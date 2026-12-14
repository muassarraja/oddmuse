"""Oddmuse flat-file storage engine.

Fully compatible with Oddmuse's on-disk format:
- page/<id>.pg: key: value records with tab-escaped multiline values
- keep/<id>/<rev>.kp: historical revisions in the same key: value format
- rc.log / oldrc.log: ASCII FS (\x1e) delimited RecentChanges log
- pageidx: newline-separated page index cache
- lock/<name>: directory-based lock files with expiration
"""

from __future__ import annotations

import base64
import gzip
import os
import re
import shutil
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .config import WikiConfig
from .models import PageData, RcEntry

FS = "\x1e"  # ASCII Record Separator used in Oddmuse rc.log

_RECORD_RE = re.compile(r"(\S+?): (.*?)(?=\n[^ \t]|\n\Z|\Z)", re.DOTALL)


def free_to_normal(page_id: str) -> str:
    """Normalize a page name: trim whitespace and convert runs of spaces to underscores."""
    if not page_id:
        return ""
    page_id = page_id.strip()
    page_id = re.sub(r"[ \t]+", "_", page_id)
    page_id = re.sub(r"_+", "_", page_id)
    page_id = page_id.strip("_")
    return page_id


def normal_to_free(page_id: str) -> str:
    """Convert underscores back to spaces for display."""
    return page_id.replace("_", " ")


def valid_id(page_id: str, max_bytes: int = 120) -> str:
    """Validate a page id. Returns empty string if valid, or error message if invalid."""
    if not page_id:
        return "Page name is missing."
    if len(page_id.encode("utf-8")) > max_bytes:
        return f"Page name is too long (maximum {max_bytes} bytes)."
    if "/" in page_id or "\\" in page_id:
        return "Page name may not contain slashes."
    if page_id.startswith(".") or ".." in page_id:
        return "Page name may not start with a dot or contain '..'."
    if page_id == "0":
        return "Invalid page name."
    if re.search(r"[\x00-\x1f\x7f]", page_id):
        return "Page name contains control characters."
    if page_id.startswith(" ") or page_id.endswith(" "):
        return "Page name may not start or end with spaces."
    return ""


def parse_data(raw: str) -> dict[str, str]:
    """Parse Oddmuse's key: value flat-file format (tab-indented continuations)."""
    result: dict[str, str] = {}
    for match in _RECORD_RE.finditer(raw):
        key = match.group(1)
        val = match.group(2).replace("\n\t", "\n")
        result[key] = val
    return result


def encode_page(record: dict[str, str]) -> str:
    """Encode a key-value dict into Oddmuse's flat-file format."""
    lines: list[str] = []
    for key, val in record.items():
        escaped = str(val).replace("\n", "\n\t")
        lines.append(f"{key}: {escaped}\n")
    return "".join(lines)


class WikiStorage:
    """Manages Oddmuse flat-file pages, revisions, rc.log, index, and locks."""

    def __init__(self, config: WikiConfig) -> None:
        self.config = config
        self.ensure_dirs()

    def ensure_dirs(self) -> None:
        self.config.data_dir.mkdir(parents=True, exist_ok=True)
        self.config.page_dir.mkdir(parents=True, exist_ok=True)
        self.config.keep_dir.mkdir(parents=True, exist_ok=True)
        self.config.temp_dir.mkdir(parents=True, exist_ok=True)

    # --- Paths ---

    def page_file(self, page_id: str) -> Path:
        return self.config.page_dir / f"{page_id}.pg"

    def keep_dir_for(self, page_id: str) -> Path:
        return self.config.keep_dir / page_id

    def keep_file(self, page_id: str, revision: int) -> Path:
        return self.keep_dir_for(page_id) / f"{revision}.kp"

    def locked_page_file(self, page_id: str) -> Path:
        return self.config.page_dir / f"{page_id}.lck"

    # --- Locking ---

    def _lock_path(self, name: str = "main") -> Path:
        return self.config.data_dir / f"lock_{name}"

    @contextmanager
    def lock(self, name: str = "main", timeout: float = 5.0) -> Iterator[None]:
        """Acquire a directory-based lock with stale-lock expiration."""
        lock_path = self._lock_path(name)
        deadline = time.time() + timeout
        while True:
            try:
                lock_path.mkdir(parents=False, exist_ok=False)
                break
            except FileExistsError:
                # Check lock expiration
                try:
                    mtime = lock_path.stat().st_mtime
                    if time.time() - mtime > self.config.lock_expiration:
                        shutil.rmtree(lock_path, ignore_errors=True)
                        continue
                except FileNotFoundError:
                    continue
                if time.time() >= deadline:
                    raise TimeoutError(f"Could not acquire lock '{name}'.")
                time.sleep(0.05)
        try:
            yield
        finally:
            shutil.rmtree(lock_path, ignore_errors=True)

    def force_release_locks(self) -> list[str]:
        """Remove any active lock directories."""
        removed: list[str] = []
        for name in ("main", "diff", "index", "merge", "visitors"):
            p = self._lock_path(name)
            if p.exists():
                shutil.rmtree(p, ignore_errors=True)
                removed.append(name)
        return removed

    # --- Page Locks & Global Edit Lock ---

    def is_site_locked(self) -> bool:
        return self.config.no_edit_file.exists()

    def set_site_lock(self, locked: bool) -> None:
        if locked:
            self.config.no_edit_file.write_text("locked\n", encoding="utf-8")
        elif self.config.no_edit_file.exists():
            self.config.no_edit_file.unlink()

    def is_page_locked(self, page_id: str) -> bool:
        return self.locked_page_file(page_id).exists()

    def set_page_lock(self, page_id: str, locked: bool, reason: str = "locked") -> None:
        p = self.locked_page_file(page_id)
        if locked:
            p.write_text(reason, encoding="utf-8")
        elif p.exists():
            p.unlink()

    # --- Index ---

    def all_pages(self) -> list[str]:
        """Return sorted list of all existing page IDs."""
        if not self.config.page_dir.exists():
            return []
        pages = [
            p.stem
            for p in self.config.page_dir.iterdir()
            if p.is_file() and p.suffix == ".pg" and not p.name.startswith(".")
        ]
        pages.sort(key=lambda s: s.lower())
        return pages

    def page_exists(self, page_id: str) -> bool:
        return self.page_file(page_id).is_file()

    def touch_index(self, ts: int | None = None) -> int:
        now = ts if ts is not None else int(time.time())
        pages = self.all_pages()
        self.config.index_file.write_text("\n".join(pages) + ("\n" if pages else ""), encoding="utf-8")
        os.utime(self.config.index_file, (now, now))
        return now

    def last_update(self) -> int:
        if self.config.index_file.exists():
            return int(self.config.index_file.stat().st_mtime)
        return int(time.time())

    # --- Reading Pages & Revisions ---

    def open_page(self, page_id: str) -> PageData:
        """Load a page from disk or return an empty revision-0 PageData."""
        pf = self.page_file(page_id)
        if pf.is_file():
            raw = pf.read_text(encoding="utf-8", errors="replace")
            return PageData.from_record(page_id, parse_data(raw))
        return PageData(page_id=page_id, ts=int(time.time()), revision=0)

    def get_page_content(self, page_id: str) -> str:
        if self.page_exists(page_id):
            return self.open_page(page_id).text
        return ""

    def get_keep_revisions(self, page_id: str) -> list[int]:
        """Return kept revision numbers sorted newest-first."""
        kd = self.keep_dir_for(page_id)
        if not kd.is_dir():
            return []
        revs: list[int] = []
        for f in kd.iterdir():
            if f.is_file() and f.suffix == ".kp" and f.stem.isdigit():
                revs.append(int(f.stem))
        revs.sort(reverse=True)
        return revs

    def get_kept_revision(self, page_id: str, revision: int) -> PageData | None:
        kf = self.keep_file(page_id, revision)
        if not kf.is_file():
            return None
        raw = kf.read_text(encoding="utf-8", errors="replace")
        return PageData.from_record(page_id, parse_data(raw))

    def get_revision(self, page_id: str, revision: int | None) -> tuple[PageData, bool]:
        """Return (PageData, found_requested). If revision is None or current, returns current page."""
        current = self.open_page(page_id)
        if not revision or revision == current.revision:
            return current, True
        kept = self.get_kept_revision(page_id, revision)
        if kept is None:
            return current, False
        return kept, True

    def get_text_at_time(self, page_id: str, target_ts: int) -> tuple[str, bool, int]:
        """Return (text, all_minor_since, oldest_ts_if_not_old_enough) at target_ts."""
        page = self.open_page(page_id)
        minor = page.minor
        if page.ts <= target_ts:
            return page.text, minor, 0
        if page.revision == 1 and page.ts > target_ts:
            return self.config.deleted_page, minor, 0
        last_keep: PageData | None = None
        for rev in self.get_keep_revisions(page_id):
            keep = self.get_kept_revision(page_id, rev)
            if keep is None:
                continue
            last_keep = keep
            if not keep.minor and keep.ts >= target_ts:
                minor = False
            if keep.ts <= target_ts:
                return keep.text, minor, 0
        if last_keep is not None and last_keep.revision == 1:
            return self.config.deleted_page, minor, 0
        if last_keep is not None:
            return last_keep.text, minor, last_keep.ts
        return self.config.deleted_page, minor, 0

    def get_all_revisions(self, page_id: str) -> list[PageData]:
        """Return current + kept revisions sorted newest-first."""
        revs: list[PageData] = []
        current = self.open_page(page_id)
        if current.exists:
            revs.append(current)
        for rev_num in self.get_keep_revisions(page_id):
            if rev_num == current.revision:
                continue
            k = self.get_kept_revision(page_id, rev_num)
            if k is not None:
                revs.append(k)
        return revs

    # --- Writing & Saving Pages ---

    def detect_languages(self, text: str) -> str:
        if not self.config.languages:
            return ""
        counts: dict[str, int] = {}
        for lang, pattern in self.config.languages.items():
            matches = re.findall(pattern, text, re.IGNORECASE)
            if len(matches) >= self.config.language_limit:
                counts[lang] = len(matches)
        return ",".join(sorted(counts, key=lambda k: (-counts[k], k)))

    def detect_cluster(self, text: str) -> str:
        if not self.config.page_cluster:
            return ""
        first_line = text.split("\n", 1)[0].strip()
        m = re.match(r"^\[\[([^\]]+)\]\]$", first_line)
        if m:
            return free_to_normal(m.group(1))
        return ""

    def save_page(
        self,
        page_id: str,
        new_text: str,
        summary: str = "",
        username: str = "",
        minor: bool = False,
        host: str = "127.0.0.1",
        now: int | None = None,
        is_upload: bool = False,
    ) -> PageData:
        """Save a new revision of a page, archiving the previous revision to keep/ and logging to rc.log."""
        with self.lock("main"):
            ts = now if now is not None else int(time.time())
            page = self.open_page(page_id)
            if page.revision >= 1:
                self._save_keep_file(page, ts)
                self._expire_keep_files(page_id, page.lastmajor, ts)

            new_rev = page.revision + 1
            lastmajor = new_rev if not minor else page.lastmajor
            lastmajorsummary = summary if not minor else page.lastmajorsummary
            languages = "" if is_upload else self.detect_languages(new_text)

            updated = PageData(
                page_id=page_id,
                text=new_text,
                revision=new_rev,
                ts=ts,
                summary=summary,
                username=username,
                minor=minor,
                lastmajor=lastmajor,
                lastmajorsummary=lastmajorsummary,
                languages=languages,
            )
            self.page_file(page_id).write_text(encode_page(updated.to_record()), encoding="utf-8")

            if new_rev == 1 and page_id in self.config.lock_on_creation:
                self.set_page_lock(page_id, True, "LockOnCreation")

            cluster = self.detect_cluster(new_text)
            self.write_rc_log(
                ts=ts,
                page_id=page_id,
                minor=minor,
                summary=summary,
                host=host,
                username=username,
                revision=new_rev,
                languages=languages,
                cluster=cluster,
            )
            self.touch_index(ts)
            return updated

    def _save_keep_file(self, page: PageData, now: int) -> None:
        if page.revision < 1:
            return
        kd = self.keep_dir_for(page.page_id)
        kd.mkdir(parents=True, exist_ok=True)
        rec = page.to_record()
        for k in ("blocks", "flags", "diff-major", "diff-minor"):
            rec.pop(k, None)
        rec["keep-ts"] = str(now)
        self.keep_file(page.page_id, page.revision).write_text(encode_page(rec), encoding="utf-8")

    def _expire_keep_files(self, page_id: str, lastmajor: int, now: int) -> int:
        if not self.config.keep_days:
            return 0
        expire_ts = now - (self.config.keep_days * 86400)
        removed = 0
        for rev in self.get_keep_revisions(page_id):
            keep = self.get_kept_revision(page_id, rev)
            if keep is None:
                continue
            if keep.keep_ts >= expire_ts:
                continue
            if self.config.keep_major and keep.revision == lastmajor:
                continue
            self.keep_file(page_id, rev).unlink(missing_ok=True)
            removed += 1
        return removed

    # --- RC Log ---

    def write_rc_log(
        self,
        ts: int,
        page_id: str,
        minor: bool,
        summary: str,
        host: str,
        username: str,
        revision: int,
        languages: str = "",
        cluster: str = "",
    ) -> None:
        clean_summary = re.sub(r"[\r\n" + FS + r"]+", " ", summary).strip()
        clean_user = re.sub(r"[\r\n" + FS + r"]+", "", username).strip()
        line = FS.join([
            str(ts),
            page_id,
            "1" if minor else "",
            clean_summary,
            host,
            clean_user,
            str(revision),
            languages,
            cluster,
        ])
        with self.config.rc_file.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def read_rc_entries(self, include_old: bool = False) -> list[RcEntry]:
        """Parse rc.log (and optionally oldrc.log) into RcEntry objects."""
        entries: list[RcEntry] = []
        files = []
        if include_old and self.config.rc_old_file.is_file():
            files.append(self.config.rc_old_file)
        if self.config.rc_file.is_file():
            files.append(self.config.rc_file)
        for path in files:
            for line in path.read_text(encoding="utf-8", errors="replace").split("\n"):
                if not line.strip():
                    continue
                parts = line.split(FS)
                if len(parts) < 7:
                    continue
                try:
                    ts = int(parts[0])
                    rev = int(parts[6]) if parts[6].isdigit() else 0
                except ValueError:
                    continue
                summary = parts[3]
                is_rb = summary.startswith("Rollback to ")
                entries.append(
                    RcEntry(
                        ts=ts,
                        page_id=parts[1],
                        minor=bool(parts[2] and parts[2] != "0"),
                        summary=summary,
                        host=parts[4],
                        username=parts[5],
                        revision=rev,
                        languages=parts[7] if len(parts) > 7 else "",
                        cluster=parts[8] if len(parts) > 8 else "",
                        is_rollback=is_rb,
                    )
                )
        return entries

    # --- Maintenance & Deletion ---

    def page_marked_for_deletion(self, page: PageData) -> bool:
        if not self.config.deleted_page:
            return False
        return page.text.startswith(self.config.deleted_page)

    def delete_page(self, page_id: str) -> bool:
        """Delete a page file, its keep directory, and any page lock."""
        pf = self.page_file(page_id)
        existed = pf.exists()
        pf.unlink(missing_ok=True)
        kd = self.keep_dir_for(page_id)
        if kd.exists():
            shutil.rmtree(kd, ignore_errors=True)
        self.locked_page_file(page_id).unlink(missing_ok=True)
        return existed

    def run_maintenance(self, now: int | None = None) -> dict[str, object]:
        """Run Oddmuse maintenance: delete expired DeletedPage pages, expire keep files, rotate/anonymize old RC log."""
        ts = now if now is not None else int(time.time())
        deleted_pages: list[str] = []
        expired_keeps = 0
        moved_rc_entries = 0

        with self.lock("main"):
            for page_id in self.all_pages():
                page = self.open_page(page_id)
                if self.page_marked_for_deletion(page):
                    expire_ts = ts - (self.config.keep_days * 86400) if self.config.keep_days else ts + 1
                    if not self.config.keep_days or page.ts < expire_ts:
                        self.delete_page(page_id)
                        deleted_pages.append(page_id)
                        continue
                expired_keeps += self._expire_keep_files(page_id, page.lastmajor, ts)

            # Rotate & anonymize rc.log entries older than keep_host_days
            if self.config.rc_file.is_file():
                cutoff = ts - (self.config.keep_host_days * 86400)
                keep_lines: list[str] = []
                old_lines: list[str] = []
                for line in self.config.rc_file.read_text(encoding="utf-8", errors="replace").split("\n"):
                    if not line.strip():
                        continue
                    parts = line.split(FS)
                    if len(parts) >= 7 and parts[0].isdigit() and int(parts[0]) < cutoff:
                        # Anonymize IP host -> Anonymous
                        parts[4] = "Anonymous"
                        old_lines.append(FS.join(parts))
                        moved_rc_entries += 1
                    else:
                        keep_lines.append(line)
                if old_lines:
                    with self.config.rc_old_file.open("a", encoding="utf-8") as fh:
                        fh.write("\n".join(old_lines) + "\n")
                    self.config.rc_file.write_text(
                        "\n".join(keep_lines) + ("\n" if keep_lines else ""),
                        encoding="utf-8",
                    )

            self.touch_index(ts)

        return {
            "deleted_pages": deleted_pages,
            "expired_keeps": expired_keeps,
            "moved_rc_entries": moved_rc_entries,
        }

    # --- File Uploads ---

    @staticmethod
    def encode_upload(content: bytes, mime_type: str) -> str:
        """Encode binary upload into Oddmuse's #FILE <mime> [gzip]\n<base64> format."""
        encoding = "gzip" if content[:2] == b"\x1f\x8b" else ""
        b64 = base64.b64encode(content).decode("ascii")
        header = f"#FILE {mime_type} {encoding}".strip()
        return f"{header}\n{b64}\n"

    @staticmethod
    def decode_upload(page: PageData) -> tuple[str, str, bytes] | None:
        """Decode an uploaded #FILE page into (mime_type, encoding, raw_bytes)."""
        hdr = page.file_header()
        if hdr is None:
            return None
        mime_type, encoding = hdr
        _, _, body = page.text.partition("\n")
        raw = base64.b64decode(body.strip())
        if encoding == "gzip" and raw[:2] == b"\x1f\x8b":
            return mime_type, encoding, raw
        return mime_type, encoding, raw
