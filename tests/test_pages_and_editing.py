"""Ported tests from t/edit.t, t/new.t, t/pagenames.t, t/summary.t, t/raw.t, t/redirection.t, t/comments.t, t/dotfiles.t."""

from __future__ import annotations


class TestPagesAndEditing:
    def test_edit_form_structure(self, client):
        r = client.get("/?action=edit;id=NewPage")
        assert r.status_code == 200
        assert 'name="text"' in r.text
        assert 'id="text"' in r.text
        assert 'class="content edit"' in r.text
        assert 'class="wrapper close"' in r.text
        assert "<footer" in r.text

    def test_create_edit_and_browse_page(self, client):
        r = client.post(
            "/",
            data={"title": "SandBox", "text": "Hello Oddmuse!", "summary": "first edit", "username": "Alex"},
            follow_redirects=False,
        )
        assert r.status_code == 303
        assert r.headers["location"] == "/SandBox"

        page = client.get("/SandBox")
        assert page.status_code == 200
        assert "Hello Oddmuse!" in page.text
        assert "Alex" in page.text
        assert "first edit" in page.text

    def test_wiki_prefix_route(self, client):
        client.post("/wiki", data={"title": "HomePage", "text": "Welcome home!"})
        r = client.get("/wiki/HomePage")
        assert r.status_code == 200
        assert "Welcome home!" in r.text

    def test_preview_does_not_save(self, client):
        r = client.post(
            "/",
            data={"title": "DraftPage", "text": "* preview item\n", "Preview": "Preview"},
        )
        assert r.status_code == 200
        assert "Preview" in r.text
        assert "<ul><li>preview item</li></ul>" in r.text
        assert not client.app.state.storage.page_exists("DraftPage")

    def test_empty_new_page_rejected(self, client):
        r = client.post("/", data={"title": "EmptyPage", "text": ""})
        assert r.status_code == 400
        assert "No changes to be saved" in r.text

    def test_noop_save_does_not_bump_revision(self, client):
        client.post("/", data={"title": "Stable", "text": "same content\n"})
        rev1 = client.app.state.storage.open_page("Stable").revision
        r = client.post("/", data={"title": "Stable", "text": "same content\n"}, follow_redirects=False)
        assert r.status_code == 303
        assert client.app.state.storage.open_page("Stable").revision == rev1

    def test_pagenames_and_dotfiles_rejected(self, client):
        for bad in (".secret", "../etc/passwd", "a/b", "0", "x" * 130):
            r = client.get(f"/?action=browse;id={bad}")
            assert r.status_code == 400, f"Expected 400 for {bad!r}"

    def test_raw_modes(self, client):
        client.post("/", data={"title": "RawTest", "text": "Line 1\nLine 2\n", "username": "Bob"})
        r1 = client.get("/?action=browse;id=RawTest;raw=1")
        assert r1.status_code == 200
        assert r1.text == "Line 1\nLine 2\n"

        r2 = client.get("/?action=browse;id=RawTest;raw=2")
        assert r2.status_code == 200
        lines = r2.text.splitlines()
        assert lines[0].endswith(" 1 Bob")
        assert lines[1] == "Line 1"

        r404 = client.get("/?action=browse;id=DoesNotExist;raw=1")
        assert r404.status_code == 404

    def test_summary_default_and_truncation(self, client):
        long_text = "word " * 60
        client.post("/", data={"title": "LongPage", "text": long_text})
        page = client.app.state.storage.open_page("LongPage")
        assert page.summary.endswith(" . . .")
        assert len(page.summary) <= 160

    def test_redirection_and_override(self, client):
        client.post("/", data={"title": "TargetPage", "text": "Arrived at target."})
        client.post("/", data={"title": "AliasPage", "text": "#REDIRECT [[TargetPage]]"})

        r = client.get("/AliasPage", follow_redirects=False)
        assert r.status_code == 302
        assert "id=TargetPage" in r.headers["location"]

        followed = client.get("/AliasPage", follow_redirects=True)
        assert "Arrived at target." in followed.text
        assert "Redirected from" in followed.text

        no_redir = client.get("/?action=browse;id=AliasPage;redirect=0", follow_redirects=False)
        assert no_redir.status_code == 200
        assert "#REDIRECT" in no_redir.text

    def test_comments_and_undelete(self, make_wiki):
        client, _ = make_wiki(comments_prefix="Comments_on_")
        client.post("/", data={"title": "Comments_on_HomePage", "text": "DeletedPage\n"})

        # Posting a comment undeletes DeletedPage and appends formatted signature
        r = client.post(
            "/",
            data={"title": "Comments_on_HomePage", "aftertext": "Nice wiki!", "username": "Clara"},
            follow_redirects=True,
        )
        assert r.status_code == 200
        assert "Nice wiki!" in r.text
        assert "-- Clara" in r.text
        assert "DeletedPage" not in client.app.state.storage.open_page("Comments_on_HomePage").text
