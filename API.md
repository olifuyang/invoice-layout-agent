# API 详细文档

报销凭据 A4 智能布局打印智能体的完整 HTTP API 参考。

启动服务后也可访问 `http://localhost:8000/docs` 查看交互式 Swagger 文档。

## 目录

- [概览](#概览)
- [认证](#认证)
- [错误码](#错误码)
- [端点列表](#端点列表)
  - [1. 健康检查](#1-健康检查)
  - [2. 打印机列表](#2-打印机列表)
  - [3. 创建会话（上传凭据）](#3-创建会话上传凭据)
  - [4. 首次推送](#4-首次推送)
  - [5. 提交用户反馈](#5-提交用户反馈)
  - [6. 确认定稿](#6-确认定稿)
  - [7. 回退版本](#7-回退版本)
  - [8. 查询会话状态](#8-查询会话状态)
  - [9. 查询推送历史](#9-查询推送历史)
  - [10. 查询主会话历史](#10-查询主会话历史)
  - [11. 获取 HTML 预览](#11-获取-html-预览)
  - [12. 获取截图](#12-获取截图)
  - [13. 下载 PDF](#13-下载-pdf)
- [完整多轮对话流程示例](#完整多轮对话流程示例)
- [数据模型参考](#数据模型参考)

---

## 概览

| 项目 | 值 |
|------|------|
| Base URL | `http://localhost:8000` |
| 协议 | HTTP/1.1 |
| 数据格式 | JSON（除文件上传为 multipart/form-data） |
| 字符编码 | UTF-8 |
| 版本 | 0.1.0 |

### 核心流程

```
创建会话 → 首次推送 → [用户反馈 → 调整后推送]×N → 确认定稿
              ↑                              ↑
         内部自调整(不记入主会话)    内部自调整(不记入主会话)
```

**主会话历史**只记录推送给用户的版本和用户反馈，不含两次推送之间的内部自调整中间版本。

---

## 认证

当前版本无需认证。正式环境建议在反向代理层（如 Nginx）添加 API Key 或 JWT 认证。

---

## 错误码

| HTTP 状态码 | 含义 | 触发场景 |
|-------------|------|----------|
| 200 | 成功 | 请求处理成功 |
| 400 | 请求错误 | 参数缺失/非法、会话状态不允许操作 |
| 404 | 未找到 | 会话 ID 不存在 |
| 409 | 冲突 | 会话已定稿，不能再修改 |
| 422 | 处理失败 | 凭据文件预处理失败（格式不支持、文件损坏） |
| 500 | 服务器错误 | PDF 生成失败等内部错误 |

错误响应体格式：

```json
{
  "detail": "错误描述信息"
}
```

---

## 端点列表

### 1. 健康检查

检查服务状态及 Mock 模块开关。

```
GET /api/health
```

**响应**

| 字段 | 类型 | 说明 |
|------|------|------|
| status | string | 固定 `"ok"` |
| version | string | 服务版本 |
| vlm_mock | bool | VLM 是否使用 Mock 实现 |
| printer_mock | bool | 打印机是否使用 Mock 实现 |

**示例**

```bash
curl http://localhost:8000/api/health
```

```json
{
  "status": "ok",
  "version": "0.1.0",
  "vlm_mock": true,
  "printer_mock": true
}
```

---

### 2. 打印机列表

列出可用打印机（Mock 模式返回模拟列表）。

```
GET /api/printers
```

**响应**

| 字段 | 类型 | 说明 |
|------|------|------|
| printers | string[] | 打印机名称列表 |

**示例**

```bash
curl http://localhost:8000/api/printers
```

```json
{
  "printers": ["MockPrinter-001", "MockPrinter-002"]
}
```

---

### 3. 创建会话（上传凭据）

上传凭据文件并创建会话。支持 PDF、JPEG、PNG、TIFF 格式。

```
POST /api/sessions
Content-Type: multipart/form-data
```

**表单参数**

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| files | File[] | 是 | 凭据文件（PDF/JPEG/PNG/TIFF），可多个 |
| algorithm | string | 否 | 布局算法：`grid`/`maxrects`/`shelf`，默认 `maxrects` |
| heuristic | string | 否 | 启发式：`BestShortSideFit`/`BestLongSideFit`/`BestAreaFit`/`BottomLeft` |
| allow_rotation | bool | 否 | 是否允许旋转，默认 `true` |
| binding_side | string | 否 | 装订位方向：`left`/`right`/`top`/`none`，默认 `left` |
| binding_width | float | 否 | 装订位宽度（mm），默认 `20.0` |
| margin_top | float | 否 | 上边距（mm），默认 `10.0` |
| margin_right | float | 否 | 右边距（mm），默认 `10.0` |
| margin_bottom | float | 否 | 下边距（mm），默认 `10.0` |
| margin_left | float | 否 | 左边距（mm），默认 `10.0` |
| gutter | float | 否 | 凭据间距（mm），默认 `3.0` |
| cut_marks | bool | 否 | 是否画裁切线，默认 `true` |
| numbering | bool | 否 | 是否画编号，默认 `true` |
| footer_content_type | string | 否 | 页脚类型：`totalAmount`/`pageNumber`/`date`/`custom` |
| footer_height | float | 否 | 页脚高度（mm） |

**响应** — `SessionCreateResponse`

| 字段 | 类型 | 说明 |
|------|------|------|
| session_id | string | 会话 ID（格式 `sess-xxxxxxxxxxxx`） |
| credential_count | int | 解析出的凭据数量 |
| strategy | dict | 生效的布局策略（含默认值） |
| message | string | 提示信息 |

**示例**

```bash
curl -X POST http://localhost:8000/api/sessions \
  -F "files=@invoice1.pdf" \
  -F "files=@invoice2.pdf" \
  -F "files=@receipt.jpg" \
  -F "binding_side=left" \
  -F "binding_width=20.0"
```

```json
{
  "session_id": "sess-a1b2c3d4e5f6",
  "credential_count": 3,
  "strategy": {
    "algorithm": "maxrects",
    "heuristic": "BestShortSideFit",
    "allow_rotation": true,
    "binding_side": "left",
    "binding_width": 20.0,
    "margin_top": 10.0,
    "margin_right": 10.0,
    "margin_bottom": 10.0,
    "margin_left": 10.0,
    "gutter": 3.0,
    "cut_marks": true,
    "numbering": true,
    "footer_height": 0.0,
    "footer_content_type": "pageNumber"
  },
  "message": "会话已创建，请调用 POST /api/sessions/{id}/initial-push 进行首次推送"
}
```

> **凭据文件说明**：PDF 会被识别为文字型（矢量可嵌入）或扫描件（需栅格化）；图片会从 EXIF 提取 DPI 计算物理尺寸，并处理 EXIF 旋转方向。

---

### 4. 首次推送

执行首次布局：初始布局 → 内部自调整（VLM 评审→调整→评审循环）→ 推送给用户。

```
POST /api/sessions/{session_id}/initial-push
```

**路径参数**

| 参数 | 类型 | 说明 |
|------|------|------|
| session_id | string | 会话 ID |

**响应** — `PushResponse`

| 字段 | 类型 | 说明 |
|------|------|------|
| session_id | string | 会话 ID |
| push_index | int | 推送序号（首次为 1） |
| screenshot_base64 | string | 布局截图（PNG base64） |
| layout | dict | 完整布局结果（LayoutResult） |
| change_summary | string | 面向用户的变更说明 |
| vlm_review | dict | VLM 评审结果（含评分和问题） |
| pending_actions | string[] | 可执行的下一步操作 |
| preview_html | string | HTML 预览内容 |

**错误**

| 状态码 | 场景 |
|--------|------|
| 404 | 会话不存在 |
| 409 | 会话已定稿 |
| 400 | 已首次推送过（请用 feedback） |

**示例**

```bash
curl -X POST http://localhost:8000/api/sessions/sess-a1b2c3d4e5f6/initial-push
```

```json
{
  "session_id": "sess-a1b2c3d4e5f6",
  "push_index": 1,
  "screenshot_base64": "iVBORw0KGgo...",
  "layout": {
    "pages": [
      {
        "index": 0,
        "slots": [
          {
            "credential_id": "cred-ab12cd34",
            "x": 30.0,
            "y": 10.0,
            "width": 90.0,
            "height": 60.0,
            "rotation": 0,
            "page_index": 0,
            "number": 1
          }
        ],
        "cut_marks": [],
        "footer": null,
        "width": 210.0,
        "height": 297.0
      }
    ],
    "unpacked_credential_ids": [],
    "efficiency": 0.82,
    "strategy": { "algorithm": "maxrects", "..." : "..." }
  },
  "change_summary": "已完成首次布局：共 1 页，放置 3 张凭据，空间利用率 82.0%。",
  "vlm_review": {
    "overall_score": 0.85,
    "dimensions": {
      "space_utilization": 0.82,
      "alignment": 0.85,
      "readability": 0.85,
      "aesthetic_balance": 0.80,
      "compliance": 0.90
    },
    "issues": [],
    "user_intent_check": { "intent": "default_optimal_layout", "satisfied": true }
  },
  "pending_actions": ["confirm", "adjust", "rollback"],
  "preview_html": "<html>...</html>"
}
```

---

### 5. 提交用户反馈

处理用户反馈：反馈翻译为工具调用 → 内部自调整 → 再次推送。

```
POST /api/sessions/{session_id}/feedback
Content-Type: application/json
```

**路径参数**

| 参数 | 类型 | 说明 |
|------|------|------|
| session_id | string | 会话 ID |

**请求体** — `FeedbackRequest`

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| feedback | string | 是 | 用户的自然语言反馈（不能为空） |

**响应** — `PushResponse`（同首次推送，push_index 递增）

**支持的反馈示例**

| 用户反馈 | 翻译为工具调用 |
|----------|----------------|
| "把第1张发票旋转90度" | `rotate_credential(id, degree=90)` |
| "重新排列" | `repack_all(algorithm=maxrects)` |
| "边距改为15" | `adjust_margin(side=left, value=15)` |
| "间距设为5" | `set_gutter(value=5)` |
| "放大第2张1.5倍" | `enlarge_slot(id, scale=1.5)` |
| "加上裁切线" | `toggle_cut_marks(enabled=true)` |
| "加页码页脚" | `add_footer(content=pageNumber)` |
| "按类型分组" | `group_credentials_by_page(group_by=invoiceType)` |
| "交换第1张和第3张" | `swap_credentials(id1, id2)` |
| "把第2张移到第1页" | `move_credential_to_page(id, page_index)` |

**示例**

```bash
curl -X POST http://localhost:8000/api/sessions/sess-a1b2c3d4e5f6/feedback \
  -H "Content-Type: application/json" \
  -d '{"feedback": "请把第1张发票旋转90度，然后调整间距为5"}'
```

```json
{
  "session_id": "sess-a1b2c3d4e5f6",
  "push_index": 2,
  "screenshot_base64": "iVBORw0KGgo...",
  "layout": { "..." : "..." },
  "change_summary": "已根据您的反馈（\"请把第1张发票旋转90度，然后调整间距为5\"）完成调整。当前共 1 页，3 张凭据，利用率 78.5%。",
  "vlm_review": { "overall_score": 0.83, "..." : "..." },
  "pending_actions": ["confirm", "adjust", "rollback"],
  "preview_html": "<html>...</html>"
}
```

---

### 6. 确认定稿

确认布局定稿，合成最终 PDF 并（可选）调用打印机。

```
POST /api/sessions/{session_id}/confirm
Content-Type: application/json
```

**路径参数**

| 参数 | 类型 | 说明 |
|------|------|------|
| session_id | string | 会话 ID |

**请求体** — `ConfirmRequest`（可选，全部字段有默认值）

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| auto_print | bool | `true` | 是否自动调用打印机 |
| printer_name | string\|null | null | 指定打印机（null 用配置默认） |
| copies | int\|null | null | 打印份数（≥1） |
| duplex | string\|null | null | 双面模式：`none`/`long`/`short` |
| color | string\|null | null | 颜色模式：`color`/`grayscale` |

**响应** — `ConfirmResponse`

| 字段 | 类型 | 说明 |
|------|------|------|
| session_id | string | 会话 ID |
| final_pdf_path | string | 生成的 PDF 文件路径 |
| summary | string | 定稿说明 |
| push_index | int | 定稿时的推送序号 |
| page_count | int | PDF 页数 |
| efficiency | float | 最终利用率 |
| print_job | dict\|null | 打印任务信息（auto_print=false 时为 null） |

**示例**

```bash
# 不打印，仅生成 PDF
curl -X POST http://localhost:8000/api/sessions/sess-a1b2c3d4e5f6/confirm \
  -H "Content-Type: application/json" \
  -d '{"auto_print": false}'
```

```json
{
  "session_id": "sess-a1b2c3d4e5f6",
  "final_pdf_path": "/tmp/invoice-layout-temp/pdf/sess-a1b2c3d4e5f6_final.pdf",
  "summary": "布局已定稿：共 1 页，3 张凭据，利用率 82.0%。即将合成 PDF。",
  "push_index": 2,
  "page_count": 1,
  "efficiency": 0.82,
  "print_job": null
}
```

---

### 7. 回退版本

回退到之前的推送版本。

```
POST /api/sessions/{session_id}/rollback
Content-Type: application/json
```

**路径参数**

| 参数 | 类型 | 说明 |
|------|------|------|
| session_id | string | 会话 ID |

**请求体** — `RollbackRequest`（可选）

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| steps | int | 1 | 回退步数（≥1，1=回到上一次推送） |

**响应** — `PushResponse`（push_index 为回退后的版本号）

**示例**

```bash
curl -X POST http://localhost:8000/api/sessions/sess-a1b2c3d4e5f6/rollback \
  -H "Content-Type: application/json" \
  -d '{"steps": 1}'
```

```json
{
  "session_id": "sess-a1b2c3d4e5f6",
  "push_index": 1,
  "screenshot_base64": "iVBORw0KGgo...",
  "change_summary": "已回退到第 1 次推送的版本：已完成首次布局...",
  "..." : "..."
}
```

---

### 8. 查询会话状态

获取会话当前状态摘要（轻量查询，不含完整历史）。

```
GET /api/sessions/{session_id}
```

**响应** — `SessionStateResponse`

| 字段 | 类型 | 说明 |
|------|------|------|
| session_id | string | 会话 ID |
| finalized | bool | 是否已定稿 |
| credential_count | int | 凭据数量 |
| push_count | int | 推送总次数 |
| current_push_index | int | 当前推送序号（0 表示未推送） |
| current_strategy | dict\|null | 当前策略 |
| current_efficiency | float | 当前利用率 |
| current_page_count | int | 当前页数 |
| conversation_turns | int | 主会话历史轮次数 |
| last_change_summary | string | 最后一次变更说明 |

**示例**

```bash
curl http://localhost:8000/api/sessions/sess-a1b2c3d4e5f6
```

```json
{
  "session_id": "sess-a1b2c3d4e5f6",
  "finalized": false,
  "credential_count": 3,
  "push_count": 2,
  "current_push_index": 2,
  "current_strategy": { "algorithm": "maxrects", "..." : "..." },
  "current_efficiency": 0.785,
  "current_page_count": 1,
  "conversation_turns": 4,
  "last_change_summary": "已根据您的反馈完成调整..."
}
```

---

### 9. 查询推送历史

列出所有推送版本的历史摘要。

```
GET /api/sessions/{session_id}/history
```

**响应** — `PushHistoryResponse`

| 字段 | 类型 | 说明 |
|------|------|------|
| session_id | string | 会话 ID |
| pushes | PushHistoryItem[] | 推送历史列表 |

**PushHistoryItem**

| 字段 | 类型 | 说明 |
|------|------|------|
| push_index | int | 推送序号 |
| timestamp | float | Unix 时间戳 |
| change_summary | string | 变更说明 |
| page_count | int | 页数 |
| efficiency | float | 利用率 |
| algorithm | string | 使用的算法 |
| is_current | bool | 是否为当前版本 |

**示例**

```bash
curl http://localhost:8000/api/sessions/sess-a1b2c3d4e5f6/history
```

```json
{
  "session_id": "sess-a1b2c3d4e5f6",
  "pushes": [
    {
      "push_index": 1,
      "timestamp": 1783702800.0,
      "change_summary": "已完成首次布局...",
      "page_count": 1,
      "efficiency": 0.82,
      "algorithm": "maxrects",
      "is_current": false
    },
    {
      "push_index": 2,
      "timestamp": 1783702850.0,
      "change_summary": "已根据反馈调整...",
      "page_count": 1,
      "efficiency": 0.785,
      "algorithm": "maxrects",
      "is_current": true
    }
  ]
}
```

---

### 10. 查询主会话历史

查询主会话历史 —— **核心端点**，只含推送给用户的版本和用户反馈，不含两次推送间的内部自调整版本。

```
GET /api/sessions/{session_id}/main-session
```

**响应** — `MainSessionHistoryResponse`

| 字段 | 类型 | 说明 |
|------|------|------|
| session_id | string | 会话 ID |
| turns | ConversationTurnItem[] | 对话轮次列表 |
| note | string | 说明文字 |

**ConversationTurnItem**

| 字段 | 类型 | 说明 |
|------|------|------|
| turn_index | int | 轮次序号（从 1 开始） |
| role | string | 角色：`system`/`vlm-reviewer`/`user`/`finalizer` |
| text | string\|null | 文本内容 |
| has_screenshot | bool | 是否含截图 |
| has_layout | bool | 是否含布局数据 |
| review_score | float\|null | VLM 评审评分（仅 vlm-reviewer 轮次） |
| tool_calls_count | int | 工具调用数量 |
| timestamp | float | Unix 时间戳 |

**主会话历史结构说明**

```
[system]      会话创建开场白
[vlm-reviewer] 首次推送（含截图、布局、评审、变更说明）
[user]         用户反馈
[vlm-reviewer] 第2次推送（含截图、布局、评审、变更说明）
[user]         用户反馈
[vlm-reviewer] 第N次推送
[finalizer]    定稿说明
```

> 两次 `[vlm-reviewer]` 之间的内部自调整（VLM 评审→调整→评审循环）**不记入**主会话历史。

**示例**

```bash
curl http://localhost:8000/api/sessions/sess-a1b2c3d4e5f6/main-session
```

```json
{
  "session_id": "sess-a1b2c3d4e5f6",
  "turns": [
    {
      "turn_index": 1,
      "role": "system",
      "text": "会话已创建：共 3 张凭据，默认策略=maxrects，装订位=left(20.0mm)。",
      "has_screenshot": false,
      "has_layout": false,
      "review_score": null,
      "tool_calls_count": 0,
      "timestamp": 1783702750.0
    },
    {
      "turn_index": 2,
      "role": "vlm-reviewer",
      "text": "已完成首次布局：共 1 页，放置 3 张凭据，空间利用率 82.0%。",
      "has_screenshot": true,
      "has_layout": true,
      "review_score": 0.85,
      "tool_calls_count": 2,
      "timestamp": 1783702800.0
    },
    {
      "turn_index": 3,
      "role": "user",
      "text": "请把第1张发票旋转90度",
      "has_screenshot": false,
      "has_layout": false,
      "review_score": null,
      "tool_calls_count": 0,
      "timestamp": 1783702830.0
    },
    {
      "turn_index": 4,
      "role": "vlm-reviewer",
      "text": "已根据您的反馈完成调整。当前共 1 页，3 张凭据，利用率 78.5%。",
      "has_screenshot": true,
      "has_layout": true,
      "review_score": 0.83,
      "tool_calls_count": 1,
      "timestamp": 1783702850.0
    }
  ],
  "note": "主会话只含推送给用户的版本和用户反馈，不含两次推送间的内部自调整版本"
}
```

---

### 11. 获取 HTML 预览

获取当前布局的 HTML 预览页面。

```
GET /api/sessions/{session_id}/preview
```

**响应** — `text/html`

**示例**

```bash
curl http://localhost:8000/api/sessions/sess-a1b2c3d4e5f6/preview
```

返回完整的 HTML 页面，包含布局的可视化预览（页面框、槽位、裁切线、装订位标注等）。

---

### 12. 获取截图

获取当前布局的 PNG 截图（供 VLM 评审或前端展示）。

```
GET /api/sessions/{session_id}/screenshot
```

**查询参数**

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| as_image | bool | false | `true`=直接返回 PNG 图片，`false`=返回 base64 JSON |

**响应**

- `as_image=false`（默认）：返回 JSON

```json
{
  "session_id": "sess-a1b2c3d4e5f6",
  "screenshot_base64": "iVBORw0KGgo..."
}
```

- `as_image=true`：直接返回 `image/png` 二进制

**示例**

```bash
# 获取 base64 JSON
curl http://localhost:8000/api/sessions/sess-a1b2c3d4e5f6/screenshot

# 直接下载 PNG 图片
curl -o screenshot.png "http://localhost:8000/api/sessions/sess-a1b2c3d4e5f6/screenshot?as_image=true"
```

---

### 13. 下载 PDF

下载当前布局的 PDF（未定稿也可生成预览版）。

```
GET /api/sessions/{session_id}/pdf
```

**响应** — `application/pdf`（文件下载）

- 未定稿：文件名 `{session_id}_preview.pdf`
- 已定稿：文件名 `{session_id}_final.pdf`

**示例**

```bash
curl -o output.pdf http://localhost:8000/api/sessions/sess-a1b2c3d4e5f6/pdf
```

---

## 完整多轮对话流程示例

以下展示一个完整的多轮对话流程（创建 → 首次推送 → 2轮反馈 → 定稿）：

```bash
BASE="http://localhost:8000"

# 步骤 1：创建会话（上传 3 个凭据文件：2个 PDF + 1个图片）
SESSION=$(curl -s -X POST "$BASE/api/sessions" \
  -F "files=@invoice1.pdf" \
  -F "files=@invoice2.pdf" \
  -F "files=@receipt.jpg" \
  -F "binding_side=left" \
  -F "binding_width=20" \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['session_id'])")

echo "会话 ID: $SESSION"

# 步骤 2：首次推送
curl -s -X POST "$BASE/api/sessions/$SESSION/initial-push" | python3 -m json.tool
# → push_index=1, 含截图、布局、评审结果

# 步骤 3：第1轮反馈 — "把第1张旋转90度"
curl -s -X POST "$BASE/api/sessions/$SESSION/feedback" \
  -H "Content-Type: application/json" \
  -d '{"feedback": "请把第1张发票旋转90度"}' | python3 -m json.tool
# → push_index=2

# 步骤 4：第2轮反馈 — "调整间距为5"
curl -s -X POST "$BASE/api/sessions/$SESSION/feedback" \
  -H "Content-Type: application/json" \
  -d '{"feedback": "间距调整为5mm"}' | python3 -m json.tool
# → push_index=3

# 步骤 5：查看主会话历史（应为 6 轮：system + reviewer + user + reviewer + user + reviewer）
curl -s "$BASE/api/sessions/$SESSION/main-session" | python3 -m json.tool

# 步骤 6：确认定稿（不打印）
curl -s -X POST "$BASE/api/sessions/$SESSION/confirm" \
  -H "Content-Type: application/json" \
  -d '{"auto_print": false}' | python3 -m json.tool
# → 生成 final PDF

# 步骤 7：下载最终 PDF
curl -o final.pdf "$BASE/api/sessions/$SESSION/pdf"
```

### 主会话历史验证

在上述流程完成后，主会话历史应为：

| 轮次 | 角色 | 内容 |
|------|------|------|
| 1 | system | 会话创建开场白 |
| 2 | vlm-reviewer | 首次推送（push 1） |
| 3 | user | "请把第1张发票旋转90度" |
| 4 | vlm-reviewer | 第2次推送（push 2） |
| 5 | user | "间距调整为5mm" |
| 6 | vlm-reviewer | 第3次推送（push 3） |
| 7 | finalizer | 定稿说明 |

> 内部自调整（每次推送前的 VLM 评审→调整→评审循环）**不会**出现在主会话历史中。

---

## 数据模型参考

### Credential（凭据）

```json
{
  "id": "cred-ab12cd34",
  "source_path": "/tmp/uploads/123_invoice1.pdf",
  "format": "PDF",
  "width": 209.97,
  "height": 148.5,
  "vector_embeddable": true,
  "constrain_rotation": false,
  "priority": 0,
  "group_id": null,
  "invoice_type": "增值税普票",
  "invoice_no": "24442000000012345678",
  "amount": 1000.0,
  "amount_no_tax": 884.96,
  "tax_amount": 115.04,
  "seller": "北京示例科技有限公司",
  "invoice_date": "2026-07-10",
  "parse_confidence": 0.9,
  "validation_flags": []
}
```

| 字段 | 说明 |
|------|------|
| format | `PDF`/`JPEG`/`PNG`/`TIFF`/`OFD` |
| vector_embeddable | PDF 文字型=true（矢量可嵌入），扫描件/图片=false |
| constrain_rotation | 带固定方向印章/二维码时=true（禁止旋转） |
| validation_flags | `SEAL_EDGE_RISK`/`EXIF_ROTATED` 等标记 |

### LayoutStrategy（布局策略）

```json
{
  "algorithm": "maxrects",
  "heuristic": "BestShortSideFit",
  "allow_rotation": true,
  "binding_side": "left",
  "binding_width": 20.0,
  "margin_top": 10.0,
  "margin_right": 10.0,
  "margin_bottom": 10.0,
  "margin_left": 10.0,
  "gutter": 3.0,
  "cut_marks": true,
  "numbering": true,
  "footer_height": 0.0,
  "footer_content_type": "pageNumber"
}
```

### VLMReviewResult（VLM 评审结果）

```json
{
  "overall_score": 0.85,
  "dimensions": {
    "space_utilization": 0.82,
    "alignment": 0.85,
    "readability": 0.85,
    "aesthetic_balance": 0.80,
    "compliance": 0.90
  },
  "issues": [
    {
      "severity": "warning",
      "type": "wasted-space",
      "credential_id": null,
      "page": 1,
      "description": "最后一页利用率较低（35%）",
      "suggestion": "考虑调整布局算法或合并到更少的页面"
    }
  ],
  "user_intent_check": {
    "intent": "rotate_first_invoice",
    "satisfied": true,
    "reason": "已将第1张发票旋转90度"
  }
}
```

### SlotLayout（槽位）

```json
{
  "credential_id": "cred-ab12cd34",
  "x": 30.0,
  "y": 10.0,
  "width": 90.0,
  "height": 60.0,
  "rotation": 90,
  "page_index": 0,
  "number": 1
}
```

> 坐标系：页面左上角原点，Y 轴向下（与 CSS 一致）。`rotation=90` 表示源凭据旋转 90° 后填入 slot，此时 slot 的 width/height 是旋转后的显示尺寸。
