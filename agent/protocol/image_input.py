"""Prepare image attachments for the active chat model."""

import base64
import os
import re
import subprocess
import sys
import tempfile

from agent.tools.utils.credentials import DENIED_MESSAGE, is_credential_path
from agent.tools.utils.url_safety import safe_get
from common.log import logger
from common.media_download import MAX_IMAGE_BYTES, read_response
from common.utils import expand_path
from config import conf

COMPRESS_THRESHOLD = 3 * 1_048_576  # 3 MB; base64 stays under the common 5 MB per-image limit
COMPRESS_MAX_DIM = "3072"  # small print on documents and drawings is unreadable much below this

SUPPORTED_EXTENSIONS = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "gif": "image/gif",
    "webp": "image/webp",
}

# Last resort for adapters without a per-model rule or capability flag.
_MULTIMODAL_PREFIXES = (
    "gpt-",
    "o1-",
    "o3-",
    "o4-",
    "chatgpt-",
    "doubao-",
    "kimi-",
    "moonshot-",
    "qwen",
    "claude-",
    "ernie-",
    "gemini-",
    "glm-",
    "minimax-",
    "abab",
    "mimo-",
    "deepseek-",
)


def accepts_images(model) -> bool:
    """Check the effective model each request, including session overrides and fallbacks."""
    try:
        name = getattr(model, "model", None)
        name = name.strip() if isinstance(name, str) else ""
        name = name or conf().get("model")
        bot = getattr(model, "bot", None)
        if not name or bot is None:
            return False

        # A catalog tag opts custom providers in. Missing tags are inconclusive.
        meta = getattr(model, "catalog_model_meta", None)
        if callable(meta):
            try:
                caps = (meta() or {}).get("capabilities")
                if isinstance(caps, list) and "vision" in caps:
                    return True
            except Exception as exc:
                logger.debug(f"[Agent] Image capability lookup failed: {exc}")

        per_model = getattr(type(bot), "model_supports_vision", None)
        if callable(per_model):
            verdict = per_model(name)
            if verdict is not None:
                return bool(verdict)
        if hasattr(bot, "supports_vision"):
            return bool(bot.supports_vision)
        # Gateways may namespace the model, e.g. "openai/gpt-4o".
        name = name.lower()
        return name.startswith(_MULTIMODAL_PREFIXES) or re.split(r"[:/]", name)[-1].startswith(_MULTIMODAL_PREFIXES)
    except Exception as exc:
        logger.debug(f"[Agent] Native image input skipped: {exc}")
        return False


def build_image_content(image: str, cwd: str = "") -> dict:
    """Encode local files and guarded downloads in the same image_url format."""
    if image.startswith(("http://", "https://")):
        with safe_get(image, timeout=30, stream=True) as response:
            if response.status_code != 200:
                raise ValueError(f"Failed to download image: HTTP {response.status_code}")
            mime_type = response.headers.get("Content-Type", "").split(";")[0].strip()
            if not mime_type.startswith("image/"):
                mime_type = "image/jpeg"
            data = read_response(response, MAX_IMAGE_BYTES)
    else:
        path = os.path.abspath(os.path.join(cwd or os.getcwd(), expand_path(image)))
        if is_credential_path(path):
            raise PermissionError(DENIED_MESSAGE)
        if not os.path.isfile(path):
            raise FileNotFoundError(path)
        ext = os.path.splitext(path)[1].lstrip(".").lower()
        if ext not in SUPPORTED_EXTENSIONS:
            raise ValueError(f"Unsupported image format '.{ext}'")
        file_path = _maybe_compress(path)
        mime_type = SUPPORTED_EXTENSIONS[ext] if file_path == path else "image/jpeg"
        try:
            with open(file_path, "rb") as f:
                data = f.read()
        finally:
            if file_path != path:
                os.remove(file_path)

    encoded = base64.b64encode(data).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{encoded}"}}


def _maybe_compress(path: str) -> str:
    """Compress image to under COMPRESS_THRESHOLD with max long-edge 3072px (2048px as fallback)."""
    file_size = os.path.getsize(path)
    if file_size <= COMPRESS_THRESHOLD:
        return path

    tmp = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
    tmp.close()

    def _try_sips(max_dim: str, quality: str) -> bool:
        try:
            info = subprocess.run(
                ["sips", "-g", "pixelHeight", "-g", "pixelWidth", path],
                capture_output=True,
                text=True,
                check=True,
            )
            dimensions = {}
            for line in info.stdout.splitlines():
                name, _, value = line.strip().partition(": ")
                if name in ("pixelHeight", "pixelWidth"):
                    dimensions[name] = int(value)
            if len(dimensions) != 2 or min(dimensions.values()) <= 0:
                return False
            # Unlike convert's ">" geometry, sips -Z also enlarges images.
            # Omit resampling when the source already fits the maximum.
            resize = ["-Z", max_dim] if max(dimensions.values()) > int(max_dim) else []
            subprocess.run(
                ["sips", *resize, "-s", "format", "jpeg", "-s", "formatOptions", quality, path, "--out", tmp.name],
                capture_output=True,
                check=True,
            )
            return True
        except (FileNotFoundError, subprocess.CalledProcessError, ValueError):
            return False

    def _try_convert(max_dim: str, quality: str) -> bool:
        # On Windows a bare "convert" is System32's FAT-to-NTFS volume
        # converter, which is found before anything on PATH.
        if sys.platform == "win32":
            return False
        try:
            subprocess.run(
                ["convert", path, "-resize", f"{max_dim}x{max_dim}>", "-quality", quality, tmp.name],
                capture_output=True,
                check=True,
            )
            return True
        except (FileNotFoundError, subprocess.CalledProcessError):
            return False

    def _try_pillow(max_dim: str, quality: str) -> bool:
        # Windows and the Docker image have neither tool; Pillow is a core dependency.
        try:
            from PIL import Image, ImageOps

            with Image.open(path) as img:
                # The JPEG is saved without EXIF, so bake the orientation in.
                img = ImageOps.exif_transpose(img)
                if img.mode in ("I", "I;16"):
                    # 16-bit grayscale: scale it to 8 bits, or the conversion below clips it to white.
                    img = img.point(lambda v: v / 256)
                if img.mode != "RGB" or "transparency" in img.info:
                    # Flatten to RGB for JPEG, with transparent areas on white rather than black.
                    rgba = img.convert("RGBA")
                    img = Image.new("RGB", rgba.size, "white")
                    img.paste(rgba, mask=rgba)
                img.thumbnail((int(max_dim), int(max_dim)))  # only shrinks, like convert's ">"
                img.save(tmp.name, "JPEG", quality=int(quality))
            return True
        except Exception as e:
            logger.debug(f"[Agent] Pillow compression failed: {e}")
            return False

    attempts = [
        (COMPRESS_MAX_DIM, "85"),
        (COMPRESS_MAX_DIM, "70"),
        ("2048", "70"),
        ("2048", "50"),
    ]

    for max_dim, quality in attempts:
        ok = _try_sips(max_dim, quality) or _try_convert(max_dim, quality) or _try_pillow(max_dim, quality)
        if not ok:
            continue
        new_size = os.path.getsize(tmp.name)
        logger.debug(
            f"[Agent] Compressed image ({file_size // 1024}KB -> {new_size // 1024}KB, max_dim={max_dim}, q={quality})"
        )
        if new_size <= COMPRESS_THRESHOLD:
            return tmp.name

    if os.path.exists(tmp.name) and os.path.getsize(tmp.name) > 0:
        return tmp.name

    os.remove(tmp.name)
    return path
