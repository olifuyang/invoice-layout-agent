"""VLM 调用接口（模型调用信息模块——可 Mock 的两个模块之一）。

提供统一接口 VLMProvider，以及 Mock 实现 MockVLMProvider。
真实环境替换为 RealVLMProvider（接入实际多模态大模型 API）即可。

Mock 实现采用规则驱动，能根据截图描述和用户反馈返回合理的结构化响应，
保证端到端流程可测试、可演示。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from models import ToolInvocation, VLMReviewDimension, VLMReviewResult, VLMIssue  # noqa: E402

if TYPE_CHECKING:
    pass


# --------------------------------------------------------------------------- #
# VLM 响应数据结构
# --------------------------------------------------------------------------- #
@dataclass
class VLMResponse:
    """VLM 调用的统一响应。"""

    # 文本回复
    text: str = ""
    # 工具调用列表（function calling）
    tool_calls: list[ToolInvocation] = field(default_factory=list)
    # 结构化评审结果（仅 review 场景）
    review_result: VLMReviewResult | None = None
    # 原始响应（调试用）
    raw: dict = field(default_factory=dict)
    # 本次调用的 token 用量（mock 估算）
    usage: dict = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# VLM Provider 接口
# --------------------------------------------------------------------------- #
class VLMProvider:
    """VLM 调用接口。真实环境由子类接入实际多模态大模型 API。"""

    def chat_with_tools(
        self,
        system_prompt: str,
        messages: list[dict],
        tools: list[dict] | None = None,
        response_format: dict | None = None,
    ) -> VLMResponse:
        """带工具调用的对话。"""
        raise NotImplementedError

    def chat(
        self,
        system_prompt: str,
        messages: list[dict],
    ) -> str:
        """纯文本对话。"""
        raise NotImplementedError


# --------------------------------------------------------------------------- #
# Mock VLM Provider
# --------------------------------------------------------------------------- #
class MockVLMProvider(VLMProvider):
    """Mock VLM Provider —— 规则驱动，模拟多模态大模型的评审与反馈翻译。

    能力：
    1. 评审模式：根据布局描述（JSON）返回合理的 VLMReviewResult。
    2. 反馈翻译模式：解析用户自然语言反馈，返回对应的 ToolInvocation 列表。
    3. 纯文本对话：返回确认性文本。
    """

    def __init__(self, config=None):
        self.config = config
        self._call_count = 0

    # ------------------------------ 对外接口 ------------------------------ #
    def chat_with_tools(
        self,
        system_prompt: str,
        messages: list[dict],
        tools: list[dict] | None = None,
        response_format: dict | None = None,
    ) -> VLMResponse:
        self._call_count += 1

        # 根据 system_prompt 判断是评审还是反馈翻译
        if "评审" in system_prompt or "review" in system_prompt.lower():
            return self._mock_review(system_prompt, messages, tools)
        elif "反馈" in system_prompt or "feedback" in system_prompt.lower():
            return self._mock_feedback_translation(system_prompt, messages, tools)
        else:
            return self._mock_generic(system_prompt, messages, tools)

    def chat(
        self,
        system_prompt: str,
        messages: list[dict],
    ) -> str:
        self._call_count += 1
        last_msg = messages[-1] if messages else {}
        content = last_msg.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                c.get("text", "") for c in content if isinstance(c, dict)
            )

        # 检测是否是变更说明/定稿说明生成场景，返回规则驱动的自然语言
        summary = self._try_generate_summary(content)
        if summary:
            return summary

        return f"已收到您的请求：{content[:100]}。我已分析并准备好执行。"

    # ------------------------------ Mock 摘要生成 ------------------------------ #
    def _try_generate_summary(self, content: str) -> str | None:
        """当检测到是变更说明/定稿说明生成场景时，返回规则驱动的自然语言摘要。

        检测依据：内容中包含"首次推送"、"本次推送"、"上次推送"、"定稿"等关键词。
        """
        if not content:
            return None

        # 解析布局信息（从 content 中提取 JSON）
        layout_info = self._extract_layout_info_from_text(content)

        is_initial = "首次推送" in content
        is_incremental = "本次推送" in content and "上次推送" in content
        is_final = "定稿" in content and ("最终" in content or "确认" in content)

        if not (is_initial or is_incremental or is_final):
            return None

        page_count = layout_info.get("page_count", 1)
        slot_count = layout_info.get("slot_count", 0)
        efficiency = layout_info.get("efficiency", 0.7)
        unpacked_count = layout_info.get("unpacked_count", 0)
        algorithm = layout_info.get("algorithm", "maxrects")
        eff_pct = efficiency * 100

        if is_initial:
            parts = [
                f"已完成首次布局：共 {page_count} 页，放置 {slot_count} 张凭据，空间利用率 {eff_pct:.1f}%。",
                f"布局策略：{algorithm}算法，已根据凭据尺寸自动优化排列。",
            ]
            if unpacked_count:
                parts.append(f"注意：有 {unpacked_count} 张凭证未能放入，建议调整边距或减少凭证。")
            return " ".join(parts)

        if is_incremental:
            # 尝试提取用户反馈
            feedback = ""
            if "用户反馈" in content:
                idx = content.find("用户反馈")
                snippet = content[idx:idx + 200]
                if '"' in snippet:
                    start = snippet.find('"')
                    end = snippet.find('"', start + 1)
                    if end > start:
                        feedback = snippet[start + 1:end]

            # 提取工具调用
            tool_count = content.count("tool") if "tool" in content else 0
            # 提取评分
            score = layout_info.get("overall_score", 0.0)
            prev_score = layout_info.get("previous_score", 0.0)

            parts = []
            if feedback:
                parts.append(f'已根据您的反馈（"{feedback[:30]}"）完成调整。')
            elif tool_count > 0:
                parts.append(f"已执行 {tool_count} 项布局调整。")
            else:
                parts.append("已重新评估并优化布局。")

            parts.append(f"当前共 {page_count} 页，{slot_count} 张凭据，利用率 {eff_pct:.1f}%。")

            if score and prev_score and abs(score - prev_score) > 0.01:
                if score > prev_score:
                    parts.append(f"布局质量从 {prev_score:.2f} 提升至 {score:.2f}。")
                else:
                    parts.append(f"布局质量调整为 {score:.2f}（此前 {prev_score:.2f}）。")

            if unpacked_count:
                parts.append(f"注意：有 {unpacked_count} 张凭证未能放入。")

            return " ".join(parts)

        if is_final:
            parts = [
                f"布局已定稿：共 {page_count} 页，{slot_count} 张凭据，利用率 {eff_pct:.1f}%。",
                "即将合成 PDF 并发送打印。",
            ]
            return " ".join(parts)

        return None

    @staticmethod
    def _extract_layout_info_from_text(text: str) -> dict:
        """从文本中提取布局关键信息（page_count/slot_count/efficiency 等）。"""
        import re as _re

        info: dict = {}

        # 尝试从 JSON 片段中提取
        # 找 page_count
        m = _re.search(r'"page_count"\s*:\s*(\d+)', text)
        if m:
            info["page_count"] = int(m.group(1))
        m = _re.search(r'"total_slots"\s*:\s*(\d+)', text)
        if m:
            info["slot_count"] = int(m.group(1))
        m = _re.search(r'"efficiency"\s*:\s*([\d.]+)', text)
        if m:
            try:
                info["efficiency"] = float(m.group(1))
            except ValueError:
                pass
        m = _re.search(r'"unpacked_credential_ids"\s*:\s*\[([^\]]*)\]', text)
        if m:
            ids_str = m.group(1).strip()
            if ids_str:
                info["unpacked_count"] = ids_str.count('"') // 2
            else:
                info["unpacked_count"] = 0
        else:
            info["unpacked_count"] = 0
        m = _re.search(r'"algorithm"\s*:\s*"([^"]+)"', text)
        if m:
            info["algorithm"] = m.group(1)

        # 评分（综合评分 / 上次评分）
        m = _re.search(r'综合评分[:：]\s*([\d.]+)', text)
        if m:
            try:
                info["overall_score"] = float(m.group(1))
            except ValueError:
                pass
        m = _re.search(r'上次[:：]\s*([\d.]+)', text)
        if m:
            try:
                info["previous_score"] = float(m.group(1))
            except ValueError:
                pass

        return info

    # ------------------------------ Mock 评审 ------------------------------ #
    def _mock_review(
        self,
        system_prompt: str,
        messages: list[dict],
        tools: list[dict] | None,
    ) -> VLMResponse:
        """模拟 VLM 评审布局。从 messages 中提取布局 JSON 进行分析。"""
        layout_json_str = ""
        for msg in reversed(messages):
            content = msg.get("content", "")
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and "text" in part:
                        if "pages" in part["text"] or "efficiency" in part["text"]:
                            layout_json_str = part["text"]
                            break
            elif isinstance(content, str):
                if "pages" in content or "efficiency" in content:
                    layout_json_str = content
                    break
            if layout_json_str:
                break

        # 解析布局信息
        layout_info = self._parse_layout_summary(layout_json_str)
        efficiency = layout_info.get("efficiency", 0.7)
        page_count = layout_info.get("page_count", 1)
        slot_count = layout_info.get("slot_count", 0)
        unpacked = layout_info.get("unpacked", [])

        # 计算评分
        space_util = min(0.95, max(0.5, efficiency))
        alignment = 0.85 if slot_count > 0 else 0.5
        readability = 0.85
        aesthetic = 0.80
        compliance = 0.90 if not unpacked else 0.30

        issues: list[VLMIssue] = []

        # 如果有未放入的凭证，标记为 error
        if unpacked:
            for cid in unpacked:
                issues.append(VLMIssue(
                    severity="error",
                    type="overflow",
                    credential_id=cid,
                    description=f"凭证 {cid} 未能放入任何页面",
                    suggestion="请调整边距或间距，或减少凭证数量",
                ))

        # 如果利用率低，标记为 warning
        if efficiency < 0.5 and page_count > 1:
            issues.append(VLMIssue(
                severity="warning",
                type="wasted-space",
                page=page_count - 1,
                description=f"最后一页利用率较低（{efficiency*100:.0f}%）",
                suggestion="考虑调整布局算法或合并到更少的页面",
            ))

        review = VLMReviewResult(
            overall_score=round((space_util + alignment + readability + aesthetic + compliance) / 5, 2),
            dimensions=VLMReviewDimension(
                space_utilization=round(space_util, 2),
                alignment=round(alignment, 2),
                readability=round(readability, 2),
                aesthetic_balance=round(aesthetic, 2),
                compliance=round(compliance, 2),
            ),
            issues=issues,
            user_intent_check={
                "intent": "default_optimal_layout",
                "satisfied": len(issues) == 0 or all(i.severity != "error" for i in issues),
                "reason": "布局满足基本约束" if not unpacked else "存在未能放入的凭证",
            },
        )

        text = self._format_review_text(review, layout_info)
        return VLMResponse(
            text=text,
            review_result=review,
            raw={"mock": True, "layout_info": layout_info},
            usage={"prompt_tokens": 800, "completion_tokens": 300, "total_tokens": 1100},
        )

    # ------------------------------ Mock 反馈翻译 ------------------------------ #
    def _mock_feedback_translation(
        self,
        system_prompt: str,
        messages: list[dict],
        tools: list[dict] | None,
    ) -> VLMResponse:
        """模拟 VLM 翻译用户反馈为工具调用。"""
        # 提取用户反馈文本
        user_feedback = ""
        for msg in reversed(messages):
            if msg.get("role") == "user":
                content = msg.get("content", "")
                if isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict) and "text" in part:
                            user_feedback = part["text"]
                            break
                elif isinstance(content, str):
                    user_feedback = content
                break

        tool_calls = self._parse_feedback_to_tools(user_feedback)

        if tool_calls:
            tool_names = ", ".join(tc.tool for tc in tool_calls)
            text = f"我理解您的反馈，需要执行以下操作：{tool_names}。"
        else:
            text = "我已收到您的反馈，但未能识别具体的调整操作。请更详细地描述您想要的调整。"

        return VLMResponse(
            text=text,
            tool_calls=tool_calls,
            raw={"mock": True, "feedback": user_feedback},
            usage={"prompt_tokens": 500, "completion_tokens": 200, "total_tokens": 700},
        )

    # ------------------------------ Mock 通用 ------------------------------ #
    def _mock_generic(
        self,
        system_prompt: str,
        messages: list[dict],
        tools: list[dict] | None,
    ) -> VLMResponse:
        last_msg = messages[-1] if messages else {}
        content = last_msg.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                c.get("text", "") for c in content if isinstance(c, dict)
            )
        return VLMResponse(
            text=f"已处理请求：{str(content)[:200]}",
            raw={"mock": True},
            usage={"prompt_tokens": 300, "completion_tokens": 100, "total_tokens": 400},
        )

    # ------------------------------ 辅助：解析布局摘要 ------------------------------ #
    @staticmethod
    def _parse_layout_summary(text: str) -> dict:
        """从文本中提取布局摘要信息。"""
        info: dict = {"efficiency": 0.7, "page_count": 1, "slot_count": 0, "unpacked": []}
        if not text:
            return info
        try:
            # 尝试解析 JSON
            # 找到第一个 { 到最后一个 }
            start = text.find("{")
            end = text.rfind("}")
            if start >= 0 and end > start:
                import json as _json

                data = _json.loads(text[start : end + 1])
                info["efficiency"] = float(data.get("efficiency", 0.7))
                pages = data.get("pages", [])
                info["page_count"] = len(pages)
                info["slot_count"] = sum(len(p.get("slots", [])) for p in pages)
                info["unpacked"] = data.get("unpacked_credential_ids", [])
        except (json.JSONDecodeError, ValueError, TypeError):
            # 用正则兜底
            m = re.search(r"efficiency[\":\s]+([\d.]+)", text)
            if m:
                try:
                    info["efficiency"] = float(m.group(1))
                except ValueError:
                    pass
        return info

    # ------------------------------ 辅助：反馈解析 ------------------------------ #
    @staticmethod
    def _parse_feedback_to_tools(feedback: str) -> list[ToolInvocation]:
        """把用户自然语言反馈解析为工具调用列表（规则驱动）。"""
        calls: list[ToolInvocation] = []
        if not feedback:
            return calls

        fb = feedback.lower().strip()

        # 旋转：把XX旋转90度 / 旋转第N张
        rot_match = re.search(
            r"(?:旋转|转|rotate)\s*(?:第?\s*(\d+)\s*[张条个]?\s*)?(?:发票|凭据|凭证)?\s*(\d+)\s*度",
            feedback,
        )
        if rot_match:
            idx = rot_match.group(1)
            degree = int(rot_match.group(2))
            cid = f"cred-{int(idx):02d}" if idx else None
            if cid:
                calls.append(ToolInvocation(
                    tool="rotate_credential",
                    args={"id": cid, "degree": degree},
                ))

        # 重新排列 / 重排
        if any(kw in feedback for kw in ["重排", "重新排列", "重新布局", "换个布局", "换个排法"]):
            calls.append(ToolInvocation(
                tool="repack_all",
                args={"algorithm": "maxrects"},
            ))

        # 调整边距
        margin_match = re.search(r"(?:边距|margin)\s*(左|右|上|下|left|right|top|bottom)?\s*(\d+\.?\d*)", feedback)
        if margin_match:
            side_map = {"左": "left", "右": "right", "上": "top", "下": "bottom",
                        "left": "left", "right": "right", "top": "top", "bottom": "bottom"}
            side = side_map.get(margin_match.group(1), "left")
            value = float(margin_match.group(2))
            calls.append(ToolInvocation(
                tool="adjust_margin",
                args={"side": side, "value": value},
            ))

        # 调整间距
        gutter_match = re.search(r"(?:间距|间隔|gutter)\s*(\d+\.?\d*)", feedback)
        if gutter_match:
            value = float(gutter_match.group(1))
            calls.append(ToolInvocation(
                tool="set_gutter",
                args={"value": value},
            ))

        # 放大/缩小
        enlarge_match = re.search(
            r"(?:放大|缩小|enlarge|scale)\s*(?:第?\s*(\d+)\s*[张条个]?)?\s*(\d+\.?\d*)\s*倍",
            feedback,
        )
        if enlarge_match:
            idx = enlarge_match.group(1)
            scale = float(enlarge_match.group(2))
            if "缩小" in feedback:
                scale = 1.0 / scale
            cid = f"cred-{int(idx):02d}" if idx else None
            if cid:
                calls.append(ToolInvocation(
                    tool="enlarge_slot",
                    args={"id": cid, "scale": round(scale, 2)},
                ))

        # 裁切线开关
        if any(kw in feedback for kw in ["裁切线", "虚线", "cut mark", "剪切线"]):
            enabled = "开" in feedback or "显示" in feedback or "加上" in feedback
            calls.append(ToolInvocation(
                tool="toggle_cut_marks",
                args={"enabled": enabled},
            ))

        # 页脚
        if any(kw in feedback for kw in ["页脚", "页码", "footer", "页数"]):
            content = "pageNumber"
            if "金额" in feedback or "合计" in feedback:
                content = "totalAmount"
            elif "日期" in feedback or "时间" in feedback:
                content = "date"
            calls.append(ToolInvocation(
                tool="add_footer",
                args={"content": content, "height": 8.0},
            ))

        # 分组
        if any(kw in feedback for kw in ["分组", "分类", "按类型", "按月份"]):
            group_by = "invoiceType"
            if "月份" in feedback or "时间" in feedback:
                group_by = "month"
            elif "销方" in feedback or "供应商" in feedback or "公司" in feedback:
                group_by = "seller"
            calls.append(ToolInvocation(
                tool="group_credentials_by_page",
                args={"group_by": group_by},
            ))

        # 交换
        swap_match = re.search(r"(?:交换|互换|swap)\s*(?:第?\s*(\d+)\s*[张条个]?)\s*(?:和|与)?\s*(?:第?\s*(\d+)\s*[张条个]?)", feedback)
        if swap_match:
            i1, i2 = swap_match.group(1), swap_match.group(2)
            if i1 and i2:
                calls.append(ToolInvocation(
                    tool="swap_credentials",
                    args={"id1": f"cred-{int(i1):02d}", "id2": f"cred-{int(i2):02d}"},
                ))

        # 移动到第N页
        move_match = re.search(r"(?:移动|移到|move).*?第?\s*(\d+)\s*[张条个]?\s*(?:发票|凭据|凭证)?.*?(?:到|至)\s*第?\s*(\d+)\s*页", feedback)
        if move_match:
            idx = int(move_match.group(1))
            page = int(move_match.group(2)) - 1  # 用户说第1页，实际是 page_index 0
            calls.append(ToolInvocation(
                tool="move_credential_to_page",
                args={"id": f"cred-{idx:02d}", "page_index": max(0, page)},
            ))

        return calls

    # ------------------------------ 辅助：格式化评审文本 ------------------------------ #
    @staticmethod
    def _format_review_text(review: VLMReviewResult, layout_info: dict) -> str:
        """把评审结果格式化为可读文本。"""
        lines = [
            f"布局评审完成：",
            f"  综合评分: {review.overall_score:.2f}/1.00",
            f"  空间利用率: {review.dimensions.space_utilization:.2f}",
            f"  对齐度: {review.dimensions.alignment:.2f}",
            f"  可读性: {review.dimensions.readability:.2f}",
            f"  美观平衡: {review.dimensions.aesthetic_balance:.2f}",
            f"  合规性: {review.dimensions.compliance:.2f}",
            f"  页数: {layout_info.get('page_count', 1)}",
            f"  凭证数: {layout_info.get('slot_count', 0)}",
            f"  利用率: {layout_info.get('efficiency', 0):.1%}",
        ]
        if review.issues:
            lines.append(f"  问题数: {len(review.issues)}")
            for issue in review.issues:
                lines.append(f"    [{issue.severity}] {issue.type}: {issue.description}")
                lines.append(f"      建议: {issue.suggestion}")
        else:
            lines.append("  问题数: 0（布局良好）")
        satisfied = review.user_intent_check.get("satisfied", True)
        lines.append(f"  用户意图满足: {'是' if satisfied else '否'}")
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 工厂函数
# --------------------------------------------------------------------------- #
def create_vlm_provider(config=None) -> VLMProvider:
    """根据配置创建 VLM Provider。"""
    use_mock = True
    if config and hasattr(config, "vlm"):
        use_mock = config.vlm.use_mock
    elif config and hasattr(config, "use_mock"):
        use_mock = config.use_mock

    if use_mock:
        return MockVLMProvider(config)
    # 真实环境：接入实际多模态大模型 API
    # return RealVLMProvider(config)
    raise NotImplementedError(
        "真实 VLM Provider 尚未配置。请在 config 中设置 use_mock=True 或实现 RealVLMProvider。"
    )


# --------------------------------------------------------------------------- #
# 自测
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    provider = MockVLMProvider()

    # 1. 测试评审
    layout_json = json.dumps({
        "pages": [{"index": 0, "slots": [{"credential_id": "cred-01"}, {"credential_id": "cred-02"}]}],
        "efficiency": 0.72,
        "unpacked_credential_ids": [],
    })
    resp = provider.chat_with_tools(
        system_prompt="你是布局评审专家，请评审以下布局。",
        messages=[{"role": "user", "content": f"请评审此布局：\n{layout_json}"}],
        tools=[],
    )
    print("=== 评审测试 ===")
    print(resp.text)
    assert resp.review_result is not None
    assert resp.review_result.overall_score > 0

    # 2. 测试反馈翻译
    feedback = "请把第1张发票旋转90度，然后调整间距为5"
    resp2 = provider.chat_with_tools(
        system_prompt="你是反馈翻译专家，请把用户反馈翻译为工具调用。",
        messages=[{"role": "user", "content": feedback}],
        tools=[],
    )
    print("\n=== 反馈翻译测试 ===")
    print(resp2.text)
    print(f"工具调用: {[(tc.tool, tc.args) for tc in resp2.tool_calls]}")
    assert len(resp2.tool_calls) == 2
    assert resp2.tool_calls[0].tool == "rotate_credential"
    assert resp2.tool_calls[1].tool == "set_gutter"

    # 3. 测试未放入凭证
    layout_json2 = json.dumps({
        "pages": [],
        "efficiency": 0.0,
        "unpacked_credential_ids": ["cred-01"],
    })
    resp3 = provider.chat_with_tools(
        system_prompt="评审布局",
        messages=[{"role": "user", "content": f"布局：\n{layout_json2}"}],
    )
    print("\n=== 未放入凭证测试 ===")
    print(resp3.text)
    assert any(i.severity == "error" for i in resp3.review_result.issues)

    # 4. 测试纯文本对话
    text = provider.chat("你是助手", [{"role": "user", "content": "你好"}])
    print(f"\n=== 纯文本测试 ===\n{text}")
    assert "已收到" in text

    print("\nOK")
