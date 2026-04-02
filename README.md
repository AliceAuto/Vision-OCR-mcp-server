# Vision-OCR-MCP

本项目提供一个 MCP OCR 服务，工具名为 `ocr_image`，用于识别本地图片文字。

## 1. 运行要求

- Python 3.10+
- 可用的智谱 API Key（`ZHIPUAI_API_KEY`）
- 支持图片格式：`.jpg` `.jpeg` `.png` `.webp`

## 2. 安装步骤

在项目根目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## 3. 配置环境变量

当前终端临时生效（推荐本地调试）：

```powershell
$env:ZHIPUAI_API_KEY="<YOUR_ZHIPUAI_API_KEY>"
```

持久化到用户环境变量（新终端生效）：

```powershell
setx ZHIPUAI_API_KEY "<YOUR_ZHIPUAI_API_KEY>"
```

## 4. 本地启动 MCP 服务

```powershell
python server.py
```

或使用：

```powershell
run.bat
```

## 5. 接入 Claude Desktop

编辑配置文件：

- Windows: `%APPDATA%\Claude\claude_desktop_config.json`
- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`

示例（Windows 路径按实际修改）：

```json
{
   "mcpServers": {
      "VisionOCR": {
         "command": "python",
         "args": ["D:\\Projects\\mcp\\Vision-OCR-mcp-server\\server.py"],
         "env": {
            "ZHIPUAI_API_KEY": "<YOUR_ZHIPUAI_API_KEY>"
         }
      }
   }
}
```

保存后重启 Claude Desktop。

## 6. 使用方式

在支持 MCP 的客户端调用工具：

- 单图：`ocr_image("D:/images/a.png")`
- 多图：`ocr_image(["D:/images/a.png", "D:/images/b.png"])`

## 7. 已实现能力与限制

- 支持单图/多图 OCR
- 超过 5MB 自动压缩后再上传
- 单张本地读取上限 30MB
- 单次最多 10 张图片

## 8. 常见问题

- 报错 `未读取到环境变量 ZHIPUAI_API_KEY`：未配置或当前进程未生效，重新设置后重开终端。
- 报错 `不支持的文件格式`：仅支持 `.jpg` `.jpeg` `.png` `.webp`。
- 报错 `图片压缩后仍超过 5MB`：请先手动裁剪或降低分辨率。
