# 报销凭据 A4 智能布局打印智能体 - 部署指南

## 项目结构

```
invoice-layout-agent/
├── src/                        # 源代码
│   ├── api/                    # FastAPI 服务层
│   │   ├── __init__.py
│   │   ├── schemas.py          # 请求/响应数据模型
│   │   └── server.py           # FastAPI 应用 + 全部端点（13个）
│   ├── credential/             # 凭据预处理
│   │   ├── __init__.py
│   │   └── preprocessor.py     # PDF/图片解析、元数据提取（真实实现）
│   ├── layout/                 # 布局核心
│   │   ├── __init__.py
│   │   ├── engine.py           # 布局引擎（rectpack 封装，maxrects/grid/shelf）
│   │   ├── tools.py            # 10 个布局工具（VLM function calling，真实实现）
│   │   └── validator.py        # 布局校验器（真实实现）
│   ├── printer/                # 打印机服务（可 Mock）
│   │   ├── __init__.py
│   │   └── service.py
│   ├── render/                 # 渲染层
│   │   ├── __init__.py
│   │   ├── screenshot.py       # SVG→PNG 截图（供 VLM 评审）
│   │   ├── pdf.py              # PyMuPDF 合成最终 PDF
│   │   └── preview.py          # HTML 预览
│   ├── session/                # 会话管理（核心诉求）
│   │   ├── __init__.py
│   │   └── manager.py          # 主会话历史 + 内部自调整会话隔离
│   ├── vlm/                    # 多模态大模型智能体
│   │   ├── __init__.py
│   │   ├── agent.py            # VLM Agent（评审+反馈翻译+工具编排+自调整循环）
│   │   └── provider.py         # VLM 调用接口（可 Mock）
│   ├── config.py               # 全局配置
│   └── models.py               # 数据模型层（pydantic v2）
├── offline_wheels/             # 离线依赖包（34个，含 .whl 和 .tar.gz）
├── pyproject.toml              # 项目配置
├── uv.lock                     # uv 锁定文件
├── requirements.txt            # pip 兼容的依赖清单
├── run_all_tests.py            # 全模块综合测试（102 项）
├── MIGRATION_GUIDE.sh          # 离线迁移部署脚本
├── DEPLOY.md                   # 本文件
├── ARCHITECTURE.md             # 架构设计文档
├── API.md                      # API 详细文档
└── main.py                     # CLI 入口
```

## 环境要求

- **Python 3.12**（必须 3.12，离线 wheels 按 cp312 编译；3.13/3.14 会安装失败）
- uv（推荐）或 pip
- 系统字体：CJK 中文字体已随包内置（`fonts/NotoSansSC-Regular.otf`），无需额外安装

## 部署方式

### 方式一：使用 uv（在线环境，推荐开发用）

```bash
# 1. 安装 uv
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. 进入项目目录
cd invoice-layout-agent

# 3. 同步依赖
uv sync

# 4. 运行测试验证
uv run python run_all_tests.py

# 5. 启动服务
uv run uvicorn src.api.server:app --host 0.0.0.0 --port 8000
```

### 方式二：离线安装（无网络环境，正式环境推荐）

使用提供的迁移脚本：

```bash
cd invoice-layout-agent
chmod +x MIGRATION_GUIDE.sh

# 步骤 1：离线安装依赖（分三步：构建工具→依赖→项目本身）
./MIGRATION_GUIDE.sh install

# 步骤 2：运行全模块测试验证
./MIGRATION_GUIDE.sh test

# 步骤 3：启动 API 服务
./MIGRATION_GUIDE.sh serve

# 步骤 4（另开终端）：冒烟测试
./MIGRATION_GUIDE.sh smoke
```

**离线安装原理**：
1. `rectpack` 是源码包（.tar.gz），需要 `setuptools` 来构建
2. 因此先安装 `setuptools` + `wheel`（构建工具）
3. 再用 `--no-build-isolation` 安装其余依赖（复用已装的 setuptools）
4. 最后以 editable 模式安装项目本身

手动离线安装（不使用脚本）：

```bash
cd invoice-layout-agent

# 创建虚拟环境（必须指定 Python 3.12）
uv venv --python 3.12

# 步骤 1/3：安装构建工具
uv pip install --no-index --find-links offline_wheels setuptools wheel

# 步骤 2/3：安装依赖（--no-build-isolation 复用 setuptools）
uv pip install --no-index --find-links offline_wheels --no-build-isolation -r requirements.txt

# 步骤 3/3：安装项目本身
uv pip install --no-index --find-links offline_wheels --no-build-isolation -e .

# 启动服务
uv run uvicorn src.api.server:app --host 0.0.0.0 --port 8000
```

### 方式三：使用 pip（传统方式）

```bash
cd invoice-layout-agent
python3.12 -m venv .venv
source .venv/bin/activate

# 离线安装（pip 方式不需要 --no-build-isolation，但需先装构建工具）
pip install --no-index --find-links offline_wheels setuptools wheel
pip install --no-index --find-links offline_wheels --no-build-isolation -r requirements.txt
pip install --no-index --find-links offline_wheels --no-build-isolation -e .

# 启动服务
uvicorn src.api.server:app --host 0.0.0.0 --port 8000
```

## CLI 入口

项目提供 `main.py` CLI 入口：

```bash
# 启动服务
python main.py serve
python main.py serve 127.0.0.1 9000

# 运行测试
python main.py test
```

## 配置切换（Mock → 真实模块）

### 切换 VLM 为真实多模态大模型

编辑 `src/config.py`：

```python
@dataclass(frozen=True)
class VLMConfig:
    use_mock: bool = False  # 改为 False
    reviewer_model: str = "你的模型名"
    feedback_model: str = "你的模型名"
    api_key: str = "你的 API Key"
    api_base: str = "你的 API Base URL"
```

然后在 `src/vlm/provider.py` 中实现 `RealVLMProvider` 类（继承 `VLMProvider`），
实现以下方法：
- `chat_with_tools(system_prompt, messages, tools, response_format) -> VLMResponse`
- `chat(system_prompt, messages) -> str`

在 `create_vlm_provider()` 工厂函数中根据 `use_mock` 返回对应实现。

### 切换打印机为真实打印机

编辑 `src/config.py`：

```python
@dataclass(frozen=True)
class PrintConfig:
    use_mock: bool = False  # 改为 False
    printer_name: str = "你的打印机名"
```

然后在 `src/printer/service.py` 中实现 `RealPrinterService` 类（继承 `PrinterService`），
实现以下方法：
- `print(pdf_path, printer_name, copies, duplex, color) -> PrintJob`
- `get_job_status(job_id) -> PrintJob | None`
- `list_printers() -> list[str]`

接入实际打印机驱动（如 CUPS 的 `lp`/`lpr` 命令、Windows 打印 API 等）。

## API 端点一览

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/sessions` | 上传凭据文件 + 可选策略 → 创建会话 |
| POST | `/api/sessions/{id}/initial-push` | 首次推送（初始布局 + 内部自调整）|
| POST | `/api/sessions/{id}/feedback` | 提交用户反馈 → 内部自调整 → 再次推送 |
| POST | `/api/sessions/{id}/confirm` | 确认定稿 → 合成 PDF → 调用打印机 |
| POST | `/api/sessions/{id}/rollback` | 回退到之前的推送版本 |
| GET | `/api/sessions/{id}` | 查询会话当前状态 |
| GET | `/api/sessions/{id}/history` | 查询推送历史 |
| GET | `/api/sessions/{id}/main-session` | 查询主会话历史（核心：全量信息）|
| GET | `/api/sessions/{id}/preview` | 获取当前布局的 HTML 预览 |
| GET | `/api/sessions/{id}/screenshot` | 获取当前布局的 PNG 截图（base64 或直接图片）|
| GET | `/api/sessions/{id}/pdf` | 下载当前布局的 PDF |
| GET | `/api/printers` | 列出可用打印机 |
| GET | `/api/health` | 健康检查 |

详细 API 文档见 [API.md](API.md)，启动后也可访问 `http://localhost:8000/docs` 查看交互式文档。

## 验证部署

```bash
# 健康检查
curl http://localhost:8000/api/health
# 期望: {"status":"ok","version":"0.1.0","vlm_mock":true,"printer_mock":true}

# 打印机列表
curl http://localhost:8000/api/printers
```

## 常见问题

### Q: PDF 页脚中文显示为方框？
A: 包内已内置 `fonts/NotoSansSC-Regular.otf`，正常情况下无需额外操作。若仍出现方框，检查字体文件是否完整：
```bash
ls -lh fonts/NotoSansSC-Regular.otf  # 应为约 16M
```
若字体缺失，可从系统安装或重新获取：
```bash
# Ubuntu/Debian
apt-get install fonts-noto-cjk
# 或将字体文件放到 fonts/ 目录
```

### Q: rectpack 安装失败？
A: rectpack 是源码包，需要 setuptools。离线安装时先执行：
```bash
uv pip install --no-index --find-links offline_wheels setuptools wheel
```

### Q: 离线安装报 "No solution found / Python ABI tag 不匹配"？
A: 离线 wheels 按 Python 3.12 (cp312) 编译。创建虚拟环境时必须指定 Python 3.12：
```bash
uv venv --python 3.12
```
若系统只有 Python 3.13/3.14，需先安装 Python 3.12（`apt-get install python3.12` 或从 [python.org](https://www.python.org/downloads/) 下载）。

### Q: 截图生成失败（cairosvg 报错）？
A: cairosvg 依赖系统 cairo 库。安装：
```bash
# Ubuntu/Debian
apt-get install libcairo2
# CentOS/RHEL
yum install cairo
```
