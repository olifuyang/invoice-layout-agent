"""10 个布局工具的真实实现。

每个工具接收当前 LayoutResult 与参数，返回新的 LayoutResult。
工具执行后会自动调用 validator 校验，若不合法则抛出 LayoutValidationError。

为避免循环导入，LayoutEngine / LayoutValidator 采用延迟导入（在函数内部 import），
布局数据模型从 models.py 导入。
"""
from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from models import (  # noqa: E402
    CutMark,
    Footer,
    LayoutResult,
    LayoutStrategy,
    PageLayout,
    SlotLayout,
)

if TYPE_CHECKING:
    from models import Credential


class LayoutValidationError(Exception):
    """工具执行后校验不合法时抛出。"""


# --------------------------------------------------------------------------- #
# 通用辅助
# --------------------------------------------------------------------------- #
def _with(obj, **changes):
    """对 pydantic BaseModel 做字段替换，自动忽略不存在的字段。"""
    if hasattr(obj, "model_copy") and hasattr(type(obj), "model_fields"):
        valid = {k: v for k, v in changes.items() if k in type(obj).model_fields}
        return obj.model_copy(update=valid)
    # fallback for plain objects
    import copy

    new = copy.copy(obj)
    for k, v in changes.items():
        if hasattr(new, k):
            setattr(new, k, v)
    return new


def _import_engine_cls():
    """延迟导入 LayoutEngine。"""
    try:
        from .engine import LayoutEngine
    except ImportError:
        from engine import LayoutEngine  # type: ignore[no-redef]
    return LayoutEngine


def _import_validator_cls():
    """延迟导入 LayoutValidator。"""
    try:
        from .validator import LayoutValidator
    except ImportError:
        from validator import LayoutValidator  # type: ignore[no-redef]
    return LayoutValidator


def _make_engine(layout: LayoutResult):
    """构造 LayoutEngine，使用全局 PaperConfig。"""
    LayoutEngine = _import_engine_cls()
    from config import CONFIG

    return LayoutEngine(CONFIG.layout.paper)


def _validate_or_raise(
    layout: LayoutResult,
    credentials: "list[Credential]",
    strategy: LayoutStrategy,
):
    LayoutValidator = _import_validator_cls()
    from config import CONFIG

    validator = LayoutValidator(CONFIG.layout.paper)
    res = validator.validate(layout, credentials, strategy)
    if not res.valid:
        raise LayoutValidationError("; ".join(res.errors))
    return res


def _find_slot(layout: LayoutResult, credential_id: str) -> "tuple[int, SlotLayout | None]":
    for pi, page in enumerate(layout.pages):
        for s in page.slots:
            if s.credential_id == credential_id:
                return pi, s
    return -1, None


def _reindex_pages(pages: list[PageLayout]) -> None:
    """重排页码与 slot.page_index，保持连续。"""
    for pi, page in enumerate(pages):
        page.index = pi
        for s in page.slots:
            s.page_index = pi
        for cm in page.cut_marks:
            cm.page_index = pi


def _repack_page_or_global(
    layout: LayoutResult,
    page_idx: int,
    all_creds: "list[Credential]",
    strategy: LayoutStrategy,
) -> LayoutResult:
    """尝试只重排目标页；若放不下则退回全局重排。"""
    engine = _make_engine(layout)
    page = layout.pages[page_idx]
    page_cred_ids = [s.credential_id for s in page.slots]
    page_creds = [c for c in all_creds if c.id in page_cred_ids]

    sub = engine.solve(page_creds, strategy)
    if (
        len(sub.pages) == 1
        and len(sub.pages[0].slots) == len(page_creds)
        and not sub.unpacked_credential_ids
    ):
        # 单页放得下：替换该页
        new_pages = list(layout.pages)
        new_page = sub.pages[0]
        new_page.index = page_idx
        for s in new_page.slots:
            s.page_index = page_idx
        for cm in new_page.cut_marks:
            cm.page_index = page_idx
        new_pages[page_idx] = new_page
        result = _with(layout, pages=new_pages)
        result.efficiency = engine._compute_efficiency(new_pages, all_creds)
        return result

    # 单页放不下：全局重排
    return engine.solve(all_creds, strategy)


# --------------------------------------------------------------------------- #
# 10 个工具
# --------------------------------------------------------------------------- #
def repack_all(layout, credentials, strategy, args):
    """用指定算法重新装箱全部凭证。"""
    new_strategy = _with(
        strategy,
        algorithm=args.get("algorithm", strategy.algorithm),
        heuristic=args.get("heuristic", strategy.heuristic),
        allow_rotation=args.get("allow_rotation", strategy.allow_rotation),
    )
    engine = _make_engine(layout)
    result = engine.solve(credentials, new_strategy)
    _validate_or_raise(result, credentials, new_strategy)
    return result


def rotate_credential(layout, credentials, strategy, args):
    """旋转指定发票（0/90/180/270）。90/270 互换 width/height 后重排该页。"""
    cid = args["id"]
    degree = int(args.get("degree", 90))
    if degree % 90 != 0:
        raise LayoutValidationError(f"degree 必须为 0/90/180/270，得到 {degree}")

    page_idx, slot = _find_slot(layout, cid)
    if slot is None:
        raise LayoutValidationError(f"找不到凭证: {cid}")

    new_creds = []
    for c in credentials:
        if c.id == cid:
            if degree in (90, 270):
                new_creds.append(
                    _with(c, width=float(c.height), height=float(c.width))
                )
            else:
                new_creds.append(c)
            # rotation 记录在 slot 上而非 credential 上
        else:
            new_creds.append(c)

    result = _repack_page_or_global(layout, page_idx, new_creds, strategy)
    # 更新被旋转凭证的 rotation 字段
    if degree in (90, 270):
        for p in result.pages:
            for s in p.slots:
                if s.credential_id == cid:
                    s.rotation = (s.rotation + degree) % 360
    _validate_or_raise(result, new_creds, strategy)
    return result


def move_credential_to_page(layout, credentials, strategy, args):
    """把发票移到指定页：从原页删除，加到目标页，两页各自重排。"""
    cid = args["id"]
    target = int(args["page_index"])
    src_idx, _ = _find_slot(layout, cid)
    if src_idx < 0:
        raise LayoutValidationError(f"找不到凭证: {cid}")
    if src_idx == target:
        _validate_or_raise(layout, credentials, strategy)
        return layout
    if target < 0 or target >= len(layout.pages):
        raise LayoutValidationError(
            f"page_index {target} 越界 (0..{len(layout.pages) - 1})"
        )

    engine = _make_engine(layout)
    cred_by_id = {c.id: c for c in credentials}
    src_ids = [s.credential_id for s in layout.pages[src_idx].slots if s.credential_id != cid]
    tgt_ids = [s.credential_id for s in layout.pages[target].slots] + [cid]
    src_creds = [cred_by_id[i] for i in src_ids if i in cred_by_id]
    tgt_creds = [cred_by_id[i] for i in tgt_ids if i in cred_by_id]

    tgt_sub = engine.solve(tgt_creds, strategy)
    # 目标页放不下 -> 退回全局重排
    if (
        len(tgt_sub.pages) != 1
        or tgt_sub.unpacked_credential_ids
        or len(tgt_sub.pages[0].slots) != len(tgt_creds)
    ):
        result = engine.solve(credentials, strategy)
        _validate_or_raise(result, credentials, strategy)
        return result

    src_sub = engine.solve(src_creds, strategy) if src_creds else None

    new_pages = list(layout.pages)
    # 源页
    if src_creds and src_sub is not None and src_sub.pages:
        sp = src_sub.pages[0]
    else:
        sp = PageLayout(
            index=src_idx,
            width=layout.pages[src_idx].width,
            height=layout.pages[src_idx].height,
        )
    sp.index = src_idx
    for s in sp.slots:
        s.page_index = src_idx
    for cm in sp.cut_marks:
        cm.page_index = src_idx
    # 目标页
    tp = tgt_sub.pages[0]
    tp.index = target
    for s in tp.slots:
        s.page_index = target
    for cm in tp.cut_marks:
        cm.page_index = target
    new_pages[src_idx] = sp
    new_pages[target] = tp

    result = _with(layout, pages=new_pages)
    result.efficiency = engine._compute_efficiency(new_pages, credentials)
    _validate_or_raise(result, credentials, strategy)
    return result


def swap_credentials(layout, credentials, strategy, args):
    """交换两张发票的位置（含尺寸互换）。"""
    id1, id2 = args["id1"], args["id2"]
    p1, s1 = _find_slot(layout, id1)
    p2, s2 = _find_slot(layout, id2)
    if s1 is None:
        raise LayoutValidationError(f"找不到凭证: {id1}")
    if s2 is None:
        raise LayoutValidationError(f"找不到凭证: {id2}")
    if id1 == id2:
        return layout

    engine = _make_engine(layout)
    new_pages = [
        _with(p, slots=[_with(s) for s in p.slots], cut_marks=list(p.cut_marks))
        for p in layout.pages
    ]
    ns1 = next(s for s in new_pages[p1].slots if s.credential_id == id1)
    ns2 = next(s for s in new_pages[p2].slots if s.credential_id == id2)
    # 互换位置与尺寸（旋转随之互换）
    (
        ns1.x, ns1.y, ns1.width, ns1.height, ns1.rotation,
        ns2.x, ns2.y, ns2.width, ns2.height, ns2.rotation,
    ) = (
        ns2.x, ns2.y, ns2.width, ns2.height, ns2.rotation,
        ns1.x, ns1.y, ns1.width, ns1.height, ns1.rotation,
    )
    # 受影响页重新生成裁切线
    engine._strategy = strategy
    for pi in {p1, p2}:
        new_pages[pi].cut_marks = (
            engine._generate_cut_marks(new_pages[pi].slots, pi) if strategy.cut_marks else []
        )
    result = _with(layout, pages=new_pages, strategy=strategy)
    _validate_or_raise(result, credentials, strategy)
    return result


def adjust_margin(layout, credentials, strategy, args):
    """调整边距/装订位并重新装箱。"""
    side = args["side"]
    value = float(args["value"])
    field_map = {
        "top": "margin_top",
        "right": "margin_right",
        "bottom": "margin_bottom",
        "left": "margin_left",
        "binding": "binding_width",
    }
    if side not in field_map:
        raise LayoutValidationError(f"未知 side: {side}（可选 top/right/bottom/left/binding）")
    if value < 0:
        raise LayoutValidationError(f"value 不能为负: {value}")
    new_strategy = _with(strategy, **{field_map[side]: value})
    engine = _make_engine(layout)
    result = engine.solve(credentials, new_strategy)
    _validate_or_raise(result, credentials, new_strategy)
    return result


def set_gutter(layout, credentials, strategy, args):
    """设置间距并重新装箱。"""
    value = float(args["value"])
    if value < 0:
        raise LayoutValidationError(f"gutter 不能为负: {value}")
    new_strategy = _with(strategy, gutter=value)
    engine = _make_engine(layout)
    result = engine.solve(credentials, new_strategy)
    _validate_or_raise(result, credentials, new_strategy)
    return result


def toggle_cut_marks(layout, credentials, strategy, args):
    """开关裁切线（不重排几何，仅重生成裁切线）。"""
    enabled = bool(args.get("enabled", not strategy.cut_marks))
    new_strategy = _with(strategy, cut_marks=enabled)
    engine = _make_engine(layout)
    engine._strategy = new_strategy
    new_pages = []
    for p in layout.pages:
        cms = engine._generate_cut_marks(p.slots, p.index) if enabled else []
        new_pages.append(_with(p, cut_marks=cms))
    result = _with(layout, pages=new_pages, strategy=new_strategy)
    _validate_or_raise(result, credentials, new_strategy)
    return result


def add_footer(layout, credentials, strategy, args):
    """添加页脚（并预留高度、重新装箱）。"""
    content = args.get("content", "pageNumber")
    custom_text = args.get("custom_text", "")
    height = float(args.get("height", 8.0))
    if content not in {"totalAmount", "pageNumber", "date", "custom"}:
        raise LayoutValidationError(f"未知 content: {content}")
    footer = Footer(content_type=content, custom_text=custom_text, height=height)
    new_strategy = _with(
        strategy,
        footer_height=height,
        footer_content_type=content,
        footer_custom_text=custom_text,
    )
    engine = _make_engine(layout)
    result = engine.solve(credentials, new_strategy)
    new_pages = [_with(p, footer=footer) for p in result.pages]
    result = _with(result, pages=new_pages, strategy=new_strategy)
    _validate_or_raise(result, credentials, new_strategy)
    return result


def group_credentials_by_page(layout, credentials, strategy, args):
    """按字段分组到不同页（每组独占若干页）。"""
    group_by = args.get("group_by", "invoiceType")
    order: list[str] = []
    groups: dict[str, list] = {}
    for c in credentials:
        key = _group_key(c, group_by)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(c)

    engine = _make_engine(layout)
    all_pages: list[PageLayout] = []
    for key in order:
        sub = engine.solve(groups[key], strategy)
        for p in sub.pages:
            all_pages.append(p)
    _reindex_pages(all_pages)
    result = _with(layout, pages=all_pages, strategy=strategy)
    result.efficiency = engine._compute_efficiency(all_pages, credentials)
    _validate_or_raise(result, credentials, strategy)
    return result


def enlarge_slot(layout, credentials, strategy, args):
    """放大指定发票槽位（0.5-3.0），相邻发票自动让位（重排该页）。"""
    cid = args["id"]
    scale = float(args.get("scale", 1.0))
    if not (0.5 <= scale <= 3.0):
        raise LayoutValidationError(f"scale 必须在 0.5-3.0 之间，得到 {scale}")

    page_idx, slot = _find_slot(layout, cid)
    if slot is None:
        raise LayoutValidationError(f"找不到凭证: {cid}")

    new_creds = []
    for c in credentials:
        if c.id == cid:
            new_creds.append(
                _with(c, width=float(c.width) * scale, height=float(c.height) * scale)
            )
        else:
            new_creds.append(c)

    result = _repack_page_or_global(layout, page_idx, new_creds, strategy)
    _validate_or_raise(result, new_creds, strategy)
    return result


def _group_key(cred, group_by: str) -> str:
    if group_by == "month":
        d = getattr(cred, "date", None) or getattr(cred, "invoice_date", None)
        if d:
            return str(d)[:7]
        return str(getattr(cred, "month", "unknown"))
    if group_by == "invoiceType":
        val = getattr(cred, "invoice_type", None)
        return str(val) if val is not None else "unknown"
    return str(getattr(cred, group_by, "unknown"))


# --------------------------------------------------------------------------- #
# 工具注册表
# --------------------------------------------------------------------------- #
LAYOUT_TOOLS: list[dict] = [
    {
        "name": "repack_all",
        "description": "用指定算法（grid/maxrects/shelf）重新装箱全部凭证。",
        "parameters_schema": {
            "type": "object",
            "properties": {
                "algorithm": {"type": "string", "enum": ["grid", "maxrects", "shelf"]},
                "heuristic": {
                    "type": "string",
                    "enum": ["BestShortSideFit", "BestLongSideFit", "BestAreaFit", "BottomLeft"],
                },
                "allow_rotation": {"type": "boolean"},
            },
        },
        "handler": repack_all,
    },
    {
        "name": "rotate_credential",
        "description": "旋转指定发票（0/90/180/270 度），90/270 互换宽高并重排所在页。",
        "parameters_schema": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "degree": {"type": "integer", "enum": [0, 90, 180, 270]}},
            "required": ["id"],
        },
        "handler": rotate_credential,
    },
    {
        "name": "move_credential_to_page",
        "description": "把指定发票移到目标页，原页与目标页各自重新装箱。",
        "parameters_schema": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "page_index": {"type": "integer"}},
            "required": ["id", "page_index"],
        },
        "handler": move_credential_to_page,
    },
    {
        "name": "swap_credentials",
        "description": "交换两张发票的位置（含尺寸/旋转互换）。",
        "parameters_schema": {
            "type": "object",
            "properties": {"id1": {"type": "string"}, "id2": {"type": "string"}},
            "required": ["id1", "id2"],
        },
        "handler": swap_credentials,
    },
    {
        "name": "adjust_margin",
        "description": "调整边距或装订位（top/right/bottom/left/binding）并重新装箱。",
        "parameters_schema": {
            "type": "object",
            "properties": {
                "side": {"type": "string", "enum": ["top", "right", "bottom", "left", "binding"]},
                "value": {"type": "number"},
            },
            "required": ["side", "value"],
        },
        "handler": adjust_margin,
    },
    {
        "name": "set_gutter",
        "description": "设置发票间距并重新装箱。",
        "parameters_schema": {
            "type": "object",
            "properties": {"value": {"type": "number"}},
            "required": ["value"],
        },
        "handler": set_gutter,
    },
    {
        "name": "toggle_cut_marks",
        "description": "开启或关闭裁切线（不改变几何布局，仅重生成裁切线）。",
        "parameters_schema": {
            "type": "object",
            "properties": {"enabled": {"type": "boolean"}},
        },
        "handler": toggle_cut_marks,
    },
    {
        "name": "add_footer",
        "description": "添加页脚（totalAmount/pageNumber/date/custom），预留高度并重新装箱。",
        "parameters_schema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "enum": ["totalAmount", "pageNumber", "date", "custom"]},
                "custom_text": {"type": "string"},
                "height": {"type": "number"},
            },
        },
        "handler": add_footer,
    },
    {
        "name": "group_credentials_by_page",
        "description": "按字段（invoiceType/seller/month）分组，每组独占若干页。",
        "parameters_schema": {
            "type": "object",
            "properties": {
                "group_by": {"type": "string", "enum": ["invoiceType", "seller", "month"]}
            },
        },
        "handler": group_credentials_by_page,
    },
    {
        "name": "enlarge_slot",
        "description": "放大指定发票槽位（scale 0.5-3.0），相邻发票自动让位（重排该页）。",
        "parameters_schema": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "scale": {"type": "number", "minimum": 0.5, "maximum": 3.0}},
            "required": ["id", "scale"],
        },
        "handler": enlarge_slot,
    },
]


# --------------------------------------------------------------------------- #
# 自测
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    from dataclasses import dataclass as _dc

    from config import PaperConfig
    from engine import LayoutEngine

    @_dc
    class _Cred:
        id: str
        width: float
        height: float
        invoice_type: str = "vat"
        seller: str = "S"
        date: str = "2026-07-01"

    paper = PaperConfig()
    eng = LayoutEngine(paper)
    creds = [
        _Cred(f"c{i}", 90, 60, invoice_type="vat" if i % 2 else "train", seller=f"S{i % 2}")
        for i in range(1, 7)
    ]
    base_strategy = LayoutStrategy()
    layout = eng.solve(creds, base_strategy)
    print(f"初始: pages={len(layout.pages)} slots={sum(len(p.slots) for p in layout.pages)} eff={layout.efficiency:.3f}")

    def run(name, tool_args):
        global layout
        tool = next(t for t in LAYOUT_TOOLS if t["name"] == name)
        try:
            layout = tool["handler"](layout, creds, base_strategy, tool_args)
            n = sum(len(p.slots) for p in layout.pages)
            print(f"  [{name}] OK pages={len(layout.pages)} slots={n} eff={layout.efficiency:.3f}")
        except LayoutValidationError as e:
            print(f"  [{name}] RAISED LayoutValidationError: {e}")

    # 1. repack_all -> grid
    run("repack_all", {"algorithm": "grid"})
    # 2. repack_all -> maxrects
    run("repack_all", {"algorithm": "maxrects"})
    # 3. rotate_credential
    run("rotate_credential", {"id": "c1", "degree": 90})
    run("rotate_credential", {"id": "c1", "degree": 270})
    # 4. enlarge_slot
    run("enlarge_slot", {"id": "c2", "scale": 1.5})
    run("enlarge_slot", {"id": "c2", "scale": 1.0 / 1.5})
    # 5. set_gutter
    run("set_gutter", {"value": 5.0})
    run("set_gutter", {"value": 3.0})
    # 6. adjust_margin
    run("adjust_margin", {"side": "binding", "value": 25.0})
    run("adjust_margin", {"side": "binding", "value": 20.0})
    # 7. toggle_cut_marks
    run("toggle_cut_marks", {"enabled": False})
    ncm = sum(len(p.cut_marks) for p in layout.pages)
    print(f"    裁切线关闭后总数={ncm}")
    assert ncm == 0
    run("toggle_cut_marks", {"enabled": True})
    # 8. add_footer
    run("add_footer", {"content": "pageNumber", "height": 8.0})
    assert all(p.footer is not None for p in layout.pages)
    # 9. swap_credentials
    run("swap_credentials", {"id1": "c1", "id2": "c3"})
    # 10. group_credentials_by_page
    run("group_credentials_by_page", {"group_by": "invoiceType"})
    # 11. move_credential_to_page
    layout = eng.solve(creds, LayoutStrategy(algorithm="shelf"))
    print(f"  构造两页场景: pages={len(layout.pages)}")
    if len(layout.pages) >= 2:
        run("move_credential_to_page", {"id": "c1", "page_index": 1})

    # 12. 参数非法
    try:
        enlarge_slot(layout, creds, base_strategy, {"id": "c1", "scale": 5.0})
    except LayoutValidationError as e:
        print(f"  scale=5.0 校验: {e}")

    print("\nOK")
