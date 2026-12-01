"""ADK Model Factory for shared Gemini configuration."""

from google.adk.models.google_llm import Gemini
from google.genai.types import HttpRetryOptions

from app.core.config import settings


def create_model(*, model_name: str | None = None) -> Gemini:
    """Khởi tạo model Gemini với cấu hình chung.

    Ghi chú kiến trúc: `attempts=1` ngăn SDK thực hiện HTTP retry ngầm vượt qua
    `ExecutionBudget`. Mọi retry 429 đều đi qua `ADKDetailedLoggerPlugin.on_model_error_callback`
    hoặc caller có kiểm soát budget rõ ràng.
    """
    return Gemini(
        model=model_name or settings.GOOGLE_ADK_HIGH_MODEL,
        client_kwargs={
            "api_key": settings.GEMINI_API_KEY,
        },
        retry_options=HttpRetryOptions(
            attempts=1,
        ),
    )


__all__ = ["create_model"]
