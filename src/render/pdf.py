from __future__ import annotations

"""PDF 合成器——用 PyMuPDF（fitz）把 LayoutResult 合成最终 PDF。"""

import sys
from pathlib import Path
from typing import TYPE_CHECKING

import fitz

if TYPE_CHECKING:
    from ..models import Credential, LayoutResult, PageLayout, SlotLayout

try:  # 支持包内导入与直接脚本执行
    from ..config import CONFIG, FONTS_DIR, MM_TO_PT
except ImportError:  # pragma: no cover - 直接执行回退
    _SRC = Path(__file__).resolve().parent.parent
    if str(_SRC) not in sys.path:
        sys.path.insert(0, str(_SRC))
    from config import CONFIG, FONTS_DIR, MM_TO_PT  # type: ignore


class PDFComposer:
    """用 PyMuPDF 把 LayoutResult 合成为最终 PDF。

    坐标系：PyMuPDF 用左上角原点、Y 向下（与 LayoutResult 一致，无需翻转）。
    尺寸单位是 pt，需要 mm_to_pt 转换（MM_TO_PT）。
    """

    def __init__(self, font_path: str | None = None):
        # 中文字体路径（用于页脚等中文文字）
        self._font_path = font_path or self._find_cjk_font()

    # ---- 对外接口 ----
    def compose(self, layout: LayoutResult, credentials: list, output_path: str) -> str:
        """合成 PDF 文件，返回 output_path。"""
        cred_by_id = {self._get(c, "id"): c for c in credentials}
        doc = fitz.open()
        try:
            pages = list(getattr(layout, "pages", []) or [])
            total = len(pages)
            for pg in pages:
                self._compose_page(pg, cred_by_id, doc, total)
            out = Path(output_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            doc.save(str(out))
        finally:
            doc.close()
        return output_path

    # ---- 单页 ----
    def _compose_page(self, page_layout, credentials, doc, total) -> fitz.Page:
        pt_w = float(page_layout.width) * MM_TO_PT
        pt_h = float(page_layout.height) * MM_TO_PT
        page = doc.new_page(width=pt_w, height=pt_h)

        # 插入中文字体（若可用），供页脚等中文文字使用
        if self._font_path and Path(self._font_path).exists():
            try:
                page.insert_font(fontfile=self._font_path, fontname="F0")
            except Exception:
                pass

        cred_by_id = credentials if isinstance(credentials, dict) else {
            self._get(c, "id"): c for c in (credentials or [])
        }

        # 嵌入凭据（PDF 矢量 / 图片）
        for slot in getattr(page_layout, "slots", []) or []:
            cred = cred_by_id.get(self._get(slot, "credential_id"))
            self._embed_credential(page, slot, cred)

        # 裁切线
        self._draw_cut_marks(page, getattr(page_layout, "cut_marks", []) or [])

        # 编号
        if getattr(CONFIG.layout.paper, "numbering", True):
            for slot in getattr(page_layout, "slots", []) or []:
                self._draw_number(page, slot)

        # 页脚
        self._draw_footer(page, page_layout, total, cred_by_id)
        return page

    # ---- 嵌入单个凭据 ----
    def _embed_credential(self, page, slot, credential) -> None:
        if credential is None:
            return
        src_path = self._get(credential, "source_path")
        if not src_path:
            return
        x0 = float(slot.x) * MM_TO_PT
        y0 = float(slot.y) * MM_TO_PT
        x1 = (float(slot.x) + float(slot.width)) * MM_TO_PT
        y1 = (float(slot.y) + float(slot.height)) * MM_TO_PT
        rect = fitz.Rect(x0, y0, x1, y1)
        fmt = (self._get(credential, "format", default="") or "").lower()
        rot = int(self._get(slot, "rotation", default=0) or 0)
        pno = int(self._get(credential, "page_num", default=0) or 0)

        if fmt == "pdf":
            # PDF：用 show_pdf_page 矢量嵌入（保留矢量）
            try:
                src_doc = fitz.open(src_path)
                try:
                    page.show_pdf_page(rect, src_doc, pno, rotate=rot)
                finally:
                    src_doc.close()
            except Exception:
                # 回退：把源 PDF 页栅格化后作为图片插入
                try:
                    src_doc = fitz.open(src_path)
                    try:
                        pix = src_doc[pno].get_pixmap(dpi=150)
                        page.insert_image(rect, pixmap=pix, rotate=rot)
                    finally:
                        src_doc.close()
                except Exception:
                    pass
        else:
            # 图片：insert_image
            try:
                page.insert_image(rect, filename=src_path, rotate=rot)
            except Exception:
                pass

    # ---- 裁切线（虚线线段）----
    def _draw_cut_marks(self, page, cut_marks) -> None:
        for cm in cut_marks or []:
            x1, y1, x2, y2, _orient = self._cut_mark_line(cm)
            try:
                page.draw_line(
                    fitz.Point(x1 * MM_TO_PT, y1 * MM_TO_PT),
                    fitz.Point(x2 * MM_TO_PT, y2 * MM_TO_PT),
                    color=(0.9, 0.3, 0.3), dashes=[2, 1], width=0.5,
                )
            except Exception:
                pass

    # ---- 编号 ----
    def _draw_number(self, page, slot) -> None:
        x_pt = (float(slot.x) + 2.0) * MM_TO_PT
        y_pt = (float(slot.y) + 2.0) * MM_TO_PT + 9.0
        text = f"#{self._get(slot, 'number', default='')}"
        try:
            page.insert_text((x_pt, y_pt), text, fontsize=10, fontname="helv", color=(0.3, 0.3, 0.3))
        except Exception:
            pass

    # ---- 页脚 ----
    def _draw_footer(self, page, page_layout, total_pages, credentials) -> None:
        cred_list = list(credentials.values()) if isinstance(credentials, dict) else list(credentials or [])
        text = self._footer_text(page_layout, total_pages, cred_list)
        if not text:
            return
        fontsize = 8
        fontname = "F0" if (self._font_path and Path(self._font_path).exists()) else "helv"
        y_pt = (float(page_layout.height) - 5.0) * MM_TO_PT
        x_center = (float(page_layout.width) / 2.0) * MM_TO_PT
        try:
            tw = fitz.get_text_length(text, fontname=fontname, fontsize=fontsize)
        except Exception:
            tw = len(text) * fontsize * 0.5
        try:
            page.insert_text(
                (x_center - tw / 2.0, y_pt), text,
                fontsize=fontsize, fontname=fontname, color=(0.5, 0.5, 0.5),
            )
        except Exception:
            pass

    # ---- 辅助 ----
    @staticmethod
    def _find_cjk_font() -> str | None:
        candidates = [
            CONFIG.font_path or "",
            str(FONTS_DIR / "NotoSansCJK-Regular.ttc") if FONTS_DIR else "",
            str(FONTS_DIR / "NotoSansSC-Regular.otf") if FONTS_DIR else "",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
            "/usr/share/fonts/wqy-microhei/wqy-microhei.ttc",
        ]
        for c in candidates:
            if c and Path(c).exists():
                return c
        return None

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
        x1 = float(PDFComposer._get(cm, "x1", default=0) or 0)
        y1 = float(PDFComposer._get(cm, "y1", default=0) or 0)
        x2 = float(PDFComposer._get(cm, "x2", default=0) or 0)
        y2 = float(PDFComposer._get(cm, "y2", default=0) or 0)
        orient = PDFComposer._get(cm, "orientation", default=None)
        if not orient:
            orient = "vertical" if abs(x2 - x1) < abs(y2 - y1) else "horizontal"
        return (x1, y1, x2, y2, orient)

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
    import tempfile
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

    tmp = Path(tempfile.mkdtemp())

    # 构造测试源 PDF
    sd = fitz.open()
    sp = sd.new_page(width=200, height=140)
    sp.insert_text((10, 30), "TEST INVOICE", fontsize=20, color=(0, 0, 0))
    src_pdf = str(tmp / "src.pdf")
    sd.save(src_pdf)
    sd.close()

    # 构造测试图片
    img_path = None
    try:
        from PIL import Image

        img = Image.new("RGB", (200, 140), (180, 220, 180))
        img_path = str(tmp / "src.png")
        img.save(img_path)
    except Exception:
        pass

    creds = [
        Credential(
            id="a", source_path=src_pdf, format=CredentialType.PDF,
            width=100, height=70, vector_embeddable=True, amount=1000.0,
        ),
    ]
    if img_path:
        creds.append(Credential(
            id="b", source_path=img_path, format=CredentialType.PNG,
            width=100, height=70, vector_embeddable=False, amount=500.0,
        ))

    strategy = LayoutStrategy(
        algorithm="maxrects",
        binding_side="left",
        binding_width=20.0,
        margin_left=10.0,
        margin_top=10.0,
        cut_marks=True,
        numbering=True,
    )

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

    out = str(tmp / "out.pdf")
    composer = PDFComposer()
    composer.compose(layout, creds, out)
    d = fitz.open(out)
    print("pdf OK, pages:", d.page_count, "page0 size(pt):", d[0].rect)
    d.close()
