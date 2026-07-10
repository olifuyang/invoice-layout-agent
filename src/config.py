"""全局配置"""
from pathlib import Path
from dataclasses import dataclass, field


@dataclass(frozen=True)
class PaperConfig:
    """A4 纸张配置（单位 mm）"""
    width: float = 210.0
    height: float = 297.0
    # 默认四周边距
    margin_top: float = 10.0
    margin_bottom: float = 10.0
    margin_left: float = 10.0
    margin_right: float = 10.0
    # 默认装订位（左侧）
    binding_width: float = 20.0
    binding_side: str = "left"  # left | right | top | none
    # 默认发票间距
    gutter: float = 3.0
    # 是否画裁切线
    cut_marks: bool = True
    # 是否画编号
    numbering: bool = True


@dataclass(frozen=True)
class LayoutConfig:
    """布局引擎配置"""
    paper: PaperConfig = field(default_factory=PaperConfig)
    # 最大页数（None 表示不限）
    max_pages: int | None = None
    # 每页最少发票数
    min_per_page: int = 1
    # 默认装箱算法
    default_algorithm: str = "maxrects"
    # 默认启发式
    default_heuristic: str = "BestShortSideFit"
    # 是否允许旋转
    allow_rotation: bool = True


@dataclass(frozen=True)
class VLMConfig:
    """VLM 配置（模型调用信息模块——可 Mock）"""
    # 是否使用 Mock（真实环境改为 False 并填入 API 信息）
    use_mock: bool = True
    # 模型名称
    reviewer_model: str = "claude-3-5-sonnet"
    feedback_model: str = "claude-3-5-sonnet"
    # API Key（真实环境填入）
    api_key: str = ""
    # API Base URL
    api_base: str = ""
    # 评审最大重试次数（内部自调整会话）
    max_review_rounds: int = 3
    # 截图分辨率
    screenshot_width: int = 1024
    screenshot_dpi: int = 150


@dataclass(frozen=True)
class PrintConfig:
    """打印配置（打印机调用模块——可 Mock）"""
    use_mock: bool = True
    printer_name: str = ""
    duplex: str = "none"  # none | long | short
    color: str = "color"  # color | grayscale
    copies: int = 1


@dataclass(frozen=True)
class AppConfig:
    layout: LayoutConfig = field(default_factory=LayoutConfig)
    vlm: VLMConfig = field(default_factory=VLMConfig)
    printer: PrintConfig = field(default_factory=PrintConfig)
    # 字体文件路径（中文）
    font_path: str = ""
    # 会话存储目录
    session_dir: str = "/tmp/invoice-layout-sessions"
    # 临时文件目录
    temp_dir: str = "/tmp/invoice-layout-temp"


# 全局配置实例
CONFIG = AppConfig()

# 常量
MM_TO_PT = 72.0 / 25.4  # 1mm = 2.835pt
PT_TO_MM = 25.4 / 72.0
A4_WIDTH_PT = 595.28
A4_HEIGHT_PT = 841.89

# 项目根目录
PROJECT_ROOT = Path(__file__).parent.parent
FONTS_DIR = PROJECT_ROOT / "fonts"
TEMPLATES_DIR = PROJECT_ROOT / "templates"
STATIC_DIR = PROJECT_ROOT / "static"
