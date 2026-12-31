import asyncio
import base64
import binascii
import http.client
import ipaddress
import logging
import mimetypes
import os
import re
import socket
import stat
from typing import List, Dict, Any, Tuple, Optional
from urllib.parse import urljoin, urlsplit

logger = logging.getLogger(__name__)

# Hard byte ceiling for downloaded/read media (S-05). Overridable via
# LOGICORE_MAX_MEDIA_BYTES (read at call time so tests/operators can tune).
MAX_MEDIA_BYTES_DEFAULT = 25 * 1024 * 1024  # 25 MiB
_MAX_MEDIA_REDIRECTS = 5


def _max_media_bytes() -> int:
    raw = os.environ.get("LOGICORE_MAX_MEDIA_BYTES", "")
    try:
        value = int(raw)
        if value > 0:
            return value
    except (TypeError, ValueError):
        logger.debug("Ignored exception in logicore/providers/utils.py:%d", 30, exc_info=True)
    return MAX_MEDIA_BYTES_DEFAULT


def _validate_http_url(url: str) -> Tuple[bool, str]:
    """SSRF validation via the shared web-tool validator (fail-closed)."""
    try:
        from logicore.tools.web import _validate_url_safety

        return _validate_url_safety(url)
    except Exception as exc:  # validator unavailable -> fail closed
        return False, f"URL safety validation unavailable: {exc}"


# ─────────────────────────────────────────────────────────────────────────────
# OpenAI-compatible endpoint handling
#
# Many inference servers (llama.cpp, vLLM, LM Studio, NIM, …) expose an
# OpenAI-compatible API but reject request fields the official OpenAI API
# accepts (`stream_options`, `tool_choice`, newer `max_completion_tokens`, …)
# with a 400. The helpers below let callers declare what their endpoint
# actually supports; the gateway then only sends declared fields and, for
# undeclared endpoints, retries once without the rejected field instead of
# failing the turn. Nothing here guesses beyond the official OpenAI/Groq
# first-party endpoints.
# ─────────────────────────────────────────────────────────────────────────────

OPENAI_CAPABILITY_KEYS = (
    "supports_stream_options",
    "supports_tool_choice",
    "supports_responses_api",
    "supports_keep_alive",
    "supports_vision",
    "max_tokens_param",
)


def normalize_openai_base_url(endpoint: Optional[str]) -> Optional[str]:
    """Normalize an OpenAI-compatible base URL for SDK ``base_url=`` use.

    Strips trailing slashes and a trailing ``/chat/completions`` (or
    ``/responses``) path people commonly paste from server docs — the SDK
    appends the operation path itself, so leaving it produces a doubled
    ``/chat/completions/chat/completions`` request that 404s.
    """
    if not endpoint:
        return endpoint
    url = str(endpoint).strip().rstrip("/")
    for suffix in ("/chat/completions", "/responses"):
        if url.lower().endswith(suffix):
            url = url[: -len(suffix)].rstrip("/")
            break
    return url


def is_official_openai_endpoint(endpoint: Optional[str]) -> bool:
    return not endpoint or "api.openai.com" in str(endpoint).lower()


def is_official_groq_endpoint(endpoint: Optional[str]) -> bool:
    return not endpoint or "api.groq.com" in str(endpoint).lower()


def extract_openai_capabilities(
    kwargs: Optional[Dict[str, Any]],
    model_config: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Split capability declarations out of provider kwargs/model_config.

    Recognized keys (see ``OPENAI_CAPABILITY_KEYS``) may be passed either as
    provider constructor kwargs or inside ``model_config``; they are popped
    so they are never forwarded into SDK client constructors (which would
    reject unknown arguments). Returns ``(capabilities, remaining_kwargs)``.
    The caller's ``model_config`` dict is not mutated.
    """
    caps: Dict[str, Any] = {}
    remaining: Dict[str, Any] = dict(kwargs or {})
    if model_config:
        for key in OPENAI_CAPABILITY_KEYS:
            if key in model_config and key not in caps:
                caps[key] = model_config[key]
    for key in OPENAI_CAPABILITY_KEYS:
        if key in remaining:
            caps[key] = remaining.pop(key)
    return caps, remaining

def extract_content(
    message_content: Any, workspace_root: Optional[str] = None
) -> Tuple[str, List[Dict[str, Any]]]:
    """
    Extracts text and media (images/audio) from a message content.
    Returns (text_content, list_of_media_info).
    
    media_info structure:
    {
        "url": str, # Original URL/Data URI
        "mime_type": str (optional),
        "data": bytes (optional)
    }
    """
    if isinstance(message_content, str):
        return message_content, []
    
    if isinstance(message_content, list):
        text_parts = []
        images = []
        for part in message_content:
            if isinstance(part, dict):
                part_type = part.get("type")
                if part_type == "text":
                    text_parts.append(part.get("text", ""))
                elif part_type in ("image_url", "media_url", "audio_url"):
                    # Handle both {"url": "..."} and "..."
                    val = part.get(part_type)
                    url = val.get("url") if isinstance(val, dict) else val
                    if url:
                        mime_type, data = parse_media_url(url, workspace_root=workspace_root)
                        if data is not None:
                            images.append({"url": url, "mime_type": mime_type, "data": data})
                elif part_type in ("image", "media", "audio"):
                    b64_data = part.get("data")
                    if b64_data:
                        try:
                            if isinstance(b64_data, str) and b64_data.startswith('data:'):
                                mime_type, raw_data = parse_media_url(
                                    b64_data, workspace_root=workspace_root
                                )
                            else:
                                mime_type = part.get("mime_type", "image/png")
                                if len(b64_data) > 4 * ((_max_media_bytes() + 2) // 3):
                                    continue
                                raw_data = base64.b64decode(b64_data, validate=True)
                                if len(raw_data) > _max_media_bytes():
                                    continue
                            
                            if raw_data is not None:
                                images.append({
                                "url": None,
                                "mime_type": mime_type,
                                "data": raw_data
                                })
                        except Exception:
                            logger.debug("Ignored exception in logicore/providers/utils.py:%d", 172, exc_info=True)
        return " ".join(text_parts), images
        
    return "", []

def parse_media_url(
    url: str,
    workspace_root: Optional[str] = None,
) -> Tuple[Optional[str], Optional[bytes]]:
    """
    Parses a data URL, downloads a remote URL (image, audio, video), or
    reads a local file. Returns (mime_type, media_bytes); (None, None) on
    any rejection/failure (fail-closed, logged via logger.warning).

    Hardening (S-05): HTTP(S) URLs are SSRF-validated before every request
    and every redirect hop (max 5, redirects never auto-followed), private/
    loopback/link-local/metadata targets and non-HTTP(S) schemes are
    blocked, and downloads are size-capped (``MAX_MEDIA_BYTES_DEFAULT``,
    overridable via ``LOGICORE_MAX_MEDIA_BYTES``) with streaming reads.
    Local files are size-capped and, when a workspace root is active
    (explicit param or ToolContext), opened beneath it without following
    symlinks (symlink/traversal escapes rejected).
    """
    if not isinstance(url, str):
        return None, None

    max_bytes = _max_media_bytes()

    # Check for data URI scheme
    match = re.fullmatch(r"data:((?:image|audio|video)/[a-zA-Z0-9+.-]+);base64,(.*)", url, re.DOTALL)
    if match:
        mime_type = match.group(1)
        b64_data = match.group(2).strip()
        if len(b64_data) > 4 * ((max_bytes + 2) // 3):
            return None, None
        try:
            decoded = base64.b64decode(b64_data, validate=True)
        except (ValueError, binascii.Error):
            return None, None
        if len(decoded) > max_bytes:
            logger.warning(
                "[media] rejecting data URI: decoded size %d exceeds cap %d",
                len(decoded), max_bytes,
            )
            return None, None
        return mime_type, decoded

    # Check for remote URL
    if url.lower().startswith(("http://", "https://")):
        return _download_pinned_media(url, max_bytes)

    try:
        if urlsplit(url).scheme and not (os.name == "nt" and os.path.splitdrive(url)[0]):
            return None, None
    except ValueError:
        return None, None

    # Local file path (confined + size-capped when a workspace is active)
    return _read_local_media_file(url, workspace_root, max_bytes)


def _download_pinned_media(url: str, max_bytes: int) -> Tuple[Optional[str], Optional[bytes]]:
    """Resolve and validate every address, then connect to a validated IP.

    TLS still verifies the original hostname. No proxy or second DNS lookup can
    redirect the connection to an internal host after validation.
    """
    from logicore.tools.web import _is_disallowed_ip

    current = url
    try:
        for _ in range(_MAX_MEDIA_REDIRECTS + 1):
            valid, reason = _validate_http_url(current)
            if not valid:
                logger.warning("[media] URL rejected: %s", reason)
                return None, None
            parsed = urlsplit(current)
            if parsed.username is not None or parsed.password is not None:
                return None, None
            host = parsed.hostname
            port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
            addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            if not addresses or any(
                not ipaddress.ip_address(a[4][0]).is_global
                or _is_disallowed_ip(ipaddress.ip_address(a[4][0])) for a in addresses
            ):
                return None, None
            address = addresses[0][4][0]
            conn_type = http.client.HTTPSConnection if parsed.scheme.lower() == "https" else http.client.HTTPConnection
            conn = conn_type(host, port, timeout=20)
            conn._create_connection = lambda _address, timeout, source_address: socket.create_connection(
                (address, port), timeout, source_address
            )
            try:
                target = parsed.path or "/"
                if parsed.query:
                    target += "?" + parsed.query
                conn.request("GET", target, headers={"Accept-Encoding": "identity"})
                response = conn.getresponse()
                if response.status in (301, 302, 303, 307, 308):
                    location = response.getheader("Location")
                    if not location:
                        return None, None
                    current = urljoin(current, location)
                    continue
                if not 200 <= response.status < 300:
                    return None, None
                if response.getheader("Content-Encoding", "identity").lower() not in ("", "identity"):
                    return None, None
                length = response.getheader("Content-Length")
                if length is not None and (not length.isdigit() or int(length) > max_bytes):
                    return None, None
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    return None, None
                mime = (response.getheader("Content-Type") or "").split(";", 1)[0].strip() or None
                return mime, body
            finally:
                conn.close()
    except Exception as exc:
        logger.warning("[media] error downloading media: %s", exc)
    return None, None


def _active_workspace_root(explicit: Optional[str]) -> Optional[str]:
    if explicit:
        return explicit
    try:
        from logicore.tools.base import get_tool_context

        ctx = get_tool_context()
        if ctx is not None:
            return getattr(ctx, "workspace_root", None)
    except Exception:
        logger.debug("Ignored exception in logicore/providers/utils.py:%d", 306, exc_info=True)
    return None


def _read_local_media_file(
    url: str, workspace_root: Optional[str], max_bytes: int
) -> Tuple[Optional[str], Optional[bytes]]:
    try:
        root = _active_workspace_root(workspace_root)
        if root:
            root_real = os.path.realpath(root)
            resolved = os.path.abspath(os.path.join(root_real, url))
            if os.path.commonpath((root_real, resolved)) != root_real:
                return None, None
            if not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd:
                return None, None
            parts = os.path.relpath(resolved, root_real).split(os.sep)
            directory = os.open(root_real, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                for part in parts[:-1]:
                    next_dir = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                    os.close(directory)
                    directory = next_dir
                fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            finally:
                os.close(directory)
        else:
            resolved = os.path.abspath(url)
            fd = os.open(resolved, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        mime_type, _ = mimetypes.guess_type(resolved)
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
                return None, None
            data = f.read(max_bytes + 1)
        if len(data) > max_bytes:
            logger.warning("[media] rejecting local file %r: exceeded cap while reading", url)
            return None, None
        return mime_type or "application/octet-stream", data
    except Exception as e:
        logger.warning("[media] error reading local file %s: %s", url, e)
        return None, None


async def aparse_media_url(
    url: str,
    workspace_root: Optional[str] = None,
) -> Tuple[Optional[str], Optional[bytes]]:
    """Async ``parse_media_url``: the blocking download/read runs in a worker
    thread so remote media fetches never block the asyncio event loop."""
    return await asyncio.to_thread(parse_media_url, url, workspace_root)


async def aextract_content(
    message_content: Any, workspace_root: Optional[str] = None
) -> Tuple[str, List[Dict[str, Any]]]:
    """Async ``extract_content``: offloaded via ``asyncio.to_thread``."""
    return await asyncio.to_thread(extract_content, message_content, workspace_root)


def simplify_tool_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    """
    Simplifies a complex JSON schema (e.g. from Pydantic v2) for models that 
    have limited support for JSON Schema features like anyOf, oneOf, or $ref.
    Specifically targets Ollama's tool calling requirements.
    """
    if "function" not in schema:
        return schema
    
    new_schema = schema.copy()
    new_func = new_schema["function"].copy()
    
    if "parameters" in new_func:
        params = new_func["parameters"].copy()
        if "properties" in params:
            new_properties = {}
            for param_name, param_info in params["properties"].items():
                new_info = _simplify_property(param_info)
                new_properties[param_name] = new_info
            params["properties"] = new_properties
        
        # Remove top-level things Ollama might not like
        params.pop("title", None)
        params.pop("description", None) # Task already has description in function level
        
        new_func["parameters"] = params
    
    new_schema["function"] = new_func
    return new_schema

def _simplify_property(info: Dict[str, Any]) -> Dict[str, Any]:
    """Helper to simplify a single property's schema."""
    if not isinstance(info, dict):
        return info
    
    result = info.copy()
    
    # Handle anyOf/oneOf (usually from Optional or Union)
    if "anyOf" in result or "oneOf" in result:
        options = result.get("anyOf") or result.get("oneOf")
        # Find the first non-null type
        non_null_options = [opt for opt in options if isinstance(opt, dict) and opt.get("type") != "null"]
        if non_null_options:
            base_option = non_null_options[0].copy()
            # Merge common fields (description, title) from the top level into the branch if they were there
            for key in ["description", "title", "default"]:
                if key in result and key not in base_option:
                    base_option[key] = result[key]
            result = base_option
        else:
            # Fallback to the first option if all are null? Should not happen.
            result = options[0].copy()
    
    # Remove complex validators that might confuse simple parsers
    # but keep basic types
    result.pop("title", None)
    
    # Ensure type is present and is a string (not a list)
    if "type" in result and isinstance(result["type"], list):
        # If it's a list, take the first non-null type
        types = [t for t in result["type"] if t != "null"]
        if types:
            result["type"] = types[0]
        else:
            result["type"] = result["type"][0]

    # Recursive simplification for nested objects
    if result.get("type") == "object" and "properties" in result:
        new_props = {}
        for k, v in result["properties"].items():
            new_props[k] = _simplify_property(v)
        result["properties"] = new_props
    
    # Recursive for arrays
    if result.get("type") == "array" and "items" in result:
        result["items"] = _simplify_property(result["items"])

    return result
