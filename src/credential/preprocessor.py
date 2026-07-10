"""凭据预处理层 —— 把上传的 PDF/图片文件解析为 Credential 对象。

负责：
- 识别文件格式（PDF / JPEG / PNG / TIFF）
- 提取物理尺寸（mm）
- 判断 PDF 是文字型（矢量可嵌入）还是扫描件（需栅格化）
- 提取基本元数据（发票号码、金额等，若可从 PDF 文本中提取）
- 生成唯一 ID
"""
from __future__ import annotations

import os
import re
import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from models import Credential, CredentialType, InvoiceType, ValidationFlag  # noqa: E402

if TYPE_CHECKING:
    pass


# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #
DEFAULT_DPI = 96.0  # 图片默认 DPI（无 EXIF 时）
PT_TO_MM = 25.4 / 72.0
INCH_TO_MM = 25.4

# 发票号码正则（8-20 位连续数字）；支持半角冒号、全角冒号、空白
_INVOICE_NO_RE = re.compile(r"发票号码[:：\s]*(\d{8,20})")
# 价税合计正则
_AMOUNT_RE = re.compile(r"价税合计[（(]大写[)）][:：\s]*([零一二三四五六七八九百千万亿拾佰仟圆元整¥\d.]+)")
_AMOUNT_NUM_RE = re.compile(r"[（(]小写[)）][:：\s]*¥?([\d,]+\.?\d*)")
# 销方名称
_SELLER_RE = re.compile(r"销售方名称[:：\s]*([\u4e00-\u9fa5a-zA-Z0-9（）()]+)")
# 开票日期
_DATE_RE = re.compile(r"开票日期[:：\s]*(\d{4}年\d{1,2}月\d{1,2}日|\d{4}-\d{2}-\d{2})")


class CredentialPreprocessor:
    """把上传的凭据文件解析为 Credential 对象。"""

    def __init__(self, upload_dir: str = "/tmp/invoice-layout-uploads"):
        self.upload_dir = Path(upload_dir)
        self.upload_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------ 对外接口 ------------------------------ #
    def process(self, file_path: str | Path, cred_id: str | None = None) -> Credential:
        """解析单个凭据文件，返回 Credential 对象。"""
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"凭据文件不存在: {path}")

        fmt = self._detect_format(path)
        if fmt == CredentialType.PDF:
            return self._process_pdf(path, cred_id)
        else:
            return self._process_image(path, fmt, cred_id)

    def process_batch(self, file_paths: list[str | Path]) -> list[Credential]:
        """批量解析凭据文件。"""
        return [self.process(fp) for fp in file_paths]

    # ------------------------------ PDF 解析 ------------------------------ #
    def _process_pdf(self, path: Path, cred_id: str | None) -> Credential:
        import fitz  # PyMuPDF

        doc = fitz.open(str(path))
        try:
            page = doc[0]
            # 页面尺寸（pt → mm）
            width_mm = page.rect.width * PT_TO_MM
            height_mm = page.rect.height * PT_TO_MM

            # 判断是否为文字型 PDF（有可提取文本则矢量可嵌入）
            text = page.get_text("text") or ""
            vector_embeddable = len(text.strip()) > 10

            # 提取元数据
            meta = self._extract_invoice_metadata(text)

            # 检查是否带有印章/图片（可能影响旋转）
            images = page.get_images(full=True)
            has_seal = self._detect_seal_risk(text, images)

            flags = []
            if has_seal:
                flags.append(ValidationFlag.SEAL_EDGE_RISK)

            invoice_type = self._detect_invoice_type(text)

            return Credential(
                id=cred_id or f"cred-{uuid.uuid4().hex[:8]}",
                source_path=str(path.resolve()),
                format=CredentialType.PDF,
                width=round(width_mm, 2),
                height=round(height_mm, 2),
                vector_embeddable=vector_embeddable,
                constrain_rotation=has_seal,
                invoice_type=invoice_type,
                invoice_no=meta.get("invoice_no"),
                amount=meta.get("amount"),
                amount_no_tax=meta.get("amount_no_tax"),
                tax_amount=meta.get("tax_amount"),
                seller=meta.get("seller"),
                invoice_date=meta.get("invoice_date"),
                parse_confidence=0.9 if meta.get("invoice_no") else 0.5,
                validation_flags=flags,
            )
        finally:
            doc.close()

    # ------------------------------ 图片解析 ------------------------------ #
    def _process_image(self, path: Path, fmt: CredentialType, cred_id: str | None) -> Credential:
        from PIL import Image
        from PIL.ExifTags import Base as ExifBase

        with Image.open(str(path)) as img:
            px_w, px_h = img.size
            # 从 EXIF 获取 DPI
            dpi = self._get_dpi(img)
            width_mm = px_w / dpi * INCH_TO_MM
            height_mm = px_h / dpi * INCH_TO_MM

            # 检测 EXIF 旋转
            exif = img.getexif() if hasattr(img, "getexif") else None
            flags = []
            rotation = 0
            if exif:
                orientation = exif.get(ExifBase.Orientation, 1)
                if orientation in (3, 4):
                    rotation = 180
                elif orientation in (5, 6):
                    rotation = 90
                elif orientation in (7, 8):
                    rotation = 270
                if rotation:
                    flags.append(ValidationFlag.EXIF_ROTATED)
                    # 旋转后宽高互换
                    if rotation in (90, 270):
                        width_mm, height_mm = height_mm, width_mm

            return Credential(
                id=cred_id or f"cred-{uuid.uuid4().hex[:8]}",
                source_path=str(path.resolve()),
                format=fmt,
                width=round(width_mm, 2),
                height=round(height_mm, 2),
                vector_embeddable=False,
                constrain_rotation=False,
                parse_confidence=0.3,
                validation_flags=flags,
            )

    # ------------------------------ 格式检测 ------------------------------ #
    @staticmethod
    def _detect_format(path: Path) -> CredentialType:
        """根据文件扩展名和 magic bytes 检测格式。"""
        ext = path.suffix.lower()
        if ext == ".pdf":
            return CredentialType.PDF
        elif ext in (".jpg", ".jpeg"):
            return CredentialType.JPEG
        elif ext == ".png":
            return CredentialType.PNG
        elif ext in (".tif", ".tiff"):
            return CredentialType.TIFF
        elif ext == ".ofd":
            return CredentialType.OFD

        # magic bytes 检测
        try:
            with open(str(path), "rb") as f:
                header = f.read(8)
            if header[:4] == b"%PDF":
                return CredentialType.PDF
            if header[:8] == b"\x89PNG\r\n\x1a\n":
                return CredentialType.PNG
            if header[:2] == b"\xff\xd8":
                return CredentialType.JPEG
            if header[:4] in (b"II*\x00", b"MM\x00*"):
                return CredentialType.TIFF
        except Exception:
            pass

        raise ValueError(f"无法识别文件格式: {path}")

    # ------------------------------ 元数据提取 ------------------------------ #
    @staticmethod
    def _extract_invoice_metadata(text: str) -> dict:
        """从 PDF 文本中提取发票元数据。"""
        meta: dict = {}

        m = _INVOICE_NO_RE.search(text)
        if m:
            meta["invoice_no"] = m.group(1)

        m = _AMOUNT_RE.search(text)
        if m:
            meta["amount_text"] = m.group(1)

        m = _AMOUNT_NUM_RE.search(text)
        if m:
            try:
                meta["amount"] = float(m.group(1).replace(",", ""))
            except ValueError:
                pass

        m = _SELLER_RE.search(text)
        if m:
            meta["seller"] = m.group(1).strip()

        m = _DATE_RE.search(text)
        if m:
            date_str = m.group(1)
            # 统一为 YYYY-MM-DD
            date_str = date_str.replace("年", "-").replace("月", "-").replace("日", "")
            meta["invoice_date"] = date_str

        return meta

    @staticmethod
    def _detect_invoice_type(text: str) -> InvoiceType:
        """从文本中推测发票类型。"""
        if "增值税专用" in text or "专票" in text:
            return InvoiceType.VAT_SPECIAL
        if "增值税普通" in text or "普票" in text:
            return InvoiceType.VAT_GENERAL
        if "火车" in text or "车票" in text:
            return InvoiceType.TRAIN_TICKET
        if "出租" in text or "打车" in text:
            return InvoiceType.TAXI_RECEIPT
        if "餐饮" in text or "餐厅" in text:
            return InvoiceType.RESTAURANT
        return InvoiceType.UNKNOWN

    @staticmethod
    def _detect_seal_risk(text: str, images: list) -> bool:
        """检测是否有印章边缘风险（含有红色印章图片或特定关键词）。

        判定规则：
        1. 文本中明确提到"印章"/"盖章"关键词 → 有风险
        2. PDF 嵌入图片数量异常多（>8 张，可能为扫描件带多个印章/签章）→ 有风险
        """
        if "印章" in text or "盖章" in text:
            return True
        if len(images) > 8:
            return True
        return False

    @staticmethod
    def _get_dpi(img) -> float:
        """从图片 EXIF 获取 DPI，失败则返回默认值。"""
        try:
            info = img.info or {}
            dpi = info.get("dpi")
            if dpi and isinstance(dpi, (tuple, list)) and len(dpi) >= 1:
                d = dpi[0]
                if d and d > 0:
                    return float(d)
        except Exception:
            pass
        return DEFAULT_DPI


# --------------------------------------------------------------------------- #
# 自测
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    import tempfile

    import fitz

    tmp = Path(tempfile.mkdtemp())

    # 1. 测试 PDF（文字型）
    doc = fitz.open()
    page = doc.new_page(width=595, height=420)  # A4 横向
    page.insert_text((50, 50), "发票号码: 24442000000012345678", fontsize=10)
    page.insert_text((50, 80), "价税合计（大写）：壹仟元整", fontsize=10)
    page.insert_text((50, 110), "（小写）：¥1000.00", fontsize=10)
    page.insert_text((50, 140), "销售方名称: 北京示例科技有限公司", fontsize=10)
    page.insert_text((50, 170), "开票日期: 2026-07-10", fontsize=10)
    pdf_path = tmp / "test_invoice.pdf"
    doc.save(str(pdf_path))
    doc.close()

    pre = CredentialPreprocessor()
    cred = pre.process(pdf_path)
    print(f"PDF 凭据: id={cred.id} format={cred.format} size={cred.width}x{cred.height}mm")
    print(f"  vector={cred.vector_embeddable} invoice_no={cred.invoice_no} amount={cred.amount}")
    print(f"  seller={cred.seller} date={cred.invoice_date} type={cred.invoice_type}")
    assert cred.format == "PDF"
    assert cred.vector_embeddable
    assert cred.invoice_no == "24442000000012345678"
    assert cred.amount == 1000.0
    assert abs(cred.width - 209.97) < 1  # 595pt → ~210mm

    # 2. 测试图片
    from PIL import Image

    img = Image.new("RGB", (1000, 700), (255, 255, 255))
    img_path = tmp / "test_receipt.jpg"
    img.save(str(img_path), "JPEG", dpi=(96, 96))

    cred2 = pre.process(img_path)
    print(f"\n图片凭据: id={cred2.id} format={cred2.format} size={cred2.width}x{cred2.height}mm")
    print(f"  vector={cred2.vector_embeddable}")
    assert cred2.format == "JPEG"
    assert not cred2.vector_embeddable
    assert abs(cred2.width - 264.58) < 1  # 1000px / 96dpi * 25.4 ≈ 264.58mm

    # 3. 批量处理
    creds = pre.process_batch([pdf_path, img_path])
    print(f"\n批量处理: {len(creds)} 张凭据")
    assert len(creds) == 2

    # 4. 不存在文件
    try:
        pre.process("/nonexistent/file.pdf")
        assert False, "应抛出 FileNotFoundError"
    except FileNotFoundError:
        print("\n不存在文件: 正确抛出 FileNotFoundError")

    print("\nOK")
