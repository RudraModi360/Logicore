"""Approximate, multilingual-aware token counting that self-corrects upward."""

from __future__ import annotations

import json
from typing import Any, Dict, Iterable, Optional, Tuple


class TokenCounter:
    def __init__(self, chars_per_token: float = 3.4):
        self.cpt = chars_per_token
        self.scale = 1.0
        self.image_scale = 1.0
        self._last_obs: Optional[Tuple[int, int, int]] = None
        self._img_calibrated = False

    def text(self, s: str) -> int:
        if not s:
            return 0
        indic = 0
        other_non_ascii = 0
        ascii_n = 0
        for c in s:
            code = ord(c)
            if code <= 127:
                ascii_n += 1
            elif 0x0900 <= code <= 0x0DFF:
                # Indic scripts (Devanagari, Gujarati, Bengali, Tamil, etc.) tokenize densely in BPE.
                indic += 1
            else:
                other_non_ascii += 1
        return int((ascii_n / self.cpt + other_non_ascii * 1.3 + indic * 2.2) * self.scale) + 1

    def message_breakdown(self, m: Dict[str, Any]) -> Tuple[int, int]:
        """Return ``(text_tokens, raw_image_tokens)`` for one message."""
        content = m.get("content")
        raw_img = 0
        if isinstance(content, list):
            # Wire view: text parts count as text; image parts use their
            # stored estimate (never size-of-base64, which would be absurd).
            text_n = 6
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    text_n += self.text(part["text"])
                elif isinstance(part, dict) and (part.get("type") == "image_url" or "image_url" in part):
                    raw_img += int(part.get("_est_tokens") or 765)
        else:
            text_n = self.text(str(content or "")) + 6
            # Stored history: descriptor estimates. Lifted wire views (list
            # content) already counted the same estimate via _est_tokens.
            for img in ((m.get("_meta") or {}).get("images") or []):
                if isinstance(img, dict):
                    raw_img += int(img.get("est_tokens") or 0)
        if m.get("tool_calls"):
            text_n += self.text(json.dumps(m["tool_calls"], ensure_ascii=False, default=str))
        # Reasoning echoed back must be budgeted too, or the window silently
        # overflows on thinking models.
        reasoning = m.get("reasoning_content") or m.get("reasoning")
        if isinstance(reasoning, str):
            text_n += self.text(reasoning)
        return text_n, raw_img

    def scaled_image_tokens(self, raw_image_tokens: int) -> int:
        if raw_image_tokens <= 0:
            return 0
        return max(85, int(round(raw_image_tokens * self.image_scale)))

    def message(self, m: Dict[str, Any]) -> int:
        text_n, raw_img = self.message_breakdown(m)
        return text_n + self.scaled_image_tokens(raw_img)

    def split_messages(self, messages: Iterable[Dict[str, Any]]) -> Tuple[int, int]:
        total_text = 0
        total_raw_img = 0
        for m in messages:
            t, i = self.message_breakdown(m)
            total_text += t
            total_raw_img += i
        return total_text, total_raw_img

    def calibrate(self, estimated: int, actual: Optional[int]) -> None:
        """Adjust text scale cautiously from observed prompt tokens (ignoring cache-skewed lows)."""
        if not actual or estimated < 500:
            return
        ratio = actual / estimated
        if ratio > 1.0:
            clamped = min(ratio, 4.0)
            self.scale = min(3.5, self.scale * (1 + 0.3 * (clamped - 1)))
        elif 0.70 <= ratio < 1.0 and self.scale > 1.0:
            self.scale = max(1.0, self.scale * (1 + 0.15 * (ratio - 1)))

    def calibrate_view(self, text_estimated: int, raw_image_estimated: int, actual: Optional[int]) -> None:
        """Calibrate text and image token scales separately from total prompt tokens.

        Providers like DeepSeek on Azure bill images at ~0.35-0.55x of OpenAI's
        tile heuristic; calibrating ``image_scale`` avoids premature eviction
        and compaction without letting text estimates drop below 1.0x.

        When a previous observation exists (e.g. req 1 text-only followed by
        req 2 with images), delta-pair calibration cancels out fixed system/tool
        prompt overhead so ``image_scale`` converges even when ``text_estimated``
        overestimates baseline prompt tokens.
        """
        if not actual:
            return
        prev = self._last_obs
        self._last_obs = (int(text_estimated), int(raw_image_estimated), int(actual))

        # 1. Delta-pair calibration: cancels fixed prompt/tool overhead.
        if prev is not None and raw_image_estimated >= 500:
            prev_text, prev_img, prev_actual = prev
            d_img = raw_image_estimated - prev_img
            d_text = text_estimated - prev_text
            d_actual = actual - prev_actual
            if d_img >= 500 and abs(d_text) <= d_img * 0.8 and d_actual > 0:
                implied_delta = (d_actual - d_text) / d_img
                if 0.20 <= implied_delta <= 1.60:
                    # Converge quickly downward (e.g. DeepSeek ~0.4x billing),
                    # damp upward spikes so one noisy delta cannot trigger early clears.
                    if implied_delta < self.image_scale:
                        weight = 0.8 if not self._img_calibrated else 0.4
                    else:
                        weight = 0.25
                    self.image_scale = max(
                        0.35, min(1.35, self.image_scale * (1.0 - weight) + implied_delta * weight)
                    )
                    self._img_calibrated = True
                    return

        if raw_image_estimated < 500:
            self.calibrate(text_estimated + self.scaled_image_tokens(raw_image_estimated), actual)
            return
        total_raw = text_estimated + raw_image_estimated
        if total_raw <= 0 or raw_image_estimated < total_raw * 0.25:
            self.calibrate(text_estimated + self.scaled_image_tokens(raw_image_estimated), actual)
            return
        implied = (actual - text_estimated) / raw_image_estimated
        if 0.25 <= implied <= 1.60:
            weight = 0.4 if implied < self.image_scale else 0.25
            self.image_scale = max(0.35, min(1.35, self.image_scale * (1.0 - weight) + implied * weight))
            self._img_calibrated = True
        elif implied > 2.5:
            self.calibrate(text_estimated + self.scaled_image_tokens(raw_image_estimated), actual)
