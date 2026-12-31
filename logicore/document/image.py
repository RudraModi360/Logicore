import logging
logger = logging.getLogger(__name__)
import os
from typing import Any, Dict, Optional

from .base import BaseDocumentHandler


class ImageHandler(BaseDocumentHandler):
    """Handler for image files (PNG, JPG, WEBP, GIF, BMP).

    Vision-first: when the active execution context reports vision capability,
    returns compact image metadata directing the model to inspect pixels via
    ``view_image`` instead of burning latency on OCR. Falls back to hybrid OCR
    strictly when running text-only (or when ``force_ocr=True``).
    """

    def __init__(
        self,
        file_path: str,
        *,
        vision_available: Optional[bool] = None,
        force_ocr: bool = False,
    ):
        super().__init__(file_path)
        self._text = ""
        self._metadata: Dict[str, Any] = {}
        self._vision_available = vision_available
        self._force_ocr = force_ocr

    def _should_use_vision(self) -> bool:
        if self._force_ocr:
            return False
        if isinstance(self._vision_available, bool):
            return self._vision_available
        try:
            from logicore.tools.base import get_tool_context

            ctx = get_tool_context()
            extras = getattr(ctx, "extras", None) or {}
            checker = extras.get("vision_available")
            if callable(checker):
                return bool(checker())
        except Exception:
            logger.debug("Ignored exception in logicore/document/image.py:%d", 43, exc_info=True)
        return False

    def load(self) -> None:
        """Load image metadata and either defer to vision or run OCR fallback."""
        size_bytes = 0
        try:
            size_bytes = os.path.getsize(self.file_path)
        except OSError:
            logger.debug("Ignored exception in logicore/document/image.py:%d", 52, exc_info=True)

        self._metadata = {"size_bytes": size_bytes}

        try:
            from PIL import Image

            with Image.open(self.file_path) as img:
                self._metadata.update({
                    "format": img.format,
                    "mode": img.mode,
                    "width": img.width,
                    "height": img.height,
                    "n_frames": int(getattr(img, "n_frames", 1) or 1),
                })
                try:
                    from logicore.utilities.images import estimate_image_tokens

                    self._metadata["est_tokens"] = estimate_image_tokens(img.width, img.height)
                except Exception:
                    logger.debug("Ignored exception in logicore/document/image.py:%d", 72, exc_info=True)
        except ImportError:
            logger.debug("Ignored exception in logicore/document/image.py:%d", 74, exc_info=True)
        except Exception:
            logger.debug("Ignored exception in logicore/document/image.py:%d", 76, exc_info=True)

        if self._should_use_vision():
            dims = (
                f"{self._metadata.get('width')}x{self._metadata.get('height')}"
                if self._metadata.get("width") and self._metadata.get("height")
                else "unknown dimensions"
            )
            fmt = self._metadata.get("format") or "image"
            self._metadata["ocr_engine"] = "vision_deferred"
            self._text = (
                f"[Image file: {os.path.basename(self.file_path)} | {fmt} | {dims} | "
                f"{size_bytes} bytes — vision is available; call view_image('{self.file_path}') "
                f"to inspect the pixels directly.]"
            )
            return

        # Text-only fallback: hybrid OCR (pytesseract primary, VLM fallback).
        try:
            from ..services.ocr_service import ocr_from_file

            self._text = ocr_from_file(self.file_path)
            self._metadata["ocr_engine"] = "hybrid_ocr"
        except ImportError:
            self._text = "[OCR service not available]"
        except Exception as e:
            self._text = f"[OCR Failed: {e}]"

    def get_text(self) -> str:
        if not self._text:
            self.load()
        return self._text

    def get_metadata(self) -> Dict[str, Any]:
        if not self._metadata:
            self.load()
        return self._metadata
