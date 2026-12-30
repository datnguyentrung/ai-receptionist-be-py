from fastapi import APIRouter

from app.api.agent_api import router as agent_router
from app.api.chat_api import router as chat_router
from app.api.device_provisioning_api import router as device_provisioning_router
from app.api.esp32_signal_api import router as esp32_signal_router
from app.api.face_embedding_api import face_embedding_router
from app.api.inference_api import router as inference_router
from app.api.internal_account_deletion_api import router as internal_account_deletion_router
from app.api.knowledge_api import router as knowledge_router
from app.api.telegram_api import router as telegram_router

api_router = APIRouter()
api_router.include_router(agent_router)
api_router.include_router(chat_router)
api_router.include_router(internal_account_deletion_router)
api_router.include_router(knowledge_router)
api_router.include_router(face_embedding_router)
api_router.include_router(inference_router)
api_router.include_router(telegram_router)
api_router.include_router(device_provisioning_router)
api_router.include_router(esp32_signal_router)
