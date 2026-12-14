"""Oddmuse wiki markup parser and HTML renderer."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from urllib.parse import quote

from oddmuse.config import WikiConfig
from oddmuse.storage import WikiStorage, free_to_normal, normal_to_free

_REDIRECT_RE = re.compile(
    r"^\s*#REDIRECT\s+(?:\[\[([^\]|]+)(?:\|[^\]]+)?\]\]|([A-Z][a-z]+[A-Z]\w*|\S+))",
    re.IGNORECASE,
)
_WIKI_HEADING_RE = re.compile(r"^(=+)\s*(.*?)\s*=*\s*$")
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_BULLET_RE = re.compile(r"^(\*+)\s+(.*)$")
_ORDERED_RE = re.compile(r"^(\d+\.)\s+(.*)$")
_HR_RE = re.compile(r"^-{4,}\s*$")
_INCLUDE_RE = re.compile(r'^<include(?:\s+(text))?\s+"([^"]+)"\s*>\s*$', re.IGNORECASE)
_SEARCH_DIRECTIVE_RE = re.compile(r"^<search\s+(.+?)\s*>\s*$", re.IGNORECASE)
_TABLE_ROW_RE = re.compile(r"^(?:\|\|.*\|\||\|.*\|)\s*$")

_IMAGE_EXT_RE = re.compile(r"\.(?:png|jpe?g|gif|webp|svg)(?:\?.*)?$", re.IGNORECASE)
_CAMEL_RE = re.compile(r"\b(?:!)?([A-Z][a-z]+(?:[A-Z][a-z0-9]+)+)\b")

# Combined inline token pattern (applied on raw text, escaping everything safely)
_INLINE_RE = re.compile(
    r"`([^`\n]+)`"  # 1: inline code
    r"|\[\[\[([^\]]+)\]\]\]"  # 2: [[[Free Link]]] bracketed
    r"|\[\[([^\]|]+?)\|([^\]]+?)\]\]"  # 3,4: [[Target|Label]]
    r"|\[\[([^\]]+?)\]\]"  # 5: [[Target]]
    r"|\[(https?://[^\s\]]+)\s+([^\]]+?)\]"  # 6,7: [URL Label]
    r"|\[(https?://[^\s\]]+)\]"  # 8: [URL] footnote
    r"|\[([A-Za-z0-9_-]+:[^\s\]]+)\s+([^\]]+?)\]"  # 9,10: [InterWiki:Page Label]
    r"|(https?://[^\s<>\"'\)\]]+)"  # 11: bare URL
    r"|\*\*([^\n*]+?)\*\*"  # 12: **bold**
    r"|'''([^\n']+?)'''"  # 13: '''bold'''
    r"|''([^\n']+?)''"  # 14: ''italic''
    r"|(?<!\*)\*([^\n*]+?)\*(?!\*)"  # 15: *italic*
)


@dataclass
class RenderContext:
    storage: WikiStorage
    config: WikiConfig
    script_prefix: str = "/wiki"
    current_page: str = ""
    footnote_counter: int = 0
    include_stack: set[str] = field(default_factory=set)
    intermap: dict[str, str] | None = None

    def get_intermap(self) -> dict[str, str]:
        if self.intermap is None:
            self.intermap = self.storage.get_intermap()
        return self.intermap


def extract_redirect(text: str) -> str | None:
    """Return normalized target page ID if the page starts with `#REDIRECT`."""
    match = _REDIRECT_RE.match(text)
    if not match:
        return None
    target = match.group(1) or match.group(2)
    return free_to_normal(target) if target else None


def _page_href(prefix: str, page_id: str) -> str:
    return f"{prefix}/{quote(page_id, safe='')}"


def _edit_href(prefix: str, page_id: str) -> str:
    return f"{prefix}?action=edit;id={quote(page_id, safe='')}"


def _render_wiki_link(
    ctx: RenderContext, target: str, label: str | None = None, bracket: bool = False
) -> str:
    # Check InterWiki first (Site:Page)
    if ":" in target and not target.startswith(("http://", "https://")):
        site, remote_page = target.split(":", 1)
        intermap = ctx.get_intermap()
        if site in intermap:
            base = intermap[site]
            url = (
                base.replace("%s", quote(remote_page, safe="/:"))
                if "%s" in base
                else base + quote(remote_page, safe="/:")
            )
            display = html.escape(label if label else target)
            return f'<a class="inter" href="{html.escape(url, quote=True)}" rel="noopener noreferrer">{display}</a>'

    norm = free_to_normal(target)
    if not norm:
        return html.escape(label or target)

    display = html.escape(label if label else normal_to_free(norm))
    if ctx.storage.page_exists(norm):
        href = _page_href(ctx.script_prefix, norm)
        text = f"[{display}]" if bracket else display
        return f'<a class="local" href="{href}">{text}</a>'

    href = _edit_href(ctx.script_prefix, norm)
    if ctx.config.use_questionmark:
        return (
            f'<span class="new-page">{display}'
            f'<a class="edit" title="Create {html.escape(normal_to_free(norm), quote=True)}" '
            f'href="{href}">?</a></span>'
        )
    return f'<a class="edit" href="{href}">{display}</a>'


def _render_external_url(url: str, label: str | None, ctx: RenderContext) -> str:
    # Strip trailing sentence punctuation from bare URLs
    trailing = ""
    if label is None:
        while url and url[-1] in ".,;:!?)":
            trailing = url[-1] + trailing
            url = url[:-1]
    safe_url = html.escape(url, quote=True)
    if label is None and _IMAGE_EXT_RE.search(url):
        return (
            f'<img class="url" src="{safe_url}" alt="{safe_url}" loading="lazy" />'
            + html.escape(trailing)
        )
    display = html.escape(label if label is not None else url)
    return (
        f'<a class="url outside" href="{safe_url}" target="_blank" '
        f'rel="noopener noreferrer">{display}</a>' + html.escape(trailing)
    )


def _render_camel_links(escaped_segment: str, ctx: RenderContext) -> str:
    if not ctx.config.wiki_links:
        return escaped_segment

    def _sub(match: re.Match[str]) -> str:
        full = match.group(0)
        word = match.group(1)
        if full.startswith("!"):
            return word
        return _render_wiki_link(ctx, word)

    return _CAMEL_RE.sub(_sub, escaped_segment)


def render_inline(text: str, ctx: RenderContext) -> str:
    """Render inline Oddmuse markup safely to HTML."""
    out: list[str] = []
    last = 0

    for match in _INLINE_RE.finditer(text):
        if match.start() > last:
            plain = html.escape(text[last : match.start()])
            out.append(_render_camel_links(plain, ctx))
        last = match.end()

        if match.group(1) is not None:
            out.append(f"<code>{html.escape(match.group(1))}</code>")
        elif match.group(2) is not None and ctx.config.free_links:
            out.append(_render_wiki_link(ctx, match.group(2), bracket=True))
        elif match.group(3) is not None and ctx.config.free_links:
            target, label = match.group(3), match.group(4)
            if target.startswith(("http://", "https://")):
                out.append(_render_external_url(target, label, ctx))
            else:
                out.append(_render_wiki_link(ctx, target, label=label))
        elif match.group(5) is not None and ctx.config.free_links:
            out.append(_render_wiki_link(ctx, match.group(5)))
        elif match.group(6) is not None and ctx.config.bracket_text:
            out.append(_render_external_url(match.group(6), match.group(7), ctx))
        elif match.group(8) is not None:
            ctx.footnote_counter += 1
            safe_url = html.escape(match.group(8), quote=True)
            out.append(
                f'<a class="url number" href="{safe_url}" target="_blank" '
                f'rel="noopener noreferrer">[{ctx.footnote_counter}]</a>'
            )
        elif match.group(9) is not None and ctx.config.bracket_text:
            out.append(_render_wiki_link(ctx, match.group(9), label=match.group(10)))
        elif match.group(11) is not None:
            out.append(_render_external_url(match.group(11), None, ctx))
        elif match.group(12) is not None:
            out.append(f"<strong>{render_inline(match.group(12), ctx)}</strong>")
        elif match.group(13) is not None:
            out.append(f"<strong>{render_inline(match.group(13), ctx)}</strong>")
        elif match.group(14) is not None:
            out.append(f"<em>{render_inline(match.group(14), ctx)}</em>")
        elif match.group(15) is not None:
            out.append(f"<em>{render_inline(match.group(15), ctx)}</em>")
        else:
            out.append(html.escape(match.group(0)))

    if last < len(text):
        plain = html.escape(text[last:])
        out.append(_render_camel_links(plain, ctx))

    return "".join(out)


def _slugify_heading(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return slug or "section"


def _render_table(rows: list[str], ctx: RenderContext) -> str:
    html_rows: list[str] = ['<div class="table-wrap"><table class="wiki-table">']
    for row_idx, raw_row in enumerate(rows):
        stripped = raw_row.strip()
        delim = "||" if stripped.startswith("||") else "|"
        inner = stripped.strip("|")
        cells = [c.strip() for c in inner.split(delim)]
        # Skip markdown separator rows like |---|---|
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        tag = "th" if row_idx == 0 else "td"
        row_html = "".join(f"<{tag}>{render_inline(c, ctx)}</{tag}>" for c in cells)
        html_rows.append(f"<tr>{row_html}</tr>")
    html_rows.append("</table></div>")
    return "".join(html_rows)


def render_wiki_html(
    text: str,
    storage: WikiStorage,
    config: WikiConfig,
    *,
    script_prefix: str = "/wiki",
    current_page: str = "",
    _ctx: RenderContext | None = None,
) -> str:
    """Convert Oddmuse wiki text into sanitized HTML."""
    if not text:
        return ""

    ctx = _ctx or RenderContext(
        storage=storage,
        config=config,
        script_prefix=script_prefix,
        current_page=current_page,
    )

    lines = text.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    para_lines: list[str] = []
    list_depth = 0
    in_ol = False
    in_code = False
    code_lang = ""
    code_lines: list[str] = []
    quote_lines: list[str] = []
    table_lines: list[str] = []

    def flush_para() -> None:
        nonlocal para_lines
        if para_lines:
            joined = " ".join(line.strip() for line in para_lines)
            out.append(f"<p>{render_inline(joined, ctx)}</p>")
            para_lines = []

    def close_lists() -> None:
        nonlocal list_depth, in_ol
        while list_depth > 0:
            out.append("</ul>")
            list_depth -= 1
        if in_ol:
            out.append("</ol>")
            in_ol = False

    def flush_quote() -> None:
        nonlocal quote_lines
        if quote_lines:
            inner = "<br />".join(render_inline(q, ctx) for q in quote_lines)
            out.append(f"<blockquote><p>{inner}</p></blockquote>")
            quote_lines = []

    def flush_table() -> None:
        nonlocal table_lines
        if table_lines:
            out.append(_render_table(table_lines, ctx))
            table_lines = []

    def flush_all() -> None:
        flush_para()
        close_lists()
        flush_quote()
        flush_table()

    for line in lines:
        stripped = line.strip()

        # Fenced code blocks: ``` or {{{
        if in_code:
            if stripped.startswith("```") or stripped == "}}}":
                cls = f' class="language-{html.escape(code_lang)}"' if code_lang else ""
                out.append(f"<pre><code{cls}>{html.escape(chr(10).join(code_lines))}</code></pre>")
                in_code = False
                code_lang = ""
                code_lines = []
            else:
                code_lines.append(line)
            continue

        if stripped.startswith("```"):
            flush_all()
            in_code = True
            code_lang = stripped[3:].strip()
            code_lines = []
            continue

        if stripped == "{{{":
            flush_all()
            in_code = True
            code_lang = ""
            code_lines = []
            continue

        # Blank line closes current paragraph/list/quote/table
        if not stripped:
            flush_all()
            continue

        # Horizontal rule
        if _HR_RE.match(stripped):
            flush_all()
            out.append("<hr />")
            continue

        # Directives: <include "PageName">
        inc_match = _INCLUDE_RE.match(stripped)
        if inc_match:
            flush_all()
            inc_type, target = (inc_match.group(1) or "").lower(), inc_match.group(2)
            norm = free_to_normal(target)
            if norm in ctx.include_stack or norm == ctx.current_page:
                out.append(
                    f'<p class="error"><strong>Recursive include of {html.escape(norm)}!</strong></p>'
                )
            elif ctx.storage.page_exists(norm):
                inc_page = ctx.storage.get_page(norm)
                if inc_type == "text":
                    out.append(f'<pre class="include">{html.escape(inc_page.text)}</pre>')
                else:
                    ctx.include_stack.add(norm)
                    rendered = render_wiki_html(
                        inc_page.text,
                        ctx.storage,
                        ctx.config,
                        script_prefix=ctx.script_prefix,
                        current_page=norm,
                        _ctx=ctx,
                    )
                    ctx.include_stack.discard(norm)
                    out.append(f'<div class="include">{rendered}</div>')
            else:
                out.append(
                    f'<p class="include-missing">Included page not found: '
                    f"{_render_wiki_link(ctx, norm)}</p>"
                )
            continue

        # Directive: <search query>
        search_match = _SEARCH_DIRECTIVE_RE.match(stripped)
        if search_match:
            flush_all()
            hits = ctx.storage.search_pages(search_match.group(1))
            if hits:
                items = "".join(
                    f'<li><a class="local" href="{_page_href(ctx.script_prefix, h.page_id)}">'
                    f"{html.escape(h.title)}</a></li>"
                    for h in hits
                )
                out.append(f'<div class="search"><ul>{items}</ul></div>')
            else:
                out.append('<div class="search"><p>No matching pages.</p></div>')
            continue

        # Table rows
        if _TABLE_ROW_RE.match(stripped):
            flush_para()
            close_lists()
            flush_quote()
            table_lines.append(stripped)
            continue
        flush_table()

        # Headings (= H1 = or # H1)
        wiki_h = _WIKI_HEADING_RE.match(stripped)
        if wiki_h and len(wiki_h.group(1)) <= 6 and wiki_h.group(2):
            flush_all()
            level = min(6, max(1, len(wiki_h.group(1))))
            heading_text = wiki_h.group(2).rstrip("=").strip()
            anchor = _slugify_heading(heading_text)
            out.append(f'<h{level} id="{anchor}">{render_inline(heading_text, ctx)}</h{level}>')
            continue

        md_h = _MD_HEADING_RE.match(stripped)
        if md_h:
            flush_all()
            level = min(6, len(md_h.group(1)))
            heading_text = md_h.group(2).strip()
            anchor = _slugify_heading(heading_text)
            out.append(f'<h{level} id="{anchor}">{render_inline(heading_text, ctx)}</h{level}>')
            continue

        # Blockquotes
        if stripped.startswith(">"):
            flush_para()
            close_lists()
            quote_lines.append(stripped[1:].lstrip())
            continue
        flush_quote()

        # Bullet lists (*, **, ***)
        bullet = _BULLET_RE.match(stripped)
        if bullet:
            flush_para()
            if in_ol:
                out.append("</ol>")
                in_ol = False
            depth = min(6, len(bullet.group(1)))
            while list_depth < depth:
                out.append("<ul>")
                list_depth += 1
            while list_depth > depth:
                out.append("</ul>")
                list_depth -= 1
            out.append(f"<li>{render_inline(bullet.group(2), ctx)}</li>")
            continue

        # Ordered lists (1. item)
        ordered = _ORDERED_RE.match(stripped)
        if ordered:
            flush_para()
            while list_depth > 0:
                out.append("</ul>")
                list_depth -= 1
            if not in_ol:
                out.append("<ol>")
                in_ol = True
            out.append(f"<li>{render_inline(ordered.group(2), ctx)}</li>")
            continue

        close_lists()
        para_lines.append(line)

    if in_code:
        out.append(f"<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>")
    flush_all()

    return "\n".join(out)
