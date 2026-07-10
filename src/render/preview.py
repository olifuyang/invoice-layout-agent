from __future__ import annotations

"""HTML 预览生成器——生成可在浏览器查看的 HTML 预览。"""

import html
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..models import Credential, LayoutResult, PageLayout, SlotLayout

try:  # 支持包内导入与直接脚本执行
    from ..config import CONFIG
except ImportError:  # pragma: no cover - 直接执行回退
    _SRC = Path(__file__).resolve().parent.parent
    if str(_SRC) not in sys.path:
        sys.path.insert(0, str(_SRC))
    from config import CONFIG  # type: ignore


class PreviewRenderer:
    """生成可在浏览器查看的 HTML 预览。"""

    # ---- 对外接口 ----
    def render_html(self, layout: LayoutResult, credentials: list, vlm_review=None) -> str:
        """生成完整 HTML 字符串。"""
        cred_by_id = {self._get(c, "id"): c for c in credentials}
        issue_map = self._build_issue_map(vlm_review)
        pages = list(getattr(layout, "pages", []) or [])
        binding_geom = self._binding_geometry(layout)
        total = len(pages)
        pages_html: list[str] = []
        for i, pg in enumerate(pages):
            pages_html.append(self._render_page(pg, cred_by_id, issue_map, i, total, credentials, binding_geom))
        return self._wrap_html(pages_html, layout, total)

    # ---- 单页 ----
    def _render_page(self, pg, cred_by_id, issue_map, idx, total, credentials, binding_geom) -> str:
        w = float(pg.width)
        h = float(pg.height)
        parts: list[str] = [f'<div class="layout-page" style="width:{w}mm;height:{h}mm;">']
        # 页面标题
        parts.append(f'<div class="page-title">第{idx + 1}页/共{total}页</div>')
        # 装订位
        parts.append(self._render_binding(pg, binding_geom))
        # 发票槽位
        for slot in getattr(pg, "slots", []) or []:
            cred = cred_by_id.get(self._get(slot, "credential_id"))
            parts.append(self._render_slot(slot, cred, issue_map))
        # 裁切线（红色虚线，按线段渲染：水平用 border-top，垂直用 border-left）
        for cm in getattr(pg, "cut_marks", []) or []:
            x1, y1, x2, y2, orient = self._cut_mark_line(cm)
            if orient == "vertical":
                ch = abs(y2 - y1)
                parts.append(
                    f'<div class="cut-mark cut-mark-v" style="left:{x1}mm;top:{y1}mm;'
                    f'width:0mm;height:{ch}mm;"></div>'
                )
            else:
                cw = abs(x2 - x1)
                parts.append(
                    f'<div class="cut-mark cut-mark-h" style="left:{x1}mm;top:{y1}mm;'
                    f'width:{cw}mm;height:0mm;"></div>'
                )
        # 页脚（来自 Footer 模型）
        footer = self._footer_text(pg, total, credentials)
        if footer:
            parts.append(f'<div class="footer-text">{html.escape(footer)}</div>')
        parts.append("</div>")
        return "".join(parts)

    def _render_binding(self, pg, binding_geom) -> str:
        side, bw, offset_x, offset_y = binding_geom
        if side == "none" or bw <= 0:
            return ""
        w = float(pg.width)
        h = float(pg.height)
        if side == "top":
            hh = offset_y if offset_y > 0 else bw
            style = f"left:0mm;top:0mm;width:{w}mm;height:{hh}mm;"
            return f'<div class="binding binding-h" style="{style}">装订位</div>'
        if side == "right":
            style = f"left:{w - bw}mm;top:0mm;width:{bw}mm;height:{h}mm;"
            return f'<div class="binding binding-v" style="{style}"><span>装订位</span></div>'
        # left（默认）：宽度取内容原点偏移（margin + binding）
        ww = offset_x if offset_x > 0 else bw
        style = f"left:0mm;top:0mm;width:{ww}mm;height:{h}mm;"
        return f'<div class="binding binding-v" style="{style}"><span>装订位</span></div>'

    def _render_slot(self, slot, cred, issue_map) -> str:
        x = float(slot.x)
        y = float(slot.y)
        w = float(slot.width)
        h = float(slot.height)
        is_pdf = self._is_vector_pdf(cred)
        cls = "layout-slot " + ("pdf" if is_pdf else "image")
        cid = self._get(slot, "credential_id")
        msgs = issue_map.get(cid)
        if msgs:
            cls += " has-issue"
        style = f"left:{x}mm;top:{y}mm;width:{w}mm;height:{h}mm;"
        parts = [
            f'<div class="{cls}" style="{style}" data-credential="{html.escape(str(cid))}">',
            f'<div class="slot-number">#{self._get(slot, "number", default="")}</div>',
            f'<div class="slot-size">{w:.0f}×{h:.0f}mm</div>',
        ]
        rot = self._get(slot, "rotation", default=0) or 0
        if rot:
            parts.append(f'<div class="slot-rot">旋转{int(rot)}°</div>')
        parts.append(f'<div class="slot-type">{"PDF矢量" if is_pdf else "图片"}</div>')
        if msgs:
            tip = html.escape("；".join(str(m) for m in msgs if m))
            parts.append(f'<div class="issue-tooltip">{tip}</div>')
        parts.append("</div>")
        return "".join(parts)

    # ---- HTML 外壳 ----
    def _wrap_html(self, pages_html, layout, total) -> str:
        eff = getattr(layout, "efficiency", None)
        strat = getattr(layout, "strategy", None)
        algo = self._get(strat, "algorithm", default="") if strat is not None else ""
        eff_str = ""
        if eff is not None:
            try:
                eff_str = f"{float(eff) * 100:.1f}%"
            except (TypeError, ValueError):
                eff_str = ""
        meta = ""
        if eff_str or algo:
            meta = (
                f'<div class="meta">布局策略：{html.escape(str(algo))}'
                f"　利用率：{html.escape(eff_str)}</div>"
            )
        css = self._css()
        body = "".join(pages_html)
        return (
            "<!DOCTYPE html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            "<title>报销凭据布局预览</title><style>\n" + css + "\n</style></head><body>"
            '<div class="toolbar">'
            "<button onclick=\"previewAction('confirm')\">确认</button>"
            "<button onclick=\"previewAction('adjust')\">调整</button>"
            "<button onclick=\"previewAction('rollback')\">回退</button>"
            "</div>"
            f"{meta}"
            '<div class="preview-scaler"><div class="preview-container">'
            f"{body}"
            "</div></div>"
            "<script>\n" + self._js() + "\n</script>"
            "</body></html>"
        )

    def _css(self) -> str:
        return """
* { box-sizing: border-box; }
body { margin: 0; background: #f0f2f5; font-family: "PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif; color: #333; }
.toolbar { position: sticky; top: 0; z-index: 100; display: flex; gap: 8px; padding: 10px 16px; background: #fff; border-bottom: 1px solid #e0e0e0; box-shadow: 0 1px 4px rgba(0,0,0,0.05); }
.toolbar button { padding: 6px 18px; font-size: 14px; border: 1px solid #d0d0d0; background: #fff; border-radius: 4px; cursor: pointer; }
.toolbar button:hover { background: #f5f5f5; }
.meta { text-align: center; padding: 8px; color: #666; font-size: 13px; }
.preview-scaler { width: 100%; overflow: hidden; display: flex; justify-content: center; padding: 20px 0; }
.preview-container { transform-origin: top center; }
.layout-page { position: relative; background: #fff; border: 1px solid #ccc; margin: 0 auto 24px; box-shadow: 0 2px 10px rgba(0,0,0,0.12); }
.page-title { position: absolute; top: 4px; right: 8px; font-size: 12px; font-weight: bold; color: #333; z-index: 5; }
.binding { position: absolute; background: #fff3cd; opacity: 0.55; z-index: 1; display: flex; align-items: center; justify-content: center; color: #856404; font-size: 11px; }
.binding-v span { writing-mode: vertical-rl; letter-spacing: 4px; }
.layout-slot { position: absolute; border: 1px dashed #999; z-index: 2; overflow: hidden; }
.layout-slot.pdf { background: rgba(209,236,241,0.45); }
.layout-slot.image { background: rgba(212,237,218,0.45); }
.layout-slot.has-issue { border: 2px solid #e53935; }
.slot-number { position: absolute; top: 2px; left: 4px; font-weight: bold; font-size: 12px; color: #333; }
.slot-size { position: absolute; top: 18px; left: 4px; font-size: 9px; color: #666; }
.slot-rot { position: absolute; top: 32px; left: 4px; font-size: 9px; color: #856404; }
.slot-type { position: absolute; top: 50%; left: 50%; transform: translate(-50%,-50%); font-size: 12px; color: #555; }
.cut-mark { position: absolute; z-index: 3; pointer-events: none; }
.cut-mark-h { border-top: 1px dashed #e53935; }
.cut-mark-v { border-left: 1px dashed #e53935; }
.footer-text { position: absolute; bottom: 2mm; left: 0; width: 100%; text-align: center; font-size: 8px; color: #888; }
.issue-tooltip { display: none; position: absolute; top: 100%; left: 0; background: #fff; border: 1px solid #e53935; color: #e53935; font-size: 11px; padding: 4px 6px; z-index: 20; width: 200px; white-space: normal; }
.layout-slot.has-issue:hover .issue-tooltip { display: block; }
@page { size: A4; margin: 0; }
"""

    def _js(self) -> str:
        return """
function previewAction(action){ if(window.onPreviewAction){window.onPreviewAction(action);} else {console.log('preview action:', action);} }
function fitPreview(){
  var scaler = document.querySelector('.preview-scaler');
  var container = document.querySelector('.preview-container');
  if(!scaler || !container) return;
  var firstPage = container.querySelector('.layout-page');
  if(!firstPage) return;
  var avail = scaler.clientWidth - 40;
  var pageW = firstPage.offsetWidth;
  if(pageW <= 0) return;
  var scale = Math.min(1, avail / pageW);
  container.style.transform = 'scale(' + scale + ')';
}
window.addEventListener('load', fitPreview);
window.addEventListener('resize', fitPreview);
"""

    # ---- 辅助 ----
    @staticmethod
    def _is_vector_pdf(cred) -> bool:
        if cred is None:
            return False
        fmt = (getattr(cred, "format", "") or "").lower()
        return fmt == "pdf" and bool(getattr(cred, "vector_embeddable", True))

    @staticmethod
    def _build_issue_map(vlm_review) -> dict:
        issues = []
        if vlm_review is None:
            return {}
        if isinstance(vlm_review, list):
            issues = vlm_review
        elif isinstance(vlm_review, dict):
            issues = vlm_review.get("issues", []) or []
        else:
            issues = getattr(vlm_review, "issues", []) or []
        m: dict = {}
        for it in issues:
            cid = PreviewRenderer._get(it, "credential_id", "slot_number", "credentialId", "id")
            msg = PreviewRenderer._get(it, "message", "description", "text", "issue", "reason")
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
        x1 = float(PreviewRenderer._get(cm, "x1", default=0) or 0)
        y1 = float(PreviewRenderer._get(cm, "y1", default=0) or 0)
        x2 = float(PreviewRenderer._get(cm, "x2", default=0) or 0)
        y2 = float(PreviewRenderer._get(cm, "y2", default=0) or 0)
        orient = PreviewRenderer._get(cm, "orientation", default=None)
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
    review = {"issues": [{"credential_id": "b", "message": "槽位过小"}]}

    r = PreviewRenderer()
    html_out = r.render_html(layout, creds, review)
    for token in [
        "<!DOCTYPE html>", "layout-page", "layout-slot", "pdf", "image",
        "PDF矢量", "图片", "装订位", "cut-mark", "cut-mark-h", "has-issue",
        "issue-tooltip", "footer-text", "确认", "调整", "回退", "第1页/共1页",
        "旋转90", "@page", "maxrects", "82.0%", "共 1 页",
    ]:
        assert token in html_out, f"missing {token!r}"
    print("preview OK, html length:", len(html_out))
