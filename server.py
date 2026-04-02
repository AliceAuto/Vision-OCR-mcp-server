from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
from io import BytesIO
import importlib
import os
from pathlib import Path
import re
from typing import Any, Final
import uuid

import httpx
from mcp.server.fastmcp import FastMCP
from PIL import Image
from zhipuai import ZhipuAI


APP_NAME: Final[str] = "Vision-OCR-MCP"
SUPPORTED_IMAGE_SUFFIXES: Final[set[str]] = {".jpg", ".jpeg", ".png", ".webp"}
CONVERTIBLE_IMAGE_SUFFIXES: Final[set[str]] = {".bmp", ".tif", ".tiff", ".gif"}
SUPPORTED_REGION_SUFFIXES: Final[set[str]] = SUPPORTED_IMAGE_SUFFIXES | CONVERTIBLE_IMAGE_SUFFIXES | {".pdf"}
MAX_IMAGE_BYTES: Final[int] = 5 * 1024 * 1024
MAX_RAW_IMAGE_BYTES: Final[int] = 30 * 1024 * 1024
DEFAULT_PROVIDER: Final[str] = "zhipu"
DEFAULT_ZHIPU_MODEL: Final[str] = "glm-4v-flash"
DEFAULT_OPENAI_MODEL: Final[str] = "gpt-4o-mini"
DEFAULT_OPENAI_BASE_URL: Final[str] = "https://api.openai.com/v1"
MAX_BATCH_IMAGES: Final[int] = 10
MAX_PREVIEW_SIDE: Final[int] = 1600
PDF_PREVIEW_DPI: Final[int] = 96
PDF_REGION_DPI: Final[int] = 220
DEFAULT_CACHE_TARGET_KB: Final[int] = 300
DEFAULT_CACHE_MAX_ITEMS: Final[int] = 30
DEFAULT_CACHE_DIR: Final[str] = ".ocr_cache"
DEFAULT_CACHE_AGE_STEP_DAYS: Final[int] = 7
DEFAULT_CACHE_AGE_DECAY: Final[float] = 0.12
DEFAULT_CACHE_AGE_MIN_RATIO: Final[float] = 0.35
OCR_TEXT_PROMPT: Final[str] = "请提取图片中的全部可读文字，保持原有结构。如果包含数学公式，请用 LaTeX 输出。"
OCR_REGION_PROMPT: Final[str] = "请只提取该区域的全部可读文字，保持原有结构。如果包含数学公式，请用 LaTeX 输出。"

mcp = FastMCP(APP_NAME)


def _read_key_from_env_file(file_path: Path, key_name: str) -> str:
    if not file_path.exists() or not file_path.is_file():
        return ""

    for raw_line in file_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() != key_name:
            continue
        cleaned = value.strip().strip('"').strip("'")
        if cleaned:
            return cleaned
    return ""


def _read_config_value(file_key: str, env_key: str = "") -> str:
    primary = _read_key_from_env_file(Path(".env.example"), file_key)
    if primary:
        return primary
    if env_key:
        return os.environ.get(env_key, "").strip()
    return os.environ.get(file_key, "").strip()


def _read_int_config(file_key: str, default: int, min_value: int) -> int:
    raw = _read_config_value(file_key)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(min_value, value)


def _read_float_config(file_key: str, default: float, min_value: float, max_value: float) -> float:
    raw = _read_config_value(file_key)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return max(min_value, min(max_value, value))


def _read_bool_config(file_key: str, default: bool) -> bool:
    raw = _read_config_value(file_key).strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return default


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _get_cache_settings() -> dict[str, Any]:
    target_kb = _read_int_config("OCR_CACHE_TARGET_KB", DEFAULT_CACHE_TARGET_KB, 50)
    max_items = _read_int_config("OCR_CACHE_MAX_ITEMS", DEFAULT_CACHE_MAX_ITEMS, 1)
    cache_dir = (_read_config_value("OCR_CACHE_DIR") or DEFAULT_CACHE_DIR).strip()
    age_compress_enabled = _read_bool_config("OCR_CACHE_AGE_COMPRESS", True)
    age_step_days = _read_int_config("OCR_CACHE_AGE_STEP_DAYS", DEFAULT_CACHE_AGE_STEP_DAYS, 1)
    age_decay = _read_float_config("OCR_CACHE_AGE_DECAY", DEFAULT_CACHE_AGE_DECAY, 0.01, 0.5)
    age_min_ratio = _read_float_config("OCR_CACHE_AGE_MIN_RATIO", DEFAULT_CACHE_AGE_MIN_RATIO, 0.1, 1.0)
    return {
        "target_bytes": target_kb * 1024,
        "max_items": max_items,
        "cache_dir": Path(cache_dir),
        "age_compress_enabled": age_compress_enabled,
        "age_step_days": age_step_days,
        "age_decay": age_decay,
        "age_min_ratio": age_min_ratio,
    }


def _cache_index_path(cache_dir: Path) -> Path:
    return cache_dir / "index.json"


def _load_cache_index(cache_dir: Path) -> dict[str, Any]:
    index_path = _cache_index_path(cache_dir)
    if not index_path.exists():
        return {"frames": []}
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except Exception:
        return {"frames": []}
    frames = payload.get("frames", [])
    if not isinstance(frames, list):
        frames = []
    return {"frames": frames}


def _save_cache_index(cache_dir: Path, index: dict[str, Any]) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    _cache_index_path(cache_dir).write_text(
        json.dumps(index, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _compress_image_to_target(image: Image.Image, target_bytes: int) -> bytes:
    if image.mode not in {"RGB", "L"}:
        image = image.convert("RGB")
    elif image.mode == "L":
        image = image.convert("RGB")

    try:
        resample = Image.Resampling.LANCZOS
    except AttributeError:
        resample = Image.LANCZOS

    working = image
    quality = 88
    for _ in range(10):
        buffer = BytesIO()
        working.save(buffer, format="JPEG", optimize=True, quality=quality)
        compressed = buffer.getvalue()
        if len(compressed) <= min(target_bytes, MAX_IMAGE_BYTES):
            return compressed

        next_w = max(512, int(working.width * 0.85))
        next_h = max(512, int(working.height * 0.85))
        if (next_w, next_h) != working.size:
            working = working.resize((next_w, next_h), resample)
        quality = max(35, quality - 8)

    return _compress_image_to_limit(working)


def _parse_iso_utc(value: str) -> datetime:
    normalized = value.strip().replace("Z", "+00:00")
    return datetime.fromisoformat(normalized)


def _target_bytes_by_age(base_target_bytes: int, cached_at: str, settings: dict[str, Any]) -> int:
    if not settings.get("age_compress_enabled", True):
        return base_target_bytes

    try:
        cached_time = _parse_iso_utc(cached_at)
    except Exception:
        return base_target_bytes

    now = datetime.now(timezone.utc)
    age_days = max(0.0, (now - cached_time).total_seconds() / 86400.0)
    step_days = int(settings.get("age_step_days", DEFAULT_CACHE_AGE_STEP_DAYS))
    decay = float(settings.get("age_decay", DEFAULT_CACHE_AGE_DECAY))
    min_ratio = float(settings.get("age_min_ratio", DEFAULT_CACHE_AGE_MIN_RATIO))

    levels = int(age_days // step_days)
    ratio = max(min_ratio, 1.0 - levels * decay)
    return max(50 * 1024, int(base_target_bytes * ratio))


def _maintain_cache_compression(cache_dir: Path, index: dict[str, Any], settings: dict[str, Any]) -> int:
    recompressed = 0
    base_target = int(settings.get("target_bytes", DEFAULT_CACHE_TARGET_KB * 1024))

    for frame in index.get("frames", []):
        if not isinstance(frame, dict):
            continue

        frame_file = str(frame.get("file", "")).strip()
        if not frame_file:
            continue

        frame_path = cache_dir / frame_file
        if not frame_path.exists() or not frame_path.is_file():
            continue

        cached_at = str(frame.get("cached_at", "")).strip()
        target_for_age = _target_bytes_by_age(base_target, cached_at, settings)
        current_size = frame_path.stat().st_size
        if current_size <= target_for_age:
            continue

        try:
            image = Image.open(frame_path)
            compressed = _compress_image_to_target(image, target_for_age)
            if len(compressed) < current_size:
                frame_path.write_bytes(compressed)
                recompressed += 1
        except Exception:
            continue

    return recompressed


def _persist_cache_summary(
    cache_dir: Path,
    index: dict[str, Any],
    prompt: str,
    stats: dict[str, int],
    selected_frames: list[dict[str, Any]],
) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    summary_path = cache_dir / "summary_latest.md"
    summary_text = (
        "# OCR Cache Investigation Summary\n\n"
        f"generated_at: {_utc_now_iso()}\n"
        f"total_frames: {stats.get('total_frames', 0)}\n"
        f"newly_ocr: {stats.get('newly_ocr', 0)}\n"
        f"reused: {stats.get('reused', 0)}\n"
        f"recompressed: {stats.get('recompressed', 0)}\n\n"
        "## Prompt\n\n"
        f"{prompt}\n"
    )
    summary_path.write_text(summary_text, encoding="utf-8")

    index["last_summary"] = {
        "generated_at": _utc_now_iso(),
        "summary_file": str(summary_path),
        "total_frames": stats.get("total_frames", 0),
        "newly_ocr": stats.get("newly_ocr", 0),
        "reused": stats.get("reused", 0),
        "recompressed": stats.get("recompressed", 0),
        "prompt_chars": len(prompt),
        "source_paths": sorted(
            {
                str(frame.get("source_path", "")).strip()
                for frame in selected_frames
                if isinstance(frame, dict) and str(frame.get("source_path", "")).strip()
            }
        ),
    }


def _save_ocr_frame_cache(image_bytes: bytes, mime: str, cache_meta: dict[str, Any]) -> None:
    settings = _get_cache_settings()
    cache_dir: Path = settings["cache_dir"]
    target_bytes: int = settings["target_bytes"]
    max_items: int = settings["max_items"]

    image = Image.open(BytesIO(image_bytes))
    compressed = _compress_image_to_target(image, target_bytes)

    frame_id = uuid.uuid4().hex[:16]
    frame_name = f"frame_{frame_id}.jpg"
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / frame_name).write_bytes(compressed)

    index = _load_cache_index(cache_dir)
    frame_record = {
        "id": frame_id,
        "file": frame_name,
        "mime": "jpeg",
        "cached_at": _utc_now_iso(),
        "source_path": str(cache_meta.get("source_path", "")),
        "page_number": int(cache_meta.get("page_number", 1)),
        "region": str(cache_meta.get("region", "full")),
        "ocr_at": "",
        "last_ocr_chars": 0,
        "last_ocr_text": "",
    }
    index["frames"].append(frame_record)

    while len(index["frames"]) > max_items:
        removed = index["frames"].pop(0)
        old_name = str(removed.get("file", "")).strip()
        if old_name:
            old_path = cache_dir / old_name
            if old_path.exists():
                old_path.unlink()

    _maintain_cache_compression(cache_dir, index, settings)

    _save_cache_index(cache_dir, index)


def _validate_file_path(
    file_path: str,
    allowed_suffixes: set[str],
    kind: str,
    enforce_raw_size_limit: bool = True,
) -> Path:
    path = Path(file_path).expanduser()

    if not path.exists():
        raise FileNotFoundError(f"文件不存在: {path}")

    if not path.is_file():
        raise ValueError(f"路径不是文件: {path}")

    if path.suffix.lower() not in allowed_suffixes:
        supported = ", ".join(sorted(allowed_suffixes))
        raise ValueError(f"不支持的{kind}格式: {path.suffix}，仅支持: {supported}")

    if enforce_raw_size_limit:
        file_size = path.stat().st_size
        if file_size > MAX_RAW_IMAGE_BYTES:
            mb = file_size / (1024 * 1024)
            raise ValueError(f"图片大小为 {mb:.2f}MB，超过 30MB 本地处理上限")

    return path


def _validate_image_path(image_path: str) -> Path:
    return _validate_file_path(
        image_path,
        SUPPORTED_IMAGE_SUFFIXES | CONVERTIBLE_IMAGE_SUFFIXES,
        "图片",
    )


def _validate_region_path(file_path: str) -> Path:
    path = _validate_file_path(file_path, SUPPORTED_REGION_SUFFIXES, "文件", enforce_raw_size_limit=False)
    if path.suffix.lower() != ".pdf":
        _validate_file_path(str(path), SUPPORTED_REGION_SUFFIXES, "文件", enforce_raw_size_limit=True)
    return path


def _encode_base64(data: bytes) -> str:
    return base64.b64encode(data).decode("utf-8")


def _get_model_runtime() -> dict[str, str]:
    provider = _read_config_value("OCR_PROVIDER").lower() or DEFAULT_PROVIDER

    if provider == "zhipu":
        api_key = _read_config_value("ZHIPUAI_API_KEY") or _read_config_value("OCR_API_KEY")
        model = _read_config_value("ZHIPUAI_MODEL") or _read_config_value("OCR_MODEL") or DEFAULT_ZHIPU_MODEL
        if not api_key:
            raise ValueError("未读取到 ZHIPUAI_API_KEY（可放在 .env.example 或环境变量）")
        return {
            "provider": provider,
            "api_key": api_key,
            "model": model,
            "base_url": "",
        }

    if provider == "openai_compatible":
        api_key = _read_config_value("OCR_API_KEY") or _read_config_value("OPENAI_API_KEY")
        model = _read_config_value("OCR_MODEL") or _read_config_value("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL
        base_url = _read_config_value("OCR_BASE_URL") or _read_config_value("OPENAI_BASE_URL") or DEFAULT_OPENAI_BASE_URL
        if not api_key:
            raise ValueError("未读取到 OCR_API_KEY 或 OPENAI_API_KEY（可放在 .env.example 或环境变量）")
        return {
            "provider": provider,
            "api_key": api_key,
            "model": model,
            "base_url": base_url.rstrip("/"),
        }

    raise ValueError("OCR_PROVIDER 仅支持 zhipu 或 openai_compatible")


def _compress_image_to_limit(image: Image.Image) -> bytes:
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
    suffix = path.suffix.lower()
    raw = path.read_bytes()

    if suffix in SUPPORTED_IMAGE_SUFFIXES:
        mime = "jpeg" if suffix in {".jpg", ".jpeg"} else suffix.lstrip(".")
        if len(raw) <= MAX_IMAGE_BYTES:
            return raw, mime

    image = Image.open(path)
    compressed = _compress_image_to_limit(image)
    return compressed, "jpeg"


def _prepare_bytes_for_upload(raw: bytes, mime: str) -> tuple[bytes, str]:
    normalized = mime.lower().lstrip(".")
    if normalized == "jpg":
        normalized = "jpeg"

    if normalized in {"jpeg", "png", "webp"} and len(raw) <= MAX_IMAGE_BYTES:
        return raw, normalized

    image = Image.open(BytesIO(raw))
    compressed = _compress_image_to_limit(image)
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


def _extract_openai_text(payload: dict[str, Any]) -> str:
    choices = payload.get("choices", [])
    if not choices:
        raise ValueError(f"模型返回为空: {payload}")

    message = choices[0].get("message", {})
    content = message.get("content", "")
    if isinstance(content, str):
        return content.strip() or "OCR 失败: 返回内容为空"
    if isinstance(content, list):
        texts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in {"text", "output_text"}:
                text = item.get("text", "")
                if text:
                    texts.append(text)
        merged = "\n".join(texts).strip()
        return merged or "OCR 失败: 返回内容为空"
    return str(content)


def _extract_json_object(text: str) -> dict[str, int]:
    candidate = text.strip()
    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    match = re.search(r"\{[\s\S]*\}", candidate)
    if not match:
        raise ValueError("模型未返回可解析的 JSON 区域")

    parsed = json.loads(match.group(0))
    if not isinstance(parsed, dict):
        raise ValueError("模型返回的区域不是 JSON 对象")
    return parsed


def _sanitize_bbox(data: dict[str, int], width: int, height: int) -> tuple[int, int, int, int]:
    try:
        x = int(data["x"])
        y = int(data["y"])
        w = int(data["width"])
        h = int(data["height"])
    except Exception as exc:  # pragma: no cover - defensive parsing
        raise ValueError("区域 JSON 必须包含整数 x/y/width/height") from exc

    if w <= 0 or h <= 0:
        raise ValueError("定位区域宽高必须大于 0")

    x = max(0, min(x, width - 1))
    y = max(0, min(y, height - 1))
    right = max(x + 1, min(x + w, width))
    bottom = max(y + 1, min(y + h, height))

    return x, y, right, bottom


def _normalize_diagonal_bbox(
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    width: int,
    height: int,
) -> tuple[int, int, int, int]:
    left = min(int(x1), int(x2))
    right = max(int(x1), int(x2))
    top = min(int(y1), int(y2))
    bottom = max(int(y1), int(y2))

    left = max(0, min(left, width - 1))
    top = max(0, min(top, height - 1))
    right = max(left + 1, min(right, width))
    bottom = max(top + 1, min(bottom, height))

    if right - left < 2 or bottom - top < 2:
        raise ValueError("框选区域过小，请提供更大的坐标范围")

    return left, top, right, bottom


def _resize_for_preview(image: Image.Image, max_side: int = MAX_PREVIEW_SIDE) -> Image.Image:
    if max(image.size) <= max_side:
        return image.copy()

    ratio = max_side / float(max(image.size))
    new_size = (max(1, int(image.width * ratio)), max(1, int(image.height * ratio)))
    try:
        resample = Image.Resampling.LANCZOS
    except AttributeError:
        resample = Image.LANCZOS
    return image.resize(new_size, resample)


def _to_jpeg_bytes(image: Image.Image, quality: int = 88) -> bytes:
    if image.mode != "RGB":
        image = image.convert("RGB")
    buffer = BytesIO()
    image.save(buffer, format="JPEG", optimize=True, quality=quality)
    return buffer.getvalue()


def _load_fitz():
    try:
        return importlib.import_module("fitz")
    except ModuleNotFoundError as exc:
        raise RuntimeError("缺少依赖 PyMuPDF，请先执行: pip install -r requirements.txt") from exc


def _chat_with_image(
    runtime: dict[str, str],
    image_bytes: bytes,
    mime: str,
    prompt_text: str,
    cache_meta: dict[str, Any] | None = None,
) -> str:
    upload_bytes, upload_mime = _prepare_bytes_for_upload(image_bytes, mime)
    data_url = f"data:image/{upload_mime};base64,{_encode_base64(upload_bytes)}"

    if runtime["provider"] == "zhipu":
        client = ZhipuAI(api_key=runtime["api_key"])
        response = client.chat.completions.create(
            model=runtime["model"],
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": data_url}},
                        {"type": "text", "text": prompt_text},
                    ],
                }
            ],
        )
        result = _extract_response_text(response)
        if cache_meta is not None:
            _save_ocr_frame_cache(upload_bytes, upload_mime, cache_meta)
        return result

    if runtime["provider"] == "openai_compatible":
        payload = {
            "model": runtime["model"],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt_text},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                }
            ],
        }
        headers = {
            "Authorization": f"Bearer {runtime['api_key']}",
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=120) as client:
            resp = client.post(f"{runtime['base_url']}/chat/completions", headers=headers, json=payload)
            resp.raise_for_status()
            result = _extract_openai_text(resp.json())
            if cache_meta is not None:
                _save_ocr_frame_cache(upload_bytes, upload_mime, cache_meta)
            return result

    raise ValueError("不支持的模型提供方")


def _locate_region_bbox(runtime: dict[str, str], preview_bytes: bytes, description: str, width: int, height: int) -> tuple[int, int, int, int]:
    locate_prompt = (
        "你是文档区域定位器。根据文本描述返回一个 JSON 对象，不要输出其他内容。"
        f"图片尺寸是 width={width}, height={height}。"
        "JSON 格式必须是: {\"x\":整数,\"y\":整数,\"width\":整数,\"height\":整数}。"
        "x,y 为左上角像素坐标，width,height 为区域尺寸。"
        "如果描述不明确，请返回最可能区域。"
        f"描述: {description}"
    )

    text = _chat_with_image(runtime, preview_bytes, "jpeg", locate_prompt)
    data = _extract_json_object(text)
    return _sanitize_bbox(data, width, height)


def _render_preview_for_region(path: Path, page_number: int) -> tuple[bytes, tuple[int, int], tuple[int, int], int]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        fitz = _load_fitz()

        with fitz.open(path) as doc:
            if page_number < 1 or page_number > doc.page_count:
                raise ValueError(f"PDF 页码超出范围: {page_number}，总页数: {doc.page_count}")

            page = doc.load_page(page_number - 1)
            pix = page.get_pixmap(matrix=fitz.Matrix(PDF_PREVIEW_DPI / 72, PDF_PREVIEW_DPI / 72), alpha=False)
            preview = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            source_size = (int(page.rect.width), int(page.rect.height))

        preview = _resize_for_preview(preview)
        return _to_jpeg_bytes(preview), preview.size, source_size, page_number

    image = Image.open(path)
    source_size = image.size
    preview = _resize_for_preview(image)
    return _to_jpeg_bytes(preview), preview.size, source_size, 1


def _crop_region_bytes(path: Path, page_number: int, bbox_preview: tuple[int, int, int, int], preview_size: tuple[int, int], source_size: tuple[int, int]) -> tuple[bytes, str]:
    left, top, right, bottom = bbox_preview
    preview_w, preview_h = preview_size
    source_w, source_h = source_size

    scale_x = source_w / float(preview_w)
    scale_y = source_h / float(preview_h)

    src_left = max(0, min(int(left * scale_x), source_w - 1))
    src_top = max(0, min(int(top * scale_y), source_h - 1))
    src_right = max(src_left + 1, min(int(right * scale_x), source_w))
    src_bottom = max(src_top + 1, min(int(bottom * scale_y), source_h))

    if path.suffix.lower() == ".pdf":
        fitz = _load_fitz()

        with fitz.open(path) as doc:
            page = doc.load_page(page_number - 1)
            clip = fitz.Rect(src_left, src_top, src_right, src_bottom)
            pix = page.get_pixmap(matrix=fitz.Matrix(PDF_REGION_DPI / 72, PDF_REGION_DPI / 72), clip=clip, alpha=False)
            image = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        return _prepare_bytes_for_upload(_to_jpeg_bytes(image), "jpeg")

    image = Image.open(path)
    cropped = image.crop((src_left, src_top, src_right, src_bottom))
    return _prepare_bytes_for_upload(_to_jpeg_bytes(cropped), "jpeg")


def _get_source_size(path: Path, page_number: int) -> tuple[int, int, int]:
    if path.suffix.lower() == ".pdf":
        fitz = _load_fitz()
        with fitz.open(path) as doc:
            if page_number < 1 or page_number > doc.page_count:
                raise ValueError(f"PDF 页码超出范围: {page_number}，总页数: {doc.page_count}")
            page = doc.load_page(page_number - 1)
            return int(page.rect.width), int(page.rect.height), page_number

    image = Image.open(path)
    return image.width, image.height, 1


def _crop_by_source_bbox(path: Path, page_number: int, bbox_source: tuple[int, int, int, int]) -> tuple[bytes, str]:
    left, top, right, bottom = bbox_source
    if path.suffix.lower() == ".pdf":
        fitz = _load_fitz()
        with fitz.open(path) as doc:
            page = doc.load_page(page_number - 1)
            clip = fitz.Rect(left, top, right, bottom)
            pix = page.get_pixmap(matrix=fitz.Matrix(PDF_REGION_DPI / 72, PDF_REGION_DPI / 72), clip=clip, alpha=False)
            image = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        return _prepare_bytes_for_upload(_to_jpeg_bytes(image), "jpeg")

    image = Image.open(path)
    cropped = image.crop((left, top, right, bottom))
    return _prepare_bytes_for_upload(_to_jpeg_bytes(cropped), "jpeg")


def _ocr_single_path(runtime: dict[str, str], path: Path) -> str:
    image_bytes, mime = _prepare_image_for_upload(path)
    return _chat_with_image(
        runtime,
        image_bytes,
        mime,
        OCR_TEXT_PROMPT,
        cache_meta={"source_path": str(path), "page_number": 1, "region": "full"},
    )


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
        runtime = _get_model_runtime()
        input_paths = _normalize_input_paths(image_path)

        results: list[str] = []
        for idx, raw_path in enumerate(input_paths, start=1):
            path = _validate_image_path(raw_path)
            text = _ocr_single_path(runtime, path)

            if len(input_paths) == 1:
                return text

            results.append(f"### 图片 {idx}: {path.name}\n{text}")

        return "\n\n".join(results)
    except Exception as exc:
        return f"OCR 失败: {exc}"


@mcp.tool()
def ocr_region_by_description(file_path: str, region_description: str, page_number: int = 1) -> str:
    """根据文本描述定位图片/PDF区域并进行OCR，不需要整页高分辨率识别。"""
    try:
        if not region_description or not region_description.strip():
            raise ValueError("参数 region_description 不能为空")

        path = _validate_region_path(file_path)
        runtime = _get_model_runtime()

        preview_bytes, preview_size, source_size, resolved_page = _render_preview_for_region(path, page_number)
        bbox = _locate_region_bbox(runtime, preview_bytes, region_description.strip(), preview_size[0], preview_size[1])
        region_bytes, region_mime = _crop_region_bytes(path, resolved_page, bbox, preview_size, source_size)

        ocr_text = _chat_with_image(
            runtime,
            region_bytes,
            region_mime,
            OCR_REGION_PROMPT,
            cache_meta={
                "source_path": str(path),
                "page_number": resolved_page,
                "region": f"description:{region_description.strip()}",
            },
        )

        x0, y0, x1, y1 = bbox
        return (
            f"区域定位成功: preview_bbox=({x0},{y0})-({x1},{y1}), "
            f"source_size={source_size[0]}x{source_size[1]}, page={resolved_page}\n\n{ocr_text}"
        )
    except Exception as exc:
        return f"区域OCR失败: {exc}"


@mcp.tool()
def ocr_region_by_bbox(
    file_path: str,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    page_number: int = 1,
) -> str:
    """通过对角坐标框选区域并OCR，支持图片和PDF。"""
    try:
        path = _validate_region_path(file_path)
        source_w, source_h, resolved_page = _get_source_size(path, page_number)
        bbox = _normalize_diagonal_bbox(x1, y1, x2, y2, source_w, source_h)
        left, top, right, bottom = bbox

        runtime = _get_model_runtime()
        region_bytes, region_mime = _crop_by_source_bbox(path, resolved_page, bbox)
        ocr_text = _chat_with_image(
            runtime,
            region_bytes,
            region_mime,
            OCR_REGION_PROMPT,
            cache_meta={
                "source_path": str(path),
                "page_number": resolved_page,
                "region": f"bbox:{left},{top},{right},{bottom}",
            },
        )

        return (
            f"坐标框选成功: source_bbox=({left},{top})-({right},{bottom}), "
            f"source_size={source_w}x{source_h}, page={resolved_page}\n\n{ocr_text}"
        )
    except Exception as exc:
        return f"坐标区域OCR失败: {exc}"


@mcp.tool()
def ocr_cached_frames_summary(max_frames: int = 0) -> str:
    """对缓存帧批量OCR并汇总为可直接用于后续调查的提示词。"""
    try:
        settings = _get_cache_settings()
        cache_dir: Path = settings["cache_dir"]
        index = _load_cache_index(cache_dir)
        recompressed_count = _maintain_cache_compression(cache_dir, index, settings)
        frames: list[dict[str, Any]] = [f for f in index.get("frames", []) if isinstance(f, dict)]
        if not frames:
            _save_cache_index(cache_dir, index)
            return "缓存中没有可用帧。"

        if max_frames > 0:
            frames = frames[-max_frames:]

        runtime = _get_model_runtime()
        merged_lines: list[str] = []
        newly_ocr_count = 0
        reused_count = 0

        for idx, frame in enumerate(frames, start=1):
            frame_file = str(frame.get("file", "")).strip()
            if not frame_file:
                continue

            frame_path = cache_dir / frame_file
            if not frame_path.exists():
                continue

            text = str(frame.get("last_ocr_text", "") or "").strip()
            if text:
                reused_count += 1
            else:
                image_bytes = frame_path.read_bytes()
                text = _chat_with_image(runtime, image_bytes, str(frame.get("mime", "jpeg")), OCR_REGION_PROMPT)
                frame["ocr_at"] = _utc_now_iso()
                frame["last_ocr_chars"] = len(text)
                frame["last_ocr_text"] = text
                newly_ocr_count += 1

            source_path = str(frame.get("source_path", "")) or "unknown"
            page_number = int(frame.get("page_number", 1))
            region = str(frame.get("region", "full"))
            cached_at = str(frame.get("cached_at", "")) or "unknown"
            ocr_at = str(frame.get("ocr_at", "")) or "unknown"

            merged_lines.append(
                f"[{idx}] source={source_path}; page={page_number}; region={region}; "
                f"cached_at={cached_at}; last_ocr_at={ocr_at}\nOCR_TEXT:\n{text}"
            )

        _save_cache_index(cache_dir, index)

        if not merged_lines:
            return "缓存帧存在，但没有可读取的有效帧文件。"

        prompt = (
            "请基于以下缓存帧OCR结果进行后续调查、归纳关键信息，并给出下一步建议。"
            "重点关注跨帧重复信息、矛盾点和时间线。\n\n"
            + "\n\n".join(merged_lines)
        )

        stats = {
            "total_frames": len(merged_lines),
            "newly_ocr": newly_ocr_count,
            "reused": reused_count,
            "recompressed": recompressed_count,
        }
        _persist_cache_summary(cache_dir, index, prompt, stats, frames)
        _save_cache_index(cache_dir, index)

        return (
            f"缓存批量OCR完成: total_frames={len(merged_lines)}, newly_ocr={newly_ocr_count}, reused={reused_count}, recompressed={recompressed_count}, cache_dir={cache_dir}\n\n"
            f"=== INVESTIGATION_PROMPT_START ===\n{prompt}\n=== INVESTIGATION_PROMPT_END ==="
        )
    except Exception as exc:
        return f"缓存批量OCR失败: {exc}"


@mcp.tool()
def what_have_you_seen(max_frames: int = 10) -> str:
    """高触发入口：回答“你看见过什么/你见过哪些内容”并返回缓存调查汇总。"""
    summary = ocr_cached_frames_summary(max_frames)
    if summary.startswith("缓存批量OCR完成"):
        return (
            "已根据历史缓存帧整理出你让我‘看见过什么’的证据汇总。\n"
            "下面是可直接用于追问分析的调查提示词：\n\n"
            f"{summary}"
        )
    return summary


if __name__ == "__main__":
    mcp.run()
