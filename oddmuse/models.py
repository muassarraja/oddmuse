"""Data models for Oddmuse pages, revisions, RC entries, and search hits."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class PageData:
    """In-memory representation of an Oddmuse .pg or .kp flat-file record."""

    page_id: str
    text: str = ""
    revision: int = 0
    ts: int = 0
    summary: str = ""
    username: str = ""
    minor: bool = False
    lastmajor: int = 0
    lastmajorsummary: str = ""
    languages: str = ""
    keep_ts: int = 0
    diff_major: str = ""
    diff_minor: str = ""
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def exists(self) -> bool:
        return self.revision > 0

    @property
    def is_file(self) -> bool:
        return self.text.startswith("#FILE ")

    def file_header(self) -> tuple[str, str] | None:
        """If page contains an uploaded file, return (mime_type, encoding)."""
        if not self.is_file:
            return None
        first_line = self.text.split("\n", 1)[0]
        parts = first_line.split()
        if len(parts) < 2:
            return None
        mime = parts[1]
        enc = parts[2] if len(parts) >= 3 else ""
        return mime, enc

    def to_record(self) -> dict[str, str]:
        """Serialize to Oddmuse key-value dictionary."""
        rec: dict[str, str] = dict(self.extra)
        rec["ts"] = str(self.ts)
        rec["revision"] = str(self.revision)
        rec["summary"] = self.summary
        rec["username"] = self.username
        rec["minor"] = "1" if self.minor else ""
        rec["text"] = self.text
        if self.lastmajor:
            rec["lastmajor"] = str(self.lastmajor)
        if self.lastmajorsummary:
            rec["lastmajorsummary"] = self.lastmajorsummary
        if self.languages:
            rec["languages"] = self.languages
        if self.keep_ts:
            rec["keep-ts"] = str(self.keep_ts)
        if self.diff_major:
            rec["diff-major"] = self.diff_major
        if self.diff_minor:
            rec["diff-minor"] = self.diff_minor
        return rec

    @classmethod
    def from_record(cls, page_id: str, rec: dict[str, str]) -> "PageData":
        known = {
            "ts", "revision", "summary", "username", "minor", "text",
            "lastmajor", "lastmajorsummary", "languages", "keep-ts",
            "diff-major", "diff-minor",
        }
        extra = {k: v for k, v in rec.items() if k not in known}
        return cls(
            page_id=page_id,
            text=rec.get("text", ""),
            revision=int(rec.get("revision", "0") or 0),
            ts=int(rec.get("ts", "0") or 0),
            summary=rec.get("summary", ""),
            username=rec.get("username", ""),
            minor=bool(rec.get("minor", "") and rec.get("minor") != "0"),
            lastmajor=int(rec.get("lastmajor", "0") or 0),
            lastmajorsummary=rec.get("lastmajorsummary", ""),
            languages=rec.get("languages", ""),
            keep_ts=int(rec.get("keep-ts", "0") or 0),
            diff_major=rec.get("diff-major", ""),
            diff_minor=rec.get("diff-minor", ""),
            extra=extra,
        )


@dataclass
class RcEntry:
    """Single line from Oddmuse's FS-delimited rc.log / oldrc.log."""

    ts: int
    page_id: str
    minor: bool
    summary: str
    host: str
    username: str
    revision: int
    languages: str = ""
    cluster: str = ""
    is_rollback: bool = False


@dataclass
class SearchHit:
    """Search match for a wiki page."""

    page_id: str
    title: str
    extract_html: str
    ts: int = 0
    is_file: bool = False
