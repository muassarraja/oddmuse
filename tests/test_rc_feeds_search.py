"""Ported tests from t/rc.t, t/rc-pagination.t, t/cache.t, t/include.t, t/journal2.t, t/search-inclusion.t, t/search-tag.t, t/clusters.t, t/languages.t."""

from __future__ import annotations

import re
import time


class TestRecentChangesAndFeeds:
    def test_rc_days_default_and_pagination(self, client):
        r = client.get("/?action=rc;days=WTF")
        assert r.status_code == 200
        assert "Updates in the last 30 days" in r.text

        r3 = client.get("/?action=rc;days=3")
        m = re.search(r"action=rc;from=(\d+);upto=(\d+)", r3.text)
        assert m is not None
        f1, u1 = int(m.group(1)), int(m.group(2))
        assert u1 - f1 == 3 * 86400

        # Click More... once more
        r_next = client.get(f"/?action=rc;from={f1};upto={u1}")
        m2 = re.search(r"action=rc;from=(\d+);upto=(\d+)", r_next.text)
        assert m2 is not None
        assert int(m2.group(2)) - int(m2.group(1)) == 3 * 86400

    def test_rc_filters_and_raw_format(self, client):
        storage = client.app.state.storage
        now = int(time.time())
        storage.save_page("Mendacibombus", "This is the place.\n", summary="samba", username="berta", host="tisch", now=now - 30)
        storage.save_page("Bombia", "This is the time.\n", summary="tango", username="alex", host="tisch", now=now - 20)
        storage.save_page("Confusibombus", "This is order.\n", summary="ballet", username="berta", host="stuhl", minor=True, now=now - 10)
        storage.save_page("Mucidobombus", "This is chaos.\n", summary="tarantella", username="alex", host="stuhl", now=now - 5)

        r = client.get("/?action=rc;rcfilteronly=time|place")
        assert "Mendacibombus" in r.text and "samba" in r.text
        assert "Bombia" in r.text and "tango" in r.text
        assert "Mucidobombus" not in r.text

        # Minor edits hidden by default, shown with showedit=1
        r_default = client.get("/?action=rc")
        assert "Confusibombus" not in r_default.text
        r_minor = client.get("/?action=rc;showedit=1")
        assert "Confusibombus" in r_minor.text

        # Raw RC format
        raw = client.get("/?action=rc;raw=1")
        assert "title: Wiki" in raw.text
        assert "title: Mucidobombus" in raw.text
        assert "description: tarantella" in raw.text

    def test_rss_feed_and_exclude(self, client):
        storage = client.app.state.storage
        storage.save_page("PublicNews", "Big release!\n", summary="released v3")
        storage.save_page("SecretScratch", "Ignore me\n", summary="scratch")
        storage.save_page("RssExclude", "SecretScratch\n")

        rss = client.get("/?action=rss")
        assert rss.status_code == 200
        assert "application/rss+xml" in rss.headers["content-type"]
        assert "<rss version=\"2.0\">" in rss.text
        assert "<title>PublicNews</title>" in rss.text
        assert "SecretScratch" not in rss.text


class TestDirectivesAndSearch:
    def test_include_and_recursion_guard(self, client):
        storage = client.app.state.storage
        storage.save_page("Snippet", "Included *text* here.\n")
        storage.save_page("HostPage", 'Before\n<include "Snippet">\nAfter\n')
        storage.save_page("LoopA", '<include "LoopB">\n')
        storage.save_page("LoopB", '<include "LoopA">\n')

        r = client.get("/HostPage")
        assert "Included *text* here." in r.text
        assert 'class="include Snippet"' in r.text

        r_loop = client.get("/LoopA")
        assert "Recursive include" in r_loop.text

    def test_journal_and_titles_directives(self, client):
        storage = client.app.state.storage
        storage.save_page("2026-12-01_Alpha", "First entry\n")
        storage.save_page("2026-12-02_Beta", "Second entry\n")
        storage.save_page("Blog", '<journal 5 "^2026-">')
        storage.save_page("BlogTitles", '<titles 5 "^2026-">')

        r_j = client.get("/Blog")
        assert "First entry" in r_j.text
        assert "Second entry" in r_j.text
        assert r_j.text.index("Second entry") < r_j.text.index("First entry")

        r_t = client.get("/BlogTitles")
        assert "2026-12-02 Beta" in r_t.text
        assert "First entry" not in r_t.text

    def test_search_and_search_tag_and_admin_replace(self, make_wiki):
        client, _ = make_wiki(admin_pass="secret")
        storage = client.app.state.storage
        storage.save_page("Alpha", "The quick brown fox.\n")
        storage.save_page("Beta", "Another brown bear.\n")
        storage.save_page("SearchHost", "<search brown>\n")

        r = client.get("/?search=brown")
        assert r.status_code == 200
        assert "3 pages found." in r.text
        assert '<strong class="match">brown</strong>' in r.text

        r_tag = client.get("/SearchHost")
        assert "Alpha" in r_tag.text
        assert "Beta" in r_tag.text

        # Non-admin replace denied
        r_deny = client.get("/?search=brown;replace=golden")
        assert r_deny.status_code == 403

        # Admin replace succeeds
        r_ok = client.get("/?search=brown;replace=golden;pwd=secret")
        assert r_ok.status_code == 200
        assert "golden fox" in storage.open_page("Alpha").text
        assert "golden bear" in storage.open_page("Beta").text

    def test_index_random_etag_languages_and_clusters(self, make_wiki):
        client, _ = make_wiki(
            languages={"de": r"\b(?:der|die|das|und)\b"},
            language_limit=2,
            page_cluster="Cluster",
        )
        storage = client.app.state.storage
        p = storage.save_page("DeutschPage", "[[MainCluster]]\nder Hund und die Katze\n")
        assert p.languages == "de"

        entries = storage.read_rc_entries()
        assert entries[-1].cluster == "MainCluster"

        r_idx = client.get("/?action=index;raw=1")
        assert "DeutschPage" in r_idx.text

        r_page = client.get("/DeutschPage")
        assert "etag" in r_page.headers

        r_rand = client.get("/?action=random", follow_redirects=False)
        assert r_rand.status_code == 302
        assert r_rand.headers["location"] == "/DeutschPage"
