"""Ported tests from t/default-markup.t, t/default-links.t, t/questionmark.t, t/setext.t."""

from __future__ import annotations

import pytest

from oddmuse.markup import MarkupRenderer


def _render(make_wiki, text: str, **cfg_overrides) -> str:
    client, cfg = make_wiki(**cfg_overrides)
    storage = client.app.state.storage
    renderer = MarkupRenderer(cfg, storage, base_url="http://localhost")
    return renderer.render_text(text)


class TestDefaultMarkup:
    def test_zero_and_ordinary_text(self, make_wiki):
        assert "do not eat 0 from text" in _render(make_wiki, "do not eat 0 from text")
        assert "<p>ordinary text</p>" == _render(make_wiki, "ordinary text")

    def test_paragraphs(self, make_wiki):
        out = _render(make_wiki, "paragraph\n\nparagraph")
        assert out == "<p>paragraph</p><p>paragraph</p>"

    def test_nested_lists(self, make_wiki):
        assert _render(make_wiki, "* one\n*two") == "<ul><li>one *two</li></ul>"
        assert _render(make_wiki, "* one\n\n*two") == "<ul><li>one</li></ul><p>*two</p>"
        assert _render(make_wiki, "* one\n** two") == "<ul><li>one<ul><li>two</li></ul></li></ul>"
        assert (
            _render(make_wiki, "* one\n** two\n*** three\n* four")
            == "<ul><li>one<ul><li>two<ul><li>three</li></ul></li></ul></li><li>four</li></ul>"
        )
        assert (
            _render(make_wiki, "* one\n** two\n*** three\n* four\n** five\n* six")
            == "<ul><li>one<ul><li>two<ul><li>three</li></ul></li></ul></li><li>four<ul><li>five</li></ul></li><li>six</li></ul>"
        )
        assert (
            _render(make_wiki, "* one\n* two\n** one and two\n** two and three\n* three")
            == "<ul><li>one</li><li>two<ul><li>one and two</li><li>two and three</li></ul></li><li>three</li></ul>"
        )
        assert (
            _render(make_wiki, "* one and *\n* two and * more")
            == "<ul><li>one and *</li><li>two and * more</li></ul>"
        )

    def test_entities_and_escaping(self, make_wiki):
        assert "named entities: &gt;" in _render(make_wiki, "named entities: &gt;")
        assert "garbage: &amp;" in _render(make_wiki, "garbage: &")
        assert "numbered entity: &#123;" in _render(make_wiki, "numbered entity: &#123;")
        assert "numbered hex entity: &#x123;" in _render(make_wiki, "numbered hex entity: &#x123;")
        assert "named entity: &copy;" in _render(make_wiki, "named entity: &copy;")
        assert "case: &Auml;" in _render(make_wiki, "case: &Auml;")

    def test_non_links_and_escaping(self, make_wiki):
        assert "<p>Foo::Bar</p>" == _render(make_wiki, "Foo::Bar", wiki_links=True)
        assert "<p>WikiLink</p>" == _render(make_wiki, "!WikiLink", wiki_links=True)
        assert "<p>!foo</p>" == _render(make_wiki, "!foo", wiki_links=True)
        # file:/// is NOT linked when all_network_files=False
        out = _render(make_wiki, "file:///home/foo/tutorial.pdf", network_file=True, all_network_files=False)
        assert "<a " not in out
        assert "file:///home/foo/tutorial.pdf" in out

    def test_smilies(self, make_wiki):
        smilies = {
            "HAHA!": "/pics/haha.png",
            "&lt;3": "/pics/heart.png",
        }
        out1 = _render(make_wiki, "HAHA!", smilies=smilies)
        assert '<img class="smiley" src="/pics/haha.png" alt="HAHA!" />' in out1
        out2 = _render(make_wiki, "i <3 you", smilies=smilies)
        assert '<img class="smiley" src="/pics/heart.png" alt="&lt;3" />' in out2

    def test_setext_and_atx_headings_and_hr(self, make_wiki):
        out = _render(make_wiki, "Main Heading\n============\n\nSub Heading\n-----------\n\n----")
        assert "<h2>Main Heading</h2>" in out
        assert "<h3>Sub Heading</h3>" in out
        assert "<hr />" in out
        assert "<h2>Section</h2>" in _render(make_wiki, "== Section ==")

    def test_emphasis(self, make_wiki):
        out = _render(make_wiki, "Some '''bold''' and ''italic'' text.")
        assert "<strong>bold</strong>" in out
        assert "<em>italic</em>" in out


class TestLinksAndInterMap:
    def test_wikiwords_and_questionmark(self, make_wiki):
        out = _render(make_wiki, "WikiWord", wiki_links=True, use_questionmark=True)
        assert 'class="edit"' in out
        assert 'href="http://localhost/?action=edit;id=WikiWord"' in out
        assert ">?</a>" in out

        out_no_q = _render(make_wiki, "WikiWord", wiki_links=True, use_questionmark=False)
        assert '>WikiWord</a>' in out_no_q

    def test_free_links_existing_and_missing(self, make_wiki):
        client, cfg = make_wiki()
        storage = client.app.state.storage
        storage.save_page("Existing_Page", "hello\n")
        renderer = MarkupRenderer(cfg, storage, base_url="http://localhost")

        out_exist = renderer.render_text("See [[Existing Page]] and [[Existing Page|custom]] and [[[Existing Page]]]")
        assert '<a class="local" href="http://localhost/Existing_Page">Existing Page</a>' in out_exist
        assert '<a class="local" href="http://localhost/Existing_Page">custom</a>' in out_exist
        assert '<span class="bracket">[</span>1<span class="bracket">]</span>' in out_exist

        out_missing = renderer.render_text("Missing [[Free Link]]")
        assert 'href="http://localhost/?action=edit;id=Free_Link"' in out_missing

    def test_intermap_links(self, make_wiki):
        client, cfg = make_wiki(wiki_links=True)
        storage = client.app.state.storage
        storage.save_page(
            "InterMap",
            " OddMuse http://www.emacswiki.org/cgi-bin/oddmuse.pl?\n"
            " PlanetMath http://planetmath.org/encyclopedia/%s.html\n",
        )
        renderer = MarkupRenderer(cfg, storage, base_url="http://localhost")

        out1 = renderer.render_text("OddMuse:test")
        assert 'class="inter OddMuse"' in out1
        assert 'href="http://www.emacswiki.org/cgi-bin/oddmuse.pl?test"' in out1
        assert '<span class="site">OddMuse</span>' in out1
        assert '<span class="interpage">test</span>' in out1

        out2 = renderer.render_text("PlanetMath:ZipfsLaw, and foo")
        assert 'href="http://planetmath.org/encyclopedia/ZipfsLaw.html"' in out2

        out3 = renderer.render_text("[OddMuse:test]")
        assert 'class="inter OddMuse number"' in out3
        assert ">1<" in out3

        out4 = renderer.render_text("[OddMuse:test click here]")
        assert ">click here</a>" in out4

    def test_urls_brackets_and_footnotes(self, make_wiki):
        out = _render(make_wiki, "Visit http://www.emacswiki.org. Also [https://example.com Example] and [https://example.org]")
        assert '<a class="url http" href="http://www.emacswiki.org">http://www.emacswiki.org</a>.' in out
        assert '<a class="url https" href="https://example.com">Example</a>' in out
        assert 'class="url https number"' in out
        assert '<span class="bracket">[</span>1<span class="bracket">]</span>' in out

    def test_inline_image_url(self, make_wiki):
        out = _render(make_wiki, "https://example.com/pic.png")
        assert '<img class="url https" src="https://example.com/pic.png"' in out

    def test_plain_text_page(self, make_wiki):
        client, _ = make_wiki(plain_text_pages={"RawCode"})
        client.post("/", data={"title": "RawCode", "text": "* not a list\n[[NotALink]]\n"})
        r = client.get("/RawCode")
        assert "<pre>* not a list" in r.text
        assert "<ul>" not in r.text
