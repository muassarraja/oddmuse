"""RSS 2.0 feed generator for Oddmuse RecentChanges."""

from __future__ import annotations

from datetime import datetime, timezone
from email.utils import format_datetime
from urllib.parse import quote
from xml.etree.ElementTree import Element, SubElement, tostring

from oddmuse.config import WikiConfig
from oddmuse.storage import RcEntry


def build_rss_feed(
    entries: list[RcEntry],
    *,
    config: WikiConfig,
    base_url: str,
) -> str:
    """Generate an RSS 2.0 XML document for recent wiki changes."""
    root = base_url.rstrip("/")
    wiki_url = f"{root}{config.script_prefix}"

    rss = Element("rss", version="2.0")
    channel = SubElement(rss, "channel")
    SubElement(channel, "title").text = f"{config.site_name}: {config.rc_name}"
    SubElement(channel, "link").text = wiki_url
    SubElement(channel, "description").text = config.site_description
    SubElement(channel, "generator").text = "Oddmuse Python 3.0"

    for entry in entries[:50]:
        item = SubElement(channel, "item")
        SubElement(item, "title").text = entry.title
        page_link = f"{wiki_url}/{quote(entry.page_id, safe='')}"
        SubElement(item, "link").text = page_link
        SubElement(item, "guid", isPermaLink="false").text = (
            f"{page_link}#rev-{entry.revision}"
        )
        desc = entry.summary or f"Revision {entry.revision} by {entry.author}"
        SubElement(item, "description").text = desc
        SubElement(item, "author").text = entry.author
        dt = datetime.fromtimestamp(entry.ts, tz=timezone.utc)
        SubElement(item, "pubDate").text = format_datetime(dt)

    xml_bytes = tostring(rss, encoding="utf-8", xml_declaration=True)
    return xml_bytes.decode("utf-8")
