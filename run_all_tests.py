"""全模块综合测试 —— 验证引擎+工具+校验+会话+VLM+渲染+API 的端到端流程。

运行方式：uv run python run_all_tests.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

# 把 src 加入 path
_SRC = Path(__file__).parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import fitz  # noqa: E402
from PIL import Image  # noqa: E402

from config import CONFIG  # noqa: E402
from credential.preprocessor import CredentialPreprocessor  # noqa: E402
from layout.engine import LayoutEngine  # noqa: E402
from layout.tools import LAYOUT_TOOLS, LayoutValidationError  # noqa: E402
from layout.validator import LayoutValidator  # noqa: E402
from models import (  # noqa: E402
    Credential,
    CredentialType,
    InvoiceType,
    LayoutStrategy,
)
from render.pdf import PDFComposer  # noqa: E402
from render.preview import PreviewRenderer  # noqa: E402
from render.screenshot import ScreenshotGenerator  # noqa: E402
from session.manager import SessionManager  # noqa: E402
from vlm.agent import VLMAgent  # noqa: E402


# --------------------------------------------------------------------------- #
# 测试辅助
# --------------------------------------------------------------------------- #
PASS = "\033[32m✓\033[0m"
FAIL = "\033[31m✗\033[0m"
INFO = "\033[36mℹ\033[0m"

_test_count = 0
_pass_count = 0
_fail_count = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    global _test_count, _pass_count, _fail_count
    _test_count += 1
    if condition:
        _pass_count += 1
        print(f"  {PASS} {label}" + (f"  {detail}" if detail else ""))
    else:
        _fail_count += 1
        print(f"  {FAIL} {label}" + (f"  {detail}" if detail else ""))


def section(title: str) -> None:
    print(f"\n\033[1;33m═══ {title} ═══\033[0m")


def make_test_pdf(path: Path, text_lines: list[str] | None = None) -> None:
    """构造测试 PDF（含可选文本）。"""
    doc = fitz.open()
    page = doc.new_page(width=200, height=140)
    if text_lines:
        for i, line in enumerate(text_lines):
            page.insert_text((10, 20 + i * 15), line, fontsize=10, color=(0, 0, 0))
    else:
        page.insert_text((10, 30), "TEST INVOICE", fontsize=16)
    doc.save(str(path))
    doc.close()


def make_test_png(path: Path, w: int = 200, h: int = 140) -> None:
    """构造测试 PNG。"""
    img = Image.new("RGB", (w, h), (220, 240, 220))
    img.save(str(path))


# --------------------------------------------------------------------------- #
# 测试用例
# --------------------------------------------------------------------------- #
def test_data_models() -> None:
    section("1. 数据模型")
    from models import (
        Credential,
        CredentialType,
        CutMark,
        Footer,
        LayoutResult,
        LayoutStrategy,
        PageLayout,
        SlotLayout,
        VLMReviewDimension,
        VLMReviewResult,
    )

    cred = Credential(
        id="t1", source_path="/tmp/t.pdf", format=CredentialType.PDF,
        width=100, height=70, vector_embeddable=True,
    )
    check("Credential 创建", cred.id == "t1")
    check("Credential 序列化", "id" in cred.model_dump())

    strategy = LayoutStrategy()
    check("LayoutStrategy 默认 algorithm=maxrects", strategy.algorithm == "maxrects")

    slot = SlotLayout(credential_id="t1", x=10, y=10, width=100, height=70, number=1)
    cm = CutMark(page_index=0, orientation="horizontal", x1=10, y1=85, x2=110, y2=85)
    footer = Footer(content_type="pageNumber", height=8.0)
    page = PageLayout(index=0, slots=[slot], cut_marks=[cm], footer=footer)
    layout = LayoutResult(pages=[page], efficiency=0.785, strategy=strategy)
    check("LayoutResult 创建", len(layout.pages) == 1)
    check("efficiency 0-1", 0 <= layout.efficiency <= 1)

    # 校验器触发
    try:
        Credential(id="bad", source_path="/tmp/bad.pdf", format=CredentialType.PDF,
                   width=0, height=70, vector_embeddable=True)
        check("width<=0 触发校验", False)
    except Exception:
        check("width<=0 触发校验", True)


def test_layout_engine() -> None:
    section("2. 布局引擎")
    engine = LayoutEngine(CONFIG.layout.paper)
    creds = [
        Credential(
            id=f"c{i}", source_path="/tmp/t.pdf", format=CredentialType.PDF,
            width=90, height=60, vector_embeddable=True,
        )
        for i in range(6)
    ]

    for algo in ["maxrects", "grid", "shelf"]:
        strategy = LayoutStrategy(algorithm=algo)
        layout = engine.solve(creds, strategy)
        total_slots = sum(len(p.slots) for p in layout.pages)
        check(f"{algo}: 布局完成", total_slots == 6, f"pages={len(layout.pages)} slots={total_slots}")
        check(f"{algo}: 无未放入", len(layout.unpacked_credential_ids) == 0)
        check(f"{algo}: 利用率合理", 0 < layout.efficiency <= 1.0)

    # 超大凭据测试
    big = Credential(id="BIG", source_path="/tmp/big.pdf", format=CredentialType.PDF,
                     width=500, height=500, vector_embeddable=True)
    layout = engine.solve([big], LayoutStrategy())
    check("超大凭据被标记未放入", len(layout.unpacked_credential_ids) == 1)


def test_layout_validator() -> None:
    section("3. 布局校验器")
    validator = LayoutValidator(CONFIG.layout.paper)
    engine = LayoutEngine(CONFIG.layout.paper)
    creds = [
        Credential(id=f"c{i}", source_path="/tmp/t.pdf", format=CredentialType.PDF,
                   width=90, height=60, vector_embeddable=True)
        for i in range(3)
    ]
    layout = engine.solve(creds, LayoutStrategy())
    result = validator.validate(layout, creds, layout.strategy)
    check("正常布局 valid=True", result.valid)
    check("正常布局无 error", len(result.errors) == 0)


def test_layout_tools() -> None:
    section("4. 布局工具（10个）")
    engine = LayoutEngine(CONFIG.layout.paper)
    creds = [
        Credential(id=f"c{i}", source_path="/tmp/t.pdf", format=CredentialType.PDF,
                   width=90, height=60, vector_embeddable=True,
                   invoice_type=InvoiceType.VAT_GENERAL if i % 2 else InvoiceType.TRAIN_TICKET)
        for i in range(1, 7)
    ]
    strategy = LayoutStrategy()
    layout = engine.solve(creds, strategy)

    tool_names = [t["name"] for t in LAYOUT_TOOLS]
    check("10 个工具已注册", len(LAYOUT_TOOLS) == 10, f"tools={tool_names}")

    # 逐个测试
    test_cases = [
        ("repack_all", {"algorithm": "grid"}),
        ("repack_all", {"algorithm": "maxrects"}),
        ("rotate_credential", {"id": "c1", "degree": 90}),
        ("rotate_credential", {"id": "c1", "degree": 270}),
        ("set_gutter", {"value": 5.0}),
        ("adjust_margin", {"side": "left", "value": 15.0}),
        ("adjust_margin", {"side": "binding", "value": 25.0}),
        ("toggle_cut_marks", {"enabled": True}),
        ("toggle_cut_marks", {"enabled": False}),
        ("add_footer", {"content": "pageNumber", "height": 8.0}),
        ("swap_credentials", {"id1": "c1", "id2": "c2"}),
        ("enlarge_slot", {"id": "c3", "scale": 1.5}),
        ("enlarge_slot", {"id": "c3", "scale": 0.8}),
        ("group_credentials_by_page", {"group_by": "invoiceType"}),
    ]
    for tool_name, args in test_cases:
        tool = next(t for t in LAYOUT_TOOLS if t["name"] == tool_name)
        try:
            layout = tool["handler"](layout, creds, strategy, args)
            check(f"{tool_name}({args})", True)
        except LayoutValidationError as e:
            check(f"{tool_name}({args})", False, f"校验失败: {e}")

    # move_credential_to_page 需要多页场景
    layout_multi = engine.solve(creds, LayoutStrategy(algorithm="shelf"))
    if len(layout_multi.pages) >= 2:
        tool = next(t for t in LAYOUT_TOOLS if t["name"] == "move_credential_to_page")
        try:
            layout_multi = tool["handler"](layout_multi, creds, strategy, {"id": "c1", "page_index": 1})
            check("move_credential_to_page", True)
        except LayoutValidationError as e:
            check("move_credential_to_page", False, str(e))

    # 参数校验
    try:
        tool = next(t for t in LAYOUT_TOOLS if t["name"] == "enlarge_slot")
        tool["handler"](layout, creds, strategy, {"id": "c1", "scale": 5.0})
        check("enlarge_slot scale=5.0 拒绝", False)
    except LayoutValidationError:
        check("enlarge_slot scale=5.0 拒绝", True)


def test_credential_preprocessor() -> None:
    section("5. 凭据预处理")
    tmp = Path(tempfile.mkdtemp())
    pdf_path = tmp / "test.pdf"
    png_path = tmp / "test.png"
    make_test_pdf(pdf_path)
    make_test_png(png_path)

    prep = CredentialPreprocessor(upload_dir=str(tmp))

    cred_pdf = prep.process(pdf_path)
    check("PDF 解析 format=PDF", cred_pdf.format == "PDF")
    check("PDF 解析尺寸合理", cred_pdf.width > 0 and cred_pdf.height > 0)
    check("PDF vector_embeddable", cred_pdf.vector_embeddable is True)

    cred_png = prep.process(png_path)
    check("PNG 解析 format=PNG", cred_png.format == "PNG")
    check("PNG 解析尺寸合理", cred_png.width > 0 and cred_png.height > 0)

    # 批量
    creds = prep.process_batch([pdf_path, png_path])
    check("批量解析返回 2 个", len(creds) == 2)

    # 正则匹配（用真实文本验证）
    from credential.preprocessor import _INVOICE_NO_RE, _SELLER_RE
    text = "发票号码：123456789012345678\n销售方名称：北京示例科技"
    check("发票号码正则", _INVOICE_NO_RE.search(text).group(1) == "123456789012345678")
    check("销售方正则", "北京示例科技" in _SELLER_RE.search(text).group(1))


def test_vlm_agent() -> None:
    section("6. VLM Agent")
    engine = LayoutEngine(CONFIG.layout.paper)
    creds = [
        Credential(id=f"c{i}", source_path="/tmp/t.pdf", format=CredentialType.PDF,
                   width=90, height=60, vector_embeddable=True)
        for i in range(1, 7)
    ]
    strategy = LayoutStrategy()
    layout = engine.solve(creds, strategy)
    agent = VLMAgent()

    # 评审
    review, screenshot = agent.review_layout(layout, creds)
    check("review_layout 评分>0", review.overall_score > 0)
    check("review_layout 截图非空", len(screenshot) > 100)

    # 反馈翻译
    tcs = agent.translate_feedback("请把第1张发票旋转90度", layout, creds, [])
    check("translate_feedback 返回工具调用", len(tcs) >= 1)
    check("translate_feedback 工具=rotate_credential", tcs[0].tool == "rotate_credential")

    # 自调整循环
    final_layout, final_review, _, all_tcs, log = agent.run_self_adjustment(
        layout, creds, strategy, max_rounds=2
    )
    check("run_self_adjustment 评分>0", final_review.overall_score > 0)
    check("run_self_adjustment 有日志", len(log) >= 1)

    # 带前置工具调用
    feedback_tcs = agent.translate_feedback("调整间距为5", layout, creds, [])
    final_layout2, _, _, all_tcs2, _ = agent.run_self_adjustment(
        layout, creds, strategy, max_rounds=2, tool_calls_override=feedback_tcs
    )
    check("带反馈翻译的自调整", len(all_tcs2) >= 1)


def test_render() -> None:
    section("7. 渲染层（PDF + 图片凭据混合）")
    engine = LayoutEngine(CONFIG.layout.paper)
    tmp = Path(tempfile.mkdtemp())

    # 构造真实源文件：3 个 PDF + 3 个 PNG 图片
    src_pdf = str(tmp / "src.pdf")
    make_test_pdf(Path(src_pdf))
    src_png = str(tmp / "src.png")
    make_test_png(Path(src_png), 200, 140)

    pdf_creds = [
        Credential(id=f"pdf-{i}", source_path=src_pdf, format=CredentialType.PDF,
                   width=90, height=60, vector_embeddable=True)
        for i in range(1, 4)
    ]
    img_creds = [
        Credential(id=f"img-{i}", source_path=src_png, format=CredentialType.PNG,
                   width=90, height=60, vector_embeddable=False)
        for i in range(1, 4)
    ]
    creds = pdf_creds + img_creds  # 混合 6 张凭据

    layout = engine.solve(creds, LayoutStrategy())

    # 截图（含 PDF 矢量 + 图片两种类型标注）
    screenshot_gen = ScreenshotGenerator()
    png_b64 = screenshot_gen.generate(layout, creds)
    check("ScreenshotGenerator 生成 base64", len(png_b64) > 1000)

    # HTML 预览
    preview = PreviewRenderer()
    html = preview.render_html(layout, creds)
    check("PreviewRenderer 生成 HTML", "<html" in html.lower())
    check("PreviewRenderer 含布局页", "layout-page" in html)

    # PDF 合成（混合 PDF 矢量嵌入 + 图片栅格插入）
    pdf_path = str(tmp / "test_mixed.pdf")
    composer = PDFComposer()
    composer.compose(layout, creds, pdf_path)
    check("PDFComposer 混合生成 PDF", Path(pdf_path).exists())
    check("PDFComposer 文件非空", Path(pdf_path).stat().st_size > 0)

    # 验证合成 PDF 的页数与布局一致
    out_doc = fitz.open(pdf_path)
    check("PDFComposer 页数一致", out_doc.page_count == len(layout.pages))
    out_doc.close()


def test_session_manager() -> None:
    section("8. 会话管理器（核心诉求）")
    mgr = SessionManager()
    creds = [
        Credential(id=f"c{i}", source_path="/tmp/t.pdf", format=CredentialType.PDF,
                   width=90, height=60, vector_embeddable=True)
        for i in range(1, 7)
    ]

    # 创建
    session = mgr.create_session(creds)
    check("create_session", session.session_id.startswith("sess-"))

    # 首次推送
    push1 = mgr.initial_push(session.session_id)
    check("initial_push push_index=1", push1.push_index == 1)
    check("initial_push 截图非空", len(push1.screenshot) > 100)
    check("initial_push 评审>0", push1.vlm_review.overall_score > 0)
    check("initial_push 含变更说明", len(push1.change_summary) > 0)

    # 主会话历史（首次推送后应该有 2 条：system + vlm-reviewer）
    history = mgr.get_main_session_history(session.session_id)
    check("主会话历史 2 轮（system+reviewer）", len(history) == 2)
    check("主会话历史含 system", any(t["role"] == "system" for t in history))
    check("主会话历史含 vlm-reviewer", any(t["role"] == "vlm-reviewer" for t in history))

    # 提交反馈
    push2 = mgr.submit_feedback(session.session_id, "请把第1张发票旋转90度")
    check("submit_feedback push_index=2", push2.push_index == 2)

    # 主会话历史（反馈后应该有 4 条：system + reviewer + user + reviewer）
    history2 = mgr.get_main_session_history(session.session_id)
    check("主会话历史 4 轮（+user+reviewer）", len(history2) == 4)
    check("主会话历史含 user", any(t["role"] == "user" for t in history2))

    # 核心断言：主会话历史只含推送版本和用户反馈，不含内部自调整中间版本
    # 每次 submit_feedback 只会增加 2 条（user + reviewer），不会因为内部多轮调整而增加
    check("主会话不含内部自调整中间版本", len(history2) == 4)

    # 推送历史
    push_history = mgr.list_push_history(session.session_id)
    check("推送历史 2 次", len(push_history) == 2)

    # 回退
    rollback = mgr.rollback(session.session_id, steps=1)
    check("rollback 回到 push 1", rollback.push_index == 1)

    # 再次反馈
    push3 = mgr.submit_feedback(session.session_id, "调整边距为15mm")
    check("再次反馈 push_index 递增", push3.push_index >= 2)

    # 确认定稿
    result = mgr.confirm(session.session_id, auto_print=False)
    check("confirm 生成 PDF", Path(result["final_pdf_path"]).exists())
    check("confirm 含摘要", len(result["summary"]) > 0)

    # 定稿后不能操作
    try:
        mgr.submit_feedback(session.session_id, "再调整")
        check("定稿后拒绝反馈", False)
    except Exception:
        check("定稿后拒绝反馈", True)

    # 会话持久化（重新加载）
    session_id = session.session_id
    mgr2 = SessionManager()
    loaded = mgr2.get_session(session_id)
    check("会话持久化后可加载", loaded.session_id == session_id)
    check("会话持久化保留历史", len(loaded.layout_history) >= 2)


def test_api_server() -> None:
    section("9. API 服务层")
    from fastapi.testclient import TestClient
    from api.server import create_app

    app = create_app()
    client = TestClient(app)

    # 健康
    r = client.get("/api/health")
    check("GET /api/health", r.status_code == 200)

    # 打印机
    r = client.get("/api/printers")
    check("GET /api/printers", r.status_code == 200 and len(r.json()["printers"]) > 0)

    # 上传创建会话
    tmp = Path(tempfile.mkdtemp())
    pdf_files = []
    for i in range(3):
        p = tmp / f"inv-{i}.pdf"
        make_test_pdf(p)
        pdf_files.append(p)

    with open(pdf_files[0], "rb") as f0, \
         open(pdf_files[1], "rb") as f1, \
         open(pdf_files[2], "rb") as f2:
        r = client.post(
            "/api/sessions",
            files=[
                ("files", ("inv-0.pdf", f0, "application/pdf")),
                ("files", ("inv-1.pdf", f1, "application/pdf")),
                ("files", ("inv-2.pdf", f2, "application/pdf")),
            ],
        )
    check("POST /api/sessions", r.status_code == 200)
    session_id = r.json()["session_id"]
    check("会话含 3 凭据", r.json()["credential_count"] == 3)

    # 首次推送
    r = client.post(f"/api/sessions/{session_id}/initial-push")
    check("POST /initial-push", r.status_code == 200 and r.json()["push_index"] == 1)

    # 主会话历史
    r = client.get(f"/api/sessions/{session_id}/main-session")
    check("GET /main-session", r.status_code == 200 and len(r.json()["turns"]) == 2)

    # 反馈
    r = client.post(f"/api/sessions/{session_id}/feedback", json={"feedback": "旋转第1张"})
    check("POST /feedback", r.status_code == 200 and r.json()["push_index"] == 2)

    # 主会话历史（反馈后 4 条）
    r = client.get(f"/api/sessions/{session_id}/main-session")
    check("主会话历史 4 轮", len(r.json()["turns"]) == 4)

    # 预览
    r = client.get(f"/api/sessions/{session_id}/preview")
    check("GET /preview", r.status_code == 200 and "<html" in r.text.lower())

    # 截图
    r = client.get(f"/api/sessions/{session_id}/screenshot")
    check("GET /screenshot", r.status_code == 200 and len(r.json()["screenshot_base64"]) > 100)

    # 截图 PNG
    r = client.get(f"/api/sessions/{session_id}/screenshot", params={"as_image": "true"})
    check("GET /screenshot?as_image=true", r.status_code == 200 and r.headers["content-type"] == "image/png")

    # PDF 下载
    r = client.get(f"/api/sessions/{session_id}/pdf")
    check("GET /pdf", r.status_code == 200 and r.headers["content-type"] == "application/pdf")

    # 回退
    r = client.post(f"/api/sessions/{session_id}/rollback", json={"steps": 1})
    check("POST /rollback", r.status_code == 200)

    # 确认
    r = client.post(f"/api/sessions/{session_id}/confirm", json={"auto_print": False})
    check("POST /confirm", r.status_code == 200 and r.json()["final_pdf_path"])

    # 定稿后拒绝
    r = client.post(f"/api/sessions/{session_id}/feedback", json={"feedback": "x"})
    check("定稿后 409", r.status_code == 409)

    # 404
    r = client.get("/api/sessions/sess-nonexistent")
    check("不存在 404", r.status_code == 404)


def test_end_to_end_full_flow() -> None:
    section("10. 端到端完整流程（多轮对话）")
    """模拟完整的多轮对话场景：3 轮反馈后确认定稿。"""
    mgr = SessionManager()
    tmp = Path(tempfile.mkdtemp())

    # 构造 8 张凭据
    creds = []
    for i in range(8):
        pdf_path = tmp / f"inv-{i}.pdf"
        make_test_pdf(pdf_path)
        creds.append(Credential(
            id=f"cred-{i:02d}",
            source_path=str(pdf_path),
            format=CredentialType.PDF,
            width=90 + i * 2,
            height=60,
            vector_embeddable=True,
            invoice_type=InvoiceType.VAT_GENERAL if i % 3 else InvoiceType.TRAIN_TICKET,
        ))

    # 1. 创建
    session = mgr.create_session(creds)
    check("E2E: 创建会话", session.session_id.startswith("sess-"))

    # 2. 首次推送
    push1 = mgr.initial_push(session.session_id)
    check("E2E: 首次推送", push1.push_index == 1)

    # 3. 第1轮反馈
    push2 = mgr.submit_feedback(session.session_id, "请把所有发票重新排列")
    check("E2E: 第1轮反馈", push2.push_index == 2)

    # 4. 第2轮反馈
    push3 = mgr.submit_feedback(session.session_id, "调整边距为15mm，间距为5mm")
    check("E2E: 第2轮反馈", push3.push_index == 3)

    # 5. 第3轮反馈
    push4 = mgr.submit_feedback(session.session_id, "添加页脚显示页码")
    check("E2E: 第3轮反馈", push4.push_index == 4)

    # 6. 验证主会话历史（应该有 system + 1 初始reviewer + 3×(user+reviewer) = 1+1+6 = 8 条）
    #    即：system + reviewer(初始推送) + user(1)+reviewer(1) + user(2)+reviewer(2) + user(3)+reviewer(3) = 8
    history = mgr.get_main_session_history(session.session_id)
    check("E2E: 主会话历史 8 轮", len(history) == 8, f"actual={len(history)}")

    # 7. 推送历史
    push_history = mgr.list_push_history(session.session_id)
    check("E2E: 推送历史 4 次", len(push_history) == 4)

    # 8. 回退一次
    rb = mgr.rollback(session.session_id, steps=1)
    check("E2E: 回退到 push 3", rb.push_index == 3)

    # 9. 确认定稿
    result = mgr.confirm(session.session_id, auto_print=False)
    check("E2E: 确认定稿", Path(result["final_pdf_path"]).exists())
    check("E2E: 定稿 PDF 非空", Path(result["final_pdf_path"]).stat().st_size > 0)

    # 10. 验证定稿后状态
    state = mgr.get_current_state(session.session_id)
    check("E2E: 会话已定稿", state["finalized"] is True)


# --------------------------------------------------------------------------- #
# 主入口
# --------------------------------------------------------------------------- #
def main() -> int:
    print("\033[1;36m" + "═" * 70 + "\033[0m")
    print("\033[1;36m  报销凭据 A4 智能布局打印智能体 - 全模块综合测试\033[0m")
    print("\033[1;36m" + "═" * 70 + "\033[0m")

    tests = [
        test_data_models,
        test_layout_engine,
        test_layout_validator,
        test_layout_tools,
        test_credential_preprocessor,
        test_vlm_agent,
        test_render,
        test_session_manager,
        test_api_server,
        test_end_to_end_full_flow,
    ]

    for t in tests:
        try:
            t()
        except Exception as e:
            global _fail_count
            _fail_count += 1
            print(f"  {FAIL} {t.__name__} 异常: {type(e).__name__}: {e}")

    print("\n\033[1;36m" + "═" * 70 + "\033[0m")
    print(f"\033[1;36m  测试结果: {_pass_count}/{_test_count} 通过, {_fail_count} 失败\033[0m")
    print("\033[1;36m" + "═" * 70 + "\033[0m")

    return 0 if _fail_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
