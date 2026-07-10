# 报销凭据 A4 智能布局打印智能体

基于多模态大模型（VLM）的多轮对话式 A4 布局优化与打印智能体。

## 核心能力

- **多模态布局评审**：VLM 对布局截图进行 5 维度评分和问题识别
- **多轮对话调整**：推送布局 → 用户反馈 → VLM 理解并调整 → 再推送，直至满意
- **主会话全量历史**：只记录推送给用户的版本和用户反馈，不含内部自调整中间版本
- **确定性布局引擎**：基于 rectpack 的 MaxRects/Grid/Shelf 三种装箱算法
- **10 个布局工具**：旋转、移动、交换、边距、间距、裁切线、页脚、分组、放大、重排
- **多格式凭据支持**：PDF（矢量嵌入）、JPEG/PNG/TIFF（图片栅格化）
- **三种渲染输出**：HTML 预览、PNG 截图（供 VLM）、PDF 合成（供打印）
- **离线部署**：全量依赖包打包，支持无网络环境部署

## 架构概览

```
用户上传凭据 → 预处理(PDF/图片解析) → 创建会话
    ↓
首次推送: 初始布局 → 内部自调整(VLM评审→调整→评审) → 推送给用户
    ↓                                                    ↓
用户反馈 → VLM翻译为工具调用 → 内部自调整 → 推送给用户    主会话历史
    ↓                                                    (只含推送版本+用户反馈)
... 重复直至用户确认
    ↓
确认定稿 → 合成PDF → 调用打印机
```

**核心设计**：主会话与内部自调整会话隔离
- 主会话历史：只含"推送给用户的版本"和"用户反馈"，含全量信息
- 内部自调整会话：VLM 评审→调整→评审的循环，独立运行，不记入主会话

详见 [ARCHITECTURE.md](ARCHITECTURE.md)

## 快速开始

```bash
# 安装并启动
./MIGRATION_GUIDE.sh install
./MIGRATION_GUIDE.sh serve

# 访问 API 文档
# http://localhost:8000/docs
```

## 技术栈

| 组件 | 技术 | 说明 |
|------|------|------|
| 布局引擎 | rectpack | 2D 装箱（MaxRects/Grid/Shelf）|
| PDF 合成 | PyMuPDF (fitz) | 矢量嵌入 + 栅格化回退 |
| 截图生成 | cairosvg | SVG→PNG 供 VLM 评审 |
| 图片处理 | Pillow | 格式检测、尺寸提取、EXIF |
| 数据模型 | pydantic v2 | 领域模型 + 校验 |
| API 服务 | FastAPI | 13 个 REST 端点 |
| 包管理 | uv | 离线依赖打包 |

## 可 Mock 模块

以下两个模块因依赖外部信息尚未接入，当前使用 Mock 实现（规则驱动）：
1. **VLM Provider**（`src/vlm/provider.py`）：多模态大模型调用
2. **Printer Service**（`src/printer/service.py`）：打印机调用

其余所有模块均为真实完整实现，无任何 mock 或占位。

## 文档

- [ARCHITECTURE.md](ARCHITECTURE.md) - 架构设计文档
- [API.md](API.md) - API 详细文档
- [DEPLOY.md](DEPLOY.md) - 部署指南
- [MIGRATION_GUIDE.sh](MIGRATION_GUIDE.sh) - 离线迁移脚本

## 测试

```bash
# 全模块综合测试（102 项）
uv run python run_all_tests.py

# 单模块自测
uv run python src/models.py
uv run python src/layout/engine.py
uv run python src/layout/validator.py
uv run python src/layout/tools.py
uv run python src/session/manager.py
uv run python src/vlm/agent.py
uv run python src/api/server.py
```
