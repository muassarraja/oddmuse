"""Ported tests from t/revisions.t, t/history.t, t/diff.t, t/conflict.t, t/merge.t, t/rollback.t, t/major.t, t/maintain.t, t/contributors.t."""

from __future__ import annotations

import time

from oddmuse.storage import FS, encode_page, parse_data


class TestStorageFormatAndRevisions:
    def test_flat_file_encode_parse_roundtrip(self):
        rec = {
            "ts": "1700000000",
            "revision": "3",
            "summary": "multiline test",
            "username": "Alice",
            "text": "line 1\nline 2\n\tindented\nline 4\n",
        }
        encoded = encode_page(rec)
        assert "text: line 1\n\tline 2\n\t\tindented\n\tline 4\n\t\n" in encoded
        parsed = parse_data(encoded)
        assert parsed == rec

    def test_revisions_and_history(self, client):
        client.post("/", data={"title": "Doc", "text": "v1\n", "summary": "create", "username": "Alice"})
        client.post("/", data={"title": "Doc", "text": "v2\n", "summary": "minor fix", "username": "Bob", "recent_edit": "on"})
        client.post("/", data={"title": "Doc", "text": "v3\n", "summary": "major update", "username": "Alice"})

        # Check current & kept revisions
        r_rev1 = client.get("/?action=browse;id=Doc;revision=1")
        assert "v1" in r_rev1.text
        assert "Showing revision 1" in r_rev1.text

        r_missing = client.get("/?action=browse;id=Doc;revision=99")
        assert "Revision 99 not available" in r_missing.text
        assert "v3" in r_missing.text

        # HTML history
        hist = client.get("/?action=history;id=Doc")
        assert hist.status_code == 200
        assert "Revision 3" in hist.text
        assert "Revision 2" in hist.text
        assert "Revision 1" in hist.text
        assert "minor fix" in hist.text

        # Raw history
        raw_hist = client.get("/?action=history;id=Doc;raw=1")
        assert "revision: 3" in raw_hist.text
        assert "revision: 1" in raw_hist.text

        # Contributors
        contrib = client.get("/?action=contrib;id=Doc")
        assert "Alice: 2" in contrib.text
        assert "Bob: 1" in contrib.text

    def test_diff_and_major_diff(self, client):
        client.post("/", data={"title": "DiffPage", "text": "Hello old world\n", "summary": "v1"})
        client.post("/", data={"title": "DiffPage", "text": "Hello mid world\n", "summary": "v2", "recent_edit": "on"})
        client.post("/", data={"title": "DiffPage", "text": "Hello new world\n", "summary": "v3", "recent_edit": "on"})

        d1 = client.get("/?action=browse;id=DiffPage;diff=1")
        assert 'class="diff"' in d1.text
        assert "<strong>mid</strong>" in d1.text
        assert "<strong>new</strong>" in d1.text

        d2 = client.get("/?action=browse;id=DiffPage;diff=2")
        assert "<strong>old</strong>" in d2.text
        assert "<strong>new</strong>" in d2.text

    def test_three_way_merge_and_conflict(self, client):
        storage = client.app.state.storage
        storage.save_page("MergeDoc", "line A\nline B\nline C\n", username="Alice", now=1000)
        # Bob edits line C while Alice started editing at ts=1000
        storage.save_page("MergeDoc", "line A\nline B\nline C by Bob\n", username="Bob", now=1010)

        # Clean non-overlapping edit by Clara based on ts=1000
        r_clean = client.post(
            "/",
            data={
                "title": "MergeDoc",
                "text": "line A by Clara\nline B\nline C\n",
                "oldtime": "1000",
                "username": "Clara",
            },
            follow_redirects=True,
        )
        assert r_clean.status_code == 200
        merged_text = storage.open_page("MergeDoc").text
        assert "line A by Clara" in merged_text
        assert "line C by Bob" in merged_text
        assert "<<<<<<<" not in merged_text

        # Conflicting edit on line A by Dave based on ts=1000
        r_conflict = client.post(
            "/",
            data={
                "title": "MergeDoc",
                "text": "line A by Dave\nline B\nline C\n",
                "oldtime": "1000",
                "username": "Dave",
            },
        )
        assert "conflict" in r_conflict.text.lower()
        assert "<<<<<<<" in storage.open_page("MergeDoc").text

    def test_rollback_single_page_and_all_pages(self, client):
        storage = client.app.state.storage
        storage.save_page("PageA", "good A\n", username="Alice", now=1000)
        storage.save_page("PageA", "vandalized A\n", username="Troll", now=2000)
        storage.save_page("PageB", "created by troll\n", username="Troll", now=2000)

        r = client.get("/?action=rollback;id=PageA;to=1500")
        assert r.status_code == 200
        assert storage.open_page("PageA").text == "good A\n"

        # Wiki-wide rollback marks post-cutoff new page as DeletedPage
        r_all = client.get("/?action=rollback;to=1500")
        assert r_all.status_code == 200
        assert storage.open_page("PageB").text.startswith("DeletedPage")

    def test_maintenance_deletes_marked_pages_and_anonymizes_old_rc(self, client):
        storage = client.app.state.storage
        cfg = client.app.state.config

        # Create a page marked DeletedPage
        storage.save_page("TrashPage", "DeletedPage\n", username="Admin", now=100)
        # Write a very old RC entry with an IP address
        with cfg.rc_file.open("a", encoding="utf-8") as fh:
            fh.write(f"1{FS}OldPage{FS}{FS}ancient edit{FS}10.20.30.40{FS}{FS}1{FS}{FS}\n")

        r = client.get("/?action=maintain")
        assert r.status_code == 200
        assert "TrashPage" in r.text
        assert "Moving" in r.text
        assert not storage.page_exists("TrashPage")

        # Verify old RC entry moved and anonymized
        raw_rc = client.get("/?action=rc;raw=1;from=1")
        assert "title: OldPage" in raw_rc.text
        assert "generator: Anonymous" in raw_rc.text
        assert "10.20.30.40" not in raw_rc.text
