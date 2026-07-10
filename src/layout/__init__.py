"""报销凭据 A4 智能布局打印智能体 —— 布局求解层。

对外暴露：
- ``LayoutEngine``: 封装 rectpack 的布局引擎，支持 grid / maxrects / shelf 三种算法。
- ``LayoutValidator``: 布局合法性校验闸门。
- ``LAYOUT_TOOLS``: 10 个布局工具的注册表。
"""
from __future__ import annotations

from models import (
    CutMark,
    Footer,
    LayoutResult,
    LayoutStrategy,
    PageLayout,
    SlotLayout,
)

from .engine import LayoutEngine
from .tools import LAYOUT_TOOLS, LayoutValidationError
from .validator import LayoutValidator, ValidationResult

__all__ = [
    "LayoutEngine",
    "LayoutValidator",
    "ValidationResult",
    "LAYOUT_TOOLS",
    "LayoutValidationError",
    # 布局数据模型（一并导出，便于上层构造/序列化）
    "LayoutResult",
    "LayoutStrategy",
    "PageLayout",
    "SlotLayout",
    "CutMark",
    "Footer",
]
