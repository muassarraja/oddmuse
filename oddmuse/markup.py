"""Oddmuse wiki markup parser and HTML renderer."""

from __future__ import annotations

import html
import re
from urllib.parse import quote

from .config import WikiConfig
from .models import PageData
from .search import search_pages
from .storage import WikiStorage, free_to_normal, normal_to_free

_IMAGE_EXT_RE = re.compile(r"\.(?:gif|jpe?g|png|bmp|svg|webp)(?:\?.*)?$", re.IGNORECASE)
_ENTITY_RE = re.compile(r"&amp;([A-Za-z]+|#[0-9]+|#x[A-Fa-f0-9]+);")
_WIKI_WORD_RE = re.compile(r"(?<![A-Za-z0-9_])(!?)([A-Z][a-z]+[A-Z][A-Za-z]*)(?:\"\"|(?![A-Za-z0-9_]))")
_REDIRECT_RE = re.compile(r"^#REDIRECT\s+(?:\[\[([^\]]+)\]\]|(\S+))", re.IGNORECASE)


def parse_redirect(text: str) -> str | None:
    """If page starts with #REDIRECT, return the normalized target page id."""
    m = _REDIRECT_RE.match(text.strip())
    if not m:
        return None
    target = m.group(1) or m.group(2)
    return free_to_normal(target) if target else None


def load_intermap(storage: WikiStorage, config: WikiConfig) -> dict[str, str]:
    """Parse Oddmuse InterMap page into {SiteName: url_template}."""
    if not config.inter_map or not storage.page_exists(config.inter_map):
        return {}
    mapping: dict[str, str] = {}
    for line in storage.get_page_content(config.inter_map).splitlines():
        m = re.match(r"^\s+([A-Z][A-Za-z0-9_-]+)\s+(\S+)", line)
        if m:
            mapping[m.group(1)] = m.group(2)
    return mapping


class MarkupRenderer:
    """Renders Oddmuse wiki markup into safe HTML."""

    def __init__(
        self,
        config: WikiConfig,
        storage: WikiStorage,
        base_url: str = "",
    ) -> None:
        self.config = config
        self.storage = storage
        self.base_url = base_url.rstrip("/")
        self._footnote_num = 0
        self._intermap: dict[str, str] | None = None
        self._include_stack: set[str] = set()

    def _get_intermap(self) -> dict[str, str]:
        if self._intermap is None:
            self._intermap = load_intermap(self.storage, self.config)
        return self._intermap

    def _url_protocols(self) -> str:
        protos = "https?|ftp|afs|news|nntp|mid|cid|mailto|wais|prospero|telnet|gophers?|irc|feed"
        if self.config.network_file:
            protos += "|file"
        return protos

    def page_url(self, page_id: str) -> str:
        return f"{self.base_url}/{quote(page_id, safe='')}"

    def action_url(self, action: str, **params: str) -> str:
        parts = [f"action={quote(action, safe='')}"]
        for k, v in params.items():
            parts.append(f"{quote(k, safe='')}={quote(str(v), safe='')}")
        prefix = self.base_url or ""
        return f"{prefix}/?{';'.join(parts)}"

    def _next_footnote(self) -> int:
        self._footnote_num += 1
        return self._footnote_num

    def _render_page_link(
        self,
        raw_name: str,
        label: str | None = None,
        bracket: bool = False,
    ) -> str:
        page_id = free_to_normal(raw_name)
        display = html.escape(label if label is not None else normal_to_free(page_id))
        if self.storage.page_exists(page_id):
            href = self.page_url(page_id)
            if bracket and label is None:
                n = self._next_footnote()
                return (
                    f'<a class="local number" href="{href}">'
                    f'<span><span class="bracket">[</span>{n}<span class="bracket">]</span></span></a>'
                )
            return f'<a class="local" href="{href}">{display}</a>'
        edit_href = self.action_url("edit", id=page_id)
        if self.config.use_questionmark and not bracket:
            return (
                f'{display}<a class="edit" title="Click to edit this page" href="{edit_href}">?</a>'
            )
        return f'<a class="edit" title="Click to edit this page" href="{edit_href}">{display}</a>'

    def _render_interlink(
        self,
        site: str,
        remote_page: str,
        label: str | None = None,
        bracket: bool = False,
    ) -> str | None:
        imap = self._get_intermap()
        if site not in imap:
            return None
        template = imap[site]
        encoded = quote(remote_page, safe="/:@!$&'()*+,;=-._~")
        if "%s" in template:
            href = template.replace("%s", encoded)
        else:
            href = template + encoded
        safe_href = html.escape(href, quote=True)
        safe_site = html.escape(site)
        safe_remote = html.escape(remote_page)
        if bracket and label is None:
            n = self._next_footnote()
            return (
                f'<a class="inter {safe_site} number" href="{safe_href}">'
                f'<span><span class="bracket">[</span>{n}<span class="bracket">]</span></span></a>'
            )
        if label is not None:
            return f'<a class="inter {safe_site}" href="{safe_href}">{html.escape(label)}</a>'
        return (
            f'<a class="inter {safe_site}" href="{safe_href}">'
            f'<span class="site">{safe_site}</span>'
            f'<span class="separator">:</span>'
            f'<span class="interpage">{safe_remote}</span></a>'
        )

    def _render_url(self, url: str, label: str | None = None, bracket: bool = False) -> str:
        # Enforce all_network_files rule for file:/// URLs
        if url.lower().startswith("file:///") and not self.config.all_network_files:
            return html.escape(url)
        proto = url.split(":", 1)[0].lower()
        safe_url = html.escape(url, quote=True)
        if bracket and label is None:
            n = self._next_footnote()
            return (
                f'<a class="url {proto} number" href="{safe_url}">'
                f'<span><span class="bracket">[</span>{n}<span class="bracket">]</span></span></a>'
            )
        if label is not None:
            return f'<a class="url {proto}" href="{safe_url}">{html.escape(label)}</a>'
        if not bracket and _IMAGE_EXT_RE.search(url) and proto in ("http", "https"):
            return f'<img class="url {proto}" src="{safe_url}" alt="{safe_url}" />'
        return f'<a class="url {proto}" href="{safe_url}">{html.escape(url)}</a>'

    def _render_download_link(
        self,
        page_id: str,
        as_image: bool = False,
        revision: int | None = None,
        alt: str | None = None,
    ) -> str:
        params: dict[str, str] = {"id": page_id}
        if revision:
            params["revision"] = str(revision)
        href = self.action_url("download", **params)
        label = html.escape(alt or normal_to_free(page_id))
        if as_image:
            return f'<img class="upload" src="{href}" alt="{label}" />'
        return f'<a class="upload" href="{href}">{label}</a>'

    def render_page(self, page: PageData, revision: int | None = None) -> str:
        """Render a full PageData object to HTML."""
        if page.page_id and page.page_id in self.config.plain_text_pages:
            return f"<pre>{html.escape(page.text)}</pre>"

        hdr = page.file_header()
        if hdr is not None:
            mime, _ = hdr
            is_img = mime.startswith("image/")
            dl = self._render_download_link(page.page_id, as_image=is_img, revision=revision)
            summary_html = (
                f"<blockquote>{html.escape(page.summary)}</blockquote>"
                if page.summary
                else "<p>No summary was provided for this file.</p>"
            )
            return f"<p>This page contains an uploaded file:</p><p>{dl}</p>{summary_html}"

        return self.render_text(page.text, page_id=page.page_id)

    def render_text(self, text: str, page_id: str = "") -> str:
        """Render raw Oddmuse wiki markup text to HTML."""
        text = text.replace("\r\n", "\n").rstrip("\n")
        if text == "":
            return ""

        lines = text.split("\n")
        out: list[str] = []
        i = 0
        n = len(lines)

        while i < n:
            line = lines[i]

            # Blank line
            if not line.strip():
                i += 1
                continue

            # Conflict block <<<<<<< ... >>>>>>>
            if line.startswith("<<<<<<< "):
                block = [line]
                i += 1
                while i < n:
                    block.append(lines[i])
                    if lines[i].startswith(">>>>>>> "):
                        i += 1
                        break
                    i += 1
                out.append(f'<pre class="conflict">{html.escape(chr(10).join(block))}\n</pre>')
                continue

            # Horizontal rule ----
            if re.match(r"^-{4,}\s*$", line):
                out.append("<hr />")
                i += 1
                continue

            # <include ...>
            inc_m = re.match(r'^<include(?:\s+(text|with-anchors))?\s+"([^"]+)">\s*$', line, re.IGNORECASE)
            if inc_m:
                inc_type = (inc_m.group(1) or "").lower()
                target = free_to_normal(inc_m.group(2))
                if target in self._include_stack or target == page_id:
                    out.append(f'<p class="error"><strong>Recursive include of {html.escape(target)}!</strong></p>')
                else:
                    content = self.storage.get_page_content(target)
                    if inc_type == "text":
                        out.append(f'<pre class="include {html.escape(target)}">{html.escape(content)}</pre>')
                    else:
                        self._include_stack.add(page_id)
                        try:
                            rendered = self.render_text(content, page_id=target)
                        finally:
                            self._include_stack.discard(page_id)
                        out.append(f'<div class="include {html.escape(target)}">{rendered}</div>')
                i += 1
                continue

            # <journal N "regex"> or <titles N "regex">
            j_m = re.match(
                r'^<(journal|titles)(?:\s+(\d+))?(?:\s+"([^"]*)")?(?:\s+(reverse))?>\s*$',
                line,
                re.IGNORECASE,
            )
            if j_m:
                kind = j_m.group(1).lower()
                limit = min(int(j_m.group(2) or 10), self.config.journal_limit)
                pat_str = j_m.group(3) or r"^\d\d\d\d-\d\d-\d\d"
                reverse_order = bool(j_m.group(4))
                try:
                    pat = re.compile(pat_str)
                except re.error:
                    pat = re.compile(re.escape(pat_str))
                matched = [p for p in self.storage.all_pages() if pat.search(p)]
                matched.sort(reverse=not reverse_order)
                matched = matched[:limit]
                chunks: list[str] = []
                for mp in matched:
                    link = self._render_page_link(mp)
                    if kind == "titles":
                        chunks.append(f"<li>{link}</li>")
                    else:
                        body = self.render_text(self.storage.get_page_content(mp), page_id=mp)
                        chunks.append(f'<div class="page"><h1>{link}</h1>{body}</div>')
                if kind == "titles":
                    out.append(f'<ul class="journal">{"".join(chunks)}</ul>')
                else:
                    out.append(f'<div class="journal">{"".join(chunks)}</div>')
                i += 1
                continue

            # <search regex>
            s_m = re.match(r"^<search\s+(.+?)>\s*$", line, re.IGNORECASE)
            if s_m:
                hits = search_pages(self.storage, s_m.group(1).strip())
                items = [
                    f'<li>{self._render_page_link(h.page_id)}</li>'
                    for h in hits
                ]
                out.append(f'<div class="search"><ul>{"".join(items)}</ul></div>')
                i += 1
                continue

            # Setext headings: Line followed by === or ---
            if i + 1 < n and re.match(r"^={3,}\s*$", lines[i + 1]):
                out.append(f"<h2>{self._render_inline(line)}</h2>")
                i += 2
                continue
            if i + 1 < n and re.match(r"^-{3,}\s*$", lines[i + 1]) and not re.match(r"^-{4,}\s*$", line):
                out.append(f"<h3>{self._render_inline(line)}</h3>")
                i += 2
                continue

            # ATX-style wiki headings: == Heading ==
            h_m = re.match(r"^(={2,5})\s*(.+?)\s*\1\s*$", line)
            if h_m:
                level = min(len(h_m.group(1)), 5)
                out.append(f"<h{level}>{self._render_inline(h_m.group(2))}</h{level}>")
                i += 1
                continue

            # Nested unordered lists (* item, ** nested, ...)
            if re.match(r"^\*+[ \t]+", line):
                list_lines: list[str] = []
                while i < n and lines[i].strip():
                    if re.match(r"^\*+[ \t]+", lines[i]):
                        list_lines.append(lines[i])
                    else:
                        # Continuation line appended to previous list item
                        list_lines[-1] = list_lines[-1] + " " + lines[i].strip()
                    i += 1
                out.append(self._render_list(list_lines))
                continue

            # Regular paragraph: collect consecutive non-blank, non-block lines
            para_lines: list[str] = []
            while i < n and lines[i].strip():
                if (
                    lines[i].startswith("<<<<<<< ")
                    or re.match(r"^-{4,}\s*$", lines[i])
                    or re.match(r"^\*+[ \t]+", lines[i])
                    or re.match(r"^(={2,5})\s*(.+?)\s*\1\s*$", lines[i])
                    or re.match(r"^<(?:include|journal|titles|search)\b", lines[i], re.IGNORECASE)
                    or (i + 1 < n and re.match(r"^={3,}\s*$", lines[i + 1]))
                ):
                    break
                para_lines.append(lines[i])
                i += 1
            joined = " ".join(para_lines)
            out.append(f"<p>{self._render_inline(joined)}</p>")

        return "".join(out)

    def _render_list(self, list_lines: list[str]) -> str:
        """Render nested * lists into valid nested <ul><li>...</li></ul> HTML."""
        parts: list[str] = []
        depth = 0
        for raw in list_lines:
            m = re.match(r"^(\*+)[ \t]+(.*)$", raw)
            if not m:
                continue
            level = min(len(m.group(1)), self.config.indent_limit)
            content = self._render_inline(m.group(2))
            if level > depth:
                while depth < level:
                    parts.append("<ul><li>")
                    depth += 1
            elif level < depth:
                while depth > level:
                    parts.append("</li></ul>")
                    depth -= 1
                parts.append("</li><li>")
            else:
                parts.append("</li><li>")
            parts.append(content)
        while depth > 0:
            parts.append("</li></ul>")
            depth -= 1
        return "".join(parts)

    def _render_inline(self, raw: str) -> str:
        """Render inline links, URLs, InterWiki links, WikiWords, smilies, emphasis, and entities."""
        tokens: list[str] = []

        def stash(html_snippet: str) -> str:
            idx = len(tokens)
            tokens.append(html_snippet)
            return f"\x00TOK{idx}\x00"

        s = raw
        protos = self._url_protocols()

        # 1. [[image:Page|alt]] and [[image:Page]]
        if self.config.free_links:
            def _img_repl(m: re.Match[str]) -> str:
                return stash(self._render_download_link(free_to_normal(m.group(1)), as_image=True, alt=m.group(2)))

            s = re.sub(r"\[\[image:([^\]|]+)(?:\|([^\]]+))?\]\]", _img_repl, s)

        # 2. [[[Free Link]]] / [[[InterWiki:Page]]]
        def _triple_repl(m: re.Match[str]) -> str:
            inner = m.group(1)
            if ":" in inner:
                site, remote = inner.split(":", 1)
                inter = self._render_interlink(site, remote, bracket=True)
                if inter is not None:
                    return stash(inter)
            if self.config.free_links:
                return stash(self._render_page_link(inner, bracket=True))
            return m.group(0)

        s = re.sub(r"\[\[\[([^\]]+)\]\]\]", _triple_repl, s)

        # 3. [[URL|label]] or [[URL label]]
        if self.config.bracket_text:
            url_double_re = re.compile(rf"\[\[((?:{protos}):[^\s|\]]+)[|\s]+([^\]]+?)\]\]")
            s = url_double_re.sub(lambda m: stash(self._render_url(m.group(1), label=m.group(2), bracket=True)), s)

        # 4. [[Free Link|label]] / [[InterWiki:Page|label]] / [[Free Link]]
        if self.config.free_links:
            def _double_repl(m: re.Match[str]) -> str:
                target = m.group(1)
                label = m.group(2)
                if ":" in target:
                    site, remote = target.split(":", 1)
                    inter = self._render_interlink(site, remote, label=label, bracket=bool(label))
                    if inter is not None:
                        return stash(inter)
                return stash(self._render_page_link(target, label=label))

            s = re.sub(r"\[\[([^\]|]+?)(?:\|([^\]]+?))?\]\]", _double_repl, s)

        # 5. [URL label] and [URL]
        if self.config.bracket_text:
            url_br_text_re = re.compile(rf"\[((?:{protos}):[^\s|\]]+)[|\s]+([^\]]+?)\]")
            s = url_br_text_re.sub(lambda m: stash(self._render_url(m.group(1), label=m.group(2), bracket=True)), s)

        url_br_re = re.compile(rf"\[((?:{protos}):[^\s\]]+)\]")
        s = url_br_re.sub(lambda m: stash(self._render_url(m.group(1), bracket=True)), s)

        # 6. [InterWiki:Page label] and [InterWiki:Page]
        def _br_inter_text(m: re.Match[str]) -> str:
            inter = self._render_interlink(m.group(1), m.group(2), label=m.group(3), bracket=True)
            return stash(inter) if inter is not None else m.group(0)

        if self.config.bracket_text:
            s = re.sub(r"\[([A-Z][A-Za-z]+):([^\s\]]+)\s+([^\]]+?)\]", _br_inter_text, s)

        def _br_inter(m: re.Match[str]) -> str:
            inter = self._render_interlink(m.group(1), m.group(2), bracket=True)
            return stash(inter) if inter is not None else m.group(0)

        s = re.sub(r"\[([A-Z][A-Za-z]+):([^\s\]]+)\]", _br_inter, s)

        # 7. [WikiWord label] and [WikiWord]
        if self.config.wiki_links and self.config.bracket_wiki:
            s = re.sub(
                r"\[([A-Z][a-z]+[A-Z][A-Za-z]*)\s+([^\]]+?)\]",
                lambda m: stash(self._render_page_link(m.group(1), label=m.group(2))),
                s,
            )
            s = re.sub(
                r"\[([A-Z][a-z]+[A-Z][A-Za-z]*)\]",
                lambda m: stash(self._render_page_link(m.group(1), bracket=True)),
                s,
            )

        # 8. Bare URLs
        bare_url_re = re.compile(
            rf"((?:{protos}):[-a-zA-Z0-9/@=+$_~*.,;:?!'\"()&#%]*[-a-zA-Z0-9/@=+$_~*])"
        )
        s = bare_url_re.sub(lambda m: stash(self._render_url(m.group(1))), s)

        # 9. Bare InterWiki:Page
        def _bare_inter(m: re.Match[str]) -> str:
            inter = self._render_interlink(m.group(1), m.group(2))
            return stash(inter) if inter is not None else m.group(0)

        s = re.sub(
            r"(?<![A-Za-z0-9_])([A-Z][A-Za-z]+):([-a-zA-Z0-9_=!?#$@~`%&*+\\/:;.,]*[-a-zA-Z0-9_=#$@~`%&*+\\/])",
            _bare_inter,
            s,
        )

        # 10. Bare WikiWords (and !WikiWord escaping)
        if self.config.wiki_links:
            def _wikiword(m: re.Match[str]) -> str:
                bang, word = m.group(1), m.group(2)
                if bang == "!":
                    return stash(html.escape(word))
                return stash(self._render_page_link(word))

            s = _WIKI_WORD_RE.sub(_wikiword, s)

        # 11. Escape remaining HTML safely, then restore valid HTML entities
        s = html.escape(s)
        s = _ENTITY_RE.sub(r"&\1;", s)

        # 12. Smilies (configured against escaped or raw text)
        for pattern, img_src in self.config.smilies.items():
            safe_src = html.escape(img_src, quote=True)

            def _smiley_repl(m: re.Match[str], src: str = safe_src) -> str:
                alt_text = html.unescape(m.group(0))
                return stash(f'<img class="smiley" src="{src}" alt="{html.escape(alt_text, quote=True)}" />')

            try:
                s = re.sub(pattern, _smiley_repl, s)
            except re.error:
                continue

        # 13. Inline emphasis ('''bold''', ''italic'')
        s = re.sub(r"&#x27;&#x27;&#x27;(.+?)&#x27;&#x27;&#x27;", r"<strong>\1</strong>", s)
        s = re.sub(r"&#x27;&#x27;(.+?)&#x27;&#x27;", r"<em>\1</em>", s)

        # 14. Restore stashed HTML tokens
        def _unstash(m: re.Match[str]) -> str:
            return tokens[int(m.group(1))]

        return re.sub(r"\x00TOK(\d+)\x00", _unstash, s)
