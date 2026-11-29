"""Export span metadata only, without prompts, tool payloads, or credentials."""

import json
from pathlib import Path

from langfuse import Langfuse
from app.core.config import settings


def main():
    records = json.loads(
        Path("docs/adaptive-runtime-benchmark.json").read_text(encoding="utf-8")
    )
    mixed_path = Path("docs/adaptive-runtime-mixed-final.json")
    if mixed_path.exists():
        records.append(json.loads(mixed_path.read_text(encoding="utf-8")))
    client = Langfuse(
        public_key=settings.LANGFUSE_PUBLIC_KEY,
        secret_key=settings.LANGFUSE_SECRET_KEY,
        base_url=settings.LANGFUSE_BASE_URL or settings.LANGFUSE_HOST,
    )
    exported = []
    allowed = {
        "id",
        "traceId",
        "parentObservationId",
        "name",
        "type",
        "startTime",
        "endTime",
        "usageDetails",
        "costDetails",
        "totalCost",
        "isRootObservation",
        "model",
        "level",
    }
    try:
        for record in records:
            response = client.api.observations.get_many(
                session_id=record["request_id"],
                limit=200,
                request_options={"timeout_in_seconds": 20, "max_retries": 0},
            )
            payload = response.model_dump(mode="json", by_alias=True)
            spans = [
                {k: v for k, v in item.items() if k in allowed}
                for item in payload.get("data", [])
            ]
            trace_ids = sorted({s.get("traceId", "") for s in spans})
            # ADK observations may carry scoped session IDs. Query the full trace
            # before assessing parent integrity or generation counts.
            complete = []
            for trace_id in trace_ids:
                page = client.api.observations.get_many(
                    trace_id=trace_id,
                    limit=200,
                    request_options={"timeout_in_seconds": 20, "max_retries": 0},
                )
                complete.extend(
                    {k: v for k, v in item.items() if k in allowed}
                    for item in page.model_dump(mode="json", by_alias=True).get(
                        "data", []
                    )
                )
            spans = complete
            exported.append({"request_id": record["request_id"], "spans": spans})
            print(
                json.dumps(
                    {
                        "request_id": record["request_id"],
                        "span_count": len(spans),
                        "trace_ids": sorted({s.get("traceId", "") for s in spans}),
                    }
                ),
                flush=True,
            )
        Path("docs/adaptive-runtime-spans.json").write_text(
            json.dumps(exported, indent=2), encoding="utf-8"
        )
    finally:
        client.shutdown()


if __name__ == "__main__":
    main()
