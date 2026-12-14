"""Flat-file storage engine compatible with Oddmuse's WikiDataDir format."""

from __future__ import annotations

import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from oddmuse.config import WikiConfig
from oddmuse.diff import compute_unified_diff

FS = "\x1e"  # ASCII Record Separator used in Oddmuse rc.log

_PARSE_RE = re.compile(r"(\S+?): (.*?)(?=\n[^ \t]|\n?\Z)", re.DOTALL)
_INVALID_ID_RE = re.compile(r"[/\\<>\"'\x00-\x1f]")


class StorageError(Exception):
    """Base error for wiki storage operations."""


class InvalidPageIdError(StorageError):
    """Raised when a page ID violates Oddmuse naming rules."""


class EditConflictError(StorageError):
    """Raised when a page was modified since the editor opened it."""

    def __init__(self, current_page: Page) -> None:
        super().__init__(
            f"Edit conflict on {current_page.id} (current revision {current_page.revision})"
        )
        self.current_page = current_page


class LockedError(StorageError):
    """Raised when editing is locked globally or for a specific page."""


def free_to_normal(page_id: str) -> str:
    """Convert free-link display text to canonical Oddmuse page ID."""
    cleaned = page_id.strip()
    cleaned = re.sub(r"[ _]+", "_", cleaned)
    cleaned = cleaned.strip("_")
    return cleaned


def normal_to_free(page_id: str) -> str:
    """Convert canonical Oddmuse page ID to human-readable title."""
    return page_id.replace("_", " ")


def validate_page_id(page_id: str, max_bytes: int = 120) -> str:
    """Validate and return a normalized page ID, or raise InvalidPageIdError."""
    normalized = free_to_normal(page_id)
    if not normalized:
        raise InvalidPageIdError("Page name cannot be empty.")
    if normalized in {".", ".."} or ".." in normalized:
        raise InvalidPageIdError(f"Invalid page name: {page_id}")
    if _INVALID_ID_RE.search(normalized):
        raise InvalidPageIdError(f"Invalid characters in page name: {page_id}")
    if len(normalized.encode("utf-8")) > max_bytes:
        raise InvalidPageIdError(
            f"Page name exceeds maximum length of {max_bytes} bytes."
        )
    return normalized


def encode_page_data(data: dict[str, str | int]) -> str:
    """Serialize a page dict into Oddmuse's `key: value` format with `\\n\\t` escaping."""
    lines: list[str] = []
    for key, value in data.items():
        text = str(value).replace("\r\n", "\n").replace("\n", "\n\t")
        lines.append(f"{key}: {text}\n")
    return "".join(lines)


def parse_page_data(raw: str) -> dict[str, str]:
    """Parse Oddmuse's `key: value` format into a dictionary."""
    result: dict[str, str] = {}
    for match in _PARSE_RE.finditer(raw):
        key, value = match.group(1), match.group(2)
        result[key] = value.replace("\n\t", "\n")
    return result


@dataclass
class Page:
    """Represents a wiki page or historical revision."""

    id: str
    text: str = ""
    ts: int = 0
    revision: int = 0
    lastmajor: int = 0
    minor: bool = False
    username: str = ""
    host: str = ""
    summary: str = ""
    languages: str = ""
    keep_ts: int = 0
    diff_minor: str = ""
    diff_major: str = ""
    exists: bool = False

    @property
    def title(self) -> str:
        return normal_to_free(self.id)

    def to_record(self) -> dict[str, str | int]:
        record: dict[str, str | int] = {
            "text": self.text,
            "ts": self.ts,
            "minor": 1 if self.minor else 0,
            "username": self.username,
            "host": self.host,
            "summary": self.summary,
            "revision": self.revision,
            "lastmajor": self.lastmajor,
        }
        if self.languages:
            record["languages"] = self.languages
        if self.keep_ts:
            record["keep-ts"] = self.keep_ts
        if self.diff_minor:
            record["diff-minor"] = self.diff_minor
        if self.diff_major:
            record["diff-major"] = self.diff_major
        return record

    @classmethod
    def from_record(cls, page_id: str, data: dict[str, str], exists: bool = True) -> Page:
        def _as_int(key: str, default: int = 0) -> int:
            try:
                return int(data.get(key, default))
            except (TypeError, ValueError):
                return default

        return cls(
            id=page_id,
            text=data.get("text", ""),
            ts=_as_int("ts", 0),
            revision=_as_int("revision", 0),
            lastmajor=_as_int("lastmajor", 0),
            minor=bool(_as_int("minor", 0)),
            username=data.get("username", ""),
            host=data.get("host", ""),
            summary=data.get("summary", ""),
            languages=data.get("languages", ""),
            keep_ts=_as_int("keep-ts", 0),
            diff_minor=data.get("diff-minor", ""),
            diff_major=data.get("diff-major", ""),
            exists=exists,
        )


@dataclass(frozen=True)
class RcEntry:
    """Single entry from Oddmuse's `rc.log`."""

    ts: int
    page_id: str
    minor: bool
    summary: str
    host: str
    username: str
    revision: int
    languages: str = ""
    cluster: str = ""

    @property
    def title(self) -> str:
        return normal_to_free(self.page_id)

    @property
    def author(self) -> str:
        return self.username or self.host or "Anonymous"


@dataclass(frozen=True)
class SearchMatch:
    """Search match result for a page."""

    page_id: str
    title: str
    snippet: str
    ts: int
    revision: int
    title_match: bool


@dataclass
class MaintainReport:
    """Summary of a maintenance run."""

    deleted_pages: list[str] = field(default_factory=list)
    archived_rc_entries: int = 0
    expired_revisions: int = 0


class WikiStorage:
    """Thread-safe flat-file persistence compatible with Oddmuse."""

    def __init__(self, config: WikiConfig) -> None:
        self.config = config
        self._lock = threading.RLock()
        self.ensure_dirs()

    def ensure_dirs(self) -> None:
        self.config.data_dir.mkdir(parents=True, exist_ok=True)
        self.config.page_dir.mkdir(parents=True, exist_ok=True)
        self.config.keep_dir.mkdir(parents=True, exist_ok=True)

    def _page_file(self, page_id: str) -> Path:
        return self.config.page_dir / f"{page_id}.pg"

    def _page_lock_file(self, page_id: str) -> Path:
        return self.config.page_dir / f"{page_id}.lck"

    def _keep_dir(self, page_id: str) -> Path:
        return self.config.keep_dir / page_id

    def _keep_file(self, page_id: str, revision: int) -> Path:
        return self._keep_dir(page_id) / f"{revision}.kp"

    def _atomic_write(self, path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
            os.replace(tmp_path, path)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

    def list_pages(self) -> list[str]:
        """Return sorted list of all existing page IDs."""
        if not self.config.page_dir.exists():
            return []
        pages = [
            p.stem
            for p in self.config.page_dir.iterdir()
            if p.is_file() and p.suffix == ".pg"
        ]
        pages.sort(key=str.casefold)
        return pages

    def page_exists(self, page_id: str) -> bool:
        try:
            norm = validate_page_id(page_id, self.config.page_name_limit)
        except InvalidPageIdError:
            return False
        return self._page_file(norm).is_file()

    def get_page(self, page_id: str) -> Page:
        """Load the current revision of a page, or return an unsaved placeholder."""
        norm = validate_page_id(page_id, self.config.page_name_limit)
        pfile = self._page_file(norm)
        if not pfile.is_file():
            return Page(id=norm, ts=int(time.time()), revision=0, exists=False)
        raw = pfile.read_text(encoding="utf-8")
        return Page.from_record(norm, parse_page_data(raw), exists=True)

    def get_revision(self, page_id: str, revision: int) -> Page | None:
        """Load a specific revision (current or kept)."""
        current = self.get_page(page_id)
        if current.exists and current.revision == revision:
            return current
        kfile = self._keep_file(current.id, revision)
        if not kfile.is_file():
            return None
        raw = kfile.read_text(encoding="utf-8")
        return Page.from_record(current.id, parse_page_data(raw), exists=True)

    def get_history(self, page_id: str) -> list[Page]:
        """Return all revisions for a page in descending revision order."""
        current = self.get_page(page_id)
        revisions: dict[int, Page] = {}
        if current.exists:
            revisions[current.revision] = current
        kdir = self._keep_dir(current.id)
        if kdir.is_dir():
            for kp in kdir.glob("*.kp"):
                if kp.stem.isdigit():
                    rev_num = int(kp.stem)
                    if rev_num not in revisions:
                        raw = kp.read_text(encoding="utf-8")
                        revisions[rev_num] = Page.from_record(
                            current.id, parse_page_data(raw), exists=True
                        )
        return [revisions[r] for r in sorted(revisions.keys(), reverse=True)]

    def is_edit_locked(self) -> bool:
        return self.config.no_edit_file.is_file()

    def set_edit_lock(self, locked: bool) -> None:
        with self._lock:
            if locked:
                self._atomic_write(self.config.no_edit_file, "editing locked.\n")
            elif self.config.no_edit_file.is_file():
                self.config.no_edit_file.unlink()

    def is_page_locked(self, page_id: str) -> bool:
        norm = validate_page_id(page_id, self.config.page_name_limit)
        return self._page_lock_file(norm).is_file()

    def set_page_lock(self, page_id: str, locked: bool) -> None:
        norm = validate_page_id(page_id, self.config.page_name_limit)
        lfile = self._page_lock_file(norm)
        with self._lock:
            if locked:
                self._atomic_write(lfile, "editing locked.\n")
            elif lfile.is_file():
                lfile.unlink()

    def save_page(
        self,
        page_id: str,
        text: str,
        *,
        summary: str = "",
        username: str = "",
        host: str = "127.0.0.1",
        minor: bool = False,
        old_revision: int | None = None,
        is_admin: bool = False,
        now: int | None = None,
    ) -> Page:
        """Persist a new revision of a page, archive the old revision, and update rc.log."""
        norm = validate_page_id(page_id, self.config.page_name_limit)
        normalized_text = text.replace("\r\n", "\n")
        if len(normalized_text.encode("utf-8")) > self.config.max_post:
            raise StorageError("Page content exceeds maximum allowed size.")

        with self._lock:
            if not is_admin:
                if not self.config.edit_allowed or self.is_edit_locked():
                    raise LockedError("Editing is currently locked for this wiki.")
                if self.is_page_locked(norm):
                    raise LockedError(f"Page {norm} is locked for editing.")

            current = self.get_page(norm)
            if old_revision is not None and current.exists and old_revision != current.revision:
                raise EditConflictError(current)

            timestamp = int(now if now is not None else time.time())
            old_text = current.text if current.exists else ""

            # Archive previous revision into keep/<id>/<rev>.kp
            if current.exists and current.revision >= 1:
                keep_record = current.to_record()
                keep_record.pop("diff-minor", None)
                keep_record.pop("diff-major", None)
                keep_record["keep-ts"] = timestamp
                self._atomic_write(
                    self._keep_file(norm, current.revision),
                    encode_page_data(keep_record),
                )

            new_rev = current.revision + 1
            new_lastmajor = current.lastmajor if (minor and current.lastmajor) else new_rev
            diff_minor = compute_unified_diff(
                old_text,
                normalized_text,
                old_label=f"{norm} (rev {current.revision})",
                new_label=f"{norm} (rev {new_rev})",
            )
            diff_major = "1" if new_lastmajor == new_rev else current.diff_major

            clean_summary = summary.replace("\r", " ").replace("\n", " ").strip()
            clean_username = username.replace("\r", "").replace("\n", "").strip()

            new_page = Page(
                id=norm,
                text=normalized_text,
                ts=timestamp,
                revision=new_rev,
                lastmajor=new_lastmajor,
                minor=minor,
                username=clean_username,
                host=host,
                summary=clean_summary,
                diff_minor=diff_minor,
                diff_major=diff_major,
                exists=True,
            )

            self._atomic_write(self._page_file(norm), encode_page_data(new_page.to_record()))
            self._append_rc_log(new_page)
            return new_page

    def rollback_page(
        self,
        page_id: str,
        target_revision: int,
        *,
        username: str = "",
        host: str = "127.0.0.1",
        is_admin: bool = False,
    ) -> Page:
        """Restore a historical revision as a new revision."""
        target = self.get_revision(page_id, target_revision)
        if target is None:
            raise StorageError(f"Revision {target_revision} not found for {page_id}.")
        return self.save_page(
            page_id,
            target.text,
            summary=f"Rollback to revision {target_revision}",
            username=username,
            host=host,
            minor=False,
            is_admin=is_admin,
        )

    def delete_page(self, page_id: str) -> bool:
        """Delete a page file (keeps revision history unless purged)."""
        norm = validate_page_id(page_id, self.config.page_name_limit)
        with self._lock:
            pfile = self._page_file(norm)
            if pfile.is_file():
                pfile.unlink()
                return True
            return False

    def _append_rc_log(self, page: Page) -> None:
        self.config.data_dir.mkdir(parents=True, exist_ok=True)
        line = FS.join(
            [
                str(page.ts),
                page.id,
                "1" if page.minor else "0",
                page.summary.replace(FS, " "),
                page.host.replace(FS, " "),
                page.username.replace(FS, " "),
                str(page.revision),
                page.languages.replace(FS, " "),
                "",
            ]
        )
        with self.config.rc_file.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def get_recent_changes(
        self,
        *,
        days: int | None = None,
        show_edits: bool = True,
        show_all: bool = False,
        match: str = "",
        now: int | None = None,
    ) -> list[RcEntry]:
        """Read and filter Oddmuse's `rc.log` in newest-first order."""
        if not self.config.rc_file.is_file():
            return []

        window_days = days if days is not None else self.config.rc_default
        current_ts = int(now if now is not None else time.time())
        cutoff = current_ts - (window_days * 86400) if window_days > 0 else 0

        pattern = re.compile(match, re.IGNORECASE) if match else None
        raw_lines = self.config.rc_file.read_text(encoding="utf-8").split("\n")

        entries: list[RcEntry] = []
        seen_pages: set[str] = set()
        for line in reversed(raw_lines):
            if not line.strip():
                continue
            parts = line.split(FS)
            if len(parts) < 7:
                continue
            try:
                ts = int(parts[0])
                rev = int(parts[6])
            except ValueError:
                continue
            if cutoff and ts < cutoff:
                continue
            minor = parts[2] == "1"
            if minor and not show_edits:
                continue
            page_id = parts[1]
            if not show_all and page_id in seen_pages:
                continue
            if pattern and not (
                pattern.search(page_id)
                or pattern.search(normal_to_free(page_id))
                or pattern.search(parts[3])
                or pattern.search(parts[5])
            ):
                continue
            seen_pages.add(page_id)
            entries.append(
                RcEntry(
                    ts=ts,
                    page_id=page_id,
                    minor=minor,
                    summary=parts[3],
                    host=parts[4],
                    username=parts[5],
                    revision=rev,
                    languages=parts[7] if len(parts) > 7 else "",
                    cluster=parts[8] if len(parts) > 8 else "",
                )
            )
        return entries

    def search_pages(self, query: str, *, title_only: bool = False) -> list[SearchMatch]:
        """Search pages by regex (falling back to literal substring) across titles and bodies."""
        term = query.strip()
        if not term:
            return []
        try:
            pattern = re.compile(term, re.IGNORECASE)
        except re.error:
            pattern = re.compile(re.escape(term), re.IGNORECASE)

        matches: list[SearchMatch] = []
        for page_id in self.list_pages():
            page = self.get_page(page_id)
            title = page.title
            title_hit = bool(pattern.search(title) or pattern.search(page_id))
            body_match = None if title_only else pattern.search(page.text)
            if not title_hit and body_match is None:
                continue

            snippet = ""
            if body_match is not None:
                start = max(0, body_match.start() - 60)
                end = min(len(page.text), body_match.end() + 100)
                snippet = page.text[start:end].replace("\n", " ").strip()
                if start > 0:
                    snippet = "…" + snippet
                if end < len(page.text):
                    snippet = snippet + "…"
            else:
                snippet = page.text[:160].replace("\n", " ").strip()
                if len(page.text) > 160:
                    snippet += "…"

            matches.append(
                SearchMatch(
                    page_id=page.id,
                    title=title,
                    snippet=snippet,
                    ts=page.ts,
                    revision=page.revision,
                    title_match=title_hit,
                )
            )

        matches.sort(key=lambda m: (not m.title_match, m.title.casefold()))
        return matches

    def get_backlinks(self, page_id: str) -> list[str]:
        """Return sorted list of pages that link to `page_id`."""
        norm = validate_page_id(page_id, self.config.page_name_limit)
        free = normal_to_free(norm)
        pattern = re.compile(
            rf"\[\[\s*(?:{re.escape(norm)}|{re.escape(free)})(?:\|[^\]]*)?\s*\]\]",
            re.IGNORECASE,
        )
        results: list[str] = []
        for candidate in self.list_pages():
            if candidate == norm:
                continue
            page = self.get_page(candidate)
            if pattern.search(page.text):
                results.append(candidate)
        return results

    def get_contributors(self, page_id: str) -> list[tuple[str, int]]:
        """Return contributors sorted by edit count descending."""
        counts: dict[str, int] = {}
        for rev in self.get_history(page_id):
            author = rev.username or rev.host or "Anonymous"
            counts[author] = counts.get(author, 0) + 1
        return sorted(counts.items(), key=lambda item: (-item[1], item[0].casefold()))

    def get_intermap(self) -> dict[str, str]:
        """Parse the wiki's InterMap page if it exists."""
        if not self.config.intermap_page or not self.page_exists(self.config.intermap_page):
            return {}
        page = self.get_page(self.config.intermap_page)
        mapping: dict[str, str] = {}
        for line in page.text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            parts = stripped.split(None, 1)
            if len(parts) == 2 and parts[1].startswith(("http://", "https://")):
                mapping[parts[0]] = parts[1]
        return mapping

    def maintain(self, now: int | None = None) -> MaintainReport:
        """Delete pages marked with DeletedPage and archive old rc.log entries."""
        report = MaintainReport()
        current_ts = int(now if now is not None else time.time())
        with self._lock:
            for page_id in self.list_pages():
                page = self.get_page(page_id)
                if page.text.lstrip().startswith(self.config.deleted_page):
                    if self.delete_page(page_id):
                        report.deleted_pages.append(page_id)
                elif self.config.keep_days > 0:
                    expire_before = current_ts - (self.config.keep_days * 86400)
                    for rev in self.get_history(page_id):
                        if rev.revision == page.revision:
                            continue
                        if self.config.keep_major and rev.revision == page.lastmajor:
                            continue
                        if rev.keep_ts and rev.keep_ts < expire_before:
                            kfile = self._keep_file(page_id, rev.revision)
                            if kfile.is_file():
                                kfile.unlink()
                                report.expired_revisions += 1

            if self.config.rc_file.is_file():
                max_days = max(self.config.rc_days) if self.config.rc_days else 90
                cutoff = current_ts - (max_days * 86400)
                kept: list[str] = []
                archived: list[str] = []
                for line in self.config.rc_file.read_text(encoding="utf-8").split("\n"):
                    if not line.strip():
                        continue
                    parts = line.split(FS)
                    try:
                        ts = int(parts[0])
                    except (IndexError, ValueError):
                        continue
                    if ts < cutoff:
                        archived.append(line)
                    else:
                        kept.append(line)
                if archived:
                    with self.config.rc_old_file.open("a", encoding="utf-8") as fh:
                        fh.write("\n".join(archived) + "\n")
                    self._atomic_write(
                        self.config.rc_file, ("\n".join(kept) + "\n") if kept else ""
                    )
                    report.archived_rc_entries = len(archived)

        return report
