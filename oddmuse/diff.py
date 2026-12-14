"""Diff utilities for comparing Oddmuse page revisions."""

from __future__ import annotations

import difflib
from dataclasses import dataclass


@dataclass(frozen=True)
class DiffLine:
    """Single line inside a rendered diff."""

    kind: str  # "context", "add", "del", "header"
    text: str
    old_line: int | None = None
    new_line: int | None = None


def compute_unified_diff(
    old_text: str,
    new_text: str,
    old_label: str = "previous",
    new_label: str = "current",
    context_lines: int = 3,
) -> str:
    """Return a standard unified diff between two text revisions."""
    old_lines = old_text.splitlines(keepends=True)
    new_lines = new_text.splitlines(keepends=True)
    diff = difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile=old_label,
        tofile=new_label,
        n=context_lines,
    )
    return "".join(diff)


def compute_structured_diff(old_text: str, new_text: str) -> list[DiffLine]:
    """Return line-numbered diff entries suitable for rich HTML rendering."""
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines)
    result: list[DiffLine] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                result.append(
                    DiffLine(
                        kind="context",
                        text=old_lines[i1 + offset],
                        old_line=i1 + offset + 1,
                        new_line=j1 + offset + 1,
                    )
                )
        elif tag in ("delete", "replace"):
            for idx in range(i1, i2):
                result.append(
                    DiffLine(
                        kind="del",
                        text=old_lines[idx],
                        old_line=idx + 1,
                        new_line=None,
                    )
                )
            if tag == "replace":
                for idx in range(j1, j2):
                    result.append(
                        DiffLine(
                            kind="add",
                            text=new_lines[idx],
                            old_line=None,
                            new_line=idx + 1,
                        )
                    )
        elif tag == "insert":
            for idx in range(j1, j2):
                result.append(
                    DiffLine(
                        kind="add",
                        text=new_lines[idx],
                        old_line=None,
                        new_line=idx + 1,
                    )
                )

    return result
