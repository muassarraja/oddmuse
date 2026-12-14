# Oddmuse (Python / FastAPI)

A modernized Python port of the [Oddmuse](https://oddmuse.org/) flat-file wiki engine, built with **FastAPI**, **Jinja2**, and **Uvicorn** — no database required.

## Highlights

- **Oddmuse flat-file storage compatibility**: Stores pages in `page/<id>.pg`, historical revisions in `keep/<id>/<rev>.kp`, and RecentChanges in FS-delimited (`\x1e`) `rc.log` / `oldrc.log`.
- **Wiki markup & links**: Paragraphs, nested `*` lists, Setext/ATX headings, `[[Free Links]]`, optional `WikiWords`, `InterMap` links, footnotes `[1]`, `<include>`, `<journal>`, `<titles>`, `<search>`, smilies, and XSS-safe HTML escaping.
- **Full wiki workflows**: Page editing, live preview, revision history, word-level HTML diffs, 3-way merge with conflict markers, single-page and wiki-wide rollbacks, comments, and file uploads (`#FILE`).
- **Administration & security**: Plain or hashed admin/editor passwords, `BannedHosts`, `BannedContent`, site-wide `editlock`, per-page `pagelock`, surge protection, global search-and-replace, RSS 2.0 feeds, and maintenance log rotation/anonymization.
- **Modernized Python package**: Modular `oddmuse/` package with typed `WikiConfig`, `create_app()` factory, responsive UI, and a full `pytest` suite.

## Quickstart

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Start the wiki server on http://0.0.0.0:3000
oddmuse --port 3000 --data-dir /tmp/oddmuse
```

### Environment Variables

| Variable | Description | Default |
| --- | --- | --- |
| `WIKI_DATA_DIR` | Directory for `page/`, `keep/`, `rc.log`, and locks | `/tmp/oddmuse` |
| `WIKI_SITE_NAME` | Site title displayed in headers and feeds | `Wiki` |
| `WIKI_HOME_PAGE` | Default landing page name | `HomePage` |
| `WIKI_ADMIN_PASS` | Whitespace-separated admin password(s) | _(none)_ |
| `WIKI_EDIT_PASS` | Whitespace-separated editor password(s) | _(none)_ |
| `WIKI_UPLOAD_ALLOWED` | Allow non-admin file uploads (`1`/`true`) | `false` |
| `WIKI_WIKI_LINKS` | Enable CamelCase WikiWord linking (`1`/`true`) | `false` |

## Running Tests

```bash
pytest -v
```

## License

GNU General Public License v3.0 or later — see `LICENSE` and `GPL`.
