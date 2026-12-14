"""FastAPI web application for the Oddmuse Python wiki engine."""

from __future__ import annotations

import random
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from oddmuse import __version__
from oddmuse.config import WikiConfig
from oddmuse.diff import compute_structured_diff, compute_unified_diff
from oddmuse.markup import extract_redirect, render_wiki_html
from oddmuse.rss import build_rss_feed
from oddmuse.storage import (
    EditConflictError,
    InvalidPageIdError,
    LockedError,
    Page,
    StorageError,
    WikiStorage,
    free_to_normal,
    normal_to_free,
)

PACKAGE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = PACKAGE_DIR / "templates"
STATIC_DIR = PACKAGE_DIR / "static"


class PreviewPayload(BaseModel):
    text: str = ""
    page_id: str = ""


def parse_oddmuse_query(request: Request) -> dict[str, str]:
    """Parse both `&`- and `;`-delimited query parameters like classic Oddmuse."""
    raw = request.url.query
    if not raw:
        return {}
    normalized = raw.replace(";", "&")
    params: dict[str, str] = {}
    for key, value in parse_qsl(normalized, keep_blank_values=True):
        params[key] = value
    return params


def _format_ts(ts: int) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _format_date(ts: int) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def _format_time(ts: int) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M UTC")


def _client_host(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "127.0.0.1"


def create_app(config: WikiConfig | None = None) -> FastAPI:
    """Build and configure the Oddmuse FastAPI application."""
    cfg = config or WikiConfig()
    storage = WikiStorage(cfg)

    app = FastAPI(title=f"{cfg.site_name} (Oddmuse Python)", version=__version__)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["format_ts"] = _format_ts
    templates.env.filters["format_date"] = _format_date
    templates.env.filters["format_time"] = _format_time
    templates.env.filters["urlencode_path"] = lambda s: quote(str(s), safe="")
    templates.env.filters["normal_to_free"] = normal_to_free

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    app.state.config = cfg
    app.state.storage = storage

    def _is_admin(request: Request) -> bool:
        if not cfg.admin_passwords:
            return True
        pwd = request.cookies.get(f"{cfg.cookie_name}_pwd", "")
        return pwd in cfg.admin_passwords

    def _can_edit(request: Request) -> bool:
        if _is_admin(request):
            return True
        if not cfg.edit_allowed or storage.is_edit_locked():
            return False
        if cfg.edit_passwords:
            pwd = request.cookies.get(f"{cfg.cookie_name}_pwd", "")
            return pwd in cfg.edit_passwords
        return True

    def _cookie_username(request: Request) -> str:
        return request.cookies.get(f"{cfg.cookie_name}_username", "")

    def _base_context(request: Request, **extra: Any) -> dict[str, Any]:
        all_pages = storage.list_pages()
        ctx: dict[str, Any] = {
            "request": request,
            "config": cfg,
            "version": __version__,
            "script": cfg.script_prefix,
            "is_admin": _is_admin(request),
            "can_edit": _can_edit(request),
            "edit_locked": storage.is_edit_locked(),
            "username": _cookie_username(request),
            "page_count": len(all_pages),
            "sidebar_pages": all_pages[:50],
            "message": "",
            "error": "",
        }
        ctx.update(extra)
        return ctx

    def _render_browse(
        request: Request,
        page_id: str,
        params: dict[str, str],
        *,
        message: str = "",
        redirect_from: str = "",
    ) -> Response:
        # RecentChanges special page
        if page_id == cfg.rc_name and not params.get("revision"):
            return _render_rc(request, params)

        try:
            page = storage.get_page(page_id)
        except InvalidPageIdError as exc:
            return templates.TemplateResponse(
                request,
                "error.html",
                _base_context(request, title="Invalid Page Name", error=str(exc)),
                status_code=400,
            )

        rev_param = params.get("revision", "").strip()
        viewing_old_rev = False
        if rev_param.isdigit():
            rev_num = int(rev_param)
            if rev_num != page.revision:
                older = storage.get_revision(page.id, rev_num)
                if older is not None:
                    page = older
                    viewing_old_rev = True
                    message = message or f"Showing historical revision {rev_num}."
                else:
                    message = f"Revision {rev_num} is not available; showing current revision."

        # Handle #REDIRECT unless disabled
        if page.exists and not viewing_old_rev and params.get("redirect", "1") != "0":
            target = extract_redirect(page.text)
            if target and target != page.id and target != redirect_from:
                return RedirectResponse(
                    url=f"{cfg.script_prefix}/{quote(target, safe='')}?from={quote(page.id, safe='')}",
                    status_code=302,
                )

        if page.exists:
            body_html = render_wiki_html(
                page.text,
                storage,
                cfg,
                script_prefix=cfg.script_prefix,
                current_page=page.id,
            )
            status_code = 200
        else:
            body_html = "<p>Welcome! This page does not exist yet.</p>"
            status_code = 404

        backlinks = storage.get_backlinks(page.id) if page.exists else []
        page_locked = storage.is_page_locked(page.id)

        return templates.TemplateResponse(
            request,
            "page.html",
            _base_context(
                request,
                title=page.title,
                page=page,
                body_html=body_html,
                backlinks=backlinks,
                page_locked=page_locked,
                viewing_old_rev=viewing_old_rev,
                redirect_from=params.get("from", redirect_from),
                message=message,
            ),
            status_code=status_code,
        )

    def _render_rc(request: Request, params: dict[str, str]) -> Response:
        days_raw = params.get("days", "")
        days = int(days_raw) if days_raw.isdigit() else cfg.rc_default
        show_edits = params.get("showedit", "1") != "0"
        show_all = params.get("all", "0") == "1"
        match = params.get("match", "").strip()

        entries = storage.get_recent_changes(
            days=days,
            show_edits=show_edits,
            show_all=show_all,
            match=match,
        )
        grouped: list[tuple[str, list[Any]]] = []
        by_day: dict[str, list[Any]] = {}
        for entry in entries:
            day = _format_date(entry.ts)
            if day not in by_day:
                by_day[day] = []
                grouped.append((day, by_day[day]))
            by_day[day].append(entry)

        return templates.TemplateResponse(
            request,
            "rc.html",
            _base_context(
                request,
                title=cfg.rc_name,
                grouped_entries=grouped,
                total_entries=len(entries),
                days=days,
                show_edits=show_edits,
                show_all=show_all,
                match=match,
            ),
        )

    def _render_edit(
        request: Request,
        page_id: str,
        params: dict[str, str],
        *,
        draft_text: str | None = None,
        draft_summary: str = "",
        draft_minor: bool = False,
        preview_html: str = "",
        error: str = "",
        status_code: int = 200,
    ) -> Response:
        try:
            page = storage.get_page(page_id)
        except InvalidPageIdError as exc:
            return templates.TemplateResponse(
                request,
                "error.html",
                _base_context(request, title="Invalid Page Name", error=str(exc)),
                status_code=400,
            )

        rev_param = params.get("revision", "").strip()
        initial_text = page.text
        if rev_param.isdigit():
            older = storage.get_revision(page.id, int(rev_param))
            if older is not None:
                initial_text = older.text

        text_value = draft_text if draft_text is not None else initial_text
        page_locked = storage.is_page_locked(page.id)
        editable = _can_edit(request) and (not page_locked or _is_admin(request))

        return templates.TemplateResponse(
            request,
            "edit.html",
            _base_context(
                request,
                title=f"Edit {page.title}",
                page=page,
                text_value=text_value,
                summary_value=draft_summary,
                minor_value=draft_minor,
                preview_html=preview_html,
                page_locked=page_locked,
                editable=editable,
                error=error,
            ),
            status_code=status_code,
        )

    def _render_history(request: Request, page_id: str) -> Response:
        try:
            page = storage.get_page(page_id)
        except InvalidPageIdError as exc:
            return templates.TemplateResponse(
                request,
                "error.html",
                _base_context(request, title="Invalid Page Name", error=str(exc)),
                status_code=400,
            )
        revisions = storage.get_history(page.id)
        return templates.TemplateResponse(
            request,
            "history.html",
            _base_context(
                request,
                title=f"History of {page.title}",
                page=page,
                revisions=revisions,
            ),
        )

    def _render_diff(request: Request, page_id: str, params: dict[str, str]) -> Response:
        try:
            page = storage.get_page(page_id)
        except InvalidPageIdError as exc:
            return templates.TemplateResponse(
                request,
                "error.html",
                _base_context(request, title="Invalid Page Name", error=str(exc)),
                status_code=400,
            )
        if not page.exists:
            return templates.TemplateResponse(
                request,
                "error.html",
                _base_context(request, title="Page Not Found", error=f"Page {page.title} does not exist."),
                status_code=404,
            )

        rev_b_raw = params.get("revision", "")
        rev_a_raw = params.get("diffrevision", "")
        rev_b_num = int(rev_b_raw) if rev_b_raw.isdigit() else page.revision
        rev_a_num = int(rev_a_raw) if rev_a_raw.isdigit() else max(0, rev_b_num - 1)

        page_b = storage.get_revision(page.id, rev_b_num) or page
        page_a = storage.get_revision(page.id, rev_a_num) if rev_a_num > 0 else None

        old_text = page_a.text if page_a else ""
        new_text = page_b.text
        diff_lines = compute_structured_diff(old_text, new_text)
        unified = compute_unified_diff(
            old_text,
            new_text,
            old_label=f"{page.id} (rev {rev_a_num})",
            new_label=f"{page.id} (rev {rev_b_num})",
        )

        return templates.TemplateResponse(
            request,
            "diff.html",
            _base_context(
                request,
                title=f"Diff of {page.title}",
                page=page,
                rev_a=rev_a_num,
                rev_b=rev_b_num,
                page_a=page_a,
                page_b=page_b,
                diff_lines=diff_lines,
                unified_diff=unified,
            ),
        )

    def _render_search(request: Request, query: str) -> Response:
        matches = storage.search_pages(query)
        return templates.TemplateResponse(
            request,
            "search.html",
            _base_context(
                request,
                title=f"Search: {query}" if query else "Search",
                query=query,
                matches=matches,
            ),
        )

    def _render_index(request: Request) -> Response:
        pages = [storage.get_page(pid) for pid in storage.list_pages()]
        return templates.TemplateResponse(
            request,
            "index.html",
            _base_context(request, title="All Pages", pages=pages),
        )

    def _render_admin(request: Request, page_id: str, message: str = "") -> Response:
        page = storage.get_page(page_id) if page_id else storage.get_page(cfg.home_page)
        return templates.TemplateResponse(
            request,
            "admin.html",
            _base_context(
                request,
                title="Administration",
                page=page,
                page_locked=storage.is_page_locked(page.id),
                message=message,
            ),
        )

    def _dispatch_get(request: Request, path_page_id: str = "") -> Response:
        params = parse_oddmuse_query(request)
        action = params.get("action", "").strip().lower()
        search_query = params.get("search", "").strip()

        raw_id = params.get("id") or path_page_id or cfg.home_page
        page_id = free_to_normal(raw_id) or cfg.home_page

        if search_query and not action:
            return _render_search(request, search_query)

        if action == "edit":
            return _render_edit(request, page_id, params)
        if action == "history":
            return _render_history(request, page_id)
        if action == "diff":
            return _render_diff(request, page_id, params)
        if action == "rc":
            return _render_rc(request, params)
        if action == "rss":
            entries = storage.get_recent_changes(
                days=cfg.rc_default, show_edits=True, show_all=True
            )
            xml = build_rss_feed(entries, config=cfg, base_url=str(request.base_url))
            return Response(content=xml, media_type="application/rss+xml; charset=utf-8")
        if action == "search":
            return _render_search(request, search_query)
        if action == "index":
            return _render_index(request)
        if action == "random":
            pages = storage.list_pages()
            target = random.choice(pages) if pages else cfg.home_page
            return RedirectResponse(url=f"{cfg.script_prefix}/{quote(target, safe='')}", status_code=302)
        if action == "admin":
            return _render_admin(request, page_id)
        if action == "password":
            return templates.TemplateResponse(
                request,
                "password.html",
                _base_context(request, title="Login / Preferences"),
            )
        if action == "contrib":
            page = storage.get_page(page_id)
            contributors = storage.get_contributors(page.id)
            return templates.TemplateResponse(
                request,
                "contrib.html",
                _base_context(
                    request,
                    title=f"Contributors to {page.title}",
                    page=page,
                    contributors=contributors,
                ),
            )
        if action == "version":
            return templates.TemplateResponse(
                request,
                "version.html",
                _base_context(request, title="Version"),
            )
        if action == "raw":
            page = storage.get_page(page_id)
            if not page.exists:
                return PlainTextResponse("Page not found\n", status_code=404)
            return PlainTextResponse(page.text, media_type="text/plain; charset=utf-8")

        return _render_browse(request, page_id, params)

    async def _dispatch_post(request: Request, path_page_id: str = "") -> Response:
        params = parse_oddmuse_query(request)
        form = await request.form()
        action = str(form.get("action") or params.get("action") or "save").strip().lower()
        raw_id = str(form.get("title") or form.get("id") or params.get("id") or path_page_id or cfg.home_page)
        page_id = free_to_normal(raw_id) or cfg.home_page

        if action == "password":
            pwd = str(form.get("pwd", "")).strip()
            username = str(form.get("username", "")).strip()
            resp = RedirectResponse(url=f"{cfg.script_prefix}?action=admin", status_code=303)
            resp.set_cookie(f"{cfg.cookie_name}_pwd", pwd, httponly=True, samesite="lax")
            resp.set_cookie(f"{cfg.cookie_name}_username", username, samesite="lax")
            return resp

        if action == "editlock":
            if not _is_admin(request):
                return templates.TemplateResponse(
                    request,
                    "error.html",
                    _base_context(request, title="Forbidden", error="Administrator privileges required."),
                    status_code=403,
                )
            set_lock = str(form.get("set", "1")) == "1"
            storage.set_edit_lock(set_lock)
            msg = "Global edit lock enabled." if set_lock else "Global edit lock removed."
            return _render_admin(request, page_id, message=msg)

        if action == "pagelock":
            if not _is_admin(request):
                return templates.TemplateResponse(
                    request,
                    "error.html",
                    _base_context(request, title="Forbidden", error="Administrator privileges required."),
                    status_code=403,
                )
            set_lock = str(form.get("set", "1")) == "1"
            storage.set_page_lock(page_id, set_lock)
            msg = f"Page {normal_to_free(page_id)} {'locked' if set_lock else 'unlocked'}."
            return _render_admin(request, page_id, message=msg)

        if action == "maintain":
            if not _is_admin(request):
                return templates.TemplateResponse(
                    request,
                    "error.html",
                    _base_context(request, title="Forbidden", error="Administrator privileges required."),
                    status_code=403,
                )
            report = storage.maintain()
            msg = (
                f"Maintenance complete: deleted {len(report.deleted_pages)} page(s), "
                f"expired {report.expired_revisions} revision(s), "
                f"archived {report.archived_rc_entries} RecentChanges entries."
            )
            return _render_admin(request, page_id, message=msg)

        if action == "rollback":
            if not _can_edit(request):
                return templates.TemplateResponse(
                    request,
                    "error.html",
                    _base_context(request, title="Forbidden", error="Editing is not allowed."),
                    status_code=403,
                )
            rev_raw = str(form.get("revision", ""))
            if not rev_raw.isdigit():
                return templates.TemplateResponse(
                    request,
                    "error.html",
                    _base_context(request, title="Bad Request", error="Missing target revision."),
                    status_code=400,
                )
            storage.rollback_page(
                page_id,
                int(rev_raw),
                username=str(form.get("username") or _cookie_username(request)),
                host=_client_host(request),
                is_admin=_is_admin(request),
            )
            return RedirectResponse(url=f"{cfg.script_prefix}/{quote(page_id, safe='')}", status_code=303)

        # Save or Preview edit
        text = str(form.get("text", ""))
        summary = str(form.get("summary", ""))
        username = str(form.get("username", "")).strip() or _cookie_username(request)
        minor = str(form.get("recent_edit", "")).lower() in {"on", "1", "true", "yes"}
        old_rev_raw = str(form.get("old_revision", "")).strip()
        old_revision = int(old_rev_raw) if old_rev_raw.isdigit() else None

        if form.get("Preview") is not None:
            preview_html = render_wiki_html(
                text,
                storage,
                cfg,
                script_prefix=cfg.script_prefix,
                current_page=page_id,
            )
            return _render_edit(
                request,
                page_id,
                params,
                draft_text=text,
                draft_summary=summary,
                draft_minor=minor,
                preview_html=preview_html,
            )

        if not _can_edit(request):
            return _render_edit(
                request,
                page_id,
                params,
                draft_text=text,
                draft_summary=summary,
                draft_minor=minor,
                error="Editing is not permitted. Please log in with an edit or admin password.",
                status_code=403,
            )

        try:
            saved = storage.save_page(
                page_id,
                text,
                summary=summary,
                username=username,
                host=_client_host(request),
                minor=minor,
                old_revision=old_revision,
                is_admin=_is_admin(request),
            )
        except EditConflictError as exc:
            return _render_edit(
                request,
                page_id,
                params,
                draft_text=text,
                draft_summary=summary,
                draft_minor=minor,
                error=(
                    f"Edit conflict: {exc.current_page.title} was updated to revision "
                    f"{exc.current_page.revision} while you were editing. Review and save again."
                ),
                status_code=409,
            )
        except (LockedError, StorageError) as exc:
            return _render_edit(
                request,
                page_id,
                params,
                draft_text=text,
                draft_summary=summary,
                draft_minor=minor,
                error=str(exc),
                status_code=403,
            )

        resp = RedirectResponse(
            url=f"{cfg.script_prefix}/{quote(saved.id, safe='')}",
            status_code=303,
        )
        if username:
            resp.set_cookie(f"{cfg.cookie_name}_username", username, samesite="lax")
        return resp

    # --- Primary Wiki Routes ---

    @app.get("/")
    async def root() -> RedirectResponse:
        return RedirectResponse(url=cfg.script_prefix, status_code=302)

    @app.get("/wiki", response_class=HTMLResponse)
    async def wiki_root_get(request: Request) -> Response:
        return _dispatch_get(request, "")

    @app.post("/wiki", response_class=HTMLResponse)
    async def wiki_root_post(request: Request) -> Response:
        return await _dispatch_post(request, "")

    @app.get("/wiki/{page_id:path}", response_class=HTMLResponse)
    async def wiki_page_get(request: Request, page_id: str) -> Response:
        return _dispatch_get(request, page_id)

    @app.post("/wiki/{page_id:path}", response_class=HTMLResponse)
    async def wiki_page_post(request: Request, page_id: str) -> Response:
        return await _dispatch_post(request, page_id)

    # --- JSON API Endpoints ---

    @app.get("/api/pages")
    async def api_list_pages() -> JSONResponse:
        items = []
        for pid in storage.list_pages():
            p = storage.get_page(pid)
            items.append(
                {
                    "id": p.id,
                    "title": p.title,
                    "revision": p.revision,
                    "ts": p.ts,
                    "username": p.username,
                    "summary": p.summary,
                }
            )
        return JSONResponse({"pages": items, "count": len(items)})

    @app.get("/api/pages/{page_id}")
    async def api_get_page(page_id: str) -> JSONResponse:
        try:
            page = storage.get_page(page_id)
        except InvalidPageIdError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if not page.exists:
            return JSONResponse({"error": "Page not found", "id": page.id}, status_code=404)
        html_body = render_wiki_html(
            page.text,
            storage,
            cfg,
            script_prefix=cfg.script_prefix,
            current_page=page.id,
        )
        return JSONResponse(
            {
                "id": page.id,
                "title": page.title,
                "revision": page.revision,
                "ts": page.ts,
                "username": page.username,
                "summary": page.summary,
                "text": page.text,
                "html": html_body,
                "backlinks": storage.get_backlinks(page.id),
                "locked": storage.is_page_locked(page.id),
            }
        )

    @app.post("/api/preview")
    async def api_preview(payload: PreviewPayload) -> JSONResponse:
        rendered = render_wiki_html(
            payload.text,
            storage,
            cfg,
            script_prefix=cfg.script_prefix,
            current_page=free_to_normal(payload.page_id) if payload.page_id else "",
        )
        return JSONResponse({"html": rendered})

    @app.get("/api/search")
    async def api_search(q: str = "") -> JSONResponse:
        matches = storage.search_pages(q)
        return JSONResponse(
            {
                "query": q,
                "results": [
                    {
                        "id": m.page_id,
                        "title": m.title,
                        "snippet": m.snippet,
                        "ts": m.ts,
                        "revision": m.revision,
                        "url": f"{cfg.script_prefix}/{quote(m.page_id, safe='')}",
                    }
                    for m in matches
                ],
            }
        )

    @app.get("/api/rc")
    async def api_rc(days: int = 30, show_all: bool = False) -> JSONResponse:
        entries = storage.get_recent_changes(days=days, show_edits=True, show_all=show_all)
        return JSONResponse(
            {
                "entries": [
                    {
                        "ts": e.ts,
                        "page_id": e.page_id,
                        "title": e.title,
                        "revision": e.revision,
                        "author": e.author,
                        "summary": e.summary,
                        "minor": e.minor,
                    }
                    for e in entries
                ]
            }
        )

    return app
