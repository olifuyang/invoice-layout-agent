"""布局引擎核心 —— 封装 rectpack 的装箱求解层。

坐标系约定：
- rectpack: 原点在 bin 左下角，Y 轴向上。
- LayoutResult: 原点在页面左上角，Y 轴向下（与 CSS/DOM 一致）。
- 转换: result_y = offset_y + avail_height - rectpack_y - rect_height
"""
from __future__ import annotations

import math
import os
import sys
from typing import TYPE_CHECKING

from rectpack import PackingBin, PackingMode, newPacker
from rectpack.maxrects import MaxRectsBaf, MaxRectsBl, MaxRectsBlsf, MaxRectsBssf

# config.py / models.py 位于 src/ 根目录
_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from config import PaperConfig  # noqa: E402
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


# --------------------------------------------------------------------------- #
# 布局引擎
# --------------------------------------------------------------------------- #
class LayoutEngine:
    """封装 rectpack 的 A4 布局求解器。

    支持三种算法：
    - ``maxrects``: rectpack MaxRects 装箱（默认，利用率最高）。
    - ``grid``: 固定 cols×rows 网格。
    - ``shelf``: 流式按行排列（next-fit shelf）。
    """

    _HEURISTICS = {
        "BestShortSideFit": MaxRectsBssf,
        "BestLongSideFit": MaxRectsBlsf,
        "BestAreaFit": MaxRectsBaf,
        "BottomLeft": MaxRectsBl,
    }

    def __init__(self, paper_config: PaperConfig):
        self.paper = paper_config
        self._strategy: LayoutStrategy = LayoutStrategy()

    # ------------------------------ 入口 ------------------------------ #
    def solve(self, credentials: list[Credential], strategy: LayoutStrategy) -> LayoutResult:
        """核心方法：根据策略求解布局。"""
        self._strategy = strategy
        algo = strategy.algorithm
        if algo == "grid":
            result = self._solve_grid(credentials, strategy)
        elif algo == "maxrects":
            result = self._solve_maxrects(credentials, strategy)
        elif algo == "shelf":
            result = self._solve_shelf(credentials, strategy)
        else:
            raise ValueError(f"未知的布局算法: {algo!r}（可选 grid/maxrects/shelf）")

        result.strategy = strategy
        result.efficiency = self._compute_efficiency(result.pages, credentials)
        return result

    # -------------------------- 可用区域 -------------------------- #
    def _compute_available_area(self, strategy: LayoutStrategy) -> tuple[float, float, float, float]:
        """计算可用区域 (offset_x, offset_y, width, height)。

        坐标系为页面左上角原点、Y 向下。offset 为可用区域左上角相对页面左上角的偏移。
        已扣除四周边距、装订位与页脚预留高度。
        """
        p = self.paper
        binding = strategy.binding_width if strategy.binding_side != "none" else 0.0
        left_binding = binding if strategy.binding_side == "left" else 0.0
        right_binding = binding if strategy.binding_side == "right" else 0.0
        top_binding = binding if strategy.binding_side == "top" else 0.0

        offset_x = strategy.margin_left + left_binding
        offset_y = strategy.margin_top + top_binding
        width = p.width - strategy.margin_left - strategy.margin_right - left_binding - right_binding
        height = p.height - strategy.margin_top - strategy.margin_bottom - top_binding - strategy.footer_height
        return (offset_x, offset_y, max(0.0, width), max(0.0, height))

    # ------------------------------ maxrects ------------------------------ #
    def _solve_maxrects(self, credentials: list[Credential], strategy: LayoutStrategy) -> LayoutResult:
        offset_x, offset_y, avail_w, avail_h = self._compute_available_area(strategy)
        gutter = strategy.gutter
        if avail_w <= 0 or avail_h <= 0 or not credentials:
            return LayoutResult(unpacked_credential_ids=[c.id for c in credentials])

        pack_algo = self._HEURISTICS.get(strategy.heuristic, MaxRectsBssf)
        packer = newPacker(
            mode=PackingMode.Offline,
            bin_algo=PackingBin.BBF,
            pack_algo=pack_algo,
            rotation=strategy.allow_rotation,
        )

        bin_area = avail_w * avail_h
        total_area = sum((c.width + gutter) * (c.height + gutter) for c in credentials)
        est_pages = max(1, math.ceil(total_area / bin_area) + 1) if bin_area > 0 else 1
        num_bins = est_pages if strategy.max_pages is None else min(est_pages, strategy.max_pages)
        num_bins = max(1, num_bins)

        packer.add_bin(avail_w, avail_h, num_bins)
        for c in credentials:
            packer.add_rect(c.width + gutter, c.height + gutter, rid=c.id)
        packer.pack()

        cred_by_id = {c.id: c for c in credentials}
        pages: list[PageLayout] = []
        placed_ids: set[str] = set()

        for bin_index, abin in enumerate(packer):
            slots: list[SlotLayout] = []
            for rect in abin:
                cid = rect.rid
                placed_ids.add(cid)
                cred = cred_by_id.get(cid)
                if cred is None:
                    continue
                slot_w, slot_h, rotation = self._decode_rect_size(rect, cred, gutter)
                slot_x = offset_x + rect.x
                slot_y = offset_y + avail_h - rect.y - slot_h
                slots.append(
                    SlotLayout(
                        credential_id=cid,
                        x=slot_x,
                        y=slot_y,
                        width=slot_w,
                        height=slot_h,
                        rotation=rotation,
                        page_index=bin_index,
                    )
                )
            self._assign_numbers(slots)
            cut_marks = self._generate_cut_marks(slots, bin_index) if strategy.cut_marks else []
            footer = self._make_footer(strategy) if strategy.footer_height > 0 else None
            pages.append(
                PageLayout(
                    index=bin_index,
                    slots=slots,
                    cut_marks=cut_marks,
                    footer=footer,
                    width=self.paper.width,
                    height=self.paper.height,
                )
            )

        unpacked = [c.id for c in credentials if c.id not in placed_ids]
        return LayoutResult(pages=pages, unpacked_credential_ids=unpacked)

    @staticmethod
    def _decode_rect_size(rect, cred, gutter: float) -> tuple[float, float, int]:
        """根据 rectpack rect 的实际尺寸反推凭证显示尺寸及旋转状态。"""
        cw, ch = float(cred.width), float(cred.height)
        rw = rect.width - gutter
        rh = rect.height - gutter
        tol = 1e-6
        if abs(rw - cw) < tol and abs(rh - ch) < tol:
            return cw, ch, 0
        if abs(rw - ch) < tol and abs(rh - cw) < tol:
            return ch, cw, 90
        return cw, ch, 0

    @staticmethod
    def _make_footer(strategy: LayoutStrategy) -> Footer:
        return Footer(
            content_type=strategy.footer_content_type,
            custom_text=strategy.footer_custom_text,
            height=strategy.footer_height,
        )

    # ------------------------------ grid ------------------------------ #
    def _solve_grid(self, credentials: list[Credential], strategy: LayoutStrategy) -> LayoutResult:
        offset_x, offset_y, avail_w, avail_h = self._compute_available_area(strategy)
        cols, rows = strategy.cols, strategy.rows
        if cols <= 0 or rows <= 0:
            raise ValueError(f"grid 算法要求 cols/rows 为正整数，得到 cols={cols} rows={rows}")
        cell_w = avail_w / cols
        cell_h = avail_h / rows
        per_page = cols * rows
        gutter = strategy.gutter
        pages: list[PageLayout] = []

        page_idx = 0
        for start in range(0, len(credentials), per_page):
            page_creds = credentials[start : start + per_page]
            slots: list[SlotLayout] = []
            for i, c in enumerate(page_creds):
                col = i % cols
                row = i // cols
                cell_x = offset_x + col * cell_w
                cell_y = offset_y + row * cell_h
                slot_w = min(float(c.width), max(0.0, cell_w - gutter))
                slot_h = min(float(c.height), max(0.0, cell_h - gutter))
                slot_x = cell_x + (cell_w - slot_w) / 2
                slot_y = cell_y + (cell_h - slot_h) / 2
                slots.append(
                    SlotLayout(
                        credential_id=c.id,
                        x=slot_x,
                        y=slot_y,
                        width=slot_w,
                        height=slot_h,
                        page_index=page_idx,
                    )
                )
            self._assign_numbers(slots)
            cut_marks = self._generate_cut_marks(slots, page_idx) if strategy.cut_marks else []
            footer = self._make_footer(strategy) if strategy.footer_height > 0 else None
            pages.append(
                PageLayout(
                    index=page_idx,
                    slots=slots,
                    cut_marks=cut_marks,
                    footer=footer,
                    width=self.paper.width,
                    height=self.paper.height,
                )
            )
            page_idx += 1
        return LayoutResult(pages=pages)

    # ------------------------------ shelf ------------------------------ #
    def _solve_shelf(self, credentials: list[Credential], strategy: LayoutStrategy) -> LayoutResult:
        offset_x, offset_y, avail_w, avail_h = self._compute_available_area(strategy)
        gutter = strategy.gutter
        if avail_w <= 0 or avail_h <= 0 or not credentials:
            return LayoutResult(unpacked_credential_ids=[c.id for c in credentials])

        pages: list[PageLayout] = []
        cur_page_slots: list[SlotLayout] = []
        cur_x = offset_x
        cur_y = offset_y
        row_h = 0.0
        page_idx = 0

        def flush():
            nonlocal cur_page_slots, page_idx
            self._assign_numbers(cur_page_slots)
            cut_marks = (
                self._generate_cut_marks(cur_page_slots, page_idx) if strategy.cut_marks else []
            )
            footer = self._make_footer(strategy) if strategy.footer_height > 0 else None
            pages.append(
                PageLayout(
                    index=page_idx,
                    slots=cur_page_slots,
                    cut_marks=cut_marks,
                    footer=footer,
                    width=self.paper.width,
                    height=self.paper.height,
                )
            )
            page_idx += 1
            cur_page_slots = []

        for c in credentials:
            w, h = float(c.width), float(c.height)
            rotation = 0
            if strategy.allow_rotation and w > avail_w + 1e-6 and h <= avail_w + 1e-6:
                w, h = h, w
                rotation = 90
            if cur_x + w > offset_x + avail_w + 1e-6 and cur_x > offset_x + 1e-6:
                cur_x = offset_x
                cur_y += row_h + gutter
                row_h = 0.0
            if cur_y + h > offset_y + avail_h + 1e-6 and cur_page_slots:
                flush()
                cur_x = offset_x
                cur_y = offset_y
                row_h = 0.0
            slot = SlotLayout(
                credential_id=c.id,
                x=cur_x,
                y=cur_y,
                width=w,
                height=h,
                rotation=rotation,
                page_index=page_idx,
            )
            cur_page_slots.append(slot)
            cur_x += w + gutter
            row_h = max(row_h, h)

        if cur_page_slots:
            flush()
        return LayoutResult(pages=pages)

    # -------------------------- 裁切线 / 编号 / 利用率 -------------------------- #
    def _generate_cut_marks(self, slots: list[SlotLayout], page: int) -> list[CutMark]:
        """在相邻发票之间生成裁切线（虚线分割）。"""
        if not slots:
            return []
        gutter = getattr(self._strategy, "gutter", 3.0)
        gap = max(gutter, 0.0)
        tol = gap + 1.0
        marks: list[CutMark] = []

        for s in slots:
            for other in slots:
                if other is s:
                    continue
                if abs(other.x - (s.x + s.width + gap)) < tol and _y_overlap(s, other):
                    cx = s.x + s.width + gap / 2
                    y_top = max(s.y, other.y)
                    y_bot = min(s.y + s.height, other.y + other.height)
                    if y_bot > y_top:
                        marks.append(
                            CutMark(page_index=page, orientation="vertical",
                                    x1=cx, y1=y_top, x2=cx, y2=y_bot)
                        )
                    break
            for other in slots:
                if other is s:
                    continue
                if abs(other.y - (s.y + s.height + gap)) < tol and _x_overlap(s, other):
                    cy = s.y + s.height + gap / 2
                    x_left = max(s.x, other.x)
                    x_right = min(s.x + s.width, other.x + other.width)
                    if x_right > x_left:
                        marks.append(
                            CutMark(page_index=page, orientation="horizontal",
                                    x1=x_left, y1=cy, x2=x_right, y2=cy)
                        )
                    break
        return marks

    def _assign_numbers(self, slots: list[SlotLayout]) -> None:
        """按阅读顺序（上→下、左→右）分配页内序号，从 1 开始。"""
        if not self._strategy.numbering:
            for s in slots:
                s.number = 0
            return
        ordered = sorted(slots, key=lambda s: (round(s.y, 1), s.x))
        for i, s in enumerate(ordered, 1):
            s.number = i

    def _compute_efficiency(self, pages: list[PageLayout], credentials: list[Credential]) -> float:
        """利用率 = 全部凭证面积 / (页数 × 单页可用面积)。"""
        if not pages:
            return 0.0
        _, _, avail_w, avail_h = self._compute_available_area(self._strategy)
        page_area = avail_w * avail_h * len(pages)
        if page_area <= 0:
            return 0.0
        total_cred_area = sum(float(c.width) * float(c.height) for c in credentials)
        return min(1.0, total_cred_area / page_area)


# --------------------------------------------------------------------------- #
# 几何小工具
# --------------------------------------------------------------------------- #
def _x_overlap(a: SlotLayout, b: SlotLayout) -> bool:
    return a.x < b.x + b.width - 1e-6 and b.x < a.x + a.width - 1e-6


def _y_overlap(a: SlotLayout, b: SlotLayout) -> bool:
    return a.y < b.y + b.height - 1e-6 and b.y < a.y + a.height - 1e-6


# --------------------------------------------------------------------------- #
# 自测
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    from dataclasses import dataclass as _dc

    @_dc
    class _Cred:
        id: str
        width: float
        height: float

    paper = PaperConfig()
    creds = [_Cred(f"c{i}", 90, 60) for i in range(1, 7)]

    eng = LayoutEngine(paper)
    for algo in ("maxrects", "grid", "shelf"):
        st = LayoutStrategy(algorithm=algo, cols=2, rows=3)
        res = eng.solve(creds, st)
        print(f"\n=== {algo} === pages={len(res.pages)} eff={res.efficiency:.3f} unpacked={res.unpacked_credential_ids}")
        for p in res.pages:
            print(f" page {p.index}: {len(p.slots)} slots, {len(p.cut_marks)} cutmarks")
            for s in p.slots:
                print(f"   #{s.number} {s.credential_id} x={s.x:.1f} y={s.y:.1f} w={s.width:.1f} h={s.height:.1f} rot={s.rotation}")

    # 溢出测试
    big = [_Cred("BIG", 400, 400)]
    res = eng.solve(big, LayoutStrategy())
    print(f"\n=== overflow === pages={len(res.pages)} unpacked={res.unpacked_credential_ids}")

    # 坐标系验证
    st = LayoutStrategy()
    res = eng.solve(creds, st)
    ox, oy, aw, ah = eng._compute_available_area(st)
    bad = [
        s.credential_id
        for p in res.pages
        for s in p.slots
        if not (ox - 1e-6 <= s.x and s.x + s.width <= ox + aw + 1e-6 and oy - 1e-6 <= s.y and s.y + s.height <= oy + ah + 1e-6)
    ]
    print(f"\nslots out of bounds: {bad}")
    assert not bad, "存在越界槽位"
    print("OK")
