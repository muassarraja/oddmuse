"""Tests for Oddmuse wiki markup rendering and XSS safety."""

from __future__ import annotations

from oddmuse.config import WikiConfig
from oddmuse.markup import extract_redirect, render_wiki_html
from oddmuse.storage import WikiStorage


def _setup(tmp_path, **cfg_kwargs):
    cfg = WikiConfig(data_dir=tmp_path / "data", **cfg_kwargs)
    storage = WikiStorage(cfg)
    return cfg, storage


def test_headings_lists_formatting_and_code(tmp_path) -> None:
    cfg, storage = _setup(tmp_path)
    src = """= Title =
== Subtitle ==

A paragraph with **bold**, *italic*, and `inline code`.

* Item one
** Nested item
* Item two

```python
print("<script>alert(1)</script>")
```
"""
    rendered = render_wiki_html(src, storage, cfg)
    assert '<h1 id="title">Title</h1>' in rendered
    assert '<h2 id="subtitle">Subtitle</h2>' in rendered
    assert "<strong>bold</strong>" in rendered
    assert "<em>italic</em>" in rendered
    assert "<code>inline code</code>" in rendered
    assert "<ul>" in rendered and "<li>Nested item</li>" in rendered
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
    assert "<script>" not in rendered


def test_links_questionmark_and_interwiki(tmp_path) -> None:
    cfg, storage = _setup(tmp_path)
    storage.save_page("Existing_Page", "Hello")
    storage.save_page("InterMap", "Wikipedia https://en.wikipedia.org/wiki/")

    src = (
        "Link to [[Existing Page]] and [[Missing Page]] and "
        "[[Existing Page|Custom Label]] and [https://example.com Example] and "
        "[https://example.org] and [[Wikipedia:Python|Py]]."
    )
    rendered = render_wiki_html(src, storage, cfg)
    assert 'href="/wiki/Existing_Page">Existing Page</a>' in rendered
    assert 'href="/wiki/Existing_Page">Custom Label</a>' in rendered
    assert 'href="/wiki?action=edit;id=Missing_Page">?</a>' in rendered
    assert 'href="https://example.com"' in rendered
    assert ">[1]</a>" in rendered
    assert 'href="https://en.wikipedia.org/wiki/Python"' in rendered


def test_redirect_include_and_tables(tmp_path) -> None:
    cfg, storage = _setup(tmp_path)
    assert extract_redirect("#REDIRECT [[Target Page]]") == "Target_Page"
    assert extract_redirect("Normal text") is None

    storage.save_page("Snippet", "Included **content**.")
    src = """<include "Snippet">

| Name | Role |
| --- | --- |
| Oddmuse | Wiki |
"""
    rendered = render_wiki_html(src, storage, cfg, current_page="Main")
    assert "Included <strong>content</strong>." in rendered
    assert '<table class="wiki-table">' in rendered
    assert "<th>Name</th>" in rendered
    assert "<td>Oddmuse</td>" in rendered


def test_recursive_include_guard(tmp_path) -> None:
    cfg, storage = _setup(tmp_path)
    storage.save_page("Loop", '<include "Loop">')
    rendered = render_wiki_html('<include "Loop">', storage, cfg, current_page="Loop")
    assert "Recursive include" in rendered
