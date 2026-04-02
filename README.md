# Vision-OCR-MCP 项目开发文档

## 1. 项目概述

项目名称：Vision-OCR-MCP

项目定位：基于大模型视觉能力的本地图像 OCR（光学字符识别）MCP 服务端。

核心价值：将“图片读取 -> Base64 编码 -> 视觉模型 API 调用 -> 结果解析”的流程封装为标准 MCP Tool，使任何支持 MCP 协议的 AI 客户端都能直接读取本地图片文字。

## 2. 技术栈选型

- 开发语言：Python 3.10+
- MCP 框架：mcp（FastMCP）
- 视觉大模型 API：智谱 AI GLM-4V-Flash
- 运行环境：Windows / macOS / Linux

## 3. 系统架构设计

```text
[用户]
  │ (发送: "识别 D:/1.png")
  ▼
[MCP Client]
  │ (调用 tool: ocr_image, 传入 path)
  ▼
┌─────────────────────────────────────────┐
│         Vision-OCR-MCP Server           │
│  1. 接收绝对路径参数                      │
│  2. 验证文件是否存在 (.png/.jpg)         │
│  3. 读取二进制流 -> Base64 编码          │
│  4. 构造多模态 Prompt 请求体             │
└─────────────────────────────────────────┘
  │ (HTTPS POST JSON)
  ▼
[智谱 GLM-4V API]
  │ (返回识别出的纯文本 / Markdown)
  ▼
[MCP Server] -> [MCP Client] -> [用户看到结果]
```

## 4. 开发步骤指南

### Phase 1: 环境准备与依赖安装

1. 获取 API Key：前往智谱开放平台注册并创建 API Key。
2. 创建项目目录并初始化虚拟环境：

```bash
mkdir Vision-OCR-MCP
cd Vision-OCR-MCP
python -m venv venv
# Windows
venv\Scripts\activate
# macOS / Linux
# source venv/bin/activate
```

3. 安装依赖：

```bash
pip install -r requirements.txt
```

### Phase 2: 核心代码开发

已提供 `server.py`，包含以下模块：

- MCP 初始化模块
- 文件校验模块
- Base64 转换模块
- API 调用模块

### Phase 3: 本地调试（不经过 Claude）

```bash
mcp dev server.py
```

### Phase 4: 接入 Claude Desktop

配置文件路径通常为：

- Windows: `%APPDATA%\Claude\claude_desktop_config.json`
- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`

示例配置：

```json
{
  "mcpServers": {
    "VisionOCR": {
      "command": "python",
      "args": ["C:\\绝对\\路径\\到\\Vision-OCR-MCP\\server.py"],
      "env": {
        "ZHIPUAI_API_KEY": "你的真实API_Key"
      }
    }
  }
}
```

## 5. API 接口设计（MCP Tool）

Tool Name: ocr_image

描述：识别本地图片文件中的文字，支持印刷体、手写体与复杂公式（由模型能力决定）。

Parameters：

| 参数名 | 类型 | 必填 | 描述 |
| :--- | :--- | :--- | :--- |
| image_path | string 或 string[] | 是 | 单图传字符串；多图传字符串数组，示例 D:/images/math.png 或 ["D:/a.png","D:/b.png"] |

Returns：

- string：成功时返回文本或 Markdown（含 LaTeX 片段）。
- string：多图时按“图片 1/图片 2”分段返回每张图结果。
- string：失败时返回明确错误信息。

## 6. 异常处理与边界情况

1. 路径含空格或中文：统一使用 pathlib.Path 处理路径。
2. 超大图片：默认目标为 5MB，超限时服务端会自动压缩并降采样后再调用模型。
3. 非图片文件：严格校验后缀，只接受 .jpg/.jpeg/.png/.webp。
4. API Key 缺失：启动时或调用时给出明确提示。

## 7. 迭代路线图

- [x] V1.0：单图识别基础链路
- [x] V1.1：接入 Pillow 自动压缩大图
- [x] V1.2：支持多图识别（List[str]）
- [ ] V2.0：支持模型切换（云端/本地）
- [ ] V3.0：结构化 OCR 输出（JSON 模式）

## 8. 快速启动

```bash
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
set ZHIPUAI_API_KEY=你的key
mcp dev server.py
```
