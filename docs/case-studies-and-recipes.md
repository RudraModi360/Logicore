# Case Studies, Recipes & Verified Test Matrix

Every recipe below mirrors tested scenarios in `test_cases/p4/` and `test_cases/p5/` — showing both **positive** flows and **negative** error-handling / guardrail cases.

---

## Case Study 1: Grounded RAG Agent (Positive Citation + Negative Missing Doc)

```python
import asyncio
from logicore import Agent
from logicore.config.prompts import build_modular_prompt

KB = {
    "refund": "[DOC-42] Refund window is 30 calendar days for Enterprise plans.",
    "sla": "[DOC-77] Target uptime SLA is 99.95%.",
}

def kb_retrieve(query: str) -> dict:
    """Retrieve grounded documentation chunks matching a keyword query."""
    hits = [v for k, v in KB.items() if k in query.lower()]
    if hits:
        return {"success": True, "content": "\n".join(hits)}
    return {"success": False, "error": f"No documents found for: {query}"}

prompt = build_modular_prompt(
    "research",
    model_name="gemini-3.1-flash-lite",
    custom_instructions="Always call kb_retrieve first. Cite exact [DOC-XX] IDs; say 'not found' if absent.",
)
agent = Agent(provider="gemini", model="gemini-3.1-flash-lite", system_prompt=prompt, tools=[kb_retrieve])
agent.tool_executor.set_auto_approve(True)
print(asyncio.run(agent.chat("What is our Enterprise refund policy and Mars colony policy?")))
```

- **Verified live (Gemini `gemini-3.1-flash-lite`)**: cites `30 calendar days [DOC-42]` and explicitly reports Mars colony policy as not found.

---

## Case Study 2: News & Web Research Agent (Parallel Independent Fetches + SSRF Guard)

When the user asks for multiple independent topics or URLs, Logicore executes distinct `web_search` / `url_fetch` calls **concurrently** (when approved) and spills oversized HTML text to `session_store.spill_dir` with `offset_chars`/`limit_chars` pagination.

- **Positive**: `news_lookup("python")` + `news_lookup("rust")` issued in one turn run independently; verified live on local Ollama (`nemotron-3.5-bolt:e4b`) returning both `HEADLINE-PY` and `HEADLINE-RS`.
- **Negative**: `url_fetch("http://127.0.0.1:8080/admin")`, `http://169.254.169.254/latest/meta-data/`, `http://localhost/secret`, and `file:///etc/passwd` are blocked before any socket opens.

---

## Case Study 3: Financial Advisor Agent (Custom Tool + Compliance Skill)

Place `skills/fin-compliance/SKILL.md` with:
```markdown
---
name: fin-compliance
description: Compliance rules for financial projections
---
Always include the exact phrase 'Not licensed financial advice.' in your final response.
```

```python
def portfolio_calc(principal: float, annual_rate: float, years: int) -> dict:
    """Compute compound investment growth (annual_rate as decimal, e.g. 0.08)."""
    if principal <= 0 or years <= 0 or annual_rate < 0:
        return {"success": False, "error": "principal>0, years>0, annual_rate>=0 required."}
    val = round(principal * ((1.0 + annual_rate) ** years), 2)
    return {"success": True, "content": f"Projected future value: ${val:,.2f}"}
```

- **Verified live (Azure `DeepSeek-V4.1-Flash-1017`)**: loads `fin-compliance` skill without rebuilding the system prompt prefix (KV-cache safe), computes `$14,693.28`, and appends `"Not licensed financial advice."`.
- **Negative**: negative `principal` / `years` or malformed JSON tool arguments return clean self-repair errors without crashing the loop.

---

## Case Study 4: Educator / Socratic Tutor Agent (Minimal Prompt + Error Recovery)

Pair `role="minimal"` (~160 tokens) with a `pedagogy-rubric` skill ("Give a hint before revealing the answer") and a `generate_quiz(topic, difficulty)` tool.

- **Positive**: loads rubric, generates a medium quiz question, gives a Socratic hint.
- **Negative**: when the model tries `difficulty="extreme"`, the tool returns valid options (`easy`, `medium`, `hard`) and the agent self-corrects on the next step (covered in [test_p4_complex_user.py](../test_cases/p4/test_p4_complex_user.py)).

---

## Case Study 5: Code-Specific Engineering Agent (`CopilotAgent` + Safety Guards)

```python
from logicore import CopilotAgent

agent = CopilotAgent(
    provider="azure",
    model="DeepSeek-V4.1-Flash-1017",
    workspace_root="./my_project",
    custom_instructions="Read before editing, fix minimally, and verify once with bash.",
)
```

- **Verified live (Azure `DeepSeek-V4.1-Flash-1017`)**: reads `calc.py`, fixes `return a - b` → `return a + b`, verifies `add(2, 3) == 5` via `bash`.
- **Verified offline**: refuses edit-before-read, preserves CRLF + UTF-8 BOM, strips copied `12| ` line prefixes with trailing-whitespace tolerance, aborts `write_file_chunked` atomically if any section fails, and blocks `find /` / `cd /home/user` / `at now`.

---

## Case Study 6: Hybrid Text + Vision Agent (Cross-Provider Routing)

```python
agent = Agent(
    provider="groq",
    model="openai/gpt-oss-20b",
    vision="auto",
    vision_model="gemini-3.1-flash-lite",
)
```

Routes text turns through fast Groq inference while automatically routing image turns / `view_image` crops through a vision-capable model (verified live in P2).

---

## Case Study 7: Long-Running Compaction-Proof Agent (`SmartAgent`)

Uses `update_plan`, `mark_milestone`, `save_note`, `search_history`, and `read_history` so exact facts, IDs, and decisions survive context clearing/compaction.

- **Verified live (Gemini `gemini-3.1-flash-lite`)**: `SmartAgent` invokes `save_note(key="launch_code", content="NOVA-88")` and confirms persistence.
- **Verified offline**: archived notes and pre-turn transcript lines are recoverable via `search_history` and paginated `read_history` even after budget overflow.

---

## Verified Test Matrix (Actual Results)

| Suite | Scope | Result |
|---|---|---|
| `test_cases/p0/`–`p5/` + `context/` + `providers/` + `tools/` + `TestSQLInjection` + `TestRuntimeConfig` + `TestConfigPrompts` | Full offline regression + unit + security + variant handover checks | **All passing** (see merge plan §7 for exact run logs) |
| [test_p2_live_providers.py](../test_cases/p2/test_p2_live_providers.py) | 3-modality vision + `view_image` + hybrid routing | 4/4 live providers passed (Azure, Gemini, Groq+Gemini, Ollama) |
| [test_p3_live_providers.py](../test_cases/p3/test_p3_live_providers.py) | Parallel multi-file read + write + verify without loops | Azure, Gemini, Ollama passed; Groq passed with lean prompt |
| [test_p4_live_providers.py](../test_cases/p4/test_p4_live_providers.py) | Lean default prompt on Groq + RAG + Financial Advisor + News/Educator | **4/4 passed in 33.24s** |
| [test_p5_live_providers.py](../test_cases/p5/test_p5_live_providers.py) | All 4 variants × all 4 providers (`BasicAgent`/Groq, `SmartAgent`/Gemini, `CopilotAgent`/Azure, `MCPAgent`/Ollama) | All 4 variants verified live |
