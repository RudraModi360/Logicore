"""Strategy 0: guarantee every assistant tool call has exactly one result."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional


class RepairStrategy:
    def __init__(self, emit: Callable[..., None]):
        self.emit = emit

    def apply(self, history: List[Dict[str, Any]], note: str = "") -> Optional[List[Dict[str, Any]]]:
        """Returns a replacement history when something was fixed, otherwise None."""
        fixed: List[Dict[str, Any]] = []
        changed = 0
        h, i = history, 0
        while i < len(h):
            m = h[i]
            if m["role"] == "tool":
                changed += 1
                i += 1
                continue
            if m["role"] == "assistant" and m.get("tool_calls"):
                calls = m["tool_calls"]
                n = len(calls)
                raw_results, j = [], i + 1
                while j < len(h) and h[j]["role"] == "tool" and len(raw_results) < n:
                    raw_results.append(h[j])
                    j += 1
                by_id: Dict[str, Dict[str, Any]] = {}
                unkeyed: List[Dict[str, Any]] = []
                for res in raw_results:
                    rid = res.get("tool_call_id") or (res.get("_meta") or {}).get("tool_call_id")
                    if rid and rid not in by_id:
                        by_id[str(rid)] = res
                    else:
                        unkeyed.append(res)
                fixed.append(m)
                aligned: List[Dict[str, Any]] = []
                for call in calls:
                    cid = call.get("id")
                    if cid and str(cid) in by_id:
                        aligned.append(by_id.pop(str(cid)))
                    elif unkeyed:
                        aligned.append(unkeyed.pop(0))
                    elif by_id:
                        _, fallback = by_id.popitem()
                        aligned.append(fallback)
                    else:
                        name = call["function"]["name"]
                        stub_meta: Dict[str, Any] = {"tool": name, "stubbed": True}
                        if cid:
                            stub_meta["tool_call_id"] = cid
                        aligned.append({"role": "tool", "tool_name": name, "_meta": stub_meta,
                                        "content": f"[no result: this call did not finish ({note or 'interrupted'})]"})
                        changed += 1
                if len(aligned) == len(raw_results) and any(a is not b for a, b in zip(aligned, raw_results)):
                    changed += 1
                fixed.extend(aligned)
                i = j
                continue
            if m["role"] == "assistant" and not (m.get("content") or "").strip():
                changed += 1
                i += 1
                continue
            fixed.append(m)
            i += 1
        if changed:
            self.emit("repair", "fixed_history", changes=changed, note=note)
            return fixed
        return None
