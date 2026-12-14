"""Configuration for the Oddmuse Python wiki engine."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass
class WikiConfig:
    """Runtime configuration mirroring Oddmuse's core settings."""

    data_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("WikiDataDir", "/tmp/oddmuse"))
    )
    site_name: str = field(
        default_factory=lambda: os.environ.get("ODDMUSE_SITE_NAME", "Wiki")
    )
    site_description: str = field(
        default_factory=lambda: os.environ.get(
            "ODDMUSE_SITE_DESCRIPTION", "An Oddmuse wiki powered by Python."
        )
    )
    home_page: str = field(
        default_factory=lambda: os.environ.get("ODDMUSE_HOME_PAGE", "HomePage")
    )
    rc_name: str = field(
        default_factory=lambda: os.environ.get("ODDMUSE_RC_NAME", "RecentChanges")
    )
    deleted_page: str = "DeletedPage"
    intermap_page: str = "InterMap"
    admin_pass: str = field(
        default_factory=lambda: os.environ.get("ODDMUSE_ADMIN_PASS", "")
    )
    edit_pass: str = field(
        default_factory=lambda: os.environ.get("ODDMUSE_EDIT_PASS", "")
    )
    edit_allowed: bool = field(
        default_factory=lambda: _env_bool("ODDMUSE_EDIT_ALLOWED", True)
    )
    wiki_links: bool = field(
        default_factory=lambda: _env_bool("ODDMUSE_WIKI_LINKS", False)
    )
    free_links: bool = field(
        default_factory=lambda: _env_bool("ODDMUSE_FREE_LINKS", True)
    )
    use_questionmark: bool = field(
        default_factory=lambda: _env_bool("ODDMUSE_USE_QUESTIONMARK", True)
    )
    bracket_text: bool = True
    bracket_wiki: bool = True
    rc_days: tuple[int, ...] = (1, 3, 7, 30, 90)
    rc_default: int = 30
    keep_days: int = 0
    keep_major: bool = True
    page_name_limit: int = 120
    max_post: int = 1024 * 210
    cookie_name: str = "Wiki"
    script_prefix: str = "/wiki"
    style_sheet: str = ""
    footer_note: str = ""
    edit_note: str = ""

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir)

    @property
    def page_dir(self) -> Path:
        return self.data_dir / "page"

    @property
    def keep_dir(self) -> Path:
        return self.data_dir / "keep"

    @property
    def rc_file(self) -> Path:
        return self.data_dir / "rc.log"

    @property
    def rc_old_file(self) -> Path:
        return self.data_dir / "oldrc.log"

    @property
    def no_edit_file(self) -> Path:
        return self.data_dir / "noedit"

    @property
    def admin_passwords(self) -> set[str]:
        return {p for p in self.admin_pass.split() if p}

    @property
    def edit_passwords(self) -> set[str]:
        return {p for p in self.edit_pass.split() if p}
