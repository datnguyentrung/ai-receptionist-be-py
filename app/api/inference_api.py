from __future__ import annotations

import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from app.core.config import settings
from app.schemas.inference import ModelsListResponse, WsEnvelope
from app.services.inference.model_registry import get_inference_registry
from app.services.inference.session_pipeline import ModelInferenceSession

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/inference", tags=["Pose Inference Lab"])


@router.get("/models", response_model=ModelsListResponse)
async def list_inference_models() -> ModelsListResponse:
    """Return dynamic metadata for all models discovered in labs/models."""
    registry = get_inference_registry()
    if not registry.list_model_ids():
        registry.initialize_all()
    return ModelsListResponse(
        runtime_backend=settings.INFERENCE_RUNTIME_BACKEND,
        models=registry.list_metadata(),
    )


async def _serve_model_websocket(websocket: WebSocket, model_id: str) -> None:
    registry = get_inference_registry()
    if not registry.list_model_ids():
        registry.initialize_all()

    registered = registry.get_model(model_id)
    await websocket.accept()

    if registered is None:
        await websocket.send_json(
            {
                "type": "error",
                "session_id": "",
                "model_id": model_id,
                "seq": 1,
                "payload": {
                    "code": "MODEL_NOT_FOUND",
                    "message": f"Unknown model_id '{model_id}'. Available: {registry.list_model_ids()}",
                    "recoverable": False,
                },
            }
        )
        await websocket.close(code=1008)
        return

    session = ModelInferenceSession(websocket, registered)
    try:
        while True:
            raw_data = await websocket.receive_json()
            try:
                msg = WsEnvelope.model_validate(raw_data)
            except ValidationError as exc:
                await session._send_error("INVALID_PAYLOAD", str(exc), recoverable=True)
                continue

            msg_type = msg.type
            if msg_type == "session.init":
                await session.handle_init(msg.session_id, msg.payload)
            elif msg_type == "landmark.batch":
                await session.handle_landmark_batch(msg.payload, msg.sent_at_ms)
            elif msg_type == "stream.eos":
                await session.handle_eos(msg.payload)
            elif msg_type == "session.cancel":
                await session.handle_cancel()
            elif msg_type == "session.reset":
                await session.handle_reset()
            else:
                await session._send_error(
                    "INVALID_PAYLOAD",
                    f"Unsupported message type '{msg_type}'",
                    recoverable=True,
                )
    except WebSocketDisconnect:
        logger.info("[Inference WS] Disconnected cleanly: model=%s", model_id)
    except Exception:
        logger.exception("[Inference WS] Unexpected error: model=%s", model_id)
    finally:
        session.cleanup()


# Explicit independent WebSocket endpoints for the 3 lab models
@router.websocket("/ws/E01_LSTM")
async def ws_e01_lstm(websocket: WebSocket) -> None:
    await _serve_model_websocket(websocket, "E01_LSTM")


@router.websocket("/ws/E03_Transformer")
async def ws_e03_transformer(websocket: WebSocket) -> None:
    await _serve_model_websocket(websocket, "E03_Transformer")


@router.websocket("/ws/E06_Hybrid_Joint_Bone")
async def ws_e06_hybrid_joint_bone(websocket: WebSocket) -> None:
    await _serve_model_websocket(websocket, "E06_Hybrid_Joint_Bone")


@router.websocket("/ws/{model_id}")
async def ws_dynamic_model(websocket: WebSocket, model_id: str) -> None:
    await _serve_model_websocket(websocket, model_id)
