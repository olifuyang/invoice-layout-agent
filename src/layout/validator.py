"""布局合法性校验闸门。

校验 LayoutResult 是否满足页面边界、装订位、重叠、印章边缘风险、每页最少数量等约束，
产出 ValidationResult（valid / errors / warnings）。
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from models import LayoutResult, LayoutStrategy, PageLayout, SlotLayout  # noqa: E402

if TYPE_CHECKING:
    from config import PaperConfig
    from models import Credential


@dataclass
class ValidationResult:
    """校验结果。valid 为 True 当且仅当 errors 为空。"""

    valid: bool = True
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class LayoutValidator:
    """布局合法性校验器。"""

    # 印章边缘风险阈值（mm）：凭证离可用区边界小于该值则告警。
    SEAL_EDGE_THRESHOLD = 5.0

    def __init__(self, paper_config: "PaperConfig | None" = None):
        if paper_config is None:
            from config import PaperConfig

            paper_config = PaperConfig()
        self.paper = paper_config

    # ------------------------------ 入口 ------------------------------ #
    def validate(
        self,
        layout: LayoutResult,
        credentials: "list[Credential]",
        strategy: LayoutStrategy,
    ) -> ValidationResult:
        result = ValidationResult()
        paper = self.paper
        cred_by_id = {c.id: c for c in credentials}
        avail = self._available(strategy, paper)

        for page in layout.pages:
            self._check_overflow(page, strategy, paper, avail, result)
            self._check_binding(page, strategy, paper, result)
            self._check_overlap(page, result)
            self._check_seal_risk(page, cred_by_id, avail, result)
            self._check_min_per_page(page, strategy, result)

        # 未能放入的凭证视为错误
        if layout.unpacked_credential_ids:
            result.errors.append(
                f"有 {len(layout.unpacked_credential_ids)} 张凭证未能放入: "
                f"{layout.unpacked_credential_ids}"
            )

        result.valid = len(result.errors) == 0
        return result

    # ------------------------------ 各项检查 ------------------------------ #
    def _check_overflow(self, page: PageLayout, strategy, paper, avail, result):
        """每个 slot 不超出页面可用区域（含边距）。"""
        offset_x, offset_y, avail_w, avail_h = avail
        for s in page.slots:
            if s.x < offset_x - 1e-6:
                result.errors.append(
                    f"页面 {page.index}: 凭证 {s.credential_id} 超出左边界 "
                    f"(x={s.x:.2f} < {offset_x:.2f})"
                )
            if s.y < offset_y - 1e-6:
                result.errors.append(
                    f"页面 {page.index}: 凭证 {s.credential_id} 超出上边界 "
                    f"(y={s.y:.2f} < {offset_y:.2f})"
                )
            if s.x + s.width > offset_x + avail_w + 1e-6:
                result.errors.append(
                    f"页面 {page.index}: 凭证 {s.credential_id} 超出右边界 "
                    f"(x+w={s.x + s.width:.2f} > {offset_x + avail_w:.2f})"
                )
            if s.y + s.height > offset_y + avail_h + 1e-6:
                result.errors.append(
                    f"页面 {page.index}: 凭证 {s.credential_id} 超出下边界 "
                    f"(y+h={s.y + s.height:.2f} > {offset_y + avail_h:.2f})"
                )

    def _check_binding(self, page: PageLayout, strategy, paper, result):
        """不侵入装订位（装订位 = margin + binding_width 的区域）。"""
        if strategy.binding_side == "none" or strategy.binding_width <= 0:
            return
        bw = strategy.binding_width
        for s in page.slots:
            if strategy.binding_side == "left":
                # 左侧装订位区域：[0, margin_left + bw)
                bound = strategy.margin_left + bw
                if s.x < bound - 1e-6:
                    result.errors.append(
                        f"页面 {page.index}: 凭证 {s.credential_id} 侵入左侧装订位 "
                        f"(x={s.x:.2f} < {bound:.2f})"
                    )
            elif strategy.binding_side == "right":
                # 右侧装订位区域：(page_w - margin_right - bw, page_w]
                page_w = paper.width if paper else page.width
                bound = page_w - strategy.margin_right - bw
                if s.x + s.width > bound + 1e-6:
                    result.errors.append(
                        f"页面 {page.index}: 凭证 {s.credential_id} 侵入右侧装订位 "
                        f"(x+w={s.x + s.width:.2f} > {bound:.2f})"
                    )
            elif strategy.binding_side == "top":
                # 上方装订位区域：[0, margin_top + bw)
                bound = strategy.margin_top + bw
                if s.y < bound - 1e-6:
                    result.errors.append(
                        f"页面 {page.index}: 凭证 {s.credential_id} 侵入上方装订位 "
                        f"(y={s.y:.2f} < {bound:.2f})"
                    )

    def _check_overlap(self, page: PageLayout, result):
        """同页 slots 不重叠。"""
        slots = page.slots
        n = len(slots)
        for i in range(n):
            a = slots[i]
            for j in range(i + 1, n):
                b = slots[j]
                if (
                    a.x < b.x + b.width - 1e-6
                    and b.x < a.x + a.width - 1e-6
                    and a.y < b.y + b.height - 1e-6
                    and b.y < a.y + a.height - 1e-6
                ):
                    result.errors.append(
                        f"页面 {page.index}: 凭证 {a.credential_id} 与 {b.credential_id} 重叠"
                    )

    def _check_seal_risk(self, page: PageLayout, cred_by_id, avail, result):
        """印章边缘风险检查：带 SEAL_EDGE_RISK 标记的凭证离裁切边过近则告警。"""
        offset_x, offset_y, avail_w, avail_h = avail
        threshold = self.SEAL_EDGE_THRESHOLD
        for s in page.slots:
            cred = cred_by_id.get(s.credential_id)
            if cred is None or not self._has_seal_risk(cred):
                continue
            near = []
            if s.x - offset_x < threshold:
                near.append("左")
            if (offset_x + avail_w) - (s.x + s.width) < threshold:
                near.append("右")
            if s.y - offset_y < threshold:
                near.append("上")
            if (offset_y + avail_h) - (s.y + s.height) < threshold:
                near.append("下")
            if near:
                result.warnings.append(
                    f"页面 {page.index}: 凭证 {s.credential_id} 印章靠近裁切边 "
                    f"({'/'.join(near)})"
                )

    def _check_min_per_page(self, page: PageLayout, strategy, result):
        """每页是否达到最小数量（未达标记为告警，最后一页可能合理地较少）。"""
        if strategy.min_per_page > 0 and len(page.slots) < strategy.min_per_page:
            result.warnings.append(
                f"页面 {page.index}: 仅 {len(page.slots)} 张凭证 "
                f"(要求最少 {strategy.min_per_page})"
            )

    # ------------------------------ 辅助 ------------------------------ #
    @staticmethod
    def _has_seal_risk(cred) -> bool:
        """识别凭证是否带有印章边缘风险标记。"""
        flags = getattr(cred, "validation_flags", None) or []
        try:
            return "SEAL_EDGE_RISK" in flags
        except TypeError:
            pass
        return bool(getattr(cred, "seal_edge_risk", False))

    def _available(self, strategy, paper):
        """计算可用区域 (offset_x, offset_y, width, height)。"""
        p = paper
        if p is None:
            from config import PaperConfig

            p = PaperConfig()
        binding = strategy.binding_width if strategy.binding_side != "none" else 0.0
        left_binding = binding if strategy.binding_side == "left" else 0.0
        right_binding = binding if strategy.binding_side == "right" else 0.0
        top_binding = binding if strategy.binding_side == "top" else 0.0
        offset_x = strategy.margin_left + left_binding
        offset_y = strategy.margin_top + top_binding
        width = p.width - strategy.margin_left - strategy.margin_right - left_binding - right_binding
        height = (
            p.height - strategy.margin_top - strategy.margin_bottom - top_binding - strategy.footer_height
        )
        return (offset_x, offset_y, max(0.0, width), max(0.0, height))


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
        validation_flags: list = None
        seal_edge_risk: bool = False

    paper = PaperConfig()
    eng = LayoutEngine(paper)
    validator = LayoutValidator(paper)

    creds = [_Cred(f"c{i}", 90, 60) for i in range(1, 7)]
    st = LayoutStrategy()
    res = eng.solve(creds, st)
    vr = validator.validate(res, creds, st)
    print(f"正常布局: valid={vr.valid} errors={vr.errors} warnings={vr.warnings}")
    assert vr.valid, vr.errors

    # 1) 越界测试
    bad_page = PageLayout(
        index=0,
        slots=[SlotLayout(credential_id="c1", x=5, y=5, width=200, height=280)],
        width=210, height=297,
    )
    bad_res = LayoutResult(pages=[bad_page], strategy=st)
    vr = validator.validate(bad_res, creds, st)
    print(f"越界测试: valid={vr.valid} errors={len(vr.errors)}")
    assert not vr.valid and any("超出" in e for e in vr.errors)

    # 2) 重叠测试
    ov_page = PageLayout(
        index=0,
        slots=[
            SlotLayout(credential_id="c1", x=30, y=30, width=90, height=60),
            SlotLayout(credential_id="c2", x=50, y=50, width=90, height=60),
        ],
        width=210, height=297,
    )
    ov_res = LayoutResult(pages=[ov_page], strategy=st)
    vr = validator.validate(ov_res, creds[:2], st)
    print(f"重叠测试: valid={vr.valid} errors={len(vr.errors)}")
    assert not vr.valid and any("重叠" in e for e in vr.errors)

    # 3) 装订位测试（margin_left=10 + binding_width=20 = 30，x=5 侵入装订位）
    bind_page = PageLayout(
        index=0,
        slots=[SlotLayout(credential_id="c1", x=5, y=30, width=90, height=60)],
        width=210, height=297,
    )
    bind_res = LayoutResult(pages=[bind_page], strategy=st)
    vr = validator.validate(bind_res, creds[:1], st)
    print(f"装订位测试: valid={vr.valid} errors={len(vr.errors)}")
    assert not vr.valid and any("装订位" in e for e in vr.errors)

    # 4) 印章边缘风险测试
    seal_cred = _Cred("seal1", 90, 60, validation_flags=["SEAL_EDGE_RISK"])
    seal_page = PageLayout(
        index=0,
        slots=[SlotLayout(credential_id="seal1", x=32, y=12, width=90, height=60)],
        width=210, height=297,
    )
    seal_res = LayoutResult(pages=[seal_page], strategy=st)
    vr = validator.validate(seal_res, [seal_cred], st)
    print(f"印章风险测试: valid={vr.valid} warnings={len(vr.warnings)}")
    assert vr.valid and any("印章" in w for w in vr.warnings)

    # 5) 每页最少数量测试
    sparse_st = LayoutStrategy(min_per_page=4)
    sparse_page = PageLayout(
        index=0,
        slots=[SlotLayout(credential_id="c1", x=30, y=30, width=90, height=60)],
        width=210, height=297,
    )
    sparse_res = LayoutResult(pages=[sparse_page], strategy=sparse_st)
    vr = validator.validate(sparse_res, creds[:1], sparse_st)
    print(f"最少数量测试: valid={vr.valid} warnings={len(vr.warnings)}")
    assert vr.valid and any("最少" in w for w in vr.warnings)

    # 6) unpacked 测试
    big = [_Cred("BIG", 400, 400)]
    res = eng.solve(big, st)
    vr = validator.validate(res, big, st)
    print(f"未放入测试: valid={vr.valid} errors={vr.errors}")
    assert not vr.valid

    print("\nOK")
