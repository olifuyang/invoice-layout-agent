"""VLM Agent —— 多模态大模型智能体核心。

职责：
1. 布局评审（review）：对布局截图进行多维度评分和问题识别。
2. 反馈翻译（feedback translation）：把用户自然语言反馈转换为工具调用。
3. 调整建议（adjustment suggestion）：根据评审问题建议修复方案。
4. 自调整循环（self-adjustment loop）：评审→调整→评审，直至布局达标。

关键设计：
- 所有 VLM 调用通过 VLMProvider 抽象接口，支持 Mock 和真实实现。
- 自调整循环是独立的内部会话，不记入主会话历史。
- 高质量提示词内置于本模块，确保评审和反馈翻译的准确性和一致性。
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import TYPE_CHECKING

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from layout.tools import LAYOUT_TOOLS, LayoutValidationError  # noqa: E402
from models import (  # noqa: E402
    ConversationTurn,
    Credential,
    LayoutResult,
    LayoutStrategy,
    ToolInvocation,
    VLMReviewResult,
)
from render.screenshot import ScreenshotGenerator  # noqa: E402
from vlm.provider import VLMProvider, VLMResponse, create_vlm_provider  # noqa: E402

if TYPE_CHECKING:
    from config import AppConfig


# --------------------------------------------------------------------------- #
# 高质量提示词
# --------------------------------------------------------------------------- #

REVIEW_SYSTEM_PROMPT = """你是专业的 A4 纸张布局评审专家，专门评审报销凭据在 A4 纸上的排版布局。

## 你的核心职责
你是一个"审查者"而非"操作者"——你只负责评审布局质量，不直接修改布局。
所有布局调整由确定性引擎执行，你的评审结果是调整决策的关键输入。

## 评审维度（每项 0.00-1.00 分）
1. **空间利用率** (space_utilization): 纸张空间是否充分利用，有无大面积空白浪费。
   - 1.0: 空间几乎完全利用
   - 0.7: 大部分空间利用
   - 0.4: 有明显浪费
   - 0.0: 严重浪费

2. **对齐度** (alignment): 发票是否整齐对齐，行列是否规整。
   - 1.0: 完美对齐
   - 0.7: 基本对齐
   - 0.3: 明显错位
   - 0.0: 完全混乱

3. **可读性** (readability): 发票内容是否清晰可读，有无被裁切或遮挡。
   - 1.0: 全部清晰可读
   - 0.7: 大部分可读
   - 0.3: 部分被裁切
   - 0.0: 严重裁切

4. **美观平衡** (aesthetic_balance): 整体视觉是否平衡，有无头重脚轻或左右失衡。
   - 1.0: 完美平衡
   - 0.7: 基本平衡
   - 0.4: 轻微失衡
   - 0.0: 严重失衡

5. **合规性** (compliance): 是否满足装订位、边距、裁切线等硬性约束。
   - 1.0: 完全合规
   - 0.5: 有轻微违规
   - 0.0: 严重违规（如有凭证未能放入）

## 问题类型（severity: error/warning/info）
- **overlap**: 发票重叠（error）
- **overflow**: 超出页面边界（error）
- **seal-risk**: 印章靠近裁切边，有被裁切风险（warning）
- **cropping**: 发票内容被裁切（error）
- **misalignment**: 对齐不良（warning）
- **wasted-space**: 空间浪费（warning）

## 评审要求
1. 仔细查看布局截图中的每个发票槽位
2. 检查是否有重叠、越界、裁切等问题
3. 评估整体布局的美观度和平衡性
4. 检查装订位是否被侵入（左侧黄色区域）
5. 检查裁切线位置是否合理（红色虚线）
6. 检查是否有凭证未能放入（unpacked_credential_ids）

## 输出格式
返回结构化的 VLMReviewResult，包含：
- overall_score: 综合评分（0-1）
- dimensions: 五个维度的评分
- issues: 发现的问题列表（每个含 severity/type/description/suggestion）
- user_intent_check: 用户意图检查（intent/satisfied/reason）
"""


FEEDBACK_TRANSLATION_SYSTEM_PROMPT = """你是专业的布局调整助手，负责理解用户对布局的反馈意见并转换为具体的工具调用。

## 你的核心职责
理解用户的自然语言反馈，结合主会话历史（之前推送的版本和用户反馈），
选择最合适的布局工具来实现用户的需求。

## 可用工具
{tools_description}

## 工具调用规则
1. 可以返回多个工具调用，它们将按顺序执行
2. 每个工具调用的参数必须完整且合法
3. 凭证 ID 格式为 "cred-XX"（如 cred-01, cred-02）
4. page_index 从 0 开始（第1页=0, 第2页=1）
5. degree 必须是 0/90/180/270 之一
6. scale 必须在 0.5-3.0 之间
7. 如果用户反馈不明确或无法识别，返回空列表

## 理解用户意图的要点
1. "旋转" → rotate_credential
2. "重排/重新排列/换布局" → repack_all
3. "边距" → adjust_margin
4. "间距/间隔" → set_gutter
5. "放大/缩小" → enlarge_slot
6. "裁切线" → toggle_cut_marks
7. "页脚/页码" → add_footer
8. "分组/分类" → group_credentials_by_page
9. "交换/互换" → swap_credentials
10. "移动到第N页" → move_credential_to_page

## 主会话历史
主会话历史包含之前推送给用户的所有版本和用户反馈。
请结合历史理解用户的完整意图，确保调整方向与用户期望一致。

## 输出格式
返回工具调用列表，每个调用包含 tool 名称和 args 参数字典。
"""


ADJUSTMENT_SUGGESTION_SYSTEM_PROMPT = """你是布局优化专家。当前布局评审发现了问题，请根据问题建议调整方案。

## 你的核心职责
针对评审发现的问题，选择最合适的布局工具进行修复。
你是"建议者"，工具调用由确定性引擎执行，执行后会自动校验合法性。

## 可用工具
{tools_description}

## 调整原则
1. 针对 error 级别问题，必须给出修复方案
2. 针对 warning 级别问题，酌情给出优化建议
3. 不要过度调整，保持布局稳定性
4. 优先使用最小变更原则（只调整必要的部分）
5. 如果问题无法通过工具解决，返回空列表

## 常见问题修复方案
- overlap/overflow: repack_all 或 adjust_margin（增加边距）
- seal-risk: adjust_margin（增加边距让印章远离边缘）
- cropping: enlarge_slot（放大槽位）或 repack_all
- misalignment: repack_all（使用 grid 算法对齐）
- wasted-space: repack_all（使用 maxrects 提高利用率）

## 自调整历史
本轮自调整会话中已执行的调整记录如下，避免重复建议：
{adjustment_history}

## 输出格式
返回工具调用列表。如果当前布局已无需调整，返回空列表。
"""


# --------------------------------------------------------------------------- #
# VLM Agent
# --------------------------------------------------------------------------- #
class VLMAgent:
    """多模态大模型智能体 —— 评审、反馈翻译、工具编排。"""

    # 评审通过阈值（overall_score >= 此值且无 error 级别问题则通过）
    REVIEW_PASS_THRESHOLD = 0.70

    def __init__(
        self,
        vlm_provider: VLMProvider | None = None,
        screenshot_generator: ScreenshotGenerator | None = None,
        config: "AppConfig | None" = None,
    ):
        self.provider = vlm_provider or create_vlm_provider(config)
        self.screenshot_gen = screenshot_generator or ScreenshotGenerator()
        self.config = config
        self._tool_descriptions = self._build_tool_descriptions()

    # ------------------------------ 布局评审 ------------------------------ #
    def review_layout(
        self,
        layout: LayoutResult,
        credentials: list[Credential],
    ) -> tuple[VLMReviewResult, str]:
        """评审布局，返回 (评审结果, 截图base64)。"""
        # 生成截图
        screenshot = self.screenshot_gen.generate(layout, credentials)

        # 构造布局 JSON 摘要
        layout_summary = self._build_layout_summary(layout, credentials)

        # 调用 VLM 评审
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"请评审以下布局：\n\n{layout_summary}"},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{screenshot}"},
                    },
                ],
            }
        ]

        response = self.provider.chat_with_tools(
            system_prompt=REVIEW_SYSTEM_PROMPT,
            messages=messages,
            tools=None,
        )

        review = response.review_result or self._fallback_review(layout)
        return review, screenshot

    # ------------------------------ 反馈翻译 ------------------------------ #
    def translate_feedback(
        self,
        user_feedback: str,
        layout: LayoutResult,
        credentials: list[Credential],
        main_session_history: list[ConversationTurn] | None = None,
    ) -> list[ToolInvocation]:
        """把用户反馈翻译为工具调用列表。"""
        layout_summary = self._build_layout_summary(layout, credentials)
        history_text = self._format_main_session_history(main_session_history or [])

        system_prompt = FEEDBACK_TRANSLATION_SYSTEM_PROMPT.format(
            tools_description=self._tool_descriptions,
        )

        messages = [
            {
                "role": "user",
                "content": (
                    f"## 当前布局信息\n{layout_summary}\n\n"
                    f"## 主会话历史\n{history_text}\n\n"
                    f"## 用户反馈\n\"{user_feedback}\"\n\n"
                    f"请返回工具调用列表。"
                ),
            }
        ]

        response = self.provider.chat_with_tools(
            system_prompt=system_prompt,
            messages=messages,
            tools=LAYOUT_TOOLS,
        )

        return response.tool_calls or []

    # ------------------------------ 调整建议 ------------------------------ #
    def suggest_adjustments(
        self,
        layout: LayoutResult,
        credentials: list[Credential],
        review: VLMReviewResult,
        adjustment_history: list[dict] | None = None,
    ) -> list[ToolInvocation]:
        """根据评审结果建议调整方案。"""
        issues_text = self._format_issues(review.issues)
        history_text = self._format_adjustment_history(adjustment_history or [])
        layout_summary = self._build_layout_summary(layout, credentials)

        system_prompt = ADJUSTMENT_SUGGESTION_SYSTEM_PROMPT.format(
            tools_description=self._tool_descriptions,
            adjustment_history=history_text,
        )

        messages = [
            {
                "role": "user",
                "content": (
                    f"## 当前布局\n{layout_summary}\n\n"
                    f"## 评审发现的问题\n{issues_text}\n\n"
                    f"请返回工具调用列表来修复这些问题。"
                ),
            }
        ]

        response = self.provider.chat_with_tools(
            system_prompt=system_prompt,
            messages=messages,
            tools=LAYOUT_TOOLS,
        )

        return response.tool_calls or []

    # ------------------------------ 自调整循环 ------------------------------ #
    def run_self_adjustment(
        self,
        layout: LayoutResult,
        credentials: list[Credential],
        strategy: LayoutStrategy,
        max_rounds: int = 3,
        tool_calls_override: list[ToolInvocation] | None = None,
    ) -> tuple[LayoutResult, VLMReviewResult, str, list[ToolInvocation], list[dict]]:
        """内部自调整循环：评审→调整→评审，直至达标或达到最大轮次。

        这是独立的内部会话，不记入主会话历史。

        参数：
        - layout: 初始布局
        - credentials: 凭据列表
        - strategy: 布局策略
        - max_rounds: 最大调整轮次
        - tool_calls_override: 如果提供，先执行这些工具调用（用于反馈翻译后的执行）

        返回：
        - final_layout: 最终布局
        - final_review: 最终评审结果
        - final_screenshot: 最终截图 base64
        - all_tool_calls: 所有执行过的工具调用
        - adjustment_log: 调整日志（每轮的评审结果和工具调用）
        """
        all_tool_calls: list[ToolInvocation] = []
        adjustment_log: list[dict] = []
        current_layout = layout

        # 如果有前置工具调用（如反馈翻译结果），先执行
        if tool_calls_override:
            current_layout, executed = self._execute_tool_calls(
                current_layout, credentials, strategy, tool_calls_override
            )
            all_tool_calls.extend(executed)
            adjustment_log.append({
                "round": 0,
                "type": "feedback_override",
                "tool_calls": [{"tool": tc.tool, "args": tc.args} for tc in executed],
            })

        # 评审→调整循环
        for round_num in range(1, max_rounds + 1):
            # 评审
            review, screenshot = self.review_layout(current_layout, credentials)
            adjustment_log.append({
                "round": round_num,
                "type": "review",
                "score": review.overall_score,
                "issues_count": len(review.issues),
                "error_count": sum(1 for i in review.issues if i.severity == "error"),
            })

            # 检查是否通过
            has_errors = any(i.severity == "error" for i in review.issues)
            if not has_errors and review.overall_score >= self.REVIEW_PASS_THRESHOLD:
                return current_layout, review, screenshot, all_tool_calls, adjustment_log

            # 如果是最后一轮，不再建议调整
            if round_num >= max_rounds:
                adjustment_log.append({
                    "round": round_num,
                    "type": "max_rounds_reached",
                    "message": "已达最大调整轮次，返回当前最佳布局",
                })
                return current_layout, review, screenshot, all_tool_calls, adjustment_log

            # 建议调整
            suggestions = self.suggest_adjustments(
                current_layout, credentials, review, adjustment_log
            )

            if not suggestions:
                # VLM 认为无需调整，直接返回
                return current_layout, review, screenshot, all_tool_calls, adjustment_log

            # 执行工具调用
            current_layout, executed = self._execute_tool_calls(
                current_layout, credentials, strategy, suggestions
            )
            all_tool_calls.extend(executed)
            adjustment_log.append({
                "round": round_num,
                "type": "adjustment",
                "tool_calls": [{"tool": tc.tool, "args": tc.args} for tc in executed],
            })

        # 兜底：返回最后一次评审结果
        review, screenshot = self.review_layout(current_layout, credentials)
        return current_layout, review, screenshot, all_tool_calls, adjustment_log

    # ------------------------------ 工具执行 ------------------------------ #
    def _execute_tool_calls(
        self,
        layout: LayoutResult,
        credentials: list[Credential],
        strategy: LayoutStrategy,
        tool_calls: list[ToolInvocation],
    ) -> tuple[LayoutResult, list[ToolInvocation]]:
        """按顺序执行工具调用，返回最终布局和成功执行的工具调用列表。"""
        current_layout = layout
        executed: list[ToolInvocation] = []

        for tc in tool_calls:
            tool_def = next((t for t in LAYOUT_TOOLS if t["name"] == tc.tool), None)
            if tool_def is None:
                continue

            try:
                current_layout = tool_def["handler"](
                    current_layout, credentials, strategy, tc.args
                )
                executed.append(tc)
            except LayoutValidationError as e:
                # 工具执行失败（校验不通过），跳过此工具
                continue
            except Exception:
                continue

        return current_layout, executed

    # ------------------------------ 辅助：布局摘要 ------------------------------ #
    @staticmethod
    def _build_layout_summary(layout: LayoutResult, credentials: list[Credential]) -> str:
        """构造布局 JSON 摘要供 VLM 评审。"""
        cred_by_id = {c.id: c for c in credentials}
        pages_info = []
        for page in layout.pages:
            slots_info = []
            for s in page.slots:
                cred = cred_by_id.get(s.credential_id)
                cred_type = getattr(cred, "invoice_type", "未知") if cred else "未知"
                slots_info.append({
                    "credential_id": s.credential_id,
                    "invoice_type": str(cred_type),
                    "x": round(s.x, 1),
                    "y": round(s.y, 1),
                    "width": round(s.width, 1),
                    "height": round(s.height, 1),
                    "rotation": s.rotation,
                    "number": s.number,
                })
            pages_info.append({
                "page_index": page.index,
                "slot_count": len(page.slots),
                "slots": slots_info,
                "has_footer": page.footer is not None,
                "cut_marks_count": len(page.cut_marks),
            })

        summary = {
            "pages": pages_info,
            "page_count": len(layout.pages),
            "total_slots": sum(len(p.slots) for p in layout.pages),
            "unpacked_credential_ids": layout.unpacked_credential_ids,
            "efficiency": round(layout.efficiency, 3),
            "strategy": {
                "algorithm": layout.strategy.algorithm,
                "heuristic": layout.strategy.heuristic,
                "allow_rotation": layout.strategy.allow_rotation,
                "binding_side": layout.strategy.binding_side,
                "binding_width": layout.strategy.binding_width,
                "margin_top": layout.strategy.margin_top,
                "margin_right": layout.strategy.margin_right,
                "margin_bottom": layout.strategy.margin_bottom,
                "margin_left": layout.strategy.margin_left,
                "gutter": layout.strategy.gutter,
                "cut_marks": layout.strategy.cut_marks,
                "footer_height": layout.strategy.footer_height,
            },
        }
        return json.dumps(summary, ensure_ascii=False, indent=2)

    # ------------------------------ 辅助：工具描述 ------------------------------ #
    @staticmethod
    def _build_tool_descriptions() -> str:
        """构造工具描述文本。"""
        lines = []
        for t in LAYOUT_TOOLS:
            params = t.get("parameters_schema", {}).get("properties", {})
            required = t.get("parameters_schema", {}).get("required", [])
            param_str = ", ".join(
                f"{k}: {v.get('type', 'any')}" for k, v in params.items()
            )
            req_str = f" (必填: {', '.join(required)})" if required else ""
            lines.append(f"- {t['name']}: {t['description']}")
            lines.append(f"  参数: {param_str}{req_str}")
        return "\n".join(lines)

    # ------------------------------ 辅助：历史格式化 ------------------------------ #
    @staticmethod
    def _format_main_session_history(history: list[ConversationTurn]) -> str:
        """格式化主会话历史供 VLM 参考。"""
        if not history:
            return "（无历史记录，这是首次推送）"

        lines = []
        for i, turn in enumerate(history, 1):
            role_label = {
                "user": "用户",
                "vlm-reviewer": "VLM评审",
                "vlm-feedback": "VLM反馈翻译",
                "system": "系统",
                "finalizer": "定稿",
            }.get(turn.role, turn.role)

            text = turn.text or ""
            if turn.vlm_review:
                text += f" [评分: {turn.vlm_review.overall_score:.2f}]"

            lines.append(f"{i}. [{role_label}] {text}")

        return "\n".join(lines)

    @staticmethod
    def _format_issues(issues) -> str:
        """格式化问题列表。"""
        if not issues:
            return "无问题"
        lines = []
        for i, issue in enumerate(issues, 1):
            lines.append(
                f"{i}. [{issue.severity}] {issue.type}: {issue.description}"
            )
            if issue.credential_id:
                lines.append(f"   凭证: {issue.credential_id}")
            if issue.page is not None:
                lines.append(f"   页面: {issue.page}")
            lines.append(f"   建议: {issue.suggestion}")
        return "\n".join(lines)

    @staticmethod
    def _format_adjustment_history(history: list[dict]) -> str:
        """格式化调整历史。"""
        if not history:
            return "（无历史调整记录）"
        lines = []
        for h in history:
            round_num = h.get("round", "?")
            h_type = h.get("type", "?")
            if h_type == "review":
                score = h.get("score")
                score_str = f"{float(score):.2f}" if isinstance(score, (int, float)) else "?"
                lines.append(
                    f"第{round_num}轮评审: 评分={score_str}, "
                    f"问题数={h.get('issues_count', 0)}, 错误数={h.get('error_count', 0)}"
                )
            elif h_type == "adjustment":
                tcs = h.get("tool_calls", [])
                tc_strs = [f"{tc['tool']}({tc['args']})" for tc in tcs]
                lines.append(f"第{round_num}轮调整: {', '.join(tc_strs)}")
            elif h_type == "feedback_override":
                tcs = h.get("tool_calls", [])
                tc_strs = [f"{tc['tool']}({tc['args']})" for tc in tcs]
                lines.append(f"反馈翻译执行: {', '.join(tc_strs)}")
        return "\n".join(lines)

    # ------------------------------ 辅助：兜底评审 ------------------------------ #
    @staticmethod
    def _fallback_review(layout: LayoutResult) -> VLMReviewResult:
        """VLM 评审失败时的兜底评审。"""
        from models import VLMReviewDimension, VLMIssue

        has_unpacked = bool(layout.unpacked_credential_ids)
        issues = []
        if has_unpacked:
            for cid in layout.unpacked_credential_ids:
                issues.append(VLMIssue(
                    severity="error",
                    type="overflow",
                    credential_id=cid,
                    description=f"凭证 {cid} 未能放入",
                    suggestion="调整边距或减少凭证数量",
                ))

        return VLMReviewResult(
            overall_score=0.5 if has_unpacked else 0.75,
            dimensions=VLMReviewDimension(
                space_utilization=min(0.9, layout.efficiency),
                alignment=0.8,
                readability=0.8,
                aesthetic_balance=0.75,
                compliance=0.3 if has_unpacked else 0.9,
            ),
            issues=issues,
            user_intent_check={
                "intent": "fallback_review",
                "satisfied": not has_unpacked,
                "reason": "兜底评审" + ("，存在未放入凭证" if has_unpacked else ""),
            },
        )


# --------------------------------------------------------------------------- #
# 自测
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    from dataclasses import dataclass as _dc

    from config import PaperConfig
    from layout.engine import LayoutEngine

    @_dc
    class _Cred:
        id: str
        width: float
        height: float
        invoice_type: str = "增值税普票"
        source_path: str = "/tmp/test.pdf"
        format: str = "PDF"
        vector_embeddable: bool = True

    paper = PaperConfig()
    engine = LayoutEngine(paper)
    creds = [_Cred(f"cred-{i:02d}", 90, 60) for i in range(1, 7)]
    strategy = LayoutStrategy()
    layout = engine.solve(creds, strategy)

    agent = VLMAgent()

    # 1. 测试评审
    print("=== 评审测试 ===")
    review, screenshot = agent.review_layout(layout, creds)
    print(f"评分: {review.overall_score:.2f}")
    print(f"维度: utilization={review.dimensions.space_utilization:.2f}, alignment={review.dimensions.alignment:.2f}")
    print(f"问题数: {len(review.issues)}")
    print(f"截图长度: {len(screenshot)}")
    assert review.overall_score > 0
    assert len(screenshot) > 100

    # 2. 测试反馈翻译
    print("\n=== 反馈翻译测试 ===")
    tool_calls = agent.translate_feedback(
        "请把第1张发票旋转90度", layout, creds, []
    )
    print(f"工具调用: {[(tc.tool, tc.args) for tc in tool_calls]}")
    assert len(tool_calls) >= 1
    assert tool_calls[0].tool == "rotate_credential"

    # 3. 测试自调整循环
    print("\n=== 自调整循环测试 ===")
    final_layout, final_review, final_screenshot, all_tcs, log = agent.run_self_adjustment(
        layout, creds, strategy, max_rounds=2
    )
    print(f"最终评分: {final_review.overall_score:.2f}")
    print(f"工具调用数: {len(all_tcs)}")
    print(f"调整轮次: {len(log)}")
    assert final_review.overall_score > 0

    # 4. 测试带前置工具调用的自调整
    print("\n=== 带反馈翻译的自调整测试 ===")
    feedback_calls = agent.translate_feedback(
        "请调整间距为5，然后重新排列", layout, creds, []
    )
    final_layout2, final_review2, _, all_tcs2, log2 = agent.run_self_adjustment(
        layout, creds, strategy, max_rounds=2, tool_calls_override=feedback_calls
    )
    print(f"工具调用数: {len(all_tcs2)}")
    print(f"最终评分: {final_review2.overall_score:.2f}")
    assert len(all_tcs2) >= 1

    print("\nOK")
