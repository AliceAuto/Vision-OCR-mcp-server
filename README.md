# Vision-OCR-MCP

这是可直接发布的项目文件夹，包含运行所需的核心代码与说明。

## 文件说明

- `server.py`：MCP 服务端入口
- `requirements.txt`：Python 依赖清单
- `.env.example`：环境变量示例
- `run.bat`：Windows 下快速启动脚本

## 快速开始

1. 创建并激活虚拟环境
2. 安装依赖：`pip install -r requirements.txt`
3. 设置环境变量 `ZHIPUAI_API_KEY`
4. 启动：
   - Windows：双击 `run.bat`
   - 或执行：`python server.py`

## 说明

- 支持单图和多图 OCR
- 支持大图自动压缩与降采样
- 支持中文路径和空格路径
- 单次最多处理 10 张图片
