"""报销凭据 A4 智能布局打印智能体 - 数据模型层。

使用 pydantic v2 BaseModel 定义全部领域模型，所有时间戳默认取 time.time()，
所有枚举通过 use_enum_values=True 自动序列化为值。
"""
from __future__ import annotations

import time
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ---------------------------------------------------------------------------
# 枚举
# ---------------------------------------------------------------------------


class CredentialType(str, Enum):
    """报销凭据文件格式。"""

    PDF = "PDF"
    OFD = "OFD"
    JPEG = "JPEG"
    PNG = "PNG"
    TIFF = "TIFF"


class InvoiceType(str, Enum):
    """发票类型。"""

    VAT_GENERAL = "增值税普票"
    VAT_SPECIAL = "增值税专票"
    TRAIN_TICKET = "火车票"
    TAXI_RECEIPT = "出租车票"
    RESTAURANT = "餐饮小票"
    GENERAL_RECEIPT = "通用收据"
    UNKNOWN = "未知"


class ValidationFlag(str, Enum):
    """凭据校验标记。"""

    SEAL_EDGE_RISK = "SEAL_EDGE_RISK"
    AMOUNT_MISMATCH = "AMOUNT_MISMATCH"
    DUPLICATE_INVOICE = "DUPLICATE_INVOICE"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    EXIF_ROTATED = "EXIF_ROTATED"


# ---------------------------------------------------------------------------
# 凭据
# ---------------------------------------------------------------------------


class Credential(BaseModel):
    """报销凭据。"""

    model_config = ConfigDict(use_enum_values=True)

    id: str
    source_path: str
    format: CredentialType
    # 物理尺寸（mm）
    width: float
    height: float
    # PDF 文字型=True，扫描件/图片=False
    vector_embeddable: bool
    # 带固定方向二维码/印章的禁止旋转
    constrain_rotation: bool = False
    # 业务优先级
    priority: int = 0
    # 同报销单分组
    group_id: str | None = None
    invoice_type: InvoiceType = InvoiceType.UNKNOWN
    # 发票号码
    invoice_no: str | None = None
    # 价税合计
    amount: float | None = None
    amount_no_tax: float | None = None
    tax_amount: float | None = None
    seller: str | None = None
    invoice_date: str | None = None
    # 解析置信度（0-1）
    parse_confidence: float = 0.0
    validation_flags: list[ValidationFlag] = Field(default_factory=list)

    @field_validator("width")
    @classmethod
    def _width_positive(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("width 必须大于 0")
        return float(v)

    @field_validator("height")
    @classmethod
    def _height_positive(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("height 必须大于 0")
        return float(v)

    @field_validator("parse_confidence")
    @classmethod
    def _parse_confidence_range(cls, v: float) -> float:
        if v < 0 or v > 1:
            raise ValueError("parse_confidence 必须在 0-1 之间")
        return float(v)


# ---------------------------------------------------------------------------
# 布局策略与结果
# ---------------------------------------------------------------------------


class LayoutStrategy(BaseModel):
    """布局策略。"""

    model_config = ConfigDict(use_enum_values=True)

    # grid|maxrects|shelf
    algorithm: str = "maxrects"
    heuristic: str = "BestShortSideFit"
    allow_rotation: bool = True
    per_box_rotation_override: dict[str, bool] = Field(default_factory=dict)
    binding_side: str = "left"
    binding_width: float = 20.0
    max_pages: int | None = None
    min_per_page: int = 1
    gutter: float = 3.0
    # 独立边距字段（mm）
    margin_top: float = 10.0
    margin_right: float = 10.0
    margin_bottom: float = 10.0
    margin_left: float = 10.0
    # grid 专用
    cols: int = 2
    rows: int = 4
    # 页脚预留高度（mm），从可用高度中扣除
    footer_height: float = 0.0
    footer_content_type: str = "pageNumber"  # totalAmount|pageNumber|date|custom
    footer_custom_text: str = ""
    cut_marks: bool = True
    numbering: bool = True
    reasoning: str | None = None


class SlotLayout(BaseModel):
    """单个发票在页面上的位置（左上角原点，Y 轴向下，与 CSS 一致）。"""

    model_config = ConfigDict(use_enum_values=True)

    credential_id: str
    x: float
    y: float
    # 还原后的实际发票尺寸，不含 gutter
    width: float
    height: float
    # 0|90|180|270
    rotation: int = 0
    page_index: int = 0
    number: int = 0


class CutMark(BaseModel):
    """裁切线（相邻发票之间的虚线分割）。坐标为页面左上角原点。"""

    model_config = ConfigDict(use_enum_values=True)

    page_index: int = 0
    orientation: str = "horizontal"  # horizontal | vertical
    x1: float
    y1: float
    x2: float
    y2: float


class Footer(BaseModel):
    """页脚描述。"""

    model_config = ConfigDict(use_enum_values=True)

    content_type: str = "pageNumber"  # totalAmount|pageNumber|date|custom
    custom_text: str = ""
    height: float = 8.0


class PageLayout(BaseModel):
    """单页布局。"""

    model_config = ConfigDict(use_enum_values=True)

    index: int
    slots: list[SlotLayout] = Field(default_factory=list)
    cut_marks: list[CutMark] = Field(default_factory=list)
    footer: Footer | None = None
    width: float = 210.0
    height: float = 297.0
    footer_text: str | None = None
    footer_y: float = 5.0


class LayoutResult(BaseModel):
    """完整布局结果。"""

    model_config = ConfigDict(use_enum_values=True)

    pages: list[PageLayout] = Field(default_factory=list)
    unpacked_credential_ids: list[str] = Field(default_factory=list)
    # 总利用率（0-1）
    efficiency: float = 0.0
    strategy: LayoutStrategy = Field(default_factory=LayoutStrategy)
    timestamp: float = Field(default_factory=time.time)


# ---------------------------------------------------------------------------
# VLM 评审
# ---------------------------------------------------------------------------


class VLMReviewDimension(BaseModel):
    """评审维度评分。"""

    model_config = ConfigDict(use_enum_values=True)

    space_utilization: float
    alignment: float
    readability: float
    aesthetic_balance: float
    compliance: float


class VLMIssue(BaseModel):
    """VLM 发现的问题。"""

    model_config = ConfigDict(use_enum_values=True)

    # error|warning|info
    severity: str
    # overlap|overflow|seal-risk|cropping|misalignment|wasted-space
    type: str
    credential_id: str | None = None
    page: int | None = None
    description: str
    suggestion: str


class VLMReviewResult(BaseModel):
    """VLM 评审结果。"""

    model_config = ConfigDict(use_enum_values=True)

    # 0-1
    overall_score: float
    dimensions: VLMReviewDimension
    issues: list[VLMIssue] = Field(default_factory=list)
    # intent, satisfied, reason
    user_intent_check: dict = Field(default_factory=dict)
    timestamp: float = Field(default_factory=time.time)


# ---------------------------------------------------------------------------
# 会话与对话
# ---------------------------------------------------------------------------


class ToolInvocation(BaseModel):
    """工具调用。"""

    model_config = ConfigDict(use_enum_values=True)

    tool: str
    args: dict


class ConversationTurn(BaseModel):
    """对话轮次（主会话历史，只含推送给用户的版本和用户反馈）。"""

    model_config = ConfigDict(use_enum_values=True)

    # user|vlm-reviewer|vlm-feedback|system|finalizer
    role: str
    text: str | None = None
    # base64
    screenshot: str | None = None
    layout_json: LayoutResult | None = None
    vlm_review: VLMReviewResult | None = None
    tool_calls: list[ToolInvocation] = Field(default_factory=list)
    timestamp: float = Field(default_factory=time.time)


class LayoutSnapshot(BaseModel):
    """布局快照。"""

    model_config = ConfigDict(use_enum_values=True)

    index: int
    layout: LayoutResult
    # base64
    rendered_screenshot: str | None = None
    strategy: LayoutStrategy
    change_summary: str = ""
    timestamp: float = Field(default_factory=time.time)


class LayoutSession(BaseModel):
    """完整会话。"""

    model_config = ConfigDict(use_enum_values=True)

    session_id: str
    credentials: list[Credential] = Field(default_factory=list)
    layout_history: list[LayoutSnapshot] = Field(default_factory=list)
    current_layout_index: int = -1
    conversation_log: list[ConversationTurn] = Field(default_factory=list)
    current_strategy: LayoutStrategy = Field(default_factory=LayoutStrategy)
    finalized: bool = False


# ---------------------------------------------------------------------------
# 推送结果
# ---------------------------------------------------------------------------


class PushResult(BaseModel):
    """推送给用户的结果。"""

    model_config = ConfigDict(use_enum_values=True)

    session_id: str
    # 第几次推送
    push_index: int
    # base64 预览图
    screenshot: str
    layout: LayoutResult
    # 本次相对上次的变更说明
    change_summary: str
    vlm_review: VLMReviewResult
    pending_actions: list[str] = Field(
        default_factory=lambda: ["confirm", "adjust", "rollback"]
    )


# ---------------------------------------------------------------------------
# 自测
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    # 1. 创建一个 Credential 实例
    credential = Credential(
        id="inv-001",
        source_path="/tmp/invoices/inv-001.pdf",
        format=CredentialType.PDF,
        width=210.0,
        height=140.0,
        vector_embeddable=True,
        constrain_rotation=False,
        priority=1,
        group_id="report-2026-07",
        invoice_type=InvoiceType.VAT_GENERAL,
        invoice_no="24442000000012345678",
        amount=1000.0,
        amount_no_tax=884.96,
        tax_amount=115.04,
        seller="北京示例科技有限公司",
        invoice_date="2026-07-10",
        parse_confidence=0.95,
        validation_flags=[],
    )
    print("=" * 60)
    print("Credential:")
    print("=" * 60)
    print(credential.model_dump_json(indent=2))

    # 2. 创建一个 LayoutResult 实例
    strategy = LayoutStrategy(reasoning="单张发票直接放置在首页顶部")
    slot = SlotLayout(
        credential_id="inv-001",
        x=20.0,
        y=10.0,
        width=210.0,
        height=140.0,
        rotation=0,
        number=1,
    )
    cut_mark = CutMark(
        page_index=0,
        orientation="horizontal",
        x1=18.5, y1=152.0, x2=231.5, y2=152.0,
    )
    footer = Footer(content_type="pageNumber", custom_text="", height=8.0)
    page = PageLayout(
        index=0,
        width=210.0,
        height=297.0,
        slots=[slot],
        cut_marks=[cut_mark],
        footer=footer,
    )
    layout_result = LayoutResult(
        pages=[page],
        unpacked_credential_ids=[],
        efficiency=0.785,
        strategy=strategy,
    )
    print()
    print("=" * 60)
    print("LayoutResult:")
    print("=" * 60)
    print(layout_result.model_dump_json(indent=2))

    # 3. 校验 validator 触发
    print()
    print("=" * 60)
    print("Validator 自检:")
    print("=" * 60)
    for label, bad in [
        ("width<=0", dict(width=0.0, height=140.0)),
        ("height<=0", dict(width=210.0, height=-1.0)),
        ("confidence>1", dict(width=210.0, height=140.0, parse_confidence=1.5)),
    ]:
        try:
            Credential(
                id="bad",
                source_path="/tmp/bad.pdf",
                format=CredentialType.PDF,
                vector_embeddable=False,
                **bad,
            )
            print(f"  [{label}] 未触发校验（异常）")
        except Exception as exc:  # noqa: BLE001
            print(f"  [{label}] 已触发: {type(exc).__name__}")
