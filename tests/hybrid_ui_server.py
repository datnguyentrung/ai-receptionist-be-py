"""Local browser smoke server. Real chat/action routes; deterministic external adapters.
Run only as a test process on localhost; never import this into the production app.
"""
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
spec = importlib.util.spec_from_file_location("browser_smoke_agent_api", root / "app/api/agent_api.py")
api = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = api
spec.loader.exec_module(api)
from app.core.tenant_context import TrustedTenantContext, resolve_direct_agent_context
from app.clients.java_lead_client import JavaLeadClient
from app.core.config import settings

stats = {"inference": 0, "writes": 0}
settings.INTERNAL_GATEWAY_TOKEN = "test-process-only"

async def fake_model(**kwargs):
    stats["inference"] += 1
    components = [{"id": "root", "component": "form", "title": "Ghi danh",
        "submitLabel": "Xác nhận ghi danh", "children": ["name", "phone", "dob"],
        "action": {"event": {"name": "admission.register_lead", "context": {}}}}]
    for id_, type_, field, label in [("name", "text_input", "fullName", "Họ và tên"),
        ("phone", "phone_input", "phoneNumber", "Số điện thoại"), ("dob", "date_picker", "birthDate", "Ngày sinh")]:
        components.append({"id": id_, "component": type_, "label": label, "required": True,
            "value": {"@path": "/form/" + field}})
    raw = 'Kiểm tra thông tin. Bấm Xác nhận ghi danh để gửi.' + '<a2ui-json>' + json.dumps({
        "components": components, "dataModel": {"form": {"fullName": "", "phoneNumber": "", "birthDate": ""}}}) + '</a2ui-json>'
    return raw, 'test-tenant:' + kwargs['session_id'].removeprefix('test-tenant:')

async def fake_java(self, payload):
    stats["writes"] += 1
    return {"leadId": "browser-smoke-lead", "intakeChannel": "TBOT"}

api._run_agent_once = fake_model
JavaLeadClient.create = fake_java
api.get_agent_runner = lambda: SimpleNamespace(app_name="smoke", session_service=SimpleNamespace(get_session=no_session))
async def no_session(**kwargs):
    return None

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["http://127.0.0.1:4179"], allow_methods=["*"], allow_headers=["*"])
app.include_router(api.router)
app.dependency_overrides[resolve_direct_agent_context] = lambda: TrustedTenantContext(
    tenant_id="test-tenant", user_id="test-user", user_access_token="test-caller")
@app.get("/test/stats")
async def get_stats():
    return stats

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=18765, log_level="warning")
