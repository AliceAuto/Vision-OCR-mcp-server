from __future__ import annotations

import base64
from io import BytesIO
import os
from pathlib import Path
from typing import Final

from mcp.server.fastmcp import FastMCP
from PIL import Image
from zhipuai import ZhipuAI


APP_NAME: Final[str] = "Vision-OCR-MCP"
SUPPORTED_SUFFIXES: Final[set[str]] = {".jpg", ".jpeg", ".png", ".webp"}
MAX_IMAGE_BYTES: Final[int] = 5 * 1024 * 1024
MAX_RAW_IMAGE_BYTES: Final[int] = 30 * 1024 * 1024
MODEL_NAME: Final[str] = "glm-4v-flash"
MAX_BATCH_IMAGES: Final[int] = 10

mcp = FastMCP(APP_NAME)


def _validate_image_path(image_path: str) -> Path:
    path = Path(image_path).expanduser()

    if not path.exists():
        raise FileNotFoundError(f"文件不存在: {path}")

    if not path.is_file():
        raise ValueError(f"路径不是文件: {path}")

    if path.suffix.lower() not in SUPPORTED_SUFFIXES:
        supported = ", ".join(sorted(SUPPORTED_SUFFIXES))
        raise ValueError(f"不支持的文件格式: {path.suffix}，仅支持: {supported}")

    file_size = path.stat().st_size
    if file_size > MAX_RAW_IMAGE_BYTES:
        mb = file_size / (1024 * 1024)
        raise ValueError(f"图片大小为 {mb:.2f}MB，超过 30MB 本地处理上限")

    return path


def _encode_base64(data: bytes) -> str:
    return base64.b64encode(data).decode("utf-8")


def _get_api_key() -> str:
    api_key = os.environ.get("ZHIPUAI_API_KEY", "").strip()
    if not api_key:
        raise ValueError("未读取到环境变量 ZHIPUAI_API_KEY")
    return api_key


def _build_image_data_url(path: Path, b64: str) -> str:
    suffix = path.suffix.lower().lstrip(".")
    mime = "jpeg" if suffix in {"jpg", "jpeg"} else suffix
    return f"data:image/{mime};base64,{b64}"


def _compress_to_limit(path: Path) -> bytes:
    image = Image.open(path)
    if image.mode not in {"RGB", "L"}:
        image = image.convert("RGB")
    elif image.mode == "L":
        image = image.convert("RGB")

    try:
        resample = Image.Resampling.LANCZOS
    except AttributeError:
        resample = Image.LANCZOS

    working = image
    quality = 85

    for _ in range(8):
        buffer = BytesIO()
        working.save(buffer, format="JPEG", optimize=True, quality=quality)
        compressed = buffer.getvalue()

        if len(compressed) <= MAX_IMAGE_BYTES:
            return compressed

        next_w = max(640, int(working.width * 0.85))
        next_h = max(640, int(working.height * 0.85))

        if (next_w, next_h) == working.size and quality <= 40:
            break

        if (next_w, next_h) != working.size:
            working = working.resize((next_w, next_h), resample)

        quality = max(35, quality - 10)

    raise ValueError("图片压缩后仍超过 5MB，请手动裁剪或进一步压缩")


def _prepare_image_for_upload(path: Path) -> tuple[bytes, str]:
    raw = path.read_bytes()
    suffix = path.suffix.lower().lstrip(".")
    mime = "jpeg" if suffix in {"jpg", "jpeg"} else suffix

    if len(raw) <= MAX_IMAGE_BYTES:
        return raw, mime

    compressed = _compress_to_limit(path)
    return compressed, "jpeg"


def _extract_response_text(response: object) -> str:
    choices = getattr(response, "choices", [])
    if not choices:
        return "OCR 失败: 模型返回为空"

    message = choices[0].message
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content.strip() or "OCR 失败: 返回内容为空"

    return str(content)


def _ocr_single_path(client: ZhipuAI, path: Path) -> str:
    image_bytes, mime = _prepare_image_for_upload(path)
    b64 = _encode_base64(image_bytes)
    data_url = f"data:image/{mime};base64,{b64}"

    response = client.chat.completions.create(
        model=MODEL_NAME,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": data_url}},
                    {
                        "type": "text",
                        "text": "请提取图片中的全部可读文字，保持原有结构。"
                        "如果包含数学公式，请用 LaTeX 输出。",
                    },
                ],
            }
        ],
    )

    return _extract_response_text(response)


def _normalize_input_paths(image_path: str | list[str]) -> list[str]:
    if isinstance(image_path, str):
        normalized = [image_path]
    elif isinstance(image_path, list):
        normalized = [item for item in image_path if isinstance(item, str) and item.strip()]
    else:
        raise ValueError("参数 image_path 必须是字符串或字符串数组")

    if not normalized:
        raise ValueError("参数 image_path 不能为空")

    if len(normalized) > MAX_BATCH_IMAGES:
        raise ValueError(f"单次最多处理 {MAX_BATCH_IMAGES} 张图片")

    return normalized


@mcp.tool()
def ocr_image(image_path: str | list[str]) -> str:
    """识别本地图片中的文字并返回文本结果，支持单图与多图。"""
    try:
        client = ZhipuAI(api_key=_get_api_key())
        input_paths = _normalize_input_paths(image_path)

        results: list[str] = []
        for idx, raw_path in enumerate(input_paths, start=1):
            path = _validate_image_path(raw_path)
            text = _ocr_single_path(client, path)

            if len(input_paths) == 1:
                return text

            results.append(f"### 图片 {idx}: {path.name}\n{text}")

        return "\n\n".join(results)
    except Exception as exc:
        return f"OCR 失败: {exc}"


if __name__ == "__main__":
    mcp.run()
