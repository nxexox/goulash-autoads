"""Prompts live in versioned Markdown files (`<name>_v<N>.md`) so they can be reviewed and handed over as is."""

from functools import cache
from pathlib import Path

DIR = Path(__file__).parent


@cache
def load(name: str) -> str:
    return (DIR / f"{name}.md").read_text(encoding="utf-8").strip()
