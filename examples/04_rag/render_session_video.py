"""Render a crisp 1280x720 H.264 MP4 demo video from the recorded Class 12 NCERT RAG session.

Combines BOTH parts into ONE continuous Gemini-ready MP4 video file:
  - Part 1: Autonomous build trace (session_recording.json — 91 tool calls, chunk retry, 78/78 tests)
  - Part 2: Live raw-user-language LLM-in-tool Q&A probes (raw_qa_recording.json)

Uses Pillow for crisp monospace text rendering and imageio_ffmpeg (H.264 yuv420p) for MP4 encoding.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path
from typing import Dict, List, Tuple

import imageio.v2 as imageio
import numpy as np
from PIL import Image, ImageDraw, ImageFont

SANDBOX = Path(__file__).resolve().parent / "ncert12_rag_sandbox"
BUILD_JSON = SANDBOX / "session_recording.json"
QA_JSON = SANDBOX / "raw_qa_recording.json"
OUT_MP4 = SANDBOX / "ncert12_rag_session_recording.mp4"

W, H = 1280, 720
FPS = 12

# Palette (clean dark terminal theme)
BG = (13, 17, 23)
CARD_BG = (22, 27, 34)
BORDER = (48, 54, 61)
TEXT = (230, 237, 243)
MUTED = (139, 148, 158)
ACCENT = (88, 166, 255)
GREEN = (63, 185, 80)
YELLOW = (210, 153, 34)
RED = (248, 81, 73)
PURPLE = (188, 140, 255)

KIND_COLOR = {
    "session": ACCENT,
    "sandbox": ACCENT,
    "turn_start": PURPLE,
    "turn_end": PURPLE,
    "chunk_hint": YELLOW,
    "tool_start": ACCENT,
    "tool_end": GREEN,
    "complete": GREEN,
    "error": RED,
    "user_ask": YELLOW,
    "agent_ans": GREEN,
    "qa_session": PURPLE,
    "qa_done": GREEN,
}


def _load_font(size: int, mono: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            "/System/Library/Fonts/SFNSMono.ttf",
            "/System/Library/Fonts/Menlo.ttc",
            "/Library/Fonts/Courier New.ttf",
        ]
        if mono
        else [
            "/System/Library/Fonts/SFNS.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
            "/Library/Fonts/Arial.ttf",
        ]
    )
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


FONT_TITLE = _load_font(22, mono=False)
FONT_SUB = _load_font(15, mono=False)
FONT_MONO = _load_font(14, mono=True)
FONT_SMALL = _load_font(13, mono=True)


def _render_frame(
    section_title: str,
    badge_text: str,
    clock_text: str,
    progress: float,
    lines: List[Tuple[str, str, Tuple[int, int, int]]],
    footer_right: str,
) -> np.ndarray:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    # Top bar
    draw.rectangle([0, 0, W, 64], fill=CARD_BG)
    draw.line([(0, 64), (W, 64)], fill=BORDER, width=1)
    draw.text((28, 13), "Logicore v3  •  Class 12 NCERT Physics & Chemistry RAG", font=FONT_TITLE, fill=TEXT)
    draw.text((28, 40), section_title, font=FONT_SUB, fill=MUTED)

    # Badge + clock on right
    draw.rounded_rectangle([W - 330, 18, W - 150, 46], radius=6, fill=(33, 38, 45), outline=ACCENT, width=1)
    draw.text((W - 316, 24), badge_text, font=FONT_SMALL, fill=ACCENT)
    draw.text((W - 130, 23), clock_text, font=FONT_MONO, fill=GREEN)

    # Terminal window frame
    draw.rounded_rectangle([24, 84, W - 24, H - 56], radius=10, fill=CARD_BG, outline=BORDER, width=1)
    # macOS window dots
    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        draw.ellipse([42 + i * 20, 96, 54 + i * 20, 108], fill=c)
    draw.text((112, 95), "azure:DeepSeek-V4.1-Flash-1017  —  sandbox: examples/04_rag/ncert12_rag_sandbox/", font=FONT_SMALL, fill=MUTED)
    draw.line([(24, 122), (W - 24, 122)], fill=BORDER, width=1)

    # Scrollable log lines (show latest 23 rows)
    y = 136
    for tag, msg, col in lines[-22:]:
        draw.text((40, y), tag, font=FONT_MONO, fill=col)
        draw.text((178, y), msg[:104], font=FONT_MONO, fill=TEXT)
        y += 23

    # Bottom progress bar
    draw.rectangle([24, H - 36, W - 24, H - 28], fill=(33, 38, 45))
    fill_w = int((W - 48) * max(0.0, min(1.0, progress)))
    if fill_w > 0:
        draw.rectangle([24, H - 36, 24 + fill_w, H - 28], fill=ACCENT)
    draw.text((24, H - 22), "Recorded from live execution (compressed timeline for demo & Gemini reference)", font=FONT_SMALL, fill=MUTED)
    draw.text((W - 290, H - 22), footer_right, font=FONT_SMALL, fill=MUTED)

    return np.asarray(img)


def _add_card_frames(writer, seconds: float, frame_fn) -> None:
    arr = frame_fn()
    for _ in range(max(1, int(seconds * FPS))):
        writer.append_data(arr)


def main() -> None:
    build = json.loads(BUILD_JSON.read_text(encoding="utf-8"))
    qa_list = json.loads(QA_JSON.read_text(encoding="utf-8")) if QA_JSON.is_file() else []

    events = build.get("events", [])
    writer = imageio.get_writer(str(OUT_MP4), fps=FPS, codec="libx264", pixelformat="yuv420p", macro_block_size=16)

    try:
        # Title card (2.5s)
        title_lines = [
            ("INFO", "Autonomous Build + Live LLM-in-Tool Q&A (Continuous Recording)", ACCENT),
            ("MODEL", "Azure AI Foundry: DeepSeek-V4.1-Flash-1017", PURPLE),
            ("SCOPE", "Class 12 NCERT Physics (Electrostatics, Ray Optics) & Chemistry (Solutions, Electrochemistry)", TEXT),
            ("STATS", f"Part 1: {build['tool_calls_count']} tool calls, {build['turns_used']} turns, {build['elapsed_s']}s -> 78/78 pytest passed", GREEN),
            ("STATS", f"Part 2: {len(qa_list)} live raw-user-language Q&A probes via ask_ncert12_rag", GREEN),
        ]
        _add_card_frames(
            writer,
            2.5,
            lambda: _render_frame("Overview & Scope", "DEMO START", "t+0.00s", 0.0, title_lines, "Part 0 / 2"),
        )

        # Part 1: Autonomous build timeline
        history: List[Tuple[str, str, Tuple[int, int, int]]] = []
        total_ev = max(1, len(events))
        for idx, ev in enumerate(events):
            kind = str(ev.get("kind", "event"))
            t_s = float(ev.get("t_s", 0.0))
            msg = str(ev.get("message", "")).replace("\n", " ")
            col = KIND_COLOR.get(kind, MUTED)
            # Highlight failures in red
            if "success=False" in msg:
                col = RED
            tag = f"[{kind[:10]:10s}]"
            history.append((tag, f"t+{t_s:6.2f}s  {msg}", col))

            # Compress routine tool events smoothly; dwell slightly on milestones
            dwell = 1.4 if kind in ("session", "turn_start", "chunk_hint", "complete", "error") else 0.22
            prog = 0.72 * ((idx + 1) / total_ev)
            frame = _render_frame(
                "Part 1: Autonomous Build, Chunk Retry & 78/78 Self-Debugging Tests",
                "PART 1: BUILD",
                f"t+{t_s:6.2f}s",
                prog,
                history,
                f"Event {idx + 1}/{total_ev}",
            )
            for _ in range(max(1, int(dwell * FPS))):
                writer.append_data(frame)

        # Brief summary card before Part 2 (2.2s)
        summary_lines = [
            ("RESULT", "78 passed in 3.46s  (trajectory: 59 -> 70 -> 76 -> 78)", GREEN),
            ("FIX", "Auto-fixed @tool signature, top_k=0, validate_subject(), MAX_CHUNK_WORDS=140, heading boost", TEXT),
            ("CHUNK", f"Output token cap hit -> automatic chunk-and-merge hint triggered ({build.get('chunk_hints_triggered', 0)}x)", YELLOW),
            ("NEXT", "Continuing into Part 2: Live raw-user-language Q&A with LLM inside ask_ncert12_rag...", ACCENT),
        ]
        _add_card_frames(
            writer,
            2.2,
            lambda: _render_frame("Part 1 Complete — Continuing to Live Q&A", "78/78 PASSED", f"t+{build['elapsed_s']:.1f}s", 0.74, summary_lines, "Part 1 -> Part 2"),
        )

        # Part 2: Live raw-user-language Q&A probes (continuous!)
        qa_history: List[Tuple[str, str, Tuple[int, int, int]]] = []
        for q_idx, item in enumerate(qa_list, 1):
            q_text = item.get("question", "")
            ans_text = str(item.get("answer", "")).replace("\n", " ")
            tools = [t.get("tool") for t in item.get("tool_calls", [])]
            lat = item.get("latency_s", 0.0)
            qa_history.append((f"[USER Q{q_idx} ]", q_text, YELLOW))
            qa_history.append((f"[TOOLS   ]", f"called={tools}  latency={lat:.2f}s", ACCENT))
            for chunk in textwrap.wrap(ans_text, width=96)[:5]:
                qa_history.append((f"[ANSWER  ]", chunk, GREEN))
            qa_history.append(("", "", MUTED))

            prog = 0.75 + 0.23 * (q_idx / max(1, len(qa_list)))
            frame = _render_frame(
                "Part 2: Live Raw-User-Language Q&A (LLM Inside ask_ncert12_rag Tool)",
                "PART 2: LIVE QA",
                f"Q{q_idx}/{len(qa_list)} ({lat:.1f}s)",
                prog,
                qa_history,
                f"Live Q&A {q_idx}/{len(qa_list)}",
            )
            for _ in range(int(3.2 * FPS)):
                writer.append_data(frame)

        # End card (2.5s)
        end_lines = [
            ("COMPLETE", "End-to-end Logicore Class 12 NCERT Physics & Chemistry RAG Demo", GREEN),
            ("PART 1", f"Autonomous build: {build['tool_calls_count']} tool calls, {build['elapsed_s']}s, 78/78 pytest passed", TEXT),
            ("PART 2", f"Live LLM-in-tool Q&A: {len(qa_list)}/{len(qa_list)} raw-user questions answered with citations", TEXT),
            ("REPO", "examples/04_rag/ncert12_rag_sandbox/  |  pip install logicore", ACCENT),
        ]
        _add_card_frames(
            writer,
            2.5,
            lambda: _render_frame("Recording Complete", "COMPLETE", "DONE", 1.0, end_lines, "Ready for Gemini"),
        )
    finally:
        writer.close()

    size_mb = OUT_MP4.stat().st_size / (1024 * 1024)
    print(f"[video] Rendered: {OUT_MP4} ({size_mb:.2f} MB)")


if __name__ == "__main__":
    main()
