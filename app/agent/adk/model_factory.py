"""ADK Model Factory for shared Gemini configuration."""

from contextlib import aclosing
from time import perf_counter

from google.adk.models.google_llm import Gemini
from google.genai.types import HttpRetryOptions

from app.core.config import settings
from app.core.latency import measure_step


class TimedGemini(Gemini):
    """Separate SDK/provider time from ADK callbacks and local queueing."""

    async def _preprocess_request(self, llm_request):
        with measure_step("llm.sdk.prepare", model=self.model):
            return await super()._preprocess_request(llm_request)

    async def generate_content_async(self, llm_request, stream=False):
        with measure_step("llm.sdk", model=self.model, stream=stream) as timing:
            active_seconds = 0.0
            resumed = perf_counter()
            async with aclosing(super().generate_content_async(llm_request, stream=stream)) as responses:
                async for response in responses:
                    active_seconds += perf_counter() - resumed
                    if "firstResponseMs" not in timing:
                        timing["firstResponseMs"] = round(active_seconds * 1000, 3)
                    usage = getattr(response, "usage_metadata", None)
                    if usage is not None:
                        timing.update(
                            inputTokens=getattr(usage, "prompt_token_count", None),
                            outputTokens=getattr(usage, "candidates_token_count", None),
                            thoughtTokens=getattr(usage, "thoughts_token_count", None),
                        )
                    # Do not charge time spent by ADK consuming this response to SDK.
                    timing["sdkActiveMs"] = round(active_seconds * 1000, 3)
                    yield response
                    resumed = perf_counter()


def create_model(*, model_name: str | None = None) -> Gemini:
    """Khởi tạo model Gemini với cấu hình chung.

    Ghi chú kiến trúc: `attempts=1` ngăn SDK thực hiện HTTP retry ngầm vượt qua
    `ExecutionBudget`. Mọi retry 429 đều đi qua `ADKDetailedLoggerPlugin.on_model_error_callback`
    hoặc caller có kiểm soát budget rõ ràng.
    """
    return TimedGemini(
        model=model_name or settings.GOOGLE_ADK_HIGH_MODEL,
        client_kwargs={
            "api_key": settings.GEMINI_API_KEY,
        },
        retry_options=HttpRetryOptions(
            attempts=1,
        ),
    )


__all__ = ["create_model"]
