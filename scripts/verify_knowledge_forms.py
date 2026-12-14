"""Live Java -> Python -> Neo4j contract verification using disposable records.

Set E2E_PHONE/E2E_PASSWORD; run from the backend root with its virtualenv.
No access or refresh tokens are written to the report.
"""
import copy
import json
import logging
import os
import sys
import time
import uuid
from pathlib import Path

import requests
from dotenv import dotenv_values
from neo4j import GraphDatabase

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.test_knowledge_form_mapping import FORM_PAYLOADS, FORM_UPDATES

logging.getLogger("neo4j.notifications").setLevel(logging.ERROR)

BASE = os.environ.get("E2E_JAVA_URL", "http://127.0.0.1:8080/api/v1")
RUN = "E2E-FULL-" + uuid.uuid4().hex[:8]
OUTPUT = Path(os.environ.get("E2E_REPORT", str(ROOT / "logs/knowledge-full-e2e-report.json")))
session = requests.Session()
session.trust_env = False
report = {"run": RUN, "forms": [], "cleanup": []}
created = []


def request(method, path, payload=None):
    response = session.request(method, BASE + path, json=payload, timeout=45)
    try:
        data = response.json()
    except ValueError:
        data = response.text[:2000]
    return response.status_code, data


def emit(data):
    print(json.dumps(data, ensure_ascii=True), flush=True)


code, auth = request("POST", "/auth/mobile/login", {"phoneNumber": os.environ["E2E_PHONE"], "password": os.environ["E2E_PASSWORD"], "idDevice": "codex-knowledge-e2e", "platform": "WEB"})
assert code == 200, (code, auth)
tenant = auth["activeTenant"]["tenantId"]
session.headers.update({"Authorization": "Bearer " + auth["accessToken"], "X-Tenant-Id": tenant})
env = dotenv_values(ROOT / ".env")
driver = GraphDatabase.driver(env["NEO4J_URI"], auth=(env["NEO4J_USERNAME"], env["NEO4J_PASSWORD"]), connection_timeout=15)
database = env.get("NEO4J_DATABASE") or "neo4j"


def graph(item):
    with driver.session(database=database) as db:
        rows = db.run("""MATCH (v:TaekwondoSourceVersion {tenantId:$t,versionId:$i})
            OPTIONAL MATCH (v)-[:ASSERTS_FACT]->(f:TaekwondoKnowledgeFact {tenantId:$t})
            RETURN v.propertiesJson AS properties, v.scopeKey AS scope,
            v.effectiveFrom AS effective_from, v.effectiveTo AS effective_to,
            collect({name:f.fieldName,value:f.valueJson,predicate:f.predicate}) AS fields""", t=tenant, i=item).data()
        count = db.run("MATCH (n {tenantId:$t}) WHERE n.versionId=$i RETURN count(n) AS n", t=tenant, i=item).single()["n"]
        return {"nodes": count, "rows": rows}


def wait(item):
    deadline = time.monotonic() + 90
    while True:
        code, data = request("GET", "/knowledge/items/" + item)
        assert code == 200, (code, data)
        if data["status"] != "PROCESSING" or time.monotonic() >= deadline:
            return data
        time.sleep(2)


def verify(item, record, expected, phase):
    assert record["status"] == "PUBLISHED", record
    assert all(record["structured_payload"].get(k) == v for k, v in expected.items()), record
    snapshot = graph(item)
    assert len(snapshot["rows"]) == 1, snapshot
    row = snapshot["rows"][0]
    normalized = {k: v for k, v in record["structured_payload"].items() if k not in {"tenant_id", "_graph_sync"}}
    assert json.loads(row["properties"]) == normalized, snapshot
    actual_fields = {f["name"]: json.loads(f["value"]) for f in row["fields"]}
    assert actual_fields == normalized, {"actual": actual_fields, "expected": normalized}
    assert snapshot["nodes"] == len(normalized) + 2, snapshot
    assert row["scope"] == record["scope_key"], snapshot
    for key in ("effective_from", "effective_to"):
        assert row[key] == record.get(key), (row, record.get(key))
    return {"phase": phase, "status": record["status"], "version": record["version"], "field_count": len(normalized), "fields": actual_fields, "scope": row["scope"], "graph_nodes": snapshot["nodes"], "effective_from": row["effective_from"], "effective_to": row["effective_to"]}


try:
    driver.verify_connectivity()
    code, initial = request("GET", "/knowledge/items")
    assert code == 200
    report["initial_count"] = len(initial)
    # Resolve real operational IDs; never create/modify Java-owned catalog data.
    catalogs = {}
    for name in ("branches", "courses", "training-plans"):
        code, data = request("GET", "/" + name + "?size=100")
        assert code == 200, (name, code, data)
        catalogs[name] = data["content"]
    branches = [r["branchId"] for r in catalogs["branches"]]
    course = catalogs["courses"][0]["courseId"] if catalogs["courses"] else None
    plan = catalogs["training-plans"][0]["trainingPlanId"] if catalogs["training-plans"] else None
    assert branches and course and plan, "Catalog data required for reference coverage"
    for form_type, template in FORM_PAYLOADS.items():
        entry = {"form": form_type, "checks": []}
        report["forms"].append(entry)
        item = None
        try:
            payload = copy.deepcopy(template)
            payload["tenant_id"] = tenant
            for key in ("title", "name", "policy_code", "profile_code", "step_code", "rule_code"):
                if key in payload:
                    payload[key] = RUN + " " + payload[key]
            if "branch_ids" in payload: payload["branch_ids"] = branches[:2]
            if "branch_id" in payload: payload["branch_id"] = branches[0]
            if "course_id" in payload: payload["course_id"] = course
            for key in ("training_plan_ids", "applicable_plan_ids"):
                if key in payload: payload[key] = [plan]
            code, record = request("POST", "/knowledge/forms/" + form_type, payload)
            entry["create_http"] = code
            if isinstance(record, dict) and record.get("item_id"):
                item = record["item_id"]
                created.append(item)
                entry["item_id"] = item
            assert code == 202 and item, (code, record)
            record = wait(item)
            entry["checks"].append(verify(item, record, payload, "create"))
            changes = copy.deepcopy(FORM_UPDATES[form_type])
            if "branch_ids" in changes: changes["branch_ids"] = branches[-1:]
            if "branch_id" in changes: changes["branch_id"] = branches[-1]
            payload = {k: v for k, v in record["structured_payload"].items() if k != "_graph_sync"}
            payload.update(changes)
            code, data = request("PUT", "/knowledge/items/" + item + "/form", payload)
            entry["update_http"] = code
            assert code == 200, (code, data)
            record = wait(item)
            entry["checks"].append(verify(item, record, payload, "update_all_nonidentity_fields"))
            # Omit optional fields to model the web's undefined values; old data
            # must disappear instead of leaking through the previous version.
            clears = {
                "center-profile": {"title": payload.get("title"), "branch_ids": []},
                "facility-item": {"name": payload.get("name"), "category": "MAT", "description": "Thảm tập Taekwondo sau khi bỏ cơ sở"},
                "policy-rule": {"policy_code": payload.get("policy_code"), "category": "TRIAL", "title": payload.get("title"), "summary": "Chính sách học thử Taekwondo", "conditions": [], "branch_ids": []},
                "class-suitability": {"profile_code": payload.get("profile_code"), "min_age": 0, "target_goals": ["FITNESS"], "curriculum_modules": [], "training_plan_ids": []},
                "enrollment-step": {"step_code": payload.get("step_code"), "title": payload.get("title"), "description": "Đăng ký học võ Taekwondo", "step_order": 1, "required_documents": [], "training_plan_ids": []},
                "taekwondo-concept": {"name": payload.get("name"), "category": "TECHNIQUE", "description": "Kỹ thuật Taekwondo cơ bản"},
                "poomsae": {"name": payload.get("name"), "description": "Bài quyền Taekwondo cơ bản"},
                "belt-rank": {"name": payload.get("name"), "rank_order": 1, "color": "Trắng", "min_training_months": 0, "exam_requirements": [], "required_concepts": [], "required_poomsae": []},
                "discount-rule": {"rule_code": payload.get("rule_code"), "name": payload.get("name"), "discount_type": "PERCENTAGE", "discount_value": 15, "min_months": 1, "min_students": 1, "stackable": False, "priority": 0, "applicable_plan_ids": [], "branch_ids": []},
            }[form_type]
            clears["tenant_id"] = tenant
            code, data = request("PUT", "/knowledge/items/" + item + "/form", clears)
            entry["clear_http"] = code
            assert code == 200, (code, data)
            record = wait(item)
            entry["checks"].append(verify(item, record, clears, "clear_optional_fields"))
            entry["passed"] = True
        except Exception as exc:
            entry["passed"] = False
            entry["error"] = str(exc)
        finally:
            if item:
                code, data = request("DELETE", "/knowledge/items/" + item)
                after = request("GET", "/knowledge/items/" + item)[0]
                remaining = graph(item)["nodes"]
                entry["delete"] = {"http": code, "response": data, "get_after": after, "remaining_graph_nodes": remaining}
                if code == 200 and data.get("neo4j_deleted") == 1 and after == 404 and remaining == 0:
                    created.remove(item)
                else:
                    entry["passed"] = False
            emit({"form": form_type, "passed": entry.get("passed"), "phases": [x["phase"] for x in entry["checks"]], "error": entry.get("error"), "delete": entry.get("delete")})
finally:
    for item in created:
        code, data = request("DELETE", "/knowledge/items/" + item)
        report["cleanup"].append({"item_id": item, "http": code, "remaining": graph(item)["nodes"]})
    code, final = request("GET", "/knowledge/items")
    report["final_count"] = len(final) if code == 200 else None
    report["remaining_test_items"] = [r["item_id"] for r in final if r["title"].startswith(RUN)] if code == 200 else None
    report["passed"] = len(report["forms"]) == 9 and all(r.get("passed") for r in report["forms"]) and report["final_count"] == report.get("initial_count") and report["remaining_test_items"] == []
    driver.close()
    OUTPUT.parent.mkdir(exist_ok=True, parents=True)
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    emit({"report": str(OUTPUT), "passed": report["passed"], "initial_count": report.get("initial_count"), "final_count": report["final_count"]})
sys.exit(0 if report["passed"] else 1)
