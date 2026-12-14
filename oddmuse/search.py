"""Full-text search, highlighted extracts, and admin search-and-replace."""

from __future__ import annotations

import html
import re

from .config import WikiConfig
from .models import SearchHit
from .storage import WikiStorage, normal_to_free


def compile_search_pattern(query: str) -> re.Pattern[str]:
    """Compile a user search query as a case-insensitive regex, falling back to literal match."""
    try:
        return re.compile(query, re.IGNORECASE)
    except re.error:
        return re.compile(re.escape(query), re.IGNORECASE)


def build_extract(text: str, pattern: re.Pattern[str], max_snippets: int = 3) -> str:
    """Return HTML snippet(s) with <strong class="match"> highlighting."""
    snippets: list[str] = []
    for match in pattern.finditer(text):
        start = max(0, match.start() - 60)
        end = min(len(text), match.end() + 60)
        prefix = "…" if start > 0 else ""
        suffix = "…" if end < len(text) else ""
        before = html.escape(text[start:match.start()])
        matched = html.escape(match.group(0))
        after = html.escape(text[match.end():end])
        snippets.append(f'{prefix}{before}<strong class="match">{matched}</strong>{after}{suffix}')
        if len(snippets) >= max_snippets:
            break
    return " ".join(snippets)


def search_pages(
    storage: WikiStorage,
    query: str,
    title_only: bool = False,
) -> list[SearchHit]:
    """Search page titles and (unless title_only) bodies."""
    if not query.strip():
        return []
    pattern = compile_search_pattern(query)
    hits: list[SearchHit] = []
    for page_id in storage.all_pages():
        title = normal_to_free(page_id)
        title_match = bool(pattern.search(title) or pattern.search(page_id))
        page = storage.open_page(page_id)
        body_match = False
        extract = ""
        if not title_only and not page.is_file:
            if pattern.search(page.text):
                body_match = True
                extract = build_extract(page.text, pattern)
        if title_match or body_match:
            hits.append(
                SearchHit(
                    page_id=page_id,
                    title=title,
                    extract_html=extract,
                    ts=page.ts,
                    is_file=page.is_file,
                )
            )
    return hits


def search_and_replace(
    storage: WikiStorage,
    query: str,
    replacement: str,
    username: str = "",
    host: str = "127.0.0.1",
) -> list[str]:
    """Replace occurrences of query across all non-file pages and save new revisions."""
    pattern = compile_search_pattern(query)
    changed: list[str] = []
    for page_id in storage.all_pages():
        page = storage.open_page(page_id)
        if page.is_file:
            continue
        new_text, count = pattern.subn(replacement, page.text)
        if count > 0 and new_text != page.text:
            storage.save_page(
                page_id=page_id,
                new_text=new_text,
                summary=f"Replaced {query} -> {replacement}",
                username=username,
                minor=True,
                host=host,
            )
            changed.append(page_id)
    return changed
