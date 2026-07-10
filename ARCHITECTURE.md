# 架构设计文档

## 1. 设计理念

### 1.1 核心诉求

用户的核心诉求是：**结合多模态模型的调整 layout 能力和成熟度、准确度、可靠稳定性**。

具体表现为多轮对话流程：
1. 多模态模型给出高质量布局 → 推送给用户查看
2. 用户反馈意见 → 多模态理解并调用编排调整 → 再调用模型直到满足
3. 满足反馈确认后再次推送 → 再次查看和反馈
4. 携带所有多模态会话历史，直至确认定稿后调用打印

### 1.2 VLM-in-the-loop 架构模式

基于调研结论（LEGO-Puzzles 基准测试显示 GPT-4o 空间推理仅 57.7% 准确率），
采用 **VLM 作为审查者而非操作者** 的架构：

- **VLM 负责**：评审布局质量、理解用户反馈、建议调整方案
- **确定性引擎负责**：执行布局计算、工具调用、校验合法性
- **校验闸门**：所有布局变更必须通过 validator 校验才能生效

这确保了布局的确定性和可靠性，VLM 的不确定性被限制在"建议"层面。

### 1.3 四大可靠性保证

1. **VLM 不直接操作布局**：只评审和建议，执行由确定性引擎完成
2. **校验闸门**：每次工具调用后自动校验，不合法则拒绝
3. **结构化输出**：VLM 返回结构化结果（VLMReviewResult/ToolInvocation）
4. **确定性兜底**：VLM 失败时有规则驱动的兜底逻辑

## 2. 模块架构

```
┌─────────────────────────────────────────────────────────┐
│                    API 服务层 (FastAPI)                   │
│          src/api/server.py (13 个 REST 端点)             │
└──────────────────────┬──────────────────────────────────┘
                       │
┌──────────────────────▼──────────────────────────────────┐
│                  会话管理器 (核心编排)                     │
│              src/session/manager.py                      │
│  ┌─────────────────────────────────────────────────┐    │
│  │  主会话历史 (conversation_log)                    │    │
│  │  只含: 推送版本(vlm-reviewer) + 用户反馈(user)    │    │
│  │  + 定稿(finalizer) + 系统(system)               │    │
│  └─────────────────────────────────────────────────┘    │
│  ┌─────────────────────────────────────────────────┐    │
│  │  布局快照历史 (layout_history)                    │    │
│  │  含: 每次推送的 LayoutSnapshot                    │    │
│  └─────────────────────────────────────────────────┘    │
└──┬──────────┬──────────┬──────────┬──────────┬─────────┘
   │          │          │          │          │
   ▼          ▼          ▼          ▼          ▼
┌──────┐ ┌────────┐ ┌─────────┐ ┌────────┐ ┌─────────┐
│ 布局  │ │ VLM    │ │ 渲染层   │ │ 凭据   │ │ 打印机   │
│ 引擎  │ │ Agent  │ │         │ │ 预处理 │ │ 服务    │
│      │ │        │ │         │ │        │ │ (Mock)  │
│engine│ │agent.py│ │screenshot│ │preproc │ │printer  │
│      │ │        │ │pdf      │ │        │ │         │
│validator│provider│ │preview  │ │        │ │         │
│tools │ │ (Mock) │ │         │ │        │ │         │
└──────┘ └────────┘ └─────────┘ └────────┘ └─────────┘
```

## 3. 核心流程详解

### 3.1 首次推送流程

```
1. SessionManager.initial_push(session_id)
   │
   ├── 2. LayoutEngine.solve(credentials, strategy)
   │      └── 初始布局（maxrects/grid/shelf）
   │
   ├── 3. VLMAgent.run_self_adjustment(layout, credentials, strategy)
   │      │  ┌── 内部自调整会话（不记入主会话历史）──┐
   │      │  │                                      │
   │      ├──┼─→ review_layout(layout)               │
   │      │  │    └── 截图 + VLM 评审                │
   │      │  │                                      │
   │      ├──┼─→ 评分 >= 0.70 且无 error？           │
   │      │  │    ├── 是 → 返回                     │
   │      │  │    └── 否 → suggest_adjustments      │
   │      │  │           └── _execute_tool_calls    │
   │      │  │                └── 校验 → 接受/拒绝   │
   │      │  │           └── 回到 review（最多N轮） │
   │      │  └──────────────────────────────────────┘
   │      │
   │      └── 返回: (final_layout, final_review, screenshot, tool_calls, log)
   │
   ├── 4. 生成变更说明（首次推送提示词）
   │      └── VLM 生成自然语言 / 规则兜底
   │
   ├── 5. 记录快照到 layout_history
   │
   └── 6. 记录 vlm-reviewer turn 到主会话历史
          └── 含: 变更说明 + 截图 + 布局 + 评审 + 工具调用
```

### 3.2 反馈处理流程

```
1. SessionManager.submit_feedback(session_id, user_feedback)
   │
   ├── 2. 记录 user turn 到主会话历史
   │      └── 含: 用户反馈文本
   │
   ├── 3. VLMAgent.translate_feedback(feedback, layout, credentials, main_session_history)
   │      └── VLM 理解反馈 → 转换为工具调用列表
   │          （注入主会话历史作为上下文，确保理解完整意图）
   │
   ├── 4. VLMAgent.run_self_adjustment(layout, credentials, strategy, tool_calls_override=反馈翻译结果)
   │      └── 先执行反馈翻译的工具调用，再进入评审→调整循环
   │          （独立内部会话，不记入主会话历史）
   │
   ├── 5. 生成变更说明（增量推送提示词）
   │      └── 对比上次推送，描述变化
   │
   ├── 6. 记录快照到 layout_history
   │
   └── 7. 记录 vlm-reviewer turn 到主会话历史
```

### 3.3 主会话历史结构

主会话历史（`conversation_log`）只包含以下类型的 turn：

| role | 含义 | 何时添加 |
|------|------|----------|
| `system` | 系统消息 | 创建会话、回退时 |
| `vlm-reviewer` | 推送给用户的版本 | 每次推送（首次+反馈后）|
| `user` | 用户反馈 | 每次用户提交反馈时 |
| `finalizer` | 定稿说明 | 用户确认时 |

**关键**：内部自调整会话的中间版本和评审结果**不会**进入主会话历史。
只有"决定推送给用户的最终版本"才会被记录。

### 3.4 确认定稿流程

```
1. SessionManager.confirm(session_id, print_options, auto_print)
   │
   ├── 2. 生成定稿说明（定稿提示词）
   │
   ├── 3. 记录 finalizer turn 到主会话历史
   │
   ├── 4. PDFComposer.compose(final_layout, credentials, pdf_path)
   │      └── PyMuPDF 合成最终 PDF
   │          ├── PDF 凭据: show_pdf_page（矢量嵌入）
   │          ├── 图片凭据: insert_image
   │          ├── 裁切线: draw_line（红色虚线）
   │          ├── 编号: insert_text
   │          └── 页脚: insert_text（中文需 CJK 字体）
   │
   ├── 5. 标记 session.finalized = True
   │
   └── 6. PrinterService.print(pdf_path, ...) [可选]
          └── 调用打印机（Mock 或真实实现）
```

## 4. 数据模型

### 4.1 核心模型关系

```
LayoutSession
├── session_id: str
├── credentials: list[Credential]
├── current_strategy: LayoutStrategy
├── current_layout_index: int
├── finalized: bool
├── layout_history: list[LayoutSnapshot]    # 每次推送的快照
│   └── LayoutSnapshot
│       ├── index: int
│       ├── layout: LayoutResult
│       ├── rendered_screenshot: str (base64)
│       ├── strategy: LayoutStrategy
│       └── change_summary: str
└── conversation_log: list[ConversationTurn] # 主会话历史
    └── ConversationTurn
        ├── role: user|vlm-reviewer|system|finalizer
        ├── text: str
        ├── screenshot: str (base64)
        ├── layout_json: LayoutResult
        ├── vlm_review: VLMReviewResult
        └── tool_calls: list[ToolInvocation]
```

### 4.2 布局结果模型

```
LayoutResult
├── pages: list[PageLayout]
│   └── PageLayout
│       ├── index: int
│       ├── slots: list[SlotLayout]
│       │   └── SlotLayout
│       │       ├── credential_id: str
│       │       ├── x, y: float (mm, 左上角原点)
│       │       ├── width, height: float (mm)
│       │       ├── rotation: int (0/90/180/270)
│       │       └── number: int (页内序号)
│       ├── cut_marks: list[CutMark] (线段模型)
│       └── footer: Footer | None
├── unpacked_credential_ids: list[str]
├── efficiency: float (0-1)
└── strategy: LayoutStrategy
```

### 4.3 坐标系约定

- **LayoutResult/PageLayout/SlotLayout**：左上角原点，Y 轴向下（与 CSS/DOM 一致）
- **rectpack**：左下角原点，Y 轴向上
- **转换**：`result_y = offset_y + avail_height - rectpack_y - rect_height`
- **PyMuPDF**：左上角原点，Y 轴向下（与 LayoutResult 一致，无需翻转）

## 5. VLM 提示词设计

### 5.1 三套核心提示词

#### 评审提示词 (REVIEW_SYSTEM_PROMPT)
- 5 个评审维度：空间利用率、对齐度、可读性、美观平衡、合规性
- 6 种问题类型：overlap/overflow/seal-risk/cropping/misalignment/wasted-space
- 输出结构化 VLMReviewResult

#### 反馈翻译提示词 (FEEDBACK_TRANSLATION_SYSTEM_PROMPT)
- 10 条意图到工具的映射规则
- 注入主会话历史作为上下文
- 输出工具调用列表

#### 调整建议提示词 (ADJUSTMENT_SUGGESTION_SYSTEM_PROMPT)
- 针对每种问题类型的修复策略
- 最小变更原则
- 注入调整历史避免重复

### 5.2 三套会话编排提示词

#### 首次推送说明 (INITIAL_PUSH_SUMMARY_PROMPT)
- 描述布局特点（页数、凭据数、利用率、策略）
- 不暴露内部技术细节

#### 增量推送说明 (INCREMENTAL_PUSH_SUMMARY_PROMPT)
- 对比上次推送，描述变更
- 说明是否满足用户反馈意图
- 评分变化

#### 定稿说明 (FINAL_CONFIRMATION_SUMMARY_PROMPT)
- 最终布局摘要
- 感谢用户反馈

## 6. 10 个布局工具

| 工具 | 功能 | 参数 |
|------|------|------|
| `repack_all` | 重新装箱全部凭证 | algorithm, heuristic, allow_rotation |
| `rotate_credential` | 旋转指定发票 | id, degree (0/90/180/270) |
| `move_credential_to_page` | 移动到指定页 | id, page_index |
| `swap_credentials` | 交换两张发票位置 | id1, id2 |
| `adjust_margin` | 调整边距/装订位 | side (top/right/bottom/left/binding), value |
| `set_gutter` | 设置间距 | value |
| `toggle_cut_marks` | 开关裁切线 | enabled |
| `add_footer` | 添加页脚 | content (totalAmount/pageNumber/date/custom), height |
| `group_credentials_by_page` | 按字段分组 | group_by (invoiceType/seller/month) |
| `enlarge_slot` | 放大槽位 | id, scale (0.5-3.0) |

每个工具执行后自动调用 validator 校验，不合法则抛出 `LayoutValidationError`。

## 7. 可靠性设计

### 7.1 校验闸门

`LayoutValidator` 检查以下约束：
- **overflow**：slot 不超出页面可用区域
- **binding**：slot 不侵入装订位
- **overlap**：同页 slots 不重叠
- **seal_risk**：带印章标记的凭证离裁切边过近（告警）
- **min_per_page**：每页凭据数不少于阈值（告警）
- **unpacked**：未能放入的凭证视为错误

### 7.2 工具执行容错

`VLMAgent._execute_tool_calls`：
- 按顺序执行工具调用
- 捕获 `LayoutValidationError`，跳过失败的工具
- 捕获其他异常，跳过并继续
- 返回成功执行的工具调用列表

### 7.3 VLM 兜底

- 评审失败 → `_fallback_review()` 规则评审
- 反馈翻译失败 → 空列表（不执行任何工具）
- 变更说明生成失败 → 规则兜底说明

### 7.4 会话持久化

- 每次操作后自动持久化到 `session_dir/{session_id}.json`
- 支持跨请求恢复（从磁盘加载）
- 持久化失败不阻断主流程

## 8. Mock 模块说明

### 8.1 VLM Provider Mock

`MockVLMProvider` 提供规则驱动的模拟：
- `_mock_review()`：基于布局 JSON 生成评审结果
- `_mock_feedback_translation()`：正则解析反馈文本生成工具调用
- `_try_generate_summary()`：检测变更说明场景，生成自然语言摘要

### 8.2 Printer Service Mock

`MockPrinterService` 模拟打印：
- 验证 PDF 文件存在
- 创建 `completed` 状态的 PrintJob
- 统计 PDF 页数
- `list_printers()` 返回 `["MockPrinter", "MockPrinter-Color"]`

## 9. 凭据预处理

### 9.1 支持的格式

| 格式 | 扩展名 | magic bytes | 处理方式 |
|------|--------|-------------|----------|
| PDF | .pdf | %PDF | PyMuPDF 解析页面尺寸 + 文本提取 |
| JPEG | .jpg/.jpeg | \xff\xd8 | PIL 解析像素 + DPI 换算 |
| PNG | .png | \x89PNG | PIL 解析像素 + DPI 换算 |
| TIFF | .tif/.tiff | II*\x00 / MM\x00* | PIL 解析像素 + DPI 换算 |
| OFD | .ofd | - | 暂不支持（预留）|

### 9.2 元数据提取

从 PDF 文本中通过正则提取：
- 发票号码：`发票号码[:：\s]*(\d{8,20})`
- 价税合计：`[（(]小写[)）][:：\s]*¥?([\d,]+\.?\d*)`
- 销售方名称：`销售方名称[:：\s]*(...)`
- 开票日期：`开票日期[:：\s]*(...)`

### 9.3 图片 EXIF 处理

- 从 EXIF 获取 DPI（无则默认 96）
- 检测 EXIF Orientation（3/6/8 → 180/90/270）
- 旋转后宽高互换
- 标记 `EXIF_ROTATED` validation flag
