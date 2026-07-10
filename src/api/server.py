"""FastAPI 服务层 —— 报销凭据 A4 智能布局打印智能体的 HTTP API。

完整的多轮对话流程通过以下端点实现：
  1. POST   /api/sessions              上传凭据文件 + 可选策略 → 创建会话
  2. POST   /api/sessions/{id}/initial-push    首次推送（初始布局 + 内部自调整）
  3. POST   /api/sessions/{id}/feedback        提交用户反馈 → 内部自调整 → 再次推送
  4. POST   /api/sessions/{id}/confirm         确认定稿 → 合成 PDF → 调用打印机
  5. POST   /api/sessions/{id}/rollback        回退到之前的推送版本
  6. GET    /api/sessions/{id}                 查询会话当前状态
  7. GET    /api/sessions/{id}/history         查询推送历史
  8. GET    /api/sessions/{id}/main-session    查询主会话历史（核心：全量信息）
  9. GET    /api/sessions/{id}/preview         获取当前布局的 HTML 预览
  10. GET   /api/sessions/{id}/screenshot      获取当前布局的 PNG 截图（base64）
  11. GET   /api/sessions/{id}/pdf             下载当前布局的 PDF（未定稿也可生成）
  12. GET   /api/printers                      列出可用打印机
  13. GET   /api/health                        健康检查
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from config import CONFIG  # noqa: E402
from credential.preprocessor import CredentialPreprocessor  # noqa: E402
from models import LayoutStrategy  # noqa: E402
from render.pdf import PDFComposer  # noqa: E402
from render.preview import PreviewRenderer  # noqa: E402
from session.manager import (  # noqa: E402
    SessionError,
    SessionFinalizedError,
    SessionManager,
    SessionNotFoundError,
)

from .schemas import (  # noqa: E402
    ConfirmRequest,
    ConfirmResponse,
    ConversationTurnItem,
    ErrorResponse,
    FeedbackRequest,
    HealthResponse,
    MainSessionHistoryResponse,
    PrintersResponse,
    PushHistoryItem,
    PushHistoryResponse,
    PushResponse,
    RollbackRequest,
    SessionCreateResponse,
    SessionStateResponse,
)


# --------------------------------------------------------------------------- #
# 全局单例（懒加载）
# --------------------------------------------------------------------------- #
_app: FastAPI | None = None
_session_manager: SessionManager | None = None
_preprocessor: CredentialPreprocessor | None = None
_preview_renderer: PreviewRenderer | None = None
_pdf_composer: PDFComposer | None = None


def get_session_manager() -> SessionManager:
    global _session_manager
    if _session_manager is None:
        _session_manager = SessionManager(config=CONFIG)
    return _session_manager


def get_preprocessor() -> CredentialPreprocessor:
    global _preprocessor
    if _preprocessor is None:
        _preprocessor = CredentialPreprocessor(
            upload_dir=str(Path(CONFIG.temp_dir) / "uploads")
        )
    return _preprocessor


def get_preview_renderer() -> PreviewRenderer:
    global _preview_renderer
    if _preview_renderer is None:
        _preview_renderer = PreviewRenderer()
    return _preview_renderer


def get_pdf_composer() -> PDFComposer:
    global _pdf_composer
    if _pdf_composer is None:
        _pdf_composer = PDFComposer()
    return _pdf_composer


# --------------------------------------------------------------------------- #
# 创建 FastAPI 应用
# --------------------------------------------------------------------------- #
def create_app() -> FastAPI:
    """创建并配置 FastAPI 应用。"""
    app = FastAPI(
        title="报销凭据 A4 智能布局打印智能体",
        description=(
            "基于多模态大模型的多轮对话布局调整服务。\n\n"
            "核心流程：上传凭据 → 首次推送 → 用户反馈 → 调整后推送 → ... → 确认定稿 → 打印。\n"
            "主会话历史只含推送给用户的版本和用户反馈，不含两次推送间的内部自调整版本。"
        ),
        version="0.1.0",
    )

    # CORS（开发期放开，正式环境按需收紧）
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ------------------------------------------------------------------ #
    # 健康检查
    # ------------------------------------------------------------------ #
    @app.get("/api/health", response_model=HealthResponse, tags=["系统"])
    async def health():
        return HealthResponse(
            status="ok",
            version="0.1.0",
            vlm_mock=CONFIG.vlm.use_mock,
            printer_mock=CONFIG.printer.use_mock,
        )

    # ------------------------------------------------------------------ #
    # 打印机列表
    # ------------------------------------------------------------------ #
    @app.get("/api/printers", response_model=PrintersResponse, tags=["打印"])
    async def list_printers():
        mgr = get_session_manager()
        return PrintersResponse(printers=mgr.printer.list_printers())

    # ------------------------------------------------------------------ #
    # 创建会话（上传凭据文件）
    # ------------------------------------------------------------------ #
    @app.post(
        "/api/sessions",
        response_model=SessionCreateResponse,
        tags=["会话"],
        summary="上传凭据文件并创建会话",
    )
    async def create_session(
        files: Annotated[list[UploadFile], File(description="凭据文件（PDF/JPEG/PNG/TIFF）")],
        algorithm: Annotated[str | None, Form()] = None,
        heuristic: Annotated[str | None, Form()] = None,
        allow_rotation: Annotated[bool | None, Form()] = None,
        binding_side: Annotated[str | None, Form()] = None,
        binding_width: Annotated[float | None, Form()] = None,
        margin_top: Annotated[float | None, Form()] = None,
        margin_right: Annotated[float | None, Form()] = None,
        margin_bottom: Annotated[float | None, Form()] = None,
        margin_left: Annotated[float | None, Form()] = None,
        gutter: Annotated[float | None, Form()] = None,
        cut_marks: Annotated[bool | None, Form()] = None,
        numbering: Annotated[bool | None, Form()] = None,
        footer_content_type: Annotated[str | None, Form()] = None,
        footer_height: Annotated[float | None, Form()] = None,
    ):
        if not files:
            raise HTTPException(status_code=400, detail="至少上传一个凭据文件")

        # 1. 保存上传文件到临时目录
        preprocessor = get_preprocessor()
        saved_paths: list[str] = []
        upload_tmpdir = Path(CONFIG.temp_dir) / "uploads"
        upload_tmpdir.mkdir(parents=True, exist_ok=True)

        for f in files:
            if not f.filename:
                continue
            # 安全的文件名
            safe_name = Path(f.filename).name
            dest = upload_tmpdir / f"{os.getpid()}_{safe_name}"
            content = await f.read()
            if not content:
                continue
            dest.write_bytes(content)
            saved_paths.append(str(dest))

        if not saved_paths:
            raise HTTPException(status_code=400, detail="没有有效的凭据文件")

        # 2. 预处理凭据文件 → Credential 对象
        try:
            credentials = preprocessor.process_batch(saved_paths)
        except Exception as e:
            raise HTTPException(status_code=422, detail=f"凭据预处理失败: {e}")

        if not credentials:
            raise HTTPException(status_code=422, detail="未能解析出任何凭据")

        # 3. 构造策略（None 字段用默认）
        strategy_kwargs = {
            "algorithm": algorithm,
            "heuristic": heuristic,
            "allow_rotation": allow_rotation,
            "binding_side": binding_side,
            "binding_width": binding_width,
            "margin_top": margin_top,
            "margin_right": margin_right,
            "margin_bottom": margin_bottom,
            "margin_left": margin_left,
            "gutter": gutter,
            "cut_marks": cut_marks,
            "numbering": numbering,
        }
        if footer_content_type is not None:
            strategy_kwargs["footer_content_type"] = footer_content_type
        if footer_height is not None:
            strategy_kwargs["footer_height"] = footer_height
        # 过滤 None
        strategy_kwargs = {k: v for k, v in strategy_kwargs.items() if v is not None}

        strategy = LayoutStrategy(**strategy_kwargs) if strategy_kwargs else None

        # 4. 创建会话
        mgr = get_session_manager()
        try:
            session = mgr.create_session(credentials, strategy)
        except SessionError as e:
            raise HTTPException(status_code=400, detail=str(e))

        return SessionCreateResponse(
            session_id=session.session_id,
            credential_count=len(session.credentials),
            strategy=session.current_strategy.model_dump(),
            message="会话已创建，请调用 POST /api/sessions/{id}/initial-push 进行首次推送",
        )

    # ------------------------------------------------------------------ #
    # 首次推送
    # ------------------------------------------------------------------ #
    @app.post(
        "/api/sessions/{session_id}/initial-push",
        response_model=PushResponse,
        tags=["推送"],
        summary="首次推送（初始布局 + 内部自调整）",
    )
    async def initial_push(session_id: str):
        mgr = get_session_manager()
        try:
            push = mgr.initial_push(session_id)
        except SessionNotFoundError:
            raise HTTPException(status_code=404, detail=f"会话不存在: {session_id}")
        except SessionFinalizedError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except SessionError as e:
            raise HTTPException(status_code=400, detail=str(e))

        # 生成 HTML 预览
        session = mgr.get_session(session_id)
        preview_html = get_preview_renderer().render_html(
            push.layout, session.credentials, push.vlm_review
        )

        return _build_push_response(push, preview_html)

    # ------------------------------------------------------------------ #
    # 提交反馈
    # ------------------------------------------------------------------ #
    @app.post(
        "/api/sessions/{session_id}/feedback",
        response_model=PushResponse,
        tags=["推送"],
        summary="提交用户反馈 → 内部自调整 → 再次推送",
    )
    async def submit_feedback(session_id: str, body: FeedbackRequest):
        mgr = get_session_manager()
        try:
            push = mgr.submit_feedback(session_id, body.feedback)
        except SessionNotFoundError:
            raise HTTPException(status_code=404, detail=f"会话不存在: {session_id}")
        except SessionFinalizedError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except SessionError as e:
            raise HTTPException(status_code=400, detail=str(e))

        session = mgr.get_session(session_id)
        preview_html = get_preview_renderer().render_html(
            push.layout, session.credentials, push.vlm_review
        )

        return _build_push_response(push, preview_html)

    # ------------------------------------------------------------------ #
    # 确认定稿
    # ------------------------------------------------------------------ #
    @app.post(
        "/api/sessions/{session_id}/confirm",
        response_model=ConfirmResponse,
        tags=["定稿"],
        summary="确认定稿 → 合成 PDF → 调用打印机",
    )
    async def confirm(session_id: str, body: ConfirmRequest | None = None):
        mgr = get_session_manager()
        body = body or ConfirmRequest()
        print_options = {}
        if body.printer_name is not None:
            print_options["printer_name"] = body.printer_name
        if body.copies is not None:
            print_options["copies"] = body.copies
        if body.duplex is not None:
            print_options["duplex"] = body.duplex
        if body.color is not None:
            print_options["color"] = body.color

        try:
            result = mgr.confirm(
                session_id,
                print_options=print_options or None,
                auto_print=body.auto_print,
            )
        except SessionNotFoundError:
            raise HTTPException(status_code=404, detail=f"会话不存在: {session_id}")
        except SessionFinalizedError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except SessionError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except FileNotFoundError as e:
            raise HTTPException(status_code=500, detail=f"PDF 文件生成失败: {e}")

        return ConfirmResponse(
            session_id=result["session_id"],
            final_pdf_path=result["final_pdf_path"],
            summary=result["summary"],
            push_index=result["push_index"],
            page_count=result["page_count"],
            efficiency=result["efficiency"],
            print_job=result.get("print_job"),
        )

    # ------------------------------------------------------------------ #
    # 回退
    # ------------------------------------------------------------------ #
    @app.post(
        "/api/sessions/{session_id}/rollback",
        response_model=PushResponse,
        tags=["推送"],
        summary="回退到之前的推送版本",
    )
    async def rollback(session_id: str, body: RollbackRequest | None = None):
        mgr = get_session_manager()
        body = body or RollbackRequest()
        try:
            push = mgr.rollback(session_id, steps=body.steps)
        except SessionNotFoundError:
            raise HTTPException(status_code=404, detail=f"会话不存在: {session_id}")
        except SessionFinalizedError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except SessionError as e:
            raise HTTPException(status_code=400, detail=str(e))

        session = mgr.get_session(session_id)
        preview_html = get_preview_renderer().render_html(
            push.layout, session.credentials, push.vlm_review
        )

        return _build_push_response(push, preview_html)

    # ------------------------------------------------------------------ #
    # 查询会话状态
    # ------------------------------------------------------------------ #
    @app.get(
        "/api/sessions/{session_id}",
        response_model=SessionStateResponse,
        tags=["查询"],
    )
    async def get_session_state(session_id: str):
        mgr = get_session_manager()
        try:
            state = mgr.get_current_state(session_id)
        except SessionNotFoundError:
            raise HTTPException(status_code=404, detail=f"会话不存在: {session_id}")
        return SessionStateResponse(**state)

    # ------------------------------------------------------------------ #
    # 查询推送历史
    # ------------------------------------------------------------------ #
    @app.get(
        "/api/sessions/{session_id}/history",
        response_model=PushHistoryResponse,
        tags=["查询"],
    )
    async def get_push_history(session_id: str):
        mgr = get_session_manager()
        try:
            history = mgr.list_push_history(session_id)
        except SessionNotFoundError:
            raise HTTPException(status_code=404, detail=f"会话不存在: {session_id}")
        return PushHistoryResponse(
            session_id=session_id,
            pushes=[PushHistoryItem(**h) for h in history],
        )

    # ------------------------------------------------------------------ #
    # 查询主会话历史（核心：全量信息）
    # ------------------------------------------------------------------ #
    @app.get(
        "/api/sessions/{session_id}/main-session",
        response_model=MainSessionHistoryResponse,
        tags=["查询"],
        summary="查询主会话历史（只含推送给用户的版本和用户反馈）",
    )
    async def get_main_session_history(session_id: str):
        mgr = get_session_manager()
        try:
            turns = mgr.get_main_session_history(session_id)
        except SessionNotFoundError:
            raise HTTPException(status_code=404, detail=f"会话不存在: {session_id}")
        return MainSessionHistoryResponse(
            session_id=session_id,
            turns=[ConversationTurnItem(**t) for t in turns],
        )

    # ------------------------------------------------------------------ #
    # 获取 HTML 预览
    # ------------------------------------------------------------------ #
    @app.get(
        "/api/sessions/{session_id}/preview",
        response_class=HTMLResponse,
        tags=["查询"],
        summary="获取当前布局的 HTML 预览",
    )
    async def get_preview(session_id: str):
        mgr = get_session_manager()
        try:
            session = mgr.get_session(session_id)
        except SessionNotFoundError:
            raise HTTPException(status_code=404, detail=f"会话不存在: {session_id}")

        if session.current_layout_index < 0:
            raise HTTPException(status_code=400, detail="尚未推送任何版本")

        snapshot = session.layout_history[session.current_layout_index]
        # 找对应的评审
        review = mgr._find_review_for_snapshot(session, session.current_layout_index)
        html = get_preview_renderer().render_html(
            snapshot.layout, session.credentials, review
        )
        return HTMLResponse(content=html)

    # ------------------------------------------------------------------ #
    # 获取截图（PNG base64）
    # ------------------------------------------------------------------ #
    @app.get(
        "/api/sessions/{session_id}/screenshot",
        tags=["查询"],
        summary="获取当前布局的 PNG 截图（base64）",
    )
    async def get_screenshot(
        session_id: str,
        as_image: Annotated[bool, Query(description="true=直接返回 PNG 图片，false=返回 base64 JSON")] = False,
    ):
        mgr = get_session_manager()
        try:
            session = mgr.get_session(session_id)
        except SessionNotFoundError:
            raise HTTPException(status_code=404, detail=f"会话不存在: {session_id}")

        if session.current_layout_index < 0:
            raise HTTPException(status_code=400, detail="尚未推送任何版本")

        snapshot = session.layout_history[session.current_layout_index]
        screenshot_b64 = snapshot.rendered_screenshot or ""

        if not screenshot_b64:
            # 重新生成
            screenshot_b64 = mgr.screenshot_gen.generate(
                snapshot.layout, session.credentials
            )

        if as_image:
            import base64
            png_bytes = base64.b64decode(screenshot_b64)
            return Response(content=png_bytes, media_type="image/png")

        return JSONResponse(content={"session_id": session_id, "screenshot_base64": screenshot_b64})

    # ------------------------------------------------------------------ #
    # 下载当前布局的 PDF
    # ------------------------------------------------------------------ #
    @app.get(
        "/api/sessions/{session_id}/pdf",
        tags=["查询"],
        summary="下载当前布局的 PDF（未定稿也可生成预览版）",
    )
    async def download_pdf(session_id: str):
        mgr = get_session_manager()
        try:
            session = mgr.get_session(session_id)
        except SessionNotFoundError:
            raise HTTPException(status_code=404, detail=f"会话不存在: {session_id}")

        if session.current_layout_index < 0:
            raise HTTPException(status_code=400, detail="尚未推送任何版本")

        snapshot = session.layout_history[session.current_layout_index]
        pdf_dir = Path(CONFIG.temp_dir) / "pdf"
        pdf_dir.mkdir(parents=True, exist_ok=True)
        suffix = "final" if session.finalized else "preview"
        pdf_path = str(pdf_dir / f"{session_id}_{suffix}.pdf")
        get_pdf_composer().compose(snapshot.layout, session.credentials, pdf_path)

        pdf_bytes = Path(pdf_path).read_bytes()
        filename = f"{session_id}_{suffix}.pdf"
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ------------------------------------------------------------------ #
    # 根路径
    # ------------------------------------------------------------------ #
    @app.get("/", tags=["系统"])
    async def root():
        return {
            "name": "报销凭据 A4 智能布局打印智能体",
            "version": "0.1.0",
            "docs": "/docs",
            "endpoints": [
                "POST /api/sessions",
                "POST /api/sessions/{id}/initial-push",
                "POST /api/sessions/{id}/feedback",
                "POST /api/sessions/{id}/confirm",
                "POST /api/sessions/{id}/rollback",
                "GET /api/sessions/{id}",
                "GET /api/sessions/{id}/history",
                "GET /api/sessions/{id}/main-session",
                "GET /api/sessions/{id}/preview",
                "GET /api/sessions/{id}/screenshot",
                "GET /api/sessions/{id}/pdf",
                "GET /api/printers",
                "GET /api/health",
            ],
        }

    return app


# --------------------------------------------------------------------------- #
# 辅助
# --------------------------------------------------------------------------- #
def _build_push_response(push, preview_html: str | None = None) -> PushResponse:
    """把 PushResult 转换为 PushResponse。"""
    return PushResponse(
        session_id=push.session_id,
        push_index=push.push_index,
        screenshot_base64=push.screenshot,
        layout=push.layout.model_dump(),
        change_summary=push.change_summary,
        vlm_review=push.vlm_review.model_dump(),
        pending_actions=push.pending_actions,
        preview_html=preview_html,
    )


# --------------------------------------------------------------------------- #
# 模块级 app（供 uvicorn 加载）
# --------------------------------------------------------------------------- #
app = create_app()


# --------------------------------------------------------------------------- #
# 自测（启动服务并冒烟测试核心端点）
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    import json
    import tempfile

    from fastapi.testclient import TestClient

    print("=" * 60)
    print("API 服务层冒烟测试")
    print("=" * 60)

    client = TestClient(app)

    # 1. 健康检查
    r = client.get("/api/health")
    print(f"\n[1] 健康检查: {r.status_code}")
    print(f"    {r.json()}")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    # 2. 打印机列表
    r = client.get("/api/printers")
    print(f"\n[2] 打印机列表: {r.status_code}")
    print(f"    {r.json()}")
    assert r.status_code == 200

    # 3. 创建会话（构造测试 PDF 文件）
    import fitz

    tmp = Path(tempfile.mkdtemp())
    pdf_files = []
    for i in range(3):
        doc = fitz.open()
        page = doc.new_page(width=200, height=140)
        page.insert_text((10, 30), f"INVOICE-{i:02d}", fontsize=16, color=(0, 0, 0))
        page.insert_text((10, 60), f"发票号码：1234567{i}", fontsize=10, color=(0, 0, 0))
        page.insert_text((10, 80), f"价税合计（小写）：¥{1000 + i}.00", fontsize=10, color=(0, 0, 0))
        path = str(tmp / f"inv-{i:02d}.pdf")
        doc.save(path)
        doc.close()
        pdf_files.append(path)

    # 上传文件创建会话
    with open(pdf_files[0], "rb") as f0, \
         open(pdf_files[1], "rb") as f1, \
         open(pdf_files[2], "rb") as f2:
        r = client.post(
            "/api/sessions",
            files=[
                ("files", ("inv-00.pdf", f0, "application/pdf")),
                ("files", ("inv-01.pdf", f1, "application/pdf")),
                ("files", ("inv-02.pdf", f2, "application/pdf")),
            ],
            data={"binding_side": "left", "binding_width": "20.0"},
        )
    print(f"\n[3] 创建会话: {r.status_code}")
    print(f"    {json.dumps(r.json(), ensure_ascii=False, indent=2)[:300]}")
    assert r.status_code == 200
    session_id = r.json()["session_id"]
    assert r.json()["credential_count"] == 3

    # 4. 首次推送
    r = client.post(f"/api/sessions/{session_id}/initial-push")
    print(f"\n[4] 首次推送: {r.status_code}")
    push_data = r.json()
    print(f"    push_index={push_data['push_index']}")
    print(f"    change_summary={push_data['change_summary']}")
    print(f"    review_score={push_data['vlm_review']['overall_score']:.2f}")
    print(f"    screenshot_length={len(push_data['screenshot_base64'])}")
    assert r.status_code == 200
    assert push_data["push_index"] == 1

    # 5. 查询状态
    r = client.get(f"/api/sessions/{session_id}")
    print(f"\n[5] 会话状态: {r.status_code}")
    state = r.json()
    print(f"    push_count={state['push_count']}, current_push={state['current_push_index']}")
    assert r.status_code == 200

    # 6. 查询主会话历史
    r = client.get(f"/api/sessions/{session_id}/main-session")
    print(f"\n[6] 主会话历史: {r.status_code}")
    history = r.json()
    print(f"    轮次数: {len(history['turns'])}")
    for t in history["turns"]:
        print(f"    [{t['role']}] {t['text'][:50] if t['text'] else ''}...")
    assert r.status_code == 200
    assert len(history["turns"]) == 2  # system + vlm-reviewer

    # 7. 提交反馈
    r = client.post(
        f"/api/sessions/{session_id}/feedback",
        json={"feedback": "请把第1张发票旋转90度"},
    )
    print(f"\n[7] 提交反馈: {r.status_code}")
    push_data = r.json()
    print(f"    push_index={push_data['push_index']}")
    print(f"    change_summary={push_data['change_summary']}")
    assert r.status_code == 200
    assert push_data["push_index"] == 2

    # 8. 再次查询主会话历史
    r = client.get(f"/api/sessions/{session_id}/main-session")
    print(f"\n[8] 主会话历史（反馈后）: {r.status_code}")
    history = r.json()
    print(f"    轮次数: {len(history['turns'])}")
    for t in history["turns"]:
        print(f"    [{t['role']}] {t['text'][:50] if t['text'] else ''}...")
    assert len(history["turns"]) == 4  # system + reviewer + user + reviewer

    # 9. 推送历史
    r = client.get(f"/api/sessions/{session_id}/history")
    print(f"\n[9] 推送历史: {r.status_code}")
    print(f"    {json.dumps(r.json(), ensure_ascii=False, indent=2)[:400]}")
    assert r.status_code == 200
    assert len(r.json()["pushes"]) == 2

    # 10. 获取预览 HTML
    r = client.get(f"/api/sessions/{session_id}/preview")
    print(f"\n[10] HTML 预览: {r.status_code}, 长度={len(r.text)}")
    assert r.status_code == 200
    assert "<html" in r.text.lower()

    # 11. 获取截图
    r = client.get(f"/api/sessions/{session_id}/screenshot")
    print(f"\n[11] 截图: {r.status_code}, base64长度={len(r.json()['screenshot_base64'])}")
    assert r.status_code == 200

    # 12. 获取截图（直接 PNG）
    r = client.get(f"/api/sessions/{session_id}/screenshot", params={"as_image": "true"})
    print(f"\n[12] 截图(PNG): {r.status_code}, 字节数={len(r.content)}")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"

    # 13. 下载 PDF
    r = client.get(f"/api/sessions/{session_id}/pdf")
    print(f"\n[13] 下载PDF: {r.status_code}, 字节数={len(r.content)}")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"

    # 14. 回退
    r = client.post(f"/api/sessions/{session_id}/rollback", json={"steps": 1})
    print(f"\n[14] 回退: {r.status_code}, push_index={r.json()['push_index']}")
    assert r.status_code == 200
    assert r.json()["push_index"] == 1

    # 15. 确认定稿（不自动打印）
    r = client.post(
        f"/api/sessions/{session_id}/confirm",
        json={"auto_print": False},
    )
    print(f"\n[15] 确认定稿: {r.status_code}")
    print(f"    {json.dumps(r.json(), ensure_ascii=False, indent=2)[:400]}")
    assert r.status_code == 200
    assert r.json()["final_pdf_path"]

    # 16. 验证定稿后不能再反馈
    r = client.post(
        f"/api/sessions/{session_id}/feedback",
        json={"feedback": "再调整一下"},
    )
    print(f"\n[16] 定稿后反馈: {r.status_code} (应 409)")
    assert r.status_code == 409

    # 17. 不存在的会话
    r = client.get("/api/sessions/sess-nonexistent")
    print(f"\n[17] 不存在会话: {r.status_code} (应 404)")
    assert r.status_code == 404

    print("\n" + "=" * 60)
    print("API 服务层冒烟测试全部通过")
    print("=" * 60)
    print(f"\n启动服务: uvicorn src.api.server:app --reload --port 8000")
