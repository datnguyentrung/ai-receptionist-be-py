from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.generative_ui.models import ClientCapabilities


class NoulQuestion(BaseModel):
    type: Literal["noul"] = "noul"
    instructions: str


class ChoiceQuestion(BaseModel):
    type: Literal["choice"] = "choice"
    instructions: str
    criteria: dict[str, str]


class ScoreQuestion(BaseModel):
    type: Literal["score"] = "score"
    instructions: str
    criteria: list[str] = Field(min_length=2, max_length=10)


class ClefRequest(BaseModel):
    model: Literal["clef", "clef-flash"] = "clef"
    state: str | dict[str, str]
    questions: dict[str, NoulQuestion | ChoiceQuestion | ScoreQuestion]


class NoulClefResponse(BaseModel):
    type: Literal["noul"] = "noul"
    noul: float = Field(..., description="The response from the AI model")


class ChoiceClefResponse(BaseModel):
    type: Literal["choice"] = "choice"
    choice: str = Field(..., description="The response from the AI model")
    probabilities: dict[str, float] = Field(
        ..., description="The probabilities from the AI model"
    )
    confidence: float = Field(..., description="The confidence from the AI model")


class ScoreClefResponse(BaseModel):
    type: Literal["score"] = "score"
    score: float = Field(..., description="The response from the AI model")
    legend: dict[str, str] = Field(..., description="The legend from the AI model")
    probabilities: dict[str, float] = Field(
        ..., description="The probabilities from the AI model"
    )
    confidence: float = Field(..., description="The confidence from the AI model")


class UsageClefResponse(BaseModel):
    input_tokens: int = Field(..., description="The number of prompt tokens")
    output_tokens: int = Field(..., description="The number of output tokens")


class ResultClefResponse(BaseModel):
    model: str = Field(..., description="The model used")
    answers: dict[str, NoulClefResponse | ChoiceClefResponse | ScoreClefResponse] = (
        Field(..., description="The answers")
    )
    usage: UsageClefResponse | None = Field(
        default=None, description="The token usage if provided"
    )


class RoutingAgentResponse(BaseModel):
    """Response schema for routing agent."""

    result: ResultClefResponse
    success: bool = Field(..., description="Whether the request was successful")
    errors: list[str] = Field(
        description="Any errors that occurred",
        default_factory=list,
    )
    messages: list[str] = Field(
        description="Any messages from the AI model",
        default_factory=list,
    )


class AgentFileAttachment(BaseModel):
    """Tệp đính kèm gửi vào phiên chat (ví dụ tài liệu .md/.txt để ingestion)."""

    filename: str = Field(
        min_length=1, description="Tên file hiển thị (artifact_name)."
    )
    mime_type: str = Field(
        default="text/markdown", description="Định dạng MIME của tệp."
    )
    text: str | None = Field(
        default=None, description="Nội dung văn bản UTF-8 trực tiếp."
    )
    content_base64: str | None = Field(
        default=None, description="Nội dung nhị phân mã hóa Base64."
    )
    file_path: str | None = Field(
        default=None,
        description="Đường dẫn tương đối trong repo (ví dụ: 'docs/cam_nang_taekwondo_van_quan_chi_tiet.md').",
    )


class AgentChatRequest(BaseModel):
    """Yêu cầu chat streaming qua SSE với hệ thống ADK Agent."""

    model_config = ConfigDict(populate_by_name=True)

    message: str = Field(
        default="", description="Tin nhắn của người dùng gửi tới Agent."
    )
    user_id: str = Field(
        default="default_user", min_length=1, description="Mã định danh người dùng."
    )
    session_id: str | None = Field(
        default=None,
        description="Mã phiên hội thoại (nếu bỏ trống hệ thống sẽ tự tạo UUID mới).",
    )
    conversation_id: str | None = Field(
        default=None,
        alias="conversationId",
        description="Mã hội thoại lưu trữ trong PostgreSQL (tạo mới khi gửi tin nhắn đầu tiên).",
    )
    client_message_id: str | None = Field(
        default=None,
        alias="clientMessageId",
        description="Idempotency key do client tạo cho tin nhắn người dùng.",
    )
    attachments: list[AgentFileAttachment] = Field(
        default_factory=list,
        description="Danh sách tệp đính kèm được lưu làm ADK Artifact trong session.",
    )
    stream_tokens: bool = Field(
        default=True,
        description="Phát tuần tự các khối Text/A2UI đã validate qua SSE; không phát JSON/token UI chưa hoàn chỉnh.",
    )
    capabilities: ClientCapabilities = Field(default_factory=ClientCapabilities)
    referral_journey_token: str | None = Field(
        default=None, alias="referralJourneyToken", max_length=2048
    )
    presentation_preference: Literal["AUTO", "TEXT_ONLY", "UI_ALLOWED"] = Field(
        default="AUTO", alias="presentationPreference"
    )
