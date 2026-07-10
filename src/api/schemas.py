"""API 请求/响应数据模型。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------- #
# 通用
# --------------------------------------------------------------------------- #
class ErrorResponse(BaseModel):
    """错误响应。"""
    error: str
    detail: str | None = None
    session_id: str | None = None


class HealthResponse(BaseModel):
    """健康检查响应。"""
    status: str = "ok"
    version: str = "0.1.0"
    vlm_mock: bool = True
    printer_mock: bool = True


# --------------------------------------------------------------------------- #
# 会话创建
# --------------------------------------------------------------------------- #
class SessionCreateRequest(BaseModel):
    """创建会话请求（可选指定策略，未指定用默认）。"""
    algorithm: str | None = Field(default=None, description="布局算法：grid/maxrects/shelf")
    heuristic: str | None = Field(default=None, description="启发式：BestShortSideFit 等")
    allow_rotation: bool | None = Field(default=None)
    binding_side: str | None = Field(default=None, description="left/top/none")
    binding_width: float | None = Field(default=None)
    margin_top: float | None = Field(default=None)
    margin_right: float | None = Field(default=None)
    margin_bottom: float | None = Field(default=None)
    margin_left: float | None = Field(default=None)
    gutter: float | None = Field(default=None)
    cut_marks: bool | None = Field(default=None)
    numbering: bool | None = Field(default=None)
    footer_content_type: str | None = Field(default=None, description="totalAmount/pageNumber/date/custom")
    footer_height: float | None = Field(default=None)


class SessionCreateResponse(BaseModel):
    """创建会话响应。"""
    session_id: str
    credential_count: int
    strategy: dict
    message: str = "会话已创建，请调用首次推送"


# --------------------------------------------------------------------------- #
# 推送/反馈/确认
# --------------------------------------------------------------------------- #
class FeedbackRequest(BaseModel):
    """用户反馈请求。"""
    feedback: str = Field(..., min_length=1, description="用户的自然语言反馈")


class ConfirmRequest(BaseModel):
    """确认定稿请求。"""
    auto_print: bool = Field(default=True, description="是否自动调用打印机")
    printer_name: str | None = None
    copies: int | None = Field(default=None, ge=1)
    duplex: str | None = Field(default=None, description="none/long/short")
    color: str | None = Field(default=None, description="color/grayscale")


class RollbackRequest(BaseModel):
    """回退请求。"""
    steps: int = Field(default=1, ge=1, description="回退步数")


class PushResponse(BaseModel):
    """推送响应（首次推送和反馈后推送共用）。"""
    session_id: str
    push_index: int
    screenshot_base64: str
    layout: dict
    change_summary: str
    vlm_review: dict
    pending_actions: list[str]
    preview_html: str | None = None


class ConfirmResponse(BaseModel):
    """确认定稿响应。"""
    session_id: str
    final_pdf_path: str
    summary: str
    push_index: int
    page_count: int
    efficiency: float
    print_job: dict | None = None


# --------------------------------------------------------------------------- #
# 查询
# --------------------------------------------------------------------------- #
class SessionStateResponse(BaseModel):
    """会话状态响应。"""
    session_id: str
    finalized: bool
    credential_count: int
    push_count: int
    current_push_index: int
    current_strategy: dict | None
    current_efficiency: float
    current_page_count: int
    conversation_turns: int
    last_change_summary: str


class PushHistoryItem(BaseModel):
    """推送历史项。"""
    push_index: int
    timestamp: float
    change_summary: str
    page_count: int
    efficiency: float
    algorithm: str
    is_current: bool


class PushHistoryResponse(BaseModel):
    """推送历史响应。"""
    session_id: str
    pushes: list[PushHistoryItem]


class ConversationTurnItem(BaseModel):
    """主会话历史项。"""
    turn_index: int
    role: str
    text: str | None
    has_screenshot: bool
    has_layout: bool
    review_score: float | None
    tool_calls_count: int
    timestamp: float


class MainSessionHistoryResponse(BaseModel):
    """主会话历史响应。"""
    session_id: str
    turns: list[ConversationTurnItem]
    note: str = "主会话只含推送给用户的版本和用户反馈，不含两次推送间的内部自调整版本"


class PrintersResponse(BaseModel):
    """打印机列表响应。"""
    printers: list[str]
