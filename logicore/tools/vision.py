"""view_image tool: inspect a workspace or session-attachment image (optionally cropped).

OS-agnostic implementation adapted from context_agent's vision tool. Excludes
web-UI-specific ``inspect_preview``.
"""

from __future__ import annotations
import logging
logger = logging.getLogger(__name__)

import hashlib
import io
import os
import tempfile
from typing import Any, Dict, Optional

from pydantic import BaseModel, Field

from logicore.runtime.context.experiment.utilities.files import file_version, path_key
from logicore.utilities.images import is_image_path, make_descriptor, process_image_bytes

from .base import BaseTool, ToolResult, get_tool_context
from .filesystem import get_workspace_root, validate_path


class ViewImageParams(BaseModel):
    path: str = Field(..., description="Image file path (workspace path or attachments/<name>).")
    detail: str = Field(
        "auto",
        description="Resolution cap: 'auto' (<=1568px), 'high' (<=3072px), or 'low' (<=1024px).",
    )
    x: int = Field(0, description="Crop left coordinate (optional, requires w and h).")
    y: int = Field(0, description="Crop top coordinate (optional, requires w and h).")
    w: int = Field(0, description="Crop width (optional, >0 to crop at native resolution before resizing).")
    h: int = Field(0, description="Crop height (optional, >0 to crop at native resolution before resizing).")
    coord_space: str = Field(
        "pixels",
        description="Coordinate space for crop box: 'pixels' or 'rel1000' (0..1000 normalized).",
    )


class _StandaloneAttachmentStore:
    """Minimal traversal-safe attachment store used only when no SessionStore is bound."""

    def __init__(self, base_dir: str) -> None:
        self.dir = base_dir
        self.attachments_dir = os.path.join(base_dir, "attachments")
        os.makedirs(self.attachments_dir, exist_ok=True)

    def save_attachment(self, data: bytes, ext: str) -> str:
        digest = hashlib.sha256(data).hexdigest()[:16]
        safe_ext = ext if ext.startswith(".") and ext[1:].isalnum() else ".png"
        fname = digest + safe_ext
        os.makedirs(self.attachments_dir, exist_ok=True)
        path = os.path.join(self.attachments_dir, fname)
        if not os.path.isfile(path):
            fd, tmp = tempfile.mkstemp(prefix=".vis_", suffix=".tmp", dir=self.attachments_dir)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                os.replace(tmp, path)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    logger.debug("Ignored exception in logicore/tools/vision.py:%d", 64, exc_info=True)
                raise
        return "attachments/" + fname

    def attachment_path(self, rel: str) -> str:
        return os.path.join(self.attachments_dir, os.path.basename(str(rel or "")))


class ViewImageTool(BaseTool):
    name = "view_image"
    description = (
        "Show an image file (png/jpg/webp/gif/bmp) inline to the model. Supports "
        "optional native-resolution cropping (x, y, w, h in 'pixels' or 'rel1000') "
        "before downsizing and detail levels ('auto', 'high', 'low')."
    )
    args_schema = ViewImageParams

    def is_read_only(self, args: Optional[Dict[str, Any]] = None) -> bool:
        return True

    def is_concurrency_safe(self, args: Optional[Dict[str, Any]] = None) -> bool:
        return True

    def is_destructive(self, args: Optional[Dict[str, Any]] = None) -> bool:
        return False

    @staticmethod
    def _normalize_ws(name: str) -> str:
        """Fold Unicode spaces and common UTF-8 mojibake spaces for filename fallback matching."""
        s = name.replace("\u00e2\u0080\u00af", " ").replace("\u202f", " ").replace("\u00a0", " ")
        return " ".join(s.split())

    def _get_store(self, ctx: Any, ws_root: Optional[str]) -> Any:
        store = getattr(ctx, "session_store", None) if ctx is not None else None
        if store is not None:
            return store
        if ws_root:
            base = os.path.join(ws_root, ".logicore_vision")
        else:
            user_dir = os.path.join(tempfile.gettempdir(), f".logicore_vision_{os.getuid() if hasattr(os, 'getuid') else 'user'}")
            os.makedirs(user_dir, mode=0o700, exist_ok=True)
            base = user_dir
        return _StandaloneAttachmentStore(base)

    def _resolve_image(self, raw_path: str, store: Any, ws_root: Optional[str]) -> tuple[Optional[str], Optional[str]]:
        """Resolve an image path safely. Returns ``(resolved_path, error_message)``."""
        raw = str(raw_path or "").strip()
        if not raw:
            return None, "Image path is required."
        if raw.replace("\\", "/").startswith("attachments/"):
            resolved = store.attachment_path(raw)
            if os.path.isfile(resolved):
                return resolved, None
            return None, f"Attachment not found: '{raw}'"

        candidate = raw
        if not os.path.isabs(candidate):
            base = ws_root or get_workspace_root() or os.getcwd()
            candidate = os.path.join(base, candidate)

        resolved = os.path.realpath(candidate)
        if not os.path.exists(resolved):
            # Fallback: tolerate Unicode/mojibake whitespace differences in the same directory.
            parent, base_name = os.path.dirname(resolved), os.path.basename(resolved)
            if parent and os.path.isdir(parent) and base_name:
                target_norm = self._normalize_ws(base_name)
                try:
                    matches = [
                        os.path.join(parent, entry)
                        for entry in os.listdir(parent)
                        if self._normalize_ws(entry) == target_norm
                    ]
                except OSError:
                    matches = []
                if len(matches) == 1 and os.path.isfile(matches[0]):
                    resolved = os.path.realpath(matches[0])

        # Enforce blocked system directories + active workspace boundary
        # (prefer request-scoped ToolContext.workspace_root over global state so
        # concurrent/sequential agents never leak workspace roots into each other).
        from .filesystem import _BLOCKED_PATHS

        for blocked in _BLOCKED_PATHS:
            try:
                blocked_real = os.path.realpath(blocked)
                if os.path.commonpath([resolved, blocked_real]) == blocked_real:
                    return None, f"Access denied: path is within system directory '{blocked}'"
            except (ValueError, OSError):
                logger.debug("Ignored exception in logicore/tools/vision.py:%d", 152, exc_info=True)

        active_root = ws_root or get_workspace_root()
        if active_root:
            ok = False
            try:
                root_real = os.path.realpath(active_root)
                ok = os.path.commonpath([resolved, root_real]) == root_real
            except (ValueError, OSError):
                ok = False
            if not ok:
                att_dir = (
                    os.path.realpath(getattr(store, "attachments_dir", ""))
                    if getattr(store, "attachments_dir", "")
                    else ""
                )
                if att_dir:
                    try:
                        if os.path.commonpath([resolved, att_dir]) == att_dir:
                            ok = True
                    except (ValueError, OSError):
                        logger.debug("Ignored exception in logicore/tools/vision.py:%d", 173, exc_info=True)
            if not ok:
                return None, f"Access denied: path '{raw_path}' is outside workspace root"

        return resolved, None

    @staticmethod
    def _short_path(resolved: str, ws_root: Optional[str]) -> str:
        if ws_root:
            try:
                root_real = os.path.realpath(ws_root)
                if os.path.commonpath([resolved, root_real]) == root_real:
                    return os.path.relpath(resolved, root_real).replace("\\", "/")
            except (ValueError, OSError):
                logger.debug("Ignored exception in logicore/tools/vision.py:%d", 187, exc_info=True)
        return os.path.basename(resolved) or resolved

    def run(
        self,
        path: str,
        detail: str = "auto",
        x: int = 0,
        y: int = 0,
        w: int = 0,
        h: int = 0,
        coord_space: str = "pixels",
    ) -> ToolResult:
        ctx = get_tool_context()
        extras = getattr(ctx, "extras", None) or {}
        vision_check = extras.get("vision_available")
        if callable(vision_check) and not vision_check():
            return ToolResult(
                success=False,
                error=(
                    "Vision input is unavailable (disabled or rejected by the active model endpoint); "
                    "pixels cannot be shown. Do not retry view_image."
                ),
            )

        ws_root = (getattr(ctx, "workspace_root", None) if ctx is not None else None) or get_workspace_root()
        store = self._get_store(ctx, ws_root)
        cfg = extras.get("cfg")

        resolved, err = self._resolve_image(path, store, ws_root)
        if err or not resolved:
            return ToolResult(success=False, error=err or f"Image not found: '{path}'")

        disp = self._short_path(resolved, ws_root)
        if not os.path.exists(resolved):
            return ToolResult(success=False, error=f"File not found: '{disp}'")
        if os.path.isdir(resolved):
            return ToolResult(success=False, error=f"'{disp}' is a directory; use list_files")

        att_dir = os.path.realpath(getattr(store, "attachments_dir", "")) if getattr(store, "attachments_dir", "") else ""
        in_attachments = False
        if att_dir:
            try:
                in_attachments = os.path.commonpath([resolved, att_dir]) == att_dir
            except (ValueError, OSError):
                in_attachments = False
        if not is_image_path(resolved) and not in_attachments:
            return ToolResult(
                success=False,
                error=f"'{disp}' is not a recognised image (png/jpg/webp/gif/bmp)",
            )

        size = os.path.getsize(resolved)
        cap = int(getattr(cfg, "max_image_bytes", 10 * 1024 * 1024) or 10 * 1024 * 1024)
        if size > cap:
            return ToolResult(
                success=False,
                error=(
                    f"Image is {size} bytes, above the {cap}-byte limit; "
                    "crop it with a region or downscale it first"
                ),
            )

        try:
            with open(resolved, "rb") as handle:
                raw = handle.read()
        except OSError as exc:
            return ToolResult(success=False, error=f"Could not read '{disp}': {exc}")

        cspace = str(coord_space or "pixels").strip().lower()
        if cspace not in ("pixels", "rel1000"):
            cspace = "pixels"

        region: Optional[Dict[str, Any]] = None
        if w and h:
            if cspace == "rel1000":
                try:
                    from PIL import Image as _PILImage, ImageOps as _PILImageOps

                    with _PILImage.open(io.BytesIO(raw)) as _im:
                        _im = _PILImageOps.exif_transpose(_im)
                        nw, nh = _im.size
                except Exception as exc:
                    return ToolResult(success=False, error=f"Could not read image dimensions for crop: {exc}")
                region = {
                    "x": max(0, min(nw - 1, int(round(x * nw / 1000.0)))),
                    "y": max(0, min(nh - 1, int(round(y * nh / 1000.0)))),
                    "w": max(1, int(round(w * nw / 1000.0))),
                    "h": max(1, int(round(h * nh / 1000.0))),
                }
            else:
                region = {"x": x, "y": y, "w": w, "h": h}

        detail_norm = str(detail or "auto").strip().lower()
        if detail_norm not in ("auto", "high", "low"):
            detail_norm = "auto"

        try:
            processed = process_image_bytes(
                raw,
                detail=detail_norm,
                region=region,
                edge_auto=int(getattr(cfg, "max_image_edge_auto", 1568) or 1568),
                edge_high=int(getattr(cfg, "max_image_edge_high", 3072) or 3072),
                jpeg_quality=int(getattr(cfg, "image_jpeg_quality", 82) or 82),
            )
        except (ValueError, RuntimeError) as exc:
            return ToolResult(success=False, error=str(exc))

        rel = store.save_attachment(processed.data, processed.ext)
        desc = make_descriptor(
            processed,
            rel_path=rel,
            source_name=os.path.basename(resolved),
            detail=detail_norm,
            region=region,
        )
        version = file_version(resolved) or ""
        region_note = (
            f" | crop {region['x']},{region['y']} {region['w']}x{region['h']}px"
            if region
            else ""
        )
        orig_w, orig_h = processed.original_width, processed.original_height
        if orig_w and orig_h and (orig_w != processed.width or orig_h != processed.height):
            dims_note = (
                f"shown {processed.width}x{processed.height} "
                f"(native {orig_w}x{orig_h}; x/y/w/h crops use native pixels)"
            )
        else:
            dims_note = f"{processed.width}x{processed.height}"
        header = (
            f"[view_image {disp} | {dims_note} | {processed.mime} | "
            f"sha {desc['sha']} | ~{desc['est_tokens']} tokens | detail {detail_norm}{region_note}]"
        )
        if processed.first_frame_only:
            header += "\n(animated image: showing first frame only)"

        meta: Dict[str, Any] = {
            "path": path_key(resolved),
            "display": disp,
            "version": version,
            "range": [1, 1],
            "image_sha": desc["sha"],
        }

        visual_mem = getattr(ctx, "visual_memory", None) if ctx is not None else None
        if visual_mem is not None:
            note = disp + (f" crop={region['x']},{region['y']} {region['w']}x{region['h']}" if region else "")
            frame = visual_mem.record_frame(
                source="view_image",
                step=int(extras.get("step") or 0),
                path=rel,
                sha=desc["sha"],
                width=processed.width,
                height=processed.height,
                note=note,
            )
            meta["frame_id"] = frame.get("frame_id", "")

        return ToolResult(
            success=True,
            content=header + "\nImage shown inline with this result.",
            meta=meta,
            images=[desc],
            capped=True,
        )
