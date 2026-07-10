"""打印机调用服务（打印机调用模块——可 Mock 的两个模块之一）。

提供统一接口 PrinterService，以及 Mock 实现 MockPrinterService。
真实环境替换为 RealPrinterService（接入实际打印机驱动）即可。
"""
from __future__ import annotations

import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

if TYPE_CHECKING:
    pass


# --------------------------------------------------------------------------- #
# 打印任务状态
# --------------------------------------------------------------------------- #
@dataclass
class PrintJob:
    """打印任务。"""

    job_id: str
    pdf_path: str
    printer_name: str
    copies: int = 1
    duplex: str = "none"  # none | long | short
    color: str = "color"  # color | grayscale
    status: str = "pending"  # pending | printing | completed | failed
    created_at: float = field(default_factory=time.time)
    completed_at: float | None = None
    error: str | None = None
    pages_printed: int = 0


# --------------------------------------------------------------------------- #
# 打印机服务接口
# --------------------------------------------------------------------------- #
class PrinterService:
    """打印机调用接口。真实环境由子类接入实际打印机驱动。"""

    def print(
        self,
        pdf_path: str,
        printer_name: str = "",
        copies: int = 1,
        duplex: str = "none",
        color: str = "color",
    ) -> PrintJob:
        """发送 PDF 到打印机。"""
        raise NotImplementedError

    def get_job_status(self, job_id: str) -> PrintJob | None:
        """查询打印任务状态。"""
        raise NotImplementedError

    def list_printers(self) -> list[str]:
        """列出可用打印机。"""
        raise NotImplementedError


# --------------------------------------------------------------------------- #
# Mock 打印机服务
# --------------------------------------------------------------------------- #
class MockPrinterService(PrinterService):
    """Mock 打印机服务 —— 模拟打印流程，不实际发送到打印机。

    模拟行为：
    1. 接收 PDF 路径，验证文件存在。
    2. 创建打印任务，状态从 pending → printing → completed。
    3. 返回 PrintJob 对象。
    """

    def __init__(self, config=None):
        self.config = config
        self._jobs: dict[str, PrintJob] = {}

    # ------------------------------ 对外接口 ------------------------------ #
    def print(
        self,
        pdf_path: str,
        printer_name: str = "",
        copies: int = 1,
        duplex: str = "none",
        color: str = "color",
    ) -> PrintJob:
        """模拟打印 PDF。"""
        path = Path(pdf_path)
        if not path.exists():
            raise FileNotFoundError(f"PDF 文件不存在: {pdf_path}")

        if copies < 1:
            raise ValueError(f"copies 必须 >= 1，得到 {copies}")

        if duplex not in ("none", "long", "short"):
            raise ValueError(f"duplex 必须为 none/long/short，得到 {duplex}")

        if color not in ("color", "grayscale"):
            raise ValueError(f"color 必须为 color/grayscale，得到 {color}")

        job_id = f"print-{uuid.uuid4().hex[:8]}"
        printer = printer_name or "MockPrinter-001"

        job = PrintJob(
            job_id=job_id,
            pdf_path=str(path.resolve()),
            printer_name=printer,
            copies=copies,
            duplex=duplex,
            color=color,
            status="completed",  # mock 直接完成
            created_at=time.time(),
            completed_at=time.time(),
            pages_printed=self._count_pdf_pages(str(path)),
        )
        self._jobs[job_id] = job

        print(
            f"[MockPrinter] 打印任务已完成: job_id={job_id} "
            f"printer={printer} copies={copies} duplex={duplex} color={color} "
            f"pages={job.pages_printed}"
        )
        return job

    def get_job_status(self, job_id: str) -> PrintJob | None:
        """查询打印任务状态。"""
        return self._jobs.get(job_id)

    def list_printers(self) -> list[str]:
        """列出可用打印机（mock）。"""
        return ["MockPrinter-001", "MockPrinter-002", "MockPrinter-003"]

    # ------------------------------ 辅助 ------------------------------ #
    @staticmethod
    def _count_pdf_pages(pdf_path: str) -> int:
        """统计 PDF 页数。"""
        try:
            import fitz

            doc = fitz.open(pdf_path)
            count = doc.page_count
            doc.close()
            return count
        except Exception:
            return 0


# --------------------------------------------------------------------------- #
# 工厂函数
# --------------------------------------------------------------------------- #
def create_printer_service(config=None) -> PrinterService:
    """根据配置创建打印机服务。"""
    use_mock = True
    if config and hasattr(config, "printer"):
        use_mock = config.printer.use_mock
    elif config and hasattr(config, "use_mock"):
        use_mock = config.use_mock

    if use_mock:
        return MockPrinterService(config)
    # 真实环境：接入实际打印机驱动
    # return RealPrinterService(config)
    raise NotImplementedError(
        "真实打印机服务尚未配置。请在 config 中设置 use_mock=True 或实现 RealPrinterService。"
    )


# --------------------------------------------------------------------------- #
# 自测
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    import tempfile

    import fitz

    # 创建测试 PDF
    tmp = Path(tempfile.mkdtemp())
    doc = fitz.open()
    for i in range(3):
        doc.new_page(width=595, height=842)
    pdf_path = str(tmp / "test.pdf")
    doc.save(pdf_path)
    doc.close()

    service = MockPrinterService()

    # 1. 打印
    job = service.print(pdf_path, copies=2, duplex="long", color="grayscale")
    print(f"打印任务: id={job.job_id} status={job.status} pages={job.pages_printed}")
    assert job.status == "completed"
    assert job.pages_printed == 3
    assert job.copies == 2

    # 2. 查询状态
    job2 = service.get_job_status(job.job_id)
    print(f"查询状态: {job2.status if job2 else 'NOT FOUND'}")
    assert job2 is not None
    assert job2.status == "completed"

    # 3. 列出打印机
    printers = service.list_printers()
    print(f"可用打印机: {printers}")
    assert len(printers) >= 1

    # 4. 错误场景
    try:
        service.print("/nonexistent/file.pdf")
        assert False, "应抛出 FileNotFoundError"
    except FileNotFoundError:
        print("不存在文件: 正确抛出 FileNotFoundError")

    try:
        service.print(pdf_path, copies=0)
        assert False, "应抛出 ValueError"
    except ValueError as e:
        print(f"copies=0: 正确抛出 ValueError: {e}")

    print("\nOK")
