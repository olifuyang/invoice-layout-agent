"""会话管理器 —— 多轮对话布局调整的核心编排层。

本模块是用户核心诉求的实现：
- 主会话（main session）：只记录"推送给用户的版本"和"用户反馈"，含全量信息。
- 内部自调整会话（internal self-adjustment）：在两次推送之间独立运行，
  VLM 评审→调整→评审→...→达标，**不记入主会话历史**。
- 主会话历史会被注入到 VLM 反馈翻译的上下文中，确保 VLM 理解完整意图。
- 真正"决定推送给用户的版本"才是重要的；中间任何内部调整版本都丢弃。

完整流程：
  1. 创建会话 → 2. 首次布局 + 内部自调整 → 3. 推送(push)给用户 →
  4. 等待用户反馈 → 5. 反馈翻译为工具调用 → 6. 内部自调整 →
  7. 再次推送 → 8. 重复 4-7 直至用户确认 → 9. 合成最终 PDF → 10. 调用打印机

会话持久化：以 JSON 文件形式落盘到 session_dir，便于跨请求恢复。
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from config import CONFIG  # noqa: E402
from layout.engine import LayoutEngine  # noqa: E402
from models import (  # noqa: E402
    ConversationTurn,
    Credential,
    Footer,
    LayoutResult,
    LayoutSnapshot,
    LayoutStrategy,
    LayoutSession,
    PushResult,
    ToolInvocation,
    VLMReviewResult,
)
from printer.service import PrinterService, create_printer_service  # noqa: E402
from render.pdf import PDFComposer  # noqa: E402
from render.screenshot import ScreenshotGenerator  # noqa: E402
from vlm.agent import VLMAgent  # noqa: E402
from vlm.provider import create_vlm_provider  # noqa: E402

if TYPE_CHECKING:
    from config import AppConfig


# --------------------------------------------------------------------------- #
# 高质量提示词（针对"主会话"和"两次推送间"的特定逻辑）
# --------------------------------------------------------------------------- #

# 主会话开场提示词：构造首次推送时的变更说明（首次没有"上次"概念，描述初始策略意图）
INITIAL_PUSH_SUMMARY_PROMPT = """你是布局编排助手。现在要为用户生成"首次推送"的变更说明。

## 背景
- 这是会话的首次推送，没有历史版本可对比。
- 布局引擎已经根据凭据集和默认策略生成了初始布局。
- VLM 已经对布局做了内部自调整（评审→调整→评审），直到达标。
- 现在要把这个最终布局推送给用户查看。

## 当前布局信息
{layout_summary}

## 内部自调整日志（不展示给用户，仅作上下文参考）
{adjustment_log}

## VLM 最终评审
- 综合评分: {overall_score:.2f}
- 发现问题数: {issues_count}
- 错误级别问题数: {error_count}

## 你的任务
用简短、自然、面向用户的中文（1-3 句话）描述本次推送的布局特点，重点说明：
1. 总共用了多少页、放了多少张凭据
2. 空间利用率（百分比）
3. 关键布局策略（如算法、装订位、是否旋转、是否分组等）
4. 如有未能放入的凭证，明确告知

不要提及任何内部自调整细节、VLM 评审过程、工具调用等技术性内容。
直接输出面向用户的说明文字，不要带"说明:"等前缀。
"""

# 增量推送变更说明提示词：构造"本次推送相对上次推送"的变更说明
INCREMENTAL_PUSH_SUMMARY_PROMPT = """你是布局编排助手。现在要为用户生成"本次推送"相对"上次推送"的变更说明。

## 背景
- 用户在上次推送后给出了反馈，系统根据反馈做了调整。
- 调整过程包含：反馈翻译为工具调用 → 内部自调整循环（评审→调整→评审）。
- 现在要把调整后的最终布局再次推送给用户查看。
- 用户需要清楚知道"这次和上次相比，发生了哪些变化"。

## 上次推送的布局信息
{previous_layout_summary}

## 本次推送的布局信息
{current_layout_summary}

## 用户反馈（驱动本次调整的意图）
"{user_feedback}"

## 反馈翻译后的工具调用（系统执行了的）
{executed_tool_calls}

## VLM 最终评审
- 综合评分: {overall_score:.2f}（上次: {previous_score:.2f}）
- 发现问题数: {issues_count}

## 你的任务
用简短、自然、面向用户的中文（1-3 句话）描述本次推送相对上次的变更，重点说明：
1. 核心变化（如"已将第1张发票旋转90度"、"边距从10mm调整为15mm"、"重新排列后页数从2页减为1页"等）
2. 是否完整满足了用户的反馈意图（如果部分满足，说明哪些满足、哪些未满足）
3. 评分变化（如"布局质量从0.75提升至0.85"）
4. 如有新的问题或未能放入的凭证，明确告知

不要提及任何内部自调整细节、VLM 评审过程、工具调用名称等技术性内容。
直接输出面向用户的说明文字，不要带"说明:"等前缀。
"""

# 主会话总结提示词：用户确认后的最终定稿说明
FINAL_CONFIRMATION_SUMMARY_PROMPT = """你是布局编排助手。用户已确认布局，现在要生成最终定稿说明。

## 最终布局信息
{layout_summary}

## 完整主会话历史（所有推送版本和用户反馈）
{main_session_history}

## VLM 最终评审
- 综合评分: {overall_score:.2f}

## 你的任务
用简短、自然、面向用户的中文（1-2 句话）生成定稿说明，重点说明：
1. 布局已定稿，即将合成 PDF 并发送打印
2. 最终页数、凭据数、利用率
3. 感谢用户的多次反馈调整（如有）

直接输出面向用户的说明文字。
"""


# --------------------------------------------------------------------------- #
# 异常
# --------------------------------------------------------------------------- #
class SessionError(Exception):
    """会话管理相关错误。"""


class SessionNotFoundError(SessionError):
    """会话不存在。"""


class SessionFinalizedError(SessionError):
    """会话已定稿，不能再修改。"""


class NoFeedbackError(SessionError):
    """缺少用户反馈，无法执行调整。"""


# --------------------------------------------------------------------------- #
# 会话管理器
# --------------------------------------------------------------------------- #
class SessionManager:
    """会话管理器 —— 编排多轮对话布局调整的完整流程。

    核心职责：
    1. 创建/加载/持久化 LayoutSession。
    2. 首次推送：初始布局 → 内部自调整 → 推送给用户 → 记录主会话历史。
    3. 处理反馈：反馈翻译 → 内部自调整 → 推送给用户 → 记录主会话历史。
    4. 确认定稿：合成 PDF → 调用打印机。
    5. 回退：恢复到上一次推送的快照。

    主会话历史（conversation_log）只包含：
    - 每次推送的 vlm-reviewer turn（含截图、布局、评审、变更说明）
    - 每次用户的 user turn（含反馈文本）
    - 定稿的 finalizer turn

    内部自调整过程（VLMAgent.run_self_adjustment）的中间版本和评审
    都不会进入主会话历史。
    """

    def __init__(
        self,
        config: "AppConfig | None" = None,
        vlm_agent: VLMAgent | None = None,
        engine: LayoutEngine | None = None,
        screenshot_gen: ScreenshotGenerator | None = None,
        pdf_composer: PDFComposer | None = None,
        printer: PrinterService | None = None,
    ):
        self.config = config or CONFIG
        self.engine = engine or LayoutEngine(self.config.layout.paper)
        self.screenshot_gen = screenshot_gen or ScreenshotGenerator()
        self.pdf_composer = pdf_composer or PDFComposer()
        self.printer = printer or create_printer_service(self.config)
        # VLM Agent 内部会创建 provider，这里按需注入
        self.vlm_agent = vlm_agent or VLMAgent(
            vlm_provider=create_vlm_provider(self.config),
            screenshot_generator=self.screenshot_gen,
            config=self.config,
        )

        # 会话存储目录
        self._session_dir = Path(self.config.session_dir)
        self._session_dir.mkdir(parents=True, exist_ok=True)
        # PDF 输出目录
        self._pdf_dir = Path(self.config.temp_dir) / "pdf"
        self._pdf_dir.mkdir(parents=True, exist_ok=True)

        # 内存中的会话缓存（session_id -> LayoutSession）
        self._sessions: dict[str, LayoutSession] = {}

    # ====================================================================== #
    # 公开 API
    # ====================================================================== #

    # ------------------------------ 创建会话 ------------------------------ #
    def create_session(
        self,
        credentials: list[Credential],
        strategy: LayoutStrategy | None = None,
    ) -> LayoutSession:
        """创建新会话。

        参数：
        - credentials: 凭据列表（已预处理为 Credential 对象）
        - strategy: 初始布局策略（None 则使用默认策略）

        返回：LayoutSession（尚未推送任何版本）
        """
        if not credentials:
            raise SessionError("凭据列表不能为空")

        session_id = f"sess-{uuid.uuid4().hex[:12]}"
        strategy = strategy or self._default_strategy()

        session = LayoutSession(
            session_id=session_id,
            credentials=list(credentials),
            current_strategy=strategy,
            current_layout_index=-1,
            finalized=False,
        )

        # 记录系统开场白到主会话
        session.conversation_log.append(ConversationTurn(
            role="system",
            text=(
                f"会话已创建：共 {len(credentials)} 张凭据，"
                f"默认策略={strategy.algorithm}，装订位={strategy.binding_side}({strategy.binding_width}mm)。"
            ),
        ))

        self._sessions[session_id] = session
        self._persist(session)
        return session

    # ------------------------------ 首次推送 ------------------------------ #
    def initial_push(self, session_id: str) -> PushResult:
        """首次推送：初始布局 → 内部自调整 → 推送给用户。

        这是主会话历史的第一次"vlm-reviewer" turn。
        之前的内部自调整过程不记入主会话历史。
        """
        session = self._get_session(session_id)
        if session.finalized:
            raise SessionFinalizedError("会话已定稿，不能推送")
        if session.current_layout_index >= 0:
            raise SessionError("首次推送只能调用一次，请使用 submit_feedback")

        # 1. 初始布局
        initial_layout = self.engine.solve(session.credentials, session.current_strategy)

        # 2. 内部自调整（独立会话，不记入主会话历史）
        final_layout, final_review, screenshot, tool_calls, adj_log = (
            self.vlm_agent.run_self_adjustment(
                layout=initial_layout,
                credentials=session.credentials,
                strategy=session.current_strategy,
                max_rounds=self.config.vlm.max_review_rounds,
            )
        )

        # 3. 生成变更说明（首次推送，无上次版本对比）
        change_summary = self._build_initial_summary(final_layout, session.credentials, final_review, adj_log)

        # 4. 记录快照
        snapshot = LayoutSnapshot(
            index=len(session.layout_history),
            layout=final_layout,
            rendered_screenshot=screenshot,
            strategy=session.current_strategy,
            change_summary=change_summary,
        )
        session.layout_history.append(snapshot)
        session.current_layout_index = 0

        # 5. 记录主会话历史（vlm-reviewer turn）
        session.conversation_log.append(ConversationTurn(
            role="vlm-reviewer",
            text=change_summary,
            screenshot=screenshot,
            layout_json=final_layout,
            vlm_review=final_review,
            tool_calls=tool_calls,
        ))

        self._persist(session)

        return PushResult(
            session_id=session_id,
            push_index=1,
            screenshot=screenshot,
            layout=final_layout,
            change_summary=change_summary,
            vlm_review=final_review,
            pending_actions=["confirm", "adjust", "rollback"],
        )

    # ------------------------------ 提交反馈 ------------------------------ #
    def submit_feedback(
        self,
        session_id: str,
        user_feedback: str,
    ) -> PushResult:
        """处理用户反馈：反馈翻译 → 内部自调整 → 再次推送。

        参数：
        - session_id: 会话 ID
        - user_feedback: 用户的自然语言反馈

        返回：新的 PushResult（push_index 递增）
        """
        session = self._get_session(session_id)
        if session.finalized:
            raise SessionFinalizedError("会话已定稿，不能提交反馈")
        if session.current_layout_index < 0:
            raise SessionError("尚未首次推送，请先调用 initial_push")
        if not user_feedback or not user_feedback.strip():
            raise NoFeedbackError("用户反馈不能为空")

        # 1. 记录用户反馈到主会话历史（user turn）
        session.conversation_log.append(ConversationTurn(
            role="user",
            text=user_feedback.strip(),
        ))

        # 2. 反馈翻译为工具调用（注入主会话历史作为上下文）
        current_snapshot = session.layout_history[session.current_layout_index]
        current_layout = current_snapshot.layout

        feedback_tool_calls = self.vlm_agent.translate_feedback(
            user_feedback=user_feedback,
            layout=current_layout,
            credentials=session.credentials,
            main_session_history=session.conversation_log,
        )

        # 3. 内部自调整（独立会话，不记入主会话历史）
        #    如果反馈翻译出了工具调用，先执行它们，再进入评审→调整循环
        final_layout, final_review, screenshot, all_tool_calls, adj_log = (
            self.vlm_agent.run_self_adjustment(
                layout=current_layout,
                credentials=session.credentials,
                strategy=session.current_strategy,
                max_rounds=self.config.vlm.max_review_rounds,
                tool_calls_override=feedback_tool_calls or None,
            )
        )

        # 4. 更新策略（工具调用可能改了策略，从最终布局中取）
        session.current_strategy = final_layout.strategy

        # 5. 生成变更说明（增量推送，对比上次推送）
        previous_review = self._find_last_review(session)
        change_summary = self._build_incremental_summary(
            previous_layout=current_layout,
            current_layout=final_layout,
            credentials=session.credentials,
            previous_review=previous_review,
            current_review=final_review,
            user_feedback=user_feedback,
            executed_tool_calls=all_tool_calls,
            adj_log=adj_log,
        )

        # 6. 记录快照
        snapshot = LayoutSnapshot(
            index=len(session.layout_history),
            layout=final_layout,
            rendered_screenshot=screenshot,
            strategy=session.current_strategy,
            change_summary=change_summary,
        )
        session.layout_history.append(snapshot)
        session.current_layout_index = len(session.layout_history) - 1

        # 7. 记录主会话历史（vlm-reviewer turn）
        session.conversation_log.append(ConversationTurn(
            role="vlm-reviewer",
            text=change_summary,
            screenshot=screenshot,
            layout_json=final_layout,
            vlm_review=final_review,
            tool_calls=all_tool_calls,
        ))

        self._persist(session)

        return PushResult(
            session_id=session_id,
            push_index=len(session.layout_history),
            screenshot=screenshot,
            layout=final_layout,
            change_summary=change_summary,
            vlm_review=final_review,
            pending_actions=["confirm", "adjust", "rollback"],
        )

    # ------------------------------ 确认定稿 ------------------------------ #
    def confirm(
        self,
        session_id: str,
        print_options: dict | None = None,
        auto_print: bool = True,
    ) -> dict:
        """用户确认布局，定稿并（可选）调用打印机。

        参数：
        - session_id: 会话 ID
        - print_options: 打印选项（printer_name/copies/duplex/color），None 用配置默认
        - auto_print: 是否自动调用打印机

        返回：dict，含 final_pdf_path、print_job（如打印）、summary
        """
        session = self._get_session(session_id)
        if session.current_layout_index < 0:
            raise SessionError("尚未推送任何版本，无法确认")
        if session.finalized:
            raise SessionFinalizedError("会话已定稿")

        final_snapshot = session.layout_history[session.current_layout_index]
        final_layout = final_snapshot.layout

        # 1. 生成定稿说明
        final_summary = self._build_final_summary(final_layout, session)

        # 2. 记录定稿 turn 到主会话历史
        session.conversation_log.append(ConversationTurn(
            role="finalizer",
            text=final_summary,
            layout_json=final_layout,
        ))

        # 3. 合成最终 PDF
        pdf_path = str(self._pdf_dir / f"{session_id}_final.pdf")
        self.pdf_composer.compose(final_layout, session.credentials, pdf_path)

        # 4. 标记定稿
        session.finalized = True
        self._persist(session)

        result = {
            "session_id": session_id,
            "final_pdf_path": pdf_path,
            "summary": final_summary,
            "push_index": session.current_layout_index + 1,
            "page_count": len(final_layout.pages),
            "efficiency": final_layout.efficiency,
            "print_job": None,
        }

        # 5. 调用打印机（可选）
        if auto_print:
            opts = print_options or {}
            job = self.printer.print(
                pdf_path=pdf_path,
                printer_name=opts.get("printer_name", self.config.printer.printer_name),
                copies=opts.get("copies", self.config.printer.copies),
                duplex=opts.get("duplex", self.config.printer.duplex),
                color=opts.get("color", self.config.printer.color),
            )
            result["print_job"] = {
                "job_id": job.job_id,
                "status": job.status,
                "pages_printed": job.pages_printed,
                "printer_name": job.printer_name,
            }

        return result

    # ------------------------------ 回退 ------------------------------ #
    def rollback(self, session_id: str, steps: int = 1) -> PushResult:
        """回退到之前的推送版本。

        参数：
        - session_id: 会话 ID
        - steps: 回退步数（1=回到上一次推送，2=回到上上次，...）

        返回：回退后的 PushResult
        """
        session = self._get_session(session_id)
        if session.finalized:
            raise SessionFinalizedError("会话已定稿，不能回退")
        if session.current_layout_index < 1:
            raise SessionError("没有可回退的历史版本")

        target_index = max(0, session.current_layout_index - steps)
        if target_index == session.current_layout_index:
            raise SessionError("已经在最早的可回退版本")

        # 回退到目标快照
        session.current_layout_index = target_index
        target_snapshot = session.layout_history[target_index]
        session.current_strategy = target_snapshot.strategy

        # 在主会话历史中追加一条 system turn 记录回退
        session.conversation_log.append(ConversationTurn(
            role="system",
            text=f"用户回退到第 {target_index + 1} 次推送的版本。",
        ))

        self._persist(session)

        # 重新查找该版本的评审（从 conversation_log 中找）
        review = self._find_review_for_snapshot(session, target_index)

        return PushResult(
            session_id=session_id,
            push_index=target_index + 1,
            screenshot=target_snapshot.rendered_screenshot or "",
            layout=target_snapshot.layout,
            change_summary=f"已回退到第 {target_index + 1} 次推送的版本：{target_snapshot.change_summary}",
            vlm_review=review or self.vlm_agent._fallback_review(target_snapshot.layout),
            pending_actions=["confirm", "adjust", "rollback"],
        )

    # ------------------------------ 查询 ------------------------------ #
    def get_session(self, session_id: str) -> LayoutSession:
        """获取会话（含完整主会话历史）。"""
        return self._get_session(session_id)

    def get_current_state(self, session_id: str) -> dict:
        """获取会话当前状态摘要（不含完整历史，轻量查询）。"""
        session = self._get_session(session_id)
        snapshot = (
            session.layout_history[session.current_layout_index]
            if session.current_layout_index >= 0
            else None
        )
        return {
            "session_id": session_id,
            "finalized": session.finalized,
            "credential_count": len(session.credentials),
            "push_count": len(session.layout_history),
            "current_push_index": session.current_layout_index + 1 if snapshot else 0,
            "current_strategy": session.current_strategy.model_dump() if snapshot else None,
            "current_efficiency": snapshot.layout.efficiency if snapshot else 0,
            "current_page_count": len(snapshot.layout.pages) if snapshot else 0,
            "conversation_turns": len(session.conversation_log),
            "last_change_summary": snapshot.change_summary if snapshot else "",
        }

    def list_push_history(self, session_id: str) -> list[dict]:
        """列出所有推送版本的历史摘要。"""
        session = self._get_session(session_id)
        return [
            {
                "push_index": i + 1,
                "timestamp": s.timestamp,
                "change_summary": s.change_summary,
                "page_count": len(s.layout.pages),
                "efficiency": s.layout.efficiency,
                "algorithm": s.strategy.algorithm,
                "is_current": i == session.current_layout_index,
            }
            for i, s in enumerate(session.layout_history)
        ]

    def get_main_session_history(self, session_id: str) -> list[dict]:
        """获取主会话历史（仅推送给用户的版本和用户反馈）。

        这是用户核心诉求的体现：主会话有全量信息（不含两次推送间的版本）。
        """
        session = self._get_session(session_id)
        return [
            {
                "turn_index": i + 1,
                "role": t.role,
                "text": t.text,
                "has_screenshot": bool(t.screenshot),
                "has_layout": t.layout_json is not None,
                "review_score": t.vlm_review.overall_score if t.vlm_review else None,
                "tool_calls_count": len(t.tool_calls),
                "timestamp": t.timestamp,
            }
            for i, t in enumerate(session.conversation_log)
        ]

    # ====================================================================== #
    # 内部辅助
    # ====================================================================== #

    def _get_session(self, session_id: str) -> LayoutSession:
        """获取会话，优先从内存缓存，其次从磁盘加载。"""
        if session_id in self._sessions:
            return self._sessions[session_id]
        # 尝试从磁盘加载
        session = self._load(session_id)
        if session is None:
            raise SessionNotFoundError(f"会话不存在: {session_id}")
        self._sessions[session_id] = session
        return session

    def _persist(self, session: LayoutSession) -> None:
        """持久化会话到磁盘（JSON）。"""
        path = self._session_dir / f"{session.session_id}.json"
        try:
            # 截断过长的截图 base64（只保留前 100 字符用于调试）
            data = session.model_dump()
            # 完整保存（含截图），便于恢复
            path.write_text(
                json.dumps(data, ensure_ascii=False, default=str),
                encoding="utf-8",
            )
        except Exception as e:
            # 持久化失败不阻断主流程，但记录警告
            print(f"[SessionManager] 持久化会话失败: {e}", file=sys.stderr)

    def _load(self, session_id: str) -> LayoutSession | None:
        """从磁盘加载会话。"""
        path = self._session_dir / f"{session_id}.json"
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return LayoutSession.model_validate(data)
        except Exception as e:
            print(f"[SessionManager] 加载会话失败: {e}", file=sys.stderr)
            return None

    def _default_strategy(self) -> LayoutStrategy:
        """构造默认策略（从全局配置派生）。"""
        cfg = self.config.layout
        paper = cfg.paper
        return LayoutStrategy(
            algorithm=cfg.default_algorithm,
            heuristic=cfg.default_heuristic,
            allow_rotation=cfg.allow_rotation,
            binding_side=paper.binding_side,
            binding_width=paper.binding_width,
            max_pages=cfg.max_pages,
            min_per_page=cfg.min_per_page,
            gutter=paper.gutter,
            margin_top=paper.margin_top,
            margin_right=paper.margin_right,
            margin_bottom=paper.margin_bottom,
            margin_left=paper.margin_left,
            cut_marks=paper.cut_marks,
            numbering=paper.numbering,
        )

    # ------------------------------ 变更说明生成 ------------------------------ #
    def _build_initial_summary(
        self,
        layout: LayoutResult,
        credentials: list[Credential],
        review: VLMReviewResult,
        adj_log: list[dict],
    ) -> str:
        """构造首次推送的变更说明。

        使用 VLM 生成自然语言说明；若 VLM 失败则用规则兜底。
        """
        layout_summary = self.vlm_agent._build_layout_summary(layout, credentials)
        # 截取调整日志的关键信息（不暴露给用户的技术细节）
        adj_log_brief = self._brief_adjustment_log(adj_log)

        prompt = INITIAL_PUSH_SUMMARY_PROMPT.format(
            layout_summary=layout_summary,
            adjustment_log=adj_log_brief,
            overall_score=review.overall_score,
            issues_count=len(review.issues),
            error_count=sum(1 for i in review.issues if i.severity == "error"),
        )

        # 用 VLM 生成自然语言说明
        try:
            text = self.vlm_agent.provider.chat(
                system_prompt="你是布局编排助手，负责生成面向用户的简洁中文说明。",
                messages=[{"role": "user", "content": prompt}],
            )
            if text and text.strip():
                return text.strip()
        except Exception:
            pass

        # 兜底：规则生成
        return self._fallback_initial_summary(layout, review)

    def _build_incremental_summary(
        self,
        previous_layout: LayoutResult,
        current_layout: LayoutResult,
        credentials: list[Credential],
        previous_review: VLMReviewResult | None,
        current_review: VLMReviewResult,
        user_feedback: str,
        executed_tool_calls: list[ToolInvocation],
        adj_log: list[dict],
    ) -> str:
        """构造增量推送的变更说明。"""
        prev_summary = self.vlm_agent._build_layout_summary(previous_layout, credentials)
        curr_summary = self.vlm_agent._build_layout_summary(current_layout, credentials)
        adj_log_brief = self._brief_adjustment_log(adj_log)

        tool_calls_str = (
            ", ".join(f"{tc.tool}({tc.args})" for tc in executed_tool_calls)
            if executed_tool_calls
            else "（无工具调用，VLM 认为当前布局已满足反馈）"
        )

        prompt = INCREMENTAL_PUSH_SUMMARY_PROMPT.format(
            previous_layout_summary=prev_summary,
            current_layout_summary=curr_summary,
            user_feedback=user_feedback,
            executed_tool_calls=tool_calls_str,
            overall_score=current_review.overall_score,
            previous_score=previous_review.overall_score if previous_review else 0.0,
            issues_count=len(current_review.issues),
        )

        try:
            text = self.vlm_agent.provider.chat(
                system_prompt="你是布局编排助手，负责生成面向用户的简洁中文说明。",
                messages=[{"role": "user", "content": prompt}],
            )
            if text and text.strip():
                return text.strip()
        except Exception:
            pass

        return self._fallback_incremental_summary(
            previous_layout, current_layout, previous_review, current_review, user_feedback, executed_tool_calls
        )

    def _build_final_summary(self, layout: LayoutResult, session: LayoutSession) -> str:
        """构造最终定稿说明。"""
        layout_summary = self.vlm_agent._build_layout_summary(layout, session.credentials)
        history_text = self.vlm_agent._format_main_session_history(session.conversation_log)

        # 找最后一次评审
        last_review = self._find_last_review(session)

        prompt = FINAL_CONFIRMATION_SUMMARY_PROMPT.format(
            layout_summary=layout_summary,
            main_session_history=history_text,
            overall_score=last_review.overall_score if last_review else 0.8,
        )

        try:
            text = self.vlm_agent.provider.chat(
                system_prompt="你是布局编排助手，负责生成面向用户的简洁中文说明。",
                messages=[{"role": "user", "content": prompt}],
            )
            if text and text.strip():
                return text.strip()
        except Exception:
            pass

        return self._fallback_final_summary(layout, session)

    # ------------------------------ 兜底说明生成 ------------------------------ #
    @staticmethod
    def _fallback_initial_summary(layout: LayoutResult, review: VLMReviewResult) -> str:
        """首次推送的规则兜底说明。"""
        page_count = len(layout.pages)
        slot_count = sum(len(p.slots) for p in layout.pages)
        eff = layout.efficiency * 100
        unpacked = len(layout.unpacked_credential_ids)
        parts = [
            f"已完成首次布局：共 {page_count} 页，放置 {slot_count} 张凭据，空间利用率 {eff:.1f}%。",
            f"布局策略：{layout.strategy.algorithm}，装订位 {layout.strategy.binding_side}({layout.strategy.binding_width}mm)。",
        ]
        if unpacked:
            parts.append(f"注意：有 {unpacked} 张凭证未能放入，请调整边距或减少凭证。")
        parts.append(f"VLM 评审评分：{review.overall_score:.2f}。")
        return " ".join(parts)

    @staticmethod
    def _fallback_incremental_summary(
        previous_layout: LayoutResult,
        current_layout: LayoutResult,
        previous_review: VLMReviewResult | None,
        current_review: VLMReviewResult,
        user_feedback: str,
        executed_tool_calls: list[ToolInvocation],
    ) -> str:
        """增量推送的规则兜底说明。"""
        parts = []
        if executed_tool_calls:
            tc_names = [tc.tool for tc in executed_tool_calls]
            parts.append(f"已根据您的反馈执行 {len(executed_tool_calls)} 项调整：{', '.join(tc_names)}。")
        else:
            parts.append("已根据您的反馈重新评估布局。")

        # 页数变化
        prev_pages = len(previous_layout.pages)
        curr_pages = len(current_layout.pages)
        if curr_pages != prev_pages:
            parts.append(f"页数从 {prev_pages} 页变为 {curr_pages} 页。")
        else:
            parts.append(f"页数保持 {curr_pages} 页。")

        # 利用率变化
        prev_eff = previous_layout.efficiency * 100
        curr_eff = current_layout.efficiency * 100
        if abs(curr_eff - prev_eff) > 0.5:
            parts.append(f"利用率从 {prev_eff:.1f}% 变为 {curr_eff:.1f}%。")

        # 评分变化
        prev_score = previous_review.overall_score if previous_review else 0.0
        curr_score = current_review.overall_score
        if abs(curr_score - prev_score) > 0.01:
            parts.append(f"评审评分从 {prev_score:.2f} 变为 {curr_score:.2f}。")

        return " ".join(parts)

    @staticmethod
    def _fallback_final_summary(layout: LayoutResult, session: LayoutSession) -> str:
        """定稿说明的规则兜底。"""
        page_count = len(layout.pages)
        slot_count = sum(len(p.slots) for p in layout.pages)
        eff = layout.efficiency * 100
        feedback_count = sum(1 for t in session.conversation_log if t.role == "user")
        parts = [
            f"布局已定稿：共 {page_count} 页，{slot_count} 张凭据，利用率 {eff:.1f}%。",
            "即将合成 PDF 并发送打印。",
        ]
        if feedback_count > 0:
            parts.append(f"感谢您的 {feedback_count} 次反馈调整。")
        return " ".join(parts)

    # ------------------------------ 调整日志精简 ------------------------------ #
    @staticmethod
    def _brief_adjustment_log(adj_log: list[dict]) -> str:
        """把内部自调整日志精简为面向 VLM 的简短描述（不暴露给最终用户）。"""
        if not adj_log:
            return "（无内部自调整）"
        lines = []
        for h in adj_log:
            h_type = h.get("type", "?")
            r = h.get("round", "?")
            if h_type == "review":
                lines.append(
                    f"第{r}轮评审: 评分={h.get('score', 0):.2f}, "
                    f"问题数={h.get('issues_count', 0)}, 错误数={h.get('error_count', 0)}"
                )
            elif h_type == "adjustment":
                tcs = h.get("tool_calls", [])
                tc_strs = [tc["tool"] for tc in tcs]
                lines.append(f"第{r}轮调整: {', '.join(tc_strs)}")
            elif h_type == "feedback_override":
                tcs = h.get("tool_calls", [])
                tc_strs = [tc["tool"] for tc in tcs]
                lines.append(f"反馈翻译执行: {', '.join(tc_strs)}")
            elif h_type == "max_rounds_reached":
                lines.append(f"第{r}轮: 达到最大轮次")
        return "\n".join(lines)

    # ------------------------------ 历史评审查找 ------------------------------ #
    @staticmethod
    def _find_last_review(session: LayoutSession) -> VLMReviewResult | None:
        """从主会话历史中找最后一次 vlm-reviewer turn 的评审结果。"""
        for turn in reversed(session.conversation_log):
            if turn.role == "vlm-reviewer" and turn.vlm_review is not None:
                return turn.vlm_review
        return None

    @staticmethod
    def _find_review_for_snapshot(
        session: LayoutSession, snapshot_index: int
    ) -> VLMReviewResult | None:
        """根据快照索引找到对应的评审结果。

        快照索引 i 对应主会话历史中第 (i+1) 个 vlm-reviewer turn
        （因为前面可能有 system turn）。
        """
        reviewer_count = 0
        for turn in session.conversation_log:
            if turn.role == "vlm-reviewer":
                if reviewer_count == snapshot_index:
                    return turn.vlm_review
                reviewer_count += 1
        return None


# --------------------------------------------------------------------------- #
# 自测
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    from models import Credential, CredentialType, InvoiceType

    print("=" * 60)
    print("SessionManager 自测")
    print("=" * 60)

    mgr = SessionManager()

    # 1. 创建会话
    creds = [
        Credential(
            id=f"cred-{i:02d}",
            source_path="/tmp/test.pdf",
            format=CredentialType.PDF,
            width=90.0,
            height=60.0,
            vector_embeddable=True,
            invoice_type=InvoiceType.VAT_GENERAL,
        )
        for i in range(1, 7)
    ]
    session = mgr.create_session(creds)
    print(f"\n[1] 创建会话: {session.session_id}")
    print(f"    凭据数: {len(session.credentials)}")
    print(f"    主会话轮次: {len(session.conversation_log)}")

    # 2. 首次推送
    push1 = mgr.initial_push(session.session_id)
    print(f"\n[2] 首次推送: push_index={push1.push_index}")
    print(f"    变更说明: {push1.change_summary}")
    print(f"    评分: {push1.vlm_review.overall_score:.2f}")
    print(f"    截图长度: {len(push1.screenshot)}")
    print(f"    待办动作: {push1.pending_actions}")
    assert push1.push_index == 1
    assert len(push1.screenshot) > 100

    # 3. 查询状态
    state = mgr.get_current_state(session.session_id)
    print(f"\n[3] 当前状态: push_count={state['push_count']}, current_push={state['current_push_index']}")

    # 4. 查询主会话历史（应该只有 system + vlm-reviewer 两条）
    history = mgr.get_main_session_history(session.session_id)
    print(f"\n[4] 主会话历史: {len(history)} 轮")
    for h in history:
        print(f"    [{h['role']}] {h['text'][:60] if h['text'] else ''}...")
    assert len(history) == 2  # system + vlm-reviewer

    # 5. 提交反馈
    push2 = mgr.submit_feedback(session.session_id, "请把第1张发票旋转90度")
    print(f"\n[5] 反馈后推送: push_index={push2.push_index}")
    print(f"    变更说明: {push2.change_summary}")
    print(f"    评分: {push2.vlm_review.overall_score:.2f}")
    assert push2.push_index == 2

    # 6. 再次查询主会话历史（应该有 system + vlm-reviewer + user + vlm-reviewer）
    history2 = mgr.get_main_session_history(session.session_id)
    print(f"\n[6] 主会话历史: {len(history2)} 轮")
    for h in history2:
        print(f"    [{h['role']}] {h['text'][:60] if h['text'] else ''}...")
    assert len(history2) == 4  # system + reviewer + user + reviewer

    # 7. 推送历史
    push_history = mgr.list_push_history(session.session_id)
    print(f"\n[7] 推送历史: {len(push_history)} 次")
    for p in push_history:
        print(f"    push#{p['push_index']}: {p['change_summary'][:50]}... eff={p['efficiency']:.3f}")

    # 8. 回退
    push_rollback = mgr.rollback(session.session_id, steps=1)
    print(f"\n[8] 回退后: push_index={push_rollback.push_index}")
    assert push_rollback.push_index == 1

    # 9. 再次提交反馈
    push3 = mgr.submit_feedback(session.session_id, "请调整边距为15mm")
    print(f"\n[9] 再次反馈后: push_index={push3.push_index}")
    print(f"    变更说明: {push3.change_summary}")

    # 10. 确认定稿（不自动打印，避免 mock 副作用）
    result = mgr.confirm(session.session_id, auto_print=False)
    print(f"\n[10] 定稿: pdf={result['final_pdf_path']}")
    print(f"     摘要: {result['summary']}")
    assert result["final_pdf_path"]
    assert Path(result["final_pdf_path"]).exists()

    # 11. 验证会话已定稿
    finalized_session = mgr.get_session(session.session_id)
    assert finalized_session.finalized
    print(f"\n[11] 会话已定稿: {finalized_session.finalized}")

    # 12. 验证定稿后不能再次操作
    try:
        mgr.submit_feedback(session.session_id, "再调整一下")
        print("\n[12] 异常：定稿后应不能提交反馈")
        assert False
    except SessionFinalizedError as e:
        print(f"\n[12] 正确拦截定稿后操作: {e}")

    print("\n" + "=" * 60)
    print("SessionManager 自测全部通过")
    print("=" * 60)
