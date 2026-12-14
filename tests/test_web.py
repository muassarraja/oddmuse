"""End-to-end HTTP and API tests for the Oddmuse Python FastAPI app."""

from __future__ import annotations

from fastapi.testclient import TestClient

from oddmuse.app import create_app
from oddmuse.config import WikiConfig


def make_client(tmp_path, **cfg_kwargs) -> TestClient:
    cfg = WikiConfig(data_dir=tmp_path / "data", **cfg_kwargs)
    return TestClient(create_app(cfg))


def test_root_redirect_and_missing_homepage(tmp_path) -> None:
    client = make_client(tmp_path)
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "/wiki"

    home = client.get("/wiki")
    assert home.status_code == 404
    assert "HomePage" in home.text


def test_create_browse_edit_history_diff_and_semicolon_params(tmp_path) -> None:
    client = make_client(tmp_path)

    # Semicolon query string compatibility (?action=edit;id=HomePage)
    edit_form = client.get("/wiki?action=edit;id=HomePage")
    assert edit_form.status_code == 200
    assert "Edit HomePage" in edit_form.text

    # Save rev 1
    save1 = client.post(
        "/wiki/HomePage",
        data={
            "title": "HomePage",
            "text": "= Welcome =\n\nSee [[About Us]].",
            "summary": "Initial homepage",
            "username": "Muassar",
            "old_revision": "0",
        },
        follow_redirects=False,
    )
    assert save1.status_code == 303
    assert save1.headers["location"] == "/wiki/HomePage"

    # Browse returns 200 now
    page = client.get("/wiki/HomePage")
    assert page.status_code == 200
    assert "Welcome" in page.text
    assert 'href="/wiki?action=edit;id=About_Us"' in page.text

    # Save rev 2
    save2 = client.post(
        "/wiki/HomePage",
        data={
            "title": "HomePage",
            "text": "= Welcome =\n\nUpdated text with [[About Us]].",
            "summary": "Refine intro",
            "username": "Muassar",
            "old_revision": "1",
        },
        follow_redirects=False,
    )
    assert save2.status_code == 303

    # History & Diff
    hist = client.get("/wiki?action=history;id=HomePage")
    assert hist.status_code == 200
    assert "Refine intro" in hist.text
    assert "Initial homepage" in hist.text

    diff = client.get("/wiki?action=diff;id=HomePage;revision=2;diffrevision=1")
    assert diff.status_code == 200
    assert "Updated text" in diff.text

    # Raw
    raw = client.get("/wiki?action=raw;id=HomePage")
    assert raw.status_code == 200
    assert "Updated text" in raw.text


def test_rc_rss_search_index_and_json_api(tmp_path) -> None:
    client = make_client(tmp_path)
    client.post(
        "/wiki/Python_Guide",
        data={"title": "Python_Guide", "text": "FastAPI powers Oddmuse.", "summary": "Add guide"},
    )

    rc = client.get("/wiki/RecentChanges")
    assert rc.status_code == 200
    assert "Python Guide" in rc.text

    rss = client.get("/wiki?action=rss")
    assert rss.status_code == 200
    assert "application/rss+xml" in rss.headers["content-type"]
    assert "<title>Python Guide</title>" in rss.text

    search = client.get("/wiki?search=FastAPI")
    assert search.status_code == 200
    assert "Python Guide" in search.text

    index = client.get("/wiki?action=index")
    assert index.status_code == 200
    assert "Python Guide" in index.text

    # JSON APIs
    api_pages = client.get("/api/pages")
    assert api_pages.status_code == 200
    assert api_pages.json()["count"] == 1

    api_page = client.get("/api/pages/Python_Guide")
    assert api_page.status_code == 200
    assert "FastAPI powers Oddmuse." in api_page.json()["text"]

    api_preview = client.post("/api/preview", json={"text": "**Hello** world", "page_id": "HomePage"})
    assert api_preview.status_code == 200
    assert "<strong>Hello</strong>" in api_preview.json()["html"]

    api_search = client.get("/api/search?q=FastAPI")
    assert api_search.status_code == 200
    assert len(api_search.json()["results"]) == 1


def test_admin_auth_and_locks(tmp_path) -> None:
    client = make_client(tmp_path, admin_pass="secret123")
    # Without cookie, editlock fails
    r = client.post("/wiki", data={"action": "editlock", "set": "1"})
    assert r.status_code == 403

    # Login via password action
    login = client.post("/wiki", data={"action": "password", "pwd": "secret123", "username": "Admin"})
    assert login.status_code == 200

    # Now editlock succeeds
    r2 = client.post("/wiki", data={"action": "editlock", "set": "1"})
    assert r2.status_code == 200
    assert "Global edit lock enabled." in r2.text


def test_modern_frontend_assets_and_ui(tmp_path) -> None:
    client = make_client(tmp_path)
    css = client.get("/static/styles.css")
    assert css.status_code == 200
    assert "--accent:" in css.text

    js = client.get("/static/app.js")
    assert js.status_code == 200
    assert "oddmuse-theme" in js.text

    edit_page = client.get("/wiki?action=edit;id=HomePage")
    assert edit_page.status_code == 200
    assert 'id="live-preview-body"' in edit_page.text
    assert 'id="theme-toggle"' in edit_page.text
    assert 'id="global-search"' in edit_page.text

