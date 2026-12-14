"""Configuration for the Oddmuse wiki engine."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class WikiConfig:
    """Configuration options mirroring Oddmuse's core settings."""

    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("WIKI_DATA_DIR", "/tmp/oddmuse")))
    site_name: str = "Wiki"
    site_description: str = ""
    home_page: str = "HomePage"
    rc_name: str = "RecentChanges"
    cookie_name: str = "Wiki"
    script_name: str = ""
    full_url: str = ""
    style_sheet: str = "/static/style.css"
    style_sheet_page: str = ""
    logo_url: str = ""
    not_found_pg: str = ""

    # Editing & Auth
    edit_allowed: int = 1  # 0=no, 1=yes, 2=comments pages only, 3=comments only
    admin_pass: str = ""   # whitespace-separated passwords
    edit_pass: str = ""    # whitespace-separated passwords
    pass_hash_function: str = ""  # "", "sha256", "sha512", "md5"
    pass_salt: str = ""
    max_post: int = 1024 * 210
    page_name_limit: int = 120

    # Banning & Spam
    banned_hosts: str = "BannedHosts"
    banned_can_read: bool = True
    banned_content: str = "BannedContent"

    # Markup & Links
    wiki_links: bool = False
    free_links: bool = True
    use_questionmark: bool = True
    bracket_text: bool = True
    bracket_wiki: bool = True
    network_file: bool = True
    all_network_files: bool = False
    inter_map: str = "InterMap"
    indent_limit: int = 20
    smilies: dict[str, str] = field(default_factory=dict)
    plain_text_pages: set[str] = field(default_factory=set)
    admin_pages: set[str] = field(default_factory=set)
    lock_on_creation: set[str] = field(default_factory=set)

    # Diffs, Revisions, RecentChanges & Maintenance
    use_diff: bool = True
    use_cache: int = 2
    deleted_page: str = "DeletedPage"
    rc_days: tuple[int, ...] = (1, 3, 7, 30, 90)
    rc_default: int = 30
    keep_host_days: int = 4
    keep_days: int = 0
    keep_major: bool = True
    summary_hours: int = 4
    summary_default_length: int = 150
    show_edits: bool = False
    show_all: bool = False
    show_rollbacks: bool = False
    recent_link: bool = True
    page_cluster: str = ""

    # Feeds
    inter_wiki_moniker: str = ""
    rss_strip: str = r"^\d\d\d\d-\d\d-\d\d_"
    rss_image_url: str = ""
    rss_rights: str = ""
    rss_exclude: str = "RssExclude"

    # Uploads
    upload_allowed: bool = False
    upload_types: tuple[str, ...] = ("image/jpeg", "image/png", "image/gif", "image/webp")

    # UI & Comments
    embed_wiki: bool = False
    footer_note: str = ""
    edit_note: str = ""
    top_link_bar: int = 1
    top_search_form: int = 1
    matching_pages: bool = False
    user_goto_bar_pages: tuple[str, ...] = ()
    user_goto_bar: str = ""
    comments_prefix: str = ""
    html_headers: str = ""

    # Languages & Journal
    current_language: str = "en"
    languages: dict[str, str] = field(default_factory=dict)
    language_limit: int = 3
    journal_limit: int = 200

    # Surge protection
    surge_protection: bool = True
    surge_protection_time: int = 20
    surge_protection_views: int = 20

    # Locks
    lock_expiration: int = 60

    def __post_init__(self) -> None:
        if isinstance(self.data_dir, str):
            self.data_dir = Path(self.data_dir)

    @property
    def page_dir(self) -> Path:
        return self.data_dir / "page"

    @property
    def keep_dir(self) -> Path:
        return self.data_dir / "keep"

    @property
    def temp_dir(self) -> Path:
        return self.data_dir / "temp"

    @property
    def lock_dir(self) -> Path:
        return self.data_dir / "lock"

    @property
    def rc_file(self) -> Path:
        return self.data_dir / "rc.log"

    @property
    def rc_old_file(self) -> Path:
        return self.data_dir / "oldrc.log"

    @property
    def index_file(self) -> Path:
        return self.data_dir / "pageidx"

    @property
    def no_edit_file(self) -> Path:
        return self.data_dir / "noedit"

    @property
    def visitor_file(self) -> Path:
        return self.data_dir / "visitors.log"

    @classmethod
    def from_env(cls) -> "WikiConfig":
        """Create a WikiConfig populated from environment variables."""
        kwargs: dict = {}
        if v := os.environ.get("WIKI_DATA_DIR") or os.environ.get("WikiDataDir"):
            kwargs["data_dir"] = Path(v)
        if v := os.environ.get("WIKI_SITE_NAME"):
            kwargs["site_name"] = v
        if v := os.environ.get("WIKI_HOME_PAGE"):
            kwargs["home_page"] = v
        if v := os.environ.get("WIKI_ADMIN_PASS"):
            kwargs["admin_pass"] = v
        if v := os.environ.get("WIKI_EDIT_PASS"):
            kwargs["edit_pass"] = v
        if v := os.environ.get("WIKI_COMMENTS_PREFIX"):
            kwargs["comments_prefix"] = v
        if v := os.environ.get("WIKI_UPLOAD_ALLOWED"):
            kwargs["upload_allowed"] = v.lower() in ("1", "true", "yes")
        if v := os.environ.get("WIKI_WIKI_LINKS"):
            kwargs["wiki_links"] = v.lower() in ("1", "true", "yes")
        if v := os.environ.get("WIKI_SURGE_PROTECTION"):
            kwargs["surge_protection"] = v.lower() in ("1", "true", "yes")
        return cls(**kwargs)
