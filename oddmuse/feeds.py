"""RecentChanges filtering, pagination, raw text feed, and RSS 2.0 XML generation."""

from __future__ import annotations

import datetime
import re
import time
from email.utils import format_datetime
from xml.sax.saxutils import escape as xml_escape

from .config import WikiConfig
from .models import RcEntry
from .storage import WikiStorage, normal_to_free


def format_w3c_time(ts: int) -> str:
    dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%MZ")


def format_rfc822_time(ts: int) -> str:
    dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
    return format_datetime(dt)


def format_day(ts: int) -> str:
    dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
    return dt.strftime("%Y-%m-%d")


def format_hm(ts: int) -> str:
    dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
    return dt.strftime("%H:%M UTC")


def filter_rc_entries(
    storage: WikiStorage,
    config: WikiConfig,
    *,
    days: int | None = None,
    from_ts: int | None = None,
    upto_ts: int | None = None,
    show_edits: bool | None = None,
    show_all: bool | None = None,
    show_rollbacks: bool | None = None,
    rc_filter_only: str = "",
    rc_id_only: str = "",
    rc_user_only: str = "",
    rc_host_only: str = "",
    now: int | None = None,
) -> tuple[list[RcEntry], int, int]:
    """Filter RecentChanges entries and return (entries_newest_first, start_ts, end_ts)."""
    current_ts = now if now is not None else int(time.time())
    effective_days = days if (days is not None and days > 0) else config.rc_default
    end_ts = upto_ts if upto_ts is not None else current_ts
    start_ts = from_ts if from_ts is not None else (end_ts - effective_days * 86400)

    include_old = start_ts < (current_ts - config.keep_host_days * 86400)
    raw_entries = storage.read_rc_entries(include_old=include_old)

    want_minor = config.show_edits if show_edits is None else show_edits
    want_all = config.show_all if show_all is None else show_all
    want_rollbacks = config.show_rollbacks if show_rollbacks is None else show_rollbacks

    filter_re = None
    if rc_filter_only:
        try:
            filter_re = re.compile(rc_filter_only, re.IGNORECASE)
        except re.error:
            filter_re = re.compile(re.escape(rc_filter_only), re.IGNORECASE)

    # Filter chronologically newest-first
    filtered: list[RcEntry] = []
    seen_pages: set[str] = set()

    for entry in reversed(raw_entries):
        if entry.ts < start_ts or entry.ts > end_ts:
            continue
        if entry.minor and not want_minor:
            continue
        if entry.is_rollback and not want_rollbacks:
            continue
        if rc_id_only and entry.page_id != rc_id_only:
            continue
        if rc_user_only and entry.username != rc_user_only:
            continue
        if rc_host_only and entry.host != rc_host_only:
            continue
        if filter_re is not None:
            page_text = storage.get_page_content(entry.page_id)
            haystack = f"{entry.page_id} {normal_to_free(entry.page_id)} {entry.summary} {page_text}"
            if not filter_re.search(haystack):
                continue
        if not want_all and entry.page_id in seen_pages:
            continue
        seen_pages.add(entry.page_id)
        filtered.append(entry)

    return filtered, start_ts, end_ts


def render_rc_raw(entries: list[RcEntry], config: WikiConfig, base_url: str) -> str:
    """Render Oddmuse raw=1 text RecentChanges format."""
    lines = [f"title: {config.site_name}"]
    if config.site_description:
        lines.append(f"description: {config.site_description}")
    lines.append(f"link: {base_url}")
    lines.append("")
    for e in entries:
        author = e.username or e.host or "Anonymous"
        lines.append(f"title: {normal_to_free(e.page_id)}")
        lines.append(f"link: {base_url.rstrip('/')}/{e.page_id}")
        lines.append(f"description: {e.summary}")
        lines.append(f"generator: {author}")
        lines.append(f"last-modified: {format_w3c_time(e.ts)}")
        lines.append(f"revision: {e.revision}")
        lines.append("")
    return "\n".join(lines)


def render_rss_xml(entries: list[RcEntry], config: WikiConfig, base_url: str, storage: WikiStorage) -> str:
    """Render an RSS 2.0 XML feed of RecentChanges, honoring RssExclude."""
    excluded: set[str] = set()
    if config.rss_exclude and storage.page_exists(config.rss_exclude):
        for line in storage.get_page_content(config.rss_exclude).splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                excluded.add(line)

    items_xml: list[str] = []
    for e in entries:
        if e.page_id in excluded:
            continue
        title = normal_to_free(e.page_id)
        if config.rss_strip:
            title = re.sub(config.rss_strip, "", title)
        link = f"{base_url.rstrip('/')}/{e.page_id}"
        author = e.username or e.host or "Anonymous"
        desc = e.summary or f"Revision {e.revision} by {author}"
        items_xml.append(
            "    <item>\n"
            f"      <title>{xml_escape(title)}</title>\n"
            f"      <link>{xml_escape(link)}</link>\n"
            f"      <guid isPermaLink=\"false\">{xml_escape(link)}#{e.revision}</guid>\n"
            f"      <description>{xml_escape(desc)}</description>\n"
            f"      <pubDate>{xml_escape(format_rfc822_time(e.ts))}</pubDate>\n"
            f"      <author>{xml_escape(author)}</author>\n"
            "    </item>"
        )

    site_desc = config.site_description or f"{config.site_name} Recent Changes"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0">\n'
        "  <channel>\n"
        f"    <title>{xml_escape(config.site_name)}</title>\n"
        f"    <link>{xml_escape(base_url)}</link>\n"
        f"    <description>{xml_escape(site_desc)}</description>\n"
        + "\n".join(items_xml)
        + "\n  </channel>\n</rss>\n"
    )
