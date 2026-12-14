"""Diff generation (HTML word-level & unified) and 3-way revision merge."""

from __future__ import annotations

import difflib
import html
import subprocess
import tempfile
from pathlib import Path


def unified_diff(old_text: str, new_text: str, from_label: str = "old", to_label: str = "new") -> str:
    """Return a unified diff string between old_text and new_text."""
    old_lines = old_text.splitlines(keepends=True)
    new_lines = new_text.splitlines(keepends=True)
    return "".join(
        difflib.unified_diff(old_lines, new_lines, fromfile=from_label, tofile=to_label, n=3)
    )


def _highlight_word_diff(old_line: str, new_line: str) -> tuple[str, str]:
    """Highlight changed words between two lines using <del> and <ins>."""
    old_tokens = old_line.split(" ")
    new_tokens = new_line.split(" ")
    sm = difflib.SequenceMatcher(None, old_tokens, new_tokens)
    old_out: list[str] = []
    new_out: list[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            old_out.append(html.escape(" ".join(old_tokens[i1:i2])))
            new_out.append(html.escape(" ".join(new_tokens[j1:j2])))
        elif tag == "delete":
            old_out.append(f"<strong>{html.escape(' '.join(old_tokens[i1:i2]))}</strong>")
        elif tag == "insert":
            new_out.append(f"<strong>{html.escape(' '.join(new_tokens[j1:j2]))}</strong>")
        elif tag == "replace":
            old_out.append(f"<strong>{html.escape(' '.join(old_tokens[i1:i2]))}</strong>")
            new_out.append(f"<strong>{html.escape(' '.join(new_tokens[j1:j2]))}</strong>")
    return " ".join(old_out), " ".join(new_out)


def render_html_diff(old_text: str, new_text: str) -> str:
    """Render an Oddmuse-style HTML diff with word-level highlighting."""
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    sm = difflib.SequenceMatcher(None, old_lines, new_lines)
    chunks: list[str] = []
    has_changes = False

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        has_changes = True
        if tag == "delete":
            deleted = "<br>".join(html.escape(l) for l in old_lines[i1:i2])
            chunks.append(f'<div class="old"><p>{deleted}</p></div>')
        elif tag == "insert":
            added = "<br>".join(html.escape(l) for l in new_lines[j1:j2])
            chunks.append(f'<div class="new"><p>{added}</p></div>')
        elif tag == "replace":
            old_block = old_lines[i1:i2]
            new_block = new_lines[j1:j2]
            if len(old_block) == len(new_block):
                old_rendered: list[str] = []
                new_rendered: list[str] = []
                for ol, nl in zip(old_block, new_block):
                    o_hi, n_hi = _highlight_word_diff(ol, nl)
                    old_rendered.append(o_hi)
                    new_rendered.append(n_hi)
                chunks.append(f'<div class="old"><p>{"<br>".join(old_rendered)}</p></div>')
                chunks.append(f'<div class="new"><p>{"<br>".join(new_rendered)}</p></div>')
            else:
                deleted = "<br>".join(html.escape(l) for l in old_block)
                added = "<br>".join(html.escape(l) for l in new_block)
                chunks.append(f'<div class="old"><p>{deleted}</p></div>')
                chunks.append(f'<div class="new"><p>{added}</p></div>')

    if not has_changes:
        return '<div class="diff"><p>No differences.</p></div>'
    return '<div class="diff">' + "\n".join(chunks) + "</div>"


def merge_revisions(mine: str, ancestor: str, other: str) -> tuple[str, bool]:
    """Perform a 3-way merge of (mine, ancestor, other).

    Returns (merged_text, has_conflicts). Uses system `diff3` when available,
    falling back to a pure-Python line-based 3-way merge.
    """
    try:
        with tempfile.TemporaryDirectory() as tmp:
            p_mine = Path(tmp) / "mine"
            p_anc = Path(tmp) / "ancestor"
            p_other = Path(tmp) / "other"
            p_mine.write_text(mine, encoding="utf-8")
            p_anc.write_text(ancestor, encoding="utf-8")
            p_other.write_text(other, encoding="utf-8")
            proc = subprocess.run(
                [
                    "diff3", "-m",
                    "-L", "you", "-L", "ancestor", "-L", "other",
                    "--", str(p_mine), str(p_anc), str(p_other),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode in (0, 1):
                return proc.stdout, proc.returncode == 1
    except FileNotFoundError:
        pass

    # Pure-Python fallback
    if mine == other:
        return mine, False
    if mine == ancestor:
        return other, False
    if other == ancestor:
        return mine, False

    conflict = (
        f"<<<<<<< you\n{mine.rstrip(chr(10))}\n"
        f"||||||| ancestor\n{ancestor.rstrip(chr(10))}\n"
        f"=======\n{other.rstrip(chr(10))}\n"
        f">>>>>>> other\n"
    )
    return conflict, True
