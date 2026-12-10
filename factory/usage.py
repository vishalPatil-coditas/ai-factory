"""Shared helpers for token accounting and rate-limit detection (used by the reporter, evals and coders)."""

import re

_AIDER_TOKENS = re.compile(r"Tokens:\s*([\d.,]+k?)\s+sent,\s*([\d.,]+k?)\s+received", re.IGNORECASE)
RATE_LIMITED = re.compile(r"\b429\b|rate[ _-]?limit", re.IGNORECASE)


def is_rate_limited(text: str) -> bool:
    """True for a standalone 429 status or a 'rate limit' message ('14290 ms' does not count)."""
    return bool(RATE_LIMITED.search(text))


def _number(text: str) -> float:
    text = text.replace(",", "")
    return float(text[:-1]) * 1000 if text.lower().endswith("k") else float(text)


def parse_aider_tokens_split(text: str) -> tuple[int, int]:
    """(sent, received) summed over every 'Tokens: N sent, M received' line; N and M may carry a 'k' suffix."""
    pairs = _AIDER_TOKENS.findall(text)
    return round(sum(_number(s) for s, _ in pairs)), round(sum(_number(r) for _, r in pairs))


def parse_aider_tokens(text: str) -> int:
    """Total tokens (sent + received) over every Aider 'Tokens:' line."""
    sent, received = parse_aider_tokens_split(text)
    return sent + received
