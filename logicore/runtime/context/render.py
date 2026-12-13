"""Context v2 render: logical view, contract validation, provider adapters."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from logicore.runtime.context.capabilities import ProviderCapabilities
from logicore.runtime.context.policy import ContextV2Policy, RenderPolicy


class ContextContractError(ValueError):
    """Raised when a rendered view violates the context contract."""


def _clip(text: Any, max_chars: Optional[int]) -> str:
    value = str(text or "")
    if max_chars is None or max_chars <= 0:
        return value
    return value[: int(max_chars)]


def stable_memory_text(ledger: Any, policy: ContextV2Policy) -> str:
    """Stable memory = summary + pinned facts + notes, in that order."""
    rp = policy.render if policy is not None else RenderPolicy()
    sections: List[str] = []
    if ledger is not None and ledger.summary:
        sections.append(_clip(ledger.summary, ledger.max_summary_chars if hasattr(ledger, "max_summary_chars") else None))
    if ledger is not None:
        for fact in ledger.facts or []:
            if fact.pinned:
                sections.append(_clip(f"{fact.kind}: {fact.text}", ledger.max_fact_chars if hasattr(ledger, "max_fact_chars") else None))
        for key, value in (ledger.notes or {}).items():
            sections.append(_clip(f"[{key}] {value}", ledger.max_notes_chars if hasattr(ledger, "max_notes_chars") else None))
    return "\n\n".join(sections)


def volatile_tail_sections(
    ledger: Any,
    policy: ContextV2Policy,
    instructions: Optional[List[Dict[str, Any]]] = None,
    ephemeral: Optional[str] = None,
) -> List[str]:
    """Volatile tail sections: plan, files, saved, urls, instructions, ephemeral."""
    rp = policy.render if policy is not None else RenderPolicy()
    sections: List[str] = []
    if ledger is not None and ledger.plan:
        sections.append(_clip(ledger.plan, policy.ledger.plan_max_chars if policy is not None else None))
    if ledger is not None:
        for path, record in (ledger.files or {}).items():
            if not path:
                continue
            line = f"{path}: {record.get('display') or record.get('version') or ''}"
            sections.append(_clip(line, policy.ledger.file_line_chars if policy is not None else None))
        for saved in ledger.saved or []:
            if saved.get("path"):
                sections.append(_clip(f"saved:{saved.get('path')}:{saved.get('description') or ''}", policy.ledger.saved_in_tail_chars if hasattr(policy.ledger, 'saved_in_tail_chars') else None))
        for url, title in (ledger.urls or {}).items():
            sections.append(_clip(f"{url} {title}", policy.ledger.max_urls * 40 if policy is not None else None))
    if instructions:
        for instruction in instructions:
            if instruction.get("text"):
                sections.append(str(instruction["text"]))
    if ephemeral:
        sections.append(str(ephemeral))
    return sections


def _clean(message: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in (message or {}).items() if k != "ctx"}
    if out.get("role") == "tool":
        out = {**out, "name": out.get("tool") or out.get("name")}
        out.pop("tool", None)
    return out


def _messages_of(store: Any) -> List[Dict[str, Any]]:
    getter = getattr(store, "transcript", None)
    if callable(getter):
        return [m for m in (getter() or []) if isinstance(m, dict)]
    units = getattr(store, "units", None)
    out: List[Dict[str, Any]] = []
    if callable(units):
        for unit in units() or []:
            messages = getattr(store, "_unit_messages", None)
            bucket = messages.get(unit.id, []) if messages is not None else []
            for message in bucket:
                out.append(_clean(message))
    return out


def build_view(
    store: Any,
    ledger: Any,
    policy: ContextV2Policy,
    ephemeral: Optional[str] = None,
    instructions: Optional[List[Dict[str, Any]]] = None,
    system_prompt: str = "",
    source_messages: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Build the logical provider view: one system message + legal body + tail."""
    rp = policy.render if policy is not None else RenderPolicy()
    system_text = str(system_prompt or "")
    memory = stable_memory_text(ledger, policy)
    if memory:
        system_text = f"{system_text}\n\n{memory}" if system_text else memory
    system_text = _clip(system_text, rp.working_state_max_chars)

    messages: List[Dict[str, Any]] = []
    if rp.one_system_message:
        messages.append({"role": "system", "content": system_text})

    source = list(source_messages) if source_messages is not None else _messages_of(store)
    body = [_clean(m) for m in source if str((m or {}).get("role") or "") not in ("system",)]
    if rp.ensure_first_user and body and str(body[0].get("role") or "") != "user":
        body.insert(0, {"role": "user", "content": rp.first_user_prefix + (ledger.current_request if ledger is not None else "")})

    tail_sections = volatile_tail_sections(ledger, policy, instructions=instructions, ephemeral=ephemeral)
    if tail_sections:
        separator = str(getattr(getattr(policy, "ledger", None), "tail_separator", "\n\n") or "\n\n")
        text = separator.join(tail_sections)
        if rp.tail_mode == "merge" and body and str(body[-1].get("role") or "") == rp.tail_role:
            body[-1] = {**body[-1], "content": f"{body[-1].get('content') or ''}{separator}{text}"}
        else:
            body.append({"role": rp.tail_role, "content": text})

    if not rp.one_system_message:
        # multi-system mode: append additional system messages after the first user-legal body
        pass
    messages.extend(body)
    return messages


def validate_view(view: List[Dict[str, Any]], policy: Optional[ContextV2Policy] = None) -> None:
    """Assert the rendered view satisfies the context contract."""
    rp = policy.render if policy is not None else RenderPolicy()
    system_messages = [m for m in view or [] if str((m or {}).get("role") or "") == "system"]
    if rp.one_system_message and len(system_messages) != 1:
        raise ContextContractError(f"expected exactly one system message, got {len(system_messages)}")
    for message in view or []:
        if not isinstance(message, dict):
            raise ContextContractError("view entries must be dicts")
        if "ctx" in message or "full" in message:
            raise ContextContractError("view must not carry private ctx/full keys")
    if rp.ensure_first_user and view and str(view[0].get("role") or "") == "system":
        rest = [m for m in view if str(m.get("role") or "") != "system"]
        if rest and str(rest[0].get("role") or "") != "user":
            raise ContextContractError("first body message must be user")


def _strip_ctx(view: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{k: v for k, v in (m or {}).items() if k != "ctx"} for m in view or []]


def _adapter_openai_chat(caps: ProviderCapabilities, policy: ContextV2Policy):
    def adapt(view: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for message in _strip_ctx(view):
            if str(message.get("content") or "") == "" and caps.drop_empty_content:
                continue
            out.append(message)
        return out
    return adapt


def _adapter_openai_responses(caps: ProviderCapabilities, policy: ContextV2Policy):
    def adapt(view: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        developer_role = str(caps.developer_role or "developer")
        for message in _strip_ctx(view):
            if str(message.get("role") or "") == "system":
                out.append({"role": developer_role, "content": str(message.get("content") or "")})
            else:
                out.append(dict(message))
        return out
    return adapt


def _adapter_gemini(caps: ProviderCapabilities, policy: ContextV2Policy):
    def adapt(view: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        clean = _strip_ctx(view)
        systems = [m for m in clean if str(m.get("role") or "") == "system"]
        rest = [m for m in clean if str(m.get("role") or "") != "system"]
        if not systems:
            out = []
            for m in rest:
                mapped = dict(m)
                if mapped.get("role") == "assistant":
                    mapped["role"] = "model"
                if mapped.get("role") == "tool":
                    mapped["role"] = "user"
                out.append(mapped)
            return out
        system_instruction = str(systems[0].get("content") or "")
        if len(systems) > 1:
            strict = bool(getattr(getattr(policy, "provider", None), "strict_single_system", False)) or bool(caps.supports_multiple_system)
            if not strict:
                system_instruction = "\n\n".join([system_instruction] + [str(s.get("content") or "") for s in systems[1:]])
            else:
                raise ContextContractError("gemini requires a single system message")
        out: List[Dict[str, Any]] = [{"role": "user", "parts": [{"text": system_instruction}]}]
        for m in rest:
            mapped = dict(m)
            if mapped.get("role") == "assistant":
                mapped["role"] = "model"
            if mapped.get("role") == "tool":
                mapped["role"] = "user"
            out.append(mapped)
        return out
    return adapt


def _adapter_ollama(caps: ProviderCapabilities, policy: ContextV2Policy):
    def adapt(view: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for m in _strip_ctx(view):
            if str(m.get("content") or "") == "" and caps.drop_empty_content:
                continue
            out.append(m)
        return out
    return adapt


def _adapter_anthropic(caps: ProviderCapabilities, policy: ContextV2Policy):
    def adapt(view: List[Dict[str, Any]]) -> Dict[str, Any]:
        clean = _strip_ctx(view)
        systems = [m for m in clean if str(m.get("role") or "") == "system"]
        messages = [m for m in clean if str(m.get("role") or "") != "system"]
        system_content = "\n\n".join(str(s.get("content") or "") for s in systems)
        out_messages = []
        for m in messages:
            mapped = dict(m)
            if mapped.get("role") == "assistant":
                mapped["role"] = "assistant"
            if mapped.get("role") == "tool":
                mapped["role"] = "user"
            out_messages.append(mapped)
        return {"system": system_content, "messages": out_messages}
    return adapt


def _adapter_custom(caps: ProviderCapabilities, policy: ContextV2Policy):
    def adapt(view: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for m in _strip_ctx(view):
            if str(m.get("content") or "") == "" and caps.drop_empty_content:
                continue
            out.append(m)
        return out
    return adapt


ADAPTER_FACTORIES = {
    "openai": _adapter_openai_chat,
    "openai_chat": _adapter_openai_chat,
    "openai_responses": _adapter_openai_responses,
    "gemini": _adapter_gemini,
    "ollama": _adapter_ollama,
    "anthropic": _adapter_anthropic,
    "custom": _adapter_custom,
}


def build_provider_adapter(
    provider_kind: str,
    capabilities: Optional[ProviderCapabilities] = None,
    policy: Optional[ContextV2Policy] = None,
):
    """Return a provider-shaped adapter function for the given provider kind."""
    kind = str(provider_kind or "openai").lower()
    caps = capabilities or ProviderCapabilities(kind=kind)
    factory = ADAPTER_FACTORIES.get(kind, ADAPTER_FACTORIES["custom"])
    return factory(caps, policy or ContextV2Policy())
