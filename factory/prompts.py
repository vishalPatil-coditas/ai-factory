"""Prompt templates stored as prompts/<name>.md at the project root."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROMPTS_DIR = PROJECT_ROOT / "prompts"


def load(name: str, **vars: object) -> str:
    text = (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")
    return text.format_map(vars)


def bullets(items: list[str], empty: str = "(none)") -> str:
    """One "- item" line per entry, or `empty` when there are none."""
    return "\n".join(f"- {item}" for item in items) if items else empty
