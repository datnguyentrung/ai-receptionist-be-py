"""Authenticated localhost benchmark; secrets never appear in artifacts or output."""

import argparse
import json
import time
from pathlib import Path
from uuid import uuid4

import httpx

from app.core.config import settings


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000/api/v1/agent")
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--regression", action="store_true")
    args = parser.parse_args()
    headers = {
        "X-Internal-Service-Token": settings.INTERNAL_GATEWAY_TOKEN,
        "X-Tenant-Id": args.tenant,
        "X-User-Id": args.user,
    }
    records = []
    with httpx.Client(base_url=args.base_url, headers=headers, timeout=110) as client:
        manifest_response = client.get("/a2ui/catalog/manifest")
        manifest_response.raise_for_status()
        manifest = manifest_response.json()
        messages = (
            [
                "Địa chỉ cơ sở 2 ở đâu?",
                "So sánh cơ sở 1 và 2",
                "Thế học phí ở cơ sở thứ hai thì sao?",
                "So sánh hai cơ sở",
                "So sánh cơ sở 1 và 2; đồng thời cho biết thủ tục nhập học.",
                "Bé 5 tuổi khá nhút nhát, gia đình chỉ rảnh cuối tuần thì nên chọn lớp nào?",
            ]
            if args.regression
            else ["So sánh cơ sở 1 và 2"] * (args.runs + 1)
        )
        last_session = None
        for index, message in enumerate(messages):
            enabled = index < args.runs
            request_id = f"bench_{uuid4().hex[:12]}"
            started = time.perf_counter()
            session_id = last_session if args.regression and index == 2 else request_id
            response = client.post(
                "/chat",
                json={
                    "message": message,
                    "sessionId": session_id,
                    "requestId": request_id,
                    "capabilities": {
                        "supportsA2ui": enabled,
                        "supportedProtocolVersions": [manifest["protocolVersion"]],
                        "supportedCatalogIds": [manifest["catalogId"]],
                    },
                },
            )
            record = {
                "request_id": request_id,
                "a2ui_requested": enabled,
                "latency_seconds": round(time.perf_counter() - started, 3),
                "status_code": response.status_code,
            }
            if response.is_success:
                payload = response.json()
                last_session = payload["sessionId"]
                state_response = client.get("/sessions/" + payload["sessionId"])
                record["session_state_status"] = state_response.status_code
                state = (
                    state_response.json().get("state", {})
                    if state_response.is_success
                    else {}
                )
                record.update(message=message, response=payload, state=state)
            else:
                record["error"] = response.text[:1000]
            records.append(record)
            print(
                json.dumps(
                    {k: v for k, v in record.items() if k not in {"response", "state"}}
                ),
                flush=True,
            )
    output = Path(
        "docs/adaptive-runtime-regression.json"
        if args.regression
        else "docs/adaptive-runtime-benchmark.json"
    )
    output.write_text(
        json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
