from __future__ import annotations

"""截图生成器——把 LayoutResult 渲染成带标注的 SVG，再转 PNG（供 VLM 评审）。"""

import base64
import sys
from pathlib import Path
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape as _xml_escape

if TYPE_CHECKING:
    from ..models import Credential, LayoutResult, PageLayout, SlotLayout

try:  # 支持包内导入与直接脚本执行
    from ..config import CONFIG
except ImportError:  # pragma: no cover - 直接执行回退
    _SRC = Path(__file__).resolve().parent.parent
    if str(_SRC) not in sys.path:
        sys.path.insert(0, str(_SRC))
    from config import CONFIG  # type: ignore


class ScreenshotGenerator:
    """把 LayoutResult 渲染成带标注的 SVG，再转 PNG（给 VLM 看）。"""

    SCREENSHOT_WIDTH = 1024  # 默认截图宽度（px）

    # ---- 对外接口 ----
    def generate(self, layout: LayoutResult, credentials: list, highlight_issues: list | None = None) -> str:
        """生成带标注的 PNG 截图，返回 base64 字符串。"""
        svg = self._build_svg(layout, credentials, highlight_issues or [])
        return self._svg_to_png_base64(svg)

    # ---- SVG 构建 ----
    def _build_svg(self, layout: LayoutResult, credentials: list, highlights: list) -> str:
        cred_by_id = {self._get(c, "id"): c for c in credentials}
        issue_map = self._build_issue_map(highlights)

        pages = list(getattr(layout, "pages", []) or [])
        if not pages:
            return self._empty_svg()

        # 装订位几何从 layout.strategy 推导（PageLayout 已无 binding_offset_*）
        binding_geom = self._binding_geometry(layout)

        # 计算每页像素尺寸：scale = 1024 / page_width_mm
        page_specs = []
        for pg in pages:
            scale = self.SCREENSHOT_WIDTH / float(pg.width)
            page_specs.append((pg, scale, float(pg.width) * scale, float(pg.height) * scale))

        sep = 24  # 页间分隔高度（px）
        total_h = sum(ph for _, _, _, ph in page_specs) + sep * (len(page_specs) - 1)
        max_w = max(pw for _, _, pw, _ in page_specs)

        parts: list[str] = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{max_w:.2f}" '
            f'height="{total_h:.2f}" viewBox="0 0 {max_w:.2f} {total_h:.2f}">'
        ]

        y_cursor = 0.0
        total = len(page_specs)
        for idx, (pg, scale, pw, ph) in enumerate(page_specs):
            self._render_page_svg(parts, pg, scale, pw, ph, y_cursor, idx, total, cred_by_id, issue_map, credentials, binding_geom)
            y_cursor += ph
            if idx < total - 1:
                parts.append(
                    f'<line x1="0" y1="{y_cursor + sep / 2:.2f}" x2="{max_w:.2f}" '
                    f'y2="{y_cursor + sep / 2:.2f}" stroke="#dddddd" stroke-width="1"/>'
                )
                y_cursor += sep

        parts.append("</svg>")
        return "\n".join(parts)

    def _render_page_svg(self, parts, pg, scale, pw, ph, y_off, idx, total, cred_by_id, issue_map, credentials, binding_geom) -> None:
        # A4 页面外框（白色背景 + 灰色边框）
        parts.append(
            f'<rect x="0" y="{y_off:.2f}" width="{pw:.2f}" height="{ph:.2f}" '
            f'fill="white" stroke="#cccccc" stroke-width="2"/>'
        )
        # 页面标题"第N页/共M页"
        title = f"第{idx + 1}页/共{total}页"
        parts.append(
            f'<text x="{pw - 6:.2f}" y="{y_off + 18:.2f}" font-size="14" '
            f'font-weight="bold" fill="#333333" text-anchor="end">{_xml_escape(title)}</text>'
        )
        # 装订位区域
        self._render_binding_svg(parts, pg, scale, ph, y_off, binding_geom)
        # 发票槽位
        for slot in getattr(pg, "slots", []) or []:
            cred = cred_by_id.get(self._get(slot, "credential_id"))
            self._render_slot_svg(parts, slot, cred, scale, y_off, issue_map)
        # 裁切线（红色虚线，按线段渲染）
        for cm in getattr(pg, "cut_marks", []) or []:
            x1, y1, x2, y2, _orient = self._cut_mark_line(cm)
            parts.append(
                f'<line x1="{x1 * scale:.2f}" y1="{y_off + y1 * scale:.2f}" '
                f'x2="{x2 * scale:.2f}" y2="{y_off + y2 * scale:.2f}" '
                f'stroke="#e53935" stroke-dasharray="4,2" stroke-width="0.8"/>'
            )
        # 页脚文字（来自 Footer 模型）
        footer = self._footer_text(pg, total, credentials)
        if footer:
            parts.append(
                f'<text x="{pw / 2:.2f}" y="{y_off + ph - 8:.2f}" font-size="9" '
                f'fill="#888888" text-anchor="middle">{_xml_escape(footer)}</text>'
            )

    def _render_binding_svg(self, parts, pg, scale, ph, y_off, binding_geom) -> None:
        side, bw, offset_x, offset_y = binding_geom
        if side == "none" or bw <= 0:
            return
        pw_mm = float(pg.width)
        if side == "top":
            h_mm = offset_y if offset_y > 0 else bw
            x, y = 0.0, y_off
            w, h = pw_mm * scale, h_mm * scale
            parts.append(
                f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" '
                f'fill="#fff3cd" opacity="0.5"/>'
            )
            parts.append(
                f'<text x="{x + w / 2:.2f}" y="{y + h / 2:.2f}" font-size="12" fill="#856404" '
                f'text-anchor="middle" dominant-baseline="middle">装订位</text>'
            )
        elif side == "right":
            w = bw * scale
            x, y = pw_mm * scale - w, y_off
            h = ph
            tx, ty = x + w / 2, y + h / 2
            parts.append(
                f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" '
                f'fill="#fff3cd" opacity="0.5"/>'
            )
            parts.append(
                f'<text x="{tx:.2f}" y="{ty:.2f}" font-size="12" fill="#856404" '
                f'text-anchor="middle" dominant-baseline="middle" '
                f'transform="rotate(90 {tx:.2f} {ty:.2f})">装订位</text>'
            )
        else:  # left（默认）
            w_mm = offset_x if offset_x > 0 else bw
            x, y = 0.0, y_off
            w, h = w_mm * scale, ph
            tx, ty = x + w / 2, y + h / 2
            parts.append(
                f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" '
                f'fill="#fff3cd" opacity="0.5"/>'
            )
            parts.append(
                f'<text x="{tx:.2f}" y="{ty:.2f}" font-size="12" fill="#856404" '
                f'text-anchor="middle" dominant-baseline="middle" '
                f'transform="rotate(-90 {tx:.2f} {ty:.2f})">装订位</text>'
            )

    def _render_slot_svg(self, parts, slot, cred, scale, y_off, issue_map) -> None:
        x = float(slot.x) * scale
        y = y_off + float(slot.y) * scale
        w = float(slot.width) * scale
        h = float(slot.height) * scale
        is_pdf = self._is_vector_pdf(cred)
        bg = "#d1ecf1" if is_pdf else "#d4edda"
        label = "PDF矢量" if is_pdf else "图片"
        # 类型背景
        parts.append(
            f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" '
            f'fill="{bg}" opacity="0.4"/>'
        )
        # 灰色虚线框
        parts.append(
            f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" fill="none" '
            f'stroke="#999999" stroke-dasharray="3,3" stroke-width="1"/>'
        )
        # 编号 #N
        parts.append(
            f'<text x="{x + 5:.2f}" y="{y + 15:.2f}" font-size="14" font-weight="bold" '
            f'fill="#333333">#{self._get(slot, "number", default="")}</text>'
        )
        # 尺寸标注 WxH mm
        parts.append(
            f'<text x="{x + 5:.2f}" y="{y + 30:.2f}" font-size="10" fill="#666666">'
            f'{float(slot.width):.0f}×{float(slot.height):.0f}mm</text>'
        )
        # 旋转状态标注
        rot = self._get(slot, "rotation", default=0) or 0
        if rot:
            parts.append(
                f'<text x="{x + 5:.2f}" y="{y + 45:.2f}" font-size="10" '
                f'fill="#856404">旋转{int(rot)}°</text>'
            )
        # 类型标签（居中）
        parts.append(
            f'<text x="{x + w / 2:.2f}" y="{y + h / 2:.2f}" font-size="12" fill="#555555" '
            f'text-anchor="middle" dominant-baseline="middle">{label}</text>'
        )
        # 问题高亮：红色高亮框 + 问题标注
        cid = self._get(slot, "credential_id")
        msgs = issue_map.get(cid)
        if msgs:
            parts.append(
                f'<rect x="{x - 2:.2f}" y="{y - 2:.2f}" width="{w + 4:.2f}" height="{h + 4:.2f}" '
                f'fill="none" stroke="#e53935" stroke-width="2"/>'
            )
            for i, m in enumerate(msgs[:3]):
                parts.append(
                    f'<text x="{x + w + 6:.2f}" y="{y + 15 + i * 12:.2f}" font-size="10" '
                    f'fill="#e53935">{_xml_escape(str(m))}</text>'
                )

    # ---- PNG 转换 ----
    def _svg_to_png_base64(self, svg: str) -> str:
        """用 cairosvg 把 SVG 转成 PNG，返回 base64 字符串。"""
        import cairosvg

        png = cairosvg.svg2png(bytestring=svg.encode("utf-8"))
        return base64.b64encode(png).decode("ascii")

    # ---- 辅助 ----
    @staticmethod
    def _empty_svg() -> str:
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="60" '
            'viewBox="0 0 400 60">'
            '<rect x="0" y="0" width="400" height="60" fill="white" stroke="#cccccc" stroke-width="1"/>'
            '<text x="200" y="35" font-size="14" fill="#888888" text-anchor="middle">无布局结果</text></svg>'
        )

    @staticmethod
    def _is_vector_pdf(cred) -> bool:
        if cred is None:
            return False
        fmt = (getattr(cred, "format", "") or "").lower()
        return fmt == "pdf" and bool(getattr(cred, "vector_embeddable", True))

    @staticmethod
    def _build_issue_map(highlights: list) -> dict:
        m: dict = {}
        for it in highlights or []:
            cid = ScreenshotGenerator._get(it, "credential_id", "slot_number", "credentialId", "id")
            msg = ScreenshotGenerator._get(it, "message", "description", "text", "issue", "reason")
            if cid is not None:
                m.setdefault(cid, []).append(msg or "")
        return m

    @staticmethod
    def _get(obj, *names, default=None):
        if obj is None:
            return default
        for n in names:
            if isinstance(obj, dict):
                if n in obj:
                    return obj[n]
            elif hasattr(obj, n):
                return getattr(obj, n)
        return default

    @staticmethod
    def _cut_mark_line(cm):
        """从 CutMark 提取 (x1, y1, x2, y2, orientation)。

        CutMark 现为线段模型（page_index, orientation, x1, y1, x2, y2），
        不再是矩形。orientation 缺失时按坐标差自动推断。
        """
        if cm is None:
            return (0.0, 0.0, 0.0, 0.0, "horizontal")
        x1 = float(ScreenshotGenerator._get(cm, "x1", default=0) or 0)
        y1 = float(ScreenshotGenerator._get(cm, "y1", default=0) or 0)
        x2 = float(ScreenshotGenerator._get(cm, "x2", default=0) or 0)
        y2 = float(ScreenshotGenerator._get(cm, "y2", default=0) or 0)
        orient = ScreenshotGenerator._get(cm, "orientation", default=None)
        if not orient:
            orient = "vertical" if abs(x2 - x1) < abs(y2 - y1) else "horizontal"
        return (x1, y1, x2, y2, orient)

    @staticmethod
    def _binding_geometry(layout):
        """从 layout.strategy 推导装订位几何，返回 (side, bw, offset_x, offset_y)。

        PageLayout 已无 binding_offset_x/binding_offset_y，装订偏移按
        margin + binding 从策略计算：offset_x/offset_y 为内容区原点相对
        页面左上角的偏移（mm）。side=='none' 或 bw<=0 时 bw=0。
        strategy 缺失时回退到 CONFIG.layout.paper。
        """
        strategy = getattr(layout, "strategy", None)
        if strategy is None:
            paper = getattr(getattr(CONFIG, "layout", None), "paper", None)
            side = getattr(paper, "binding_side", "none") if paper else "none"
            bw = float(getattr(paper, "binding_width", 0) or 0) if paper else 0.0
            return (side, bw, 0.0, 0.0)
        side = getattr(strategy, "binding_side", "none") or "none"
        bw = float(getattr(strategy, "binding_width", 0) or 0)
        ml = float(getattr(strategy, "margin_left", 0) or 0)
        mt = float(getattr(strategy, "margin_top", 0) or 0)
        offset_x = ml + bw if side == "left" else 0.0
        offset_y = mt + bw if side == "top" else 0.0
        return (side, bw, offset_x, offset_y)

    def _footer_text(self, page, total_pages, credentials) -> str:
        """根据 page.footer（Footer 模型）生成页脚文本；无 Footer 时回退到 footer_text。"""
        footer = getattr(page, "footer", None)
        if footer is not None:
            ctype = self._get(footer, "content_type", default="pageNumber") or "pageNumber"
            if ctype == "pageNumber":
                idx = int(self._get(page, "index", default=0) or 0)
                return f"第 {idx + 1} 页 / 共 {total_pages} 页"
            if ctype == "totalAmount":
                total = 0.0
                for c in credentials or []:
                    amt = self._get(c, "amount")
                    if amt is None:
                        continue
                    try:
                        total += float(amt)
                    except (TypeError, ValueError):
                        pass
                return f"合计金额：¥{total:.2f}"
            if ctype == "date":
                from datetime import datetime
                return datetime.now().strftime("%Y-%m-%d")
            if ctype == "custom":
                return self._get(footer, "custom_text", default="") or ""
            return ""
        return getattr(page, "footer_text", "") or ""


if __name__ == "__main__":
    from models import (
        Credential,
        CredentialType,
        CutMark,
        Footer,
        LayoutResult,
        LayoutStrategy,
        PageLayout,
        SlotLayout,
    )

    strategy = LayoutStrategy(
        algorithm="maxrects",
        binding_side="left",
        binding_width=20.0,
        margin_left=10.0,
        margin_top=10.0,
        cut_marks=True,
        numbering=True,
    )

    creds = [
        Credential(
            id="a", source_path="/tmp/a.pdf", format=CredentialType.PDF,
            width=100, height=70, vector_embeddable=True, amount=1000.0,
        ),
        Credential(
            id="b", source_path="/tmp/b.jpg", format=CredentialType.JPEG,
            width=100, height=70, vector_embeddable=False, amount=500.0,
        ),
    ]

    page = PageLayout(
        index=0, width=210, height=297,
        slots=[
            SlotLayout(credential_id="a", x=30, y=10, width=100, height=70, rotation=0, number=1),
            SlotLayout(credential_id="b", x=30, y=90, width=100, height=70, rotation=90, number=2),
        ],
        cut_marks=[
            CutMark(page_index=0, orientation="horizontal", x1=30, y1=85, x2=130, y2=85),
        ],
        footer=Footer(content_type="pageNumber", height=8.0),
        footer_y=5.0,
    )
    layout = LayoutResult(pages=[page], efficiency=0.82, strategy=strategy)
    issues = [{"credential_id": "b", "message": "槽位过小，建议放大"}]

    gen = ScreenshotGenerator()
    svg = gen._build_svg(layout, creds, issues)
    for token in ("<svg", "装订位", "PDF矢量", "图片", "旋转90", "#1", "100×70mm",
                  "stroke-dasharray", "第1页/共1页", "共 1 页"):
        assert token in svg, f"missing {token!r} in svg"
    assert 'stroke="#e53935"' in svg  # 裁切线红色 + 高亮红色
    assert "<line " in svg  # 裁切线为线段而非矩形
    b64 = gen.generate(layout, creds, issues)
    assert isinstance(b64, str) and len(b64) > 100
    print("screenshot OK, png base64 length:", len(b64))
