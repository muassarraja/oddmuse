"""Tests for Oddmuse flat-file storage compatibility and behavior."""

from __future__ import annotations

import pytest

from oddmuse.config import WikiConfig
from oddmuse.storage import (
    FS,
    EditConflictError,
    InvalidPageIdError,
    LockedError,
    WikiStorage,
    encode_page_data,
    free_to_normal,
    normal_to_free,
    parse_page_data,
)


def make_storage(tmp_path) -> WikiStorage:
    cfg = WikiConfig(data_dir=tmp_path / "data")
    return WikiStorage(cfg)


def test_encode_and_parse_oddmuse_format() -> None:
    original = {
        "text": "Line 1\nLine 2\n\tIndented line\nLine 4",
        "ts": "1700000000",
        "revision": "3",
        "summary": "Initial edit",
    }
    encoded = encode_page_data(original)
    assert "text: Line 1\n\tLine 2\n\t\tIndented line\n\tLine 4\n" in encoded
    parsed = parse_page_data(encoded)
    assert parsed == original


def test_page_id_normalization_and_validation(tmp_path) -> None:
    storage = make_storage(tmp_path)
    assert free_to_normal("Hello World") == "Hello_World"
    assert normal_to_free("Hello_World") == "Hello World"

    with pytest.raises(InvalidPageIdError):
        storage.get_page("../etc/passwd")
    with pytest.raises(InvalidPageIdError):
        storage.get_page("")


def test_save_history_rollback_and_rc_log(tmp_path) -> None:
    storage = make_storage(tmp_path)

    p1 = storage.save_page("HomePage", "First version", summary="Create", username="Alice", now=1000)
    assert p1.revision == 1
    assert p1.exists
    assert (storage.config.page_dir / "HomePage.pg").is_file()

    p2 = storage.save_page("HomePage", "Second version", summary="Update", username="Bob", now=2000)
    assert p2.revision == 2
    assert (storage.config.keep_dir / "HomePage" / "1.kp").is_file()

    history = storage.get_history("HomePage")
    assert [r.revision for r in history] == [2, 1]
    assert storage.get_revision("HomePage", 1).text == "First version"

    # Rollback to rev 1 creates rev 3
    p3 = storage.rollback_page("HomePage", 1, username="Alice")
    assert p3.revision == 3
    assert p3.text == "First version"

    # rc.log uses ASCII FS separator
    rc_raw = storage.config.rc_file.read_text(encoding="utf-8")
    assert FS in rc_raw
    entries = storage.get_recent_changes(days=0, show_all=True)
    assert len(entries) == 3
    assert entries[0].revision == 3


def test_edit_conflict_detection(tmp_path) -> None:
    storage = make_storage(tmp_path)
    storage.save_page("Notes", "v1", username="Alice")
    storage.save_page("Notes", "v2", username="Bob")

    with pytest.raises(EditConflictError) as exc_info:
        storage.save_page("Notes", "v3", old_revision=1, username="Alice")
    assert exc_info.value.current_page.revision == 2


def test_locks_search_backlinks_and_maintenance(tmp_path) -> None:
    storage = make_storage(tmp_path)
    storage.save_page("HomePage", "See [[Guide]] for details.", username="Alice")
    storage.save_page("Guide", "Python wiki engine guide.", username="Bob")
    storage.save_page("TempPage", "DeletedPage remove me", username="Alice")

    # Search
    hits = storage.search_pages("python")
    assert [h.page_id for h in hits] == ["Guide"]

    # Backlinks
    assert storage.get_backlinks("Guide") == ["HomePage"]

    # Contributors
    storage.save_page("Guide", "Python wiki engine guide v2.", username="Alice")
    contribs = dict(storage.get_contributors("Guide"))
    assert contribs == {"Bob": 1, "Alice": 1}

    # Page lock
    storage.set_page_lock("Guide", True)
    with pytest.raises(LockedError):
        storage.save_page("Guide", "blocked", is_admin=False)
    # Admin bypasses lock
    saved = storage.save_page("Guide", "admin edit", is_admin=True)
    assert saved.revision == 3

    # Global edit lock
    storage.set_edit_lock(True)
    with pytest.raises(LockedError):
        storage.save_page("HomePage", "blocked", is_admin=False)
    storage.set_edit_lock(False)

    # Maintenance deletes DeletedPage
    report = storage.maintain()
    assert report.deleted_pages == ["TempPage"]
    assert not storage.page_exists("TempPage")
