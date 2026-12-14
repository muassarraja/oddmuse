"""Ported tests from t/password.t, t/cookie.t, t/ban.t, t/lock.t, t/lock-on-creation.t, t/security.t, t/xss.t, t/surge-protection.t, t/upload.t, t/download.t."""

from __future__ import annotations

import hashlib


class TestAuthAndLocking:
    def test_plain_and_hashed_passwords_and_cookies(self, make_wiki):
        salt = "mysalt"
        hashed = hashlib.sha256((salt + "topsecret").encode()).hexdigest()
        client, _ = make_wiki(
            admin_pass=hashed,
            edit_pass=hashlib.sha256((salt + "editpwd").encode()).hexdigest(),
            pass_hash_function="sha256",
            pass_salt=salt,
            edit_allowed=0,
        )

        # Guest cannot edit when edit_allowed=0
        r_guest = client.post("/", data={"title": "Test", "text": "nope\n"})
        assert r_guest.status_code == 403

        # Editor login via cookie allows editing
        r_login = client.post("/?action=password", data={"action": "password", "username": "Ed", "pwd": "editpwd"}, follow_redirects=False)
        assert r_login.status_code == 303
        r_ed = client.post("/", data={"title": "Test", "text": "allowed by editor\n"}, follow_redirects=False)
        assert r_ed.status_code == 303

        # Editor cannot access admin debug, admin can
        assert client.get("/?action=debug").status_code == 403
        assert client.get("/?action=debug;pwd=topsecret").status_code == 200

    def test_site_editlock_and_pagelock_and_lock_on_creation(self, make_wiki):
        client, _ = make_wiki(admin_pass="adm", lock_on_creation={"ProtectedPage"})

        # Lock on creation: first edit creates and locks page
        r1 = client.post("/", data={"title": "ProtectedPage", "text": "initial\n"}, follow_redirects=False)
        assert r1.status_code == 303
        assert client.app.state.storage.is_page_locked("ProtectedPage")

        # Guest cannot edit locked page, admin can
        assert client.post("/", data={"title": "ProtectedPage", "text": "vandal\n"}).status_code == 403
        assert client.post("/", data={"title": "ProtectedPage", "text": "admin edit\n", "pwd": "adm"}, follow_redirects=False).status_code == 303

        # Admin unlocks page
        client.get("/?action=pagelock;id=ProtectedPage;set=0;pwd=adm")
        assert not client.app.state.storage.is_page_locked("ProtectedPage")

        # Site-wide editlock
        assert client.get("/?action=editlock;set=1;pwd=adm").status_code == 200
        assert client.post("/", data={"title": "AnyPage", "text": "blocked\n"}).status_code == 403
        assert client.get("/?action=editlock;set=0;pwd=adm").status_code == 200
        assert client.post("/", data={"title": "AnyPage", "text": "works again\n"}, follow_redirects=False).status_code == 303


class TestBansSecurityAndSurge:
    def test_banned_hosts_and_banned_content(self, make_wiki):
        client, _ = make_wiki(admin_pass="adm", banned_can_read=False)
        storage = client.app.state.storage
        storage.save_page("BannedHosts", " ^192\\.0\\.2\\.99 # spammer\n")
        storage.save_page("BannedContent", " buy-viagra # spam link\n")

        # Banned host cannot read when banned_can_read=False
        r_ban = client.get("/HomePage", headers={"x-forwarded-for": "192.0.2.99"})
        assert r_ban.status_code == 403

        # Normal user blocked by BannedContent
        r_spam = client.post("/", data={"title": "SpamPage", "text": "Click buy-viagra now!\n"})
        assert r_spam.status_code == 403
        assert "banned text" in r_spam.text.lower()

        # Admin bypasses BannedContent
        r_admin = client.post("/", data={"title": "SpamPage", "text": "Discussing buy-viagra\n", "pwd": "adm"}, follow_redirects=False)
        assert r_admin.status_code == 303

    def test_xss_escaping(self, make_wiki):
        client, _ = make_wiki(admin_pass="foo")

        r_search = client.get('/?search=<script>alert("Owned!")</script>')
        assert r_search.status_code == 200
        assert "<script>alert" not in r_search.text
        assert "&lt;script&gt;alert(" in r_search.text

        r_rep = client.get("/?search=<alex>;replace=<berta>;pwd=foo")
        assert r_rep.status_code == 200
        assert "&lt;alex&gt;" in r_rep.text
        assert "&lt;berta&gt;" in r_rep.text

        client.post("/", data={"title": "XssPage", "text": "<img src=x onerror=alert(1)>\n"})
        r_page = client.get("/XssPage")
        assert "<img src=x" not in r_page.text
        assert "&lt;img src=x" in r_page.text

    def test_surge_protection(self, make_wiki):
        client, _ = make_wiki(
            admin_pass="adm",
            surge_protection=True,
            surge_protection_time=60,
            surge_protection_views=3,
        )
        for _ in range(3):
            assert client.get("/HomePage").status_code == 200
        # 4th request exceeds window limit -> 503
        assert client.get("/HomePage").status_code == 503
        # Admin bypasses surge protection
        assert client.get("/HomePage?pwd=adm").status_code == 200


class TestUploadsAndDownloads:
    def test_upload_permissions_mime_and_download(self, make_wiki):
        client, _ = make_wiki(admin_pass="adm", upload_allowed=False)
        png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"

        # Non-admin upload denied when upload_allowed=False
        r_deny = client.post(
            "/",
            data={"title": "LogoPic"},
            files={"file": ("logo.png", png_bytes, "image/png")},
        )
        assert r_deny.status_code == 403

        # Disallowed MIME type rejected with 415
        r_mime = client.post(
            "/",
            data={"title": "BadFile", "pwd": "adm"},
            files={"file": ("evil.exe", b"MZ...", "application/octet-stream")},
        )
        assert r_mime.status_code == 415

        # Admin uploads valid PNG
        r_ok = client.post(
            "/",
            data={"title": "LogoPic", "summary": "site logo", "pwd": "adm"},
            files={"file": ("logo.png", png_bytes, "image/png")},
            follow_redirects=False,
        )
        assert r_ok.status_code == 303

        # Page view shows uploaded image + summary
        r_view = client.get("/LogoPic")
        assert "This page contains an uploaded file" in r_view.text
        assert "site logo" in r_view.text
        assert "action=download;id=LogoPic" in r_view.text

        # Download serves exact binary bytes & content-type
        r_dl = client.get("/?action=download;id=LogoPic")
        assert r_dl.status_code == 200
        assert r_dl.headers["content-type"] == "image/png"
        assert r_dl.content == png_bytes
        assert "etag" in r_dl.headers

    def test_health_version_admin_unlock(self, make_wiki):
        client, _ = make_wiki(admin_pass="adm")
        assert client.get("/health").json()["status"] == "ok"
        assert "Oddmuse Python" in client.get("/?action=version").text
        assert "Administration" in client.get("/?action=admin;pwd=adm").text
        assert "Removed locks" in client.get("/?action=unlock;pwd=adm").text
