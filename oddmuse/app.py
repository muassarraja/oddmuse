"""FastAPI application factory for the Oddmuse wiki engine."""

from __future__ import annotations

import datetime
import hashlib
import html
import random
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, unquote

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .auth import UserContext, WikiAuth
from .config import WikiConfig
from .diff import merge_revisions, render_html_diff, unified_diff
from .feeds import (
    filter_rc_entries,
    format_day,
    format_hm,
    format_w3c_time,
    render_rc_raw,
    render_rss_xml,
)
from .markup import MarkupRenderer, parse_redirect
from .models import PageData
from .search import search_and_replace, search_pages
from .storage import FS, WikiStorage, free_to_normal, normal_to_free, valid_id

_PACKAGE_DIR = Path(__file__).resolve().parent
_TEMPLATES_DIR = _PACKAGE_DIR / "templates"
_STATIC_DIR = _PACKAGE_DIR / "static"


def parse_oddmuse_query(query_string: str) -> dict[str, str]:
    """Parse query string supporting both '&' and Oddmuse's ';' parameter separators."""
    if not query_string:
        return {}
    normalized = query_string.replace(";", "&")
    params: dict[str, str] = {}
    for k, v in parse_qsl(normalized, keep_blank_values=True):
        params[k] = v
    return params


def _format_timestamp(ts: int) -> str:
    if not ts:
        return ""
    dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def _build_summary(
    raw_summary: str,
    text: str,
    aftertext: str | None,
    is_new_page: bool,
    max_len: int,
) -> str:
    if raw_summary:
        summary = raw_summary
    else:
        src = aftertext if aftertext else (text if is_new_page else "")
        if src.startswith("#FILE "):
            return ""
        summary = src
        if max_len and len(summary) > max_len:
            summary = summary[:max_len]
            summary = re.sub(r"\s+\S*$", "", summary).rstrip() + " . . ."
    summary = re.sub(r"[\r\n" + FS + r"]+", " ", summary).strip()
    summary = re.sub(r"\[\[([^\]]+)\]\]", r"\1", summary)
    return summary


def _append_comment(existing: str, comment: str, user: UserContext, now: int) -> str:
    comment = comment.replace("\r", "").rstrip()
    if not comment:
        return existing
    author = user.username or "Anonymous"
    if user.homepage:
        hp = user.homepage
        if not re.match(r"^[a-zA-Z]+:", hp):
            hp = "http://" + hp
        author = f"[{hp} {author}]"
    out = existing
    if out and out != "\n":
        if not out.endswith("\n"):
            out += "\n"
        out += "\n----\n\n"
    out += f"{comment}\n\n-- {author} {_format_timestamp(now)}\n\n"
    return out


def create_app(config: WikiConfig | None = None) -> FastAPI:
    """Create and configure a FastAPI Oddmuse wiki application."""
    cfg = config if config is not None else WikiConfig.from_env()
    storage = WikiStorage(cfg)
    auth = WikiAuth(cfg, storage)
    templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))

    app = FastAPI(title=cfg.site_name, version="3.0.0")
    app.state.config = cfg
    app.state.storage = storage
    app.state.auth = auth

    if _STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    def get_base_url(request: Request) -> str:
        if cfg.script_name:
            return cfg.script_name.rstrip("/")
        return ""

    def get_full_url(request: Request) -> str:
        if cfg.full_url:
            return cfg.full_url.rstrip("/")
        return str(request.base_url).rstrip("/")

    def resolve_user(request: Request, params: dict[str, str]) -> UserContext:
        username = params.get("username") or request.cookies.get("oddmuse_username", "")
        pwd = params.get("pwd") or request.cookies.get("oddmuse_pwd", "")
        homepage = params.get("homepage") or request.cookies.get("oddmuse_homepage", "")
        host = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if not host:
            host = request.client.host if request.client else "127.0.0.1"
        return auth.resolve_user(username=username, password=pwd, homepage=homepage, host=host)

    def render_error(
        request: Request,
        user: UserContext,
        title: str,
        message: str,
        status_code: int = 400,
        detail: str = "",
    ) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                "config": cfg,
                "user": user,
                "base_url": get_base_url(request),
                "page_title": title,
                "robots": "NOINDEX,NOFOLLOW",
                "error_title": title,
                "error_message": message,
                "detail": detail,
                "message": "",
                "search_query": "",
            },
            status_code=status_code,
        )

    def check_request_guards(request: Request, user: UserContext) -> HTMLResponse | None:
        ok_surge, surge_msg = auth.check_surge_protection(user.host, user)
        if not ok_surge:
            return render_error(request, user, "Too Many Requests", surge_msg, status_code=503)
        ok_read, read_msg = auth.can_read(user)
        if not ok_read:
            return render_error(request, user, "Forbidden", read_msg, status_code=403)
        return None

    # --- Health ---

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "site": cfg.site_name}

    # --- Action Handlers ---

    def handle_browse(
        request: Request,
        params: dict[str, str],
        user: UserContext,
        page_id: str,
        flash_msg: str = "",
    ) -> Response:
        norm_id = free_to_normal(page_id or cfg.home_page)
        err = valid_id(norm_id, cfg.page_name_limit)
        if err:
            return render_error(request, user, "Invalid Page Name", err, status_code=400)

        # RecentChanges page alias
        if norm_id == cfg.rc_name and not storage.page_exists(norm_id):
            return handle_rc(request, params, user)

        raw_mode = params.get("raw", "")
        rev_param = params.get("revision", "")
        requested_rev = int(rev_param) if rev_param.isdigit() else None
        page, found_rev = storage.get_revision(norm_id, requested_rev)

        if not found_rev and requested_rev:
            flash_msg = f"Revision {requested_rev} not available (showing current revision instead)."

        # Raw output
        if raw_mode in ("1", "2"):
            if not page.exists:
                return PlainTextResponse("", status_code=404)
            if raw_mode == "2":
                body = f"{page.ts} {page.revision} {page.username}\n{page.text}"
            else:
                body = page.text
            return PlainTextResponse(body, media_type="text/plain; charset=utf-8")

        # Redirect handling
        redirected_from = params.get("redirect_from", "")
        allow_redirect = params.get("redirect", "1") != "0"
        if page.exists and allow_redirect and not requested_rev and not params.get("diff"):
            target = parse_redirect(page.text)
            if target and target != norm_id and not valid_id(target, cfg.page_name_limit):
                base = get_base_url(request)
                return RedirectResponse(
                    url=f"{base}/?action=browse;id={quote(target)};redirect_from={quote(norm_id)}",
                    status_code=302,
                )

        # Diff handling
        diff_html = ""
        diff_param = params.get("diff", "")
        if diff_param and page.exists:
            diffrev_param = params.get("diffrevision", "")
            other_page: PageData | None = None
            if diffrev_param.isdigit():
                other_page = storage.get_kept_revision(norm_id, int(diffrev_param))
            else:
                kept_revs = storage.get_keep_revisions(norm_id)
                if diff_param == "2":
                    # Diff against last major revision
                    for r in kept_revs:
                        cand = storage.get_kept_revision(norm_id, r)
                        if cand and not cand.minor:
                            other_page = cand
                            break
                elif kept_revs:
                    other_page = storage.get_kept_revision(norm_id, kept_revs[0])
            old_text = other_page.text if other_page else ""
            diff_html = render_html_diff(old_text, page.text)

        renderer = MarkupRenderer(cfg, storage, base_url=get_base_url(request))
        rendered_html = renderer.render_page(page, revision=requested_rev if found_rev else None) if page.exists else ""
        can_edit_flag, _ = auth.can_edit(norm_id, user)
        show_comment_form = bool(
            cfg.comments_prefix and norm_id.startswith(cfg.comments_prefix) and auth.can_edit(norm_id, user, is_comment=True)[0]
        )

        # ETag / caching header
        etag_src = f"{norm_id}:{page.revision}:{page.ts}:{storage.last_update()}:{int(user.is_admin)}"
        etag = '"' + hashlib.md5(etag_src.encode("utf-8")).hexdigest() + '"'

        resp = templates.TemplateResponse(
            request=request,
            name="page.html",
            context={
                "config": cfg,
                "user": user,
                "base_url": get_base_url(request),
                "page": page,
                "display_title": normal_to_free(norm_id),
                "page_title": normal_to_free(norm_id),
                "rendered_html": rendered_html,
                "diff_html": diff_html,
                "can_edit": can_edit_flag,
                "page_locked": storage.is_page_locked(norm_id),
                "viewing_revision": requested_rev if (requested_rev and found_rev and requested_rev != storage.open_page(norm_id).revision) else None,
                "redirected_from": redirected_from,
                "show_comment_form": show_comment_form,
                "last_edited": _format_timestamp(page.ts),
                "message": flash_msg,
                "robots": "NOINDEX,NOFOLLOW" if (requested_rev or diff_param) else "",
                "search_query": "",
            },
        )
        resp.headers["ETag"] = etag
        return resp

    def handle_edit(
        request: Request,
        params: dict[str, str],
        user: UserContext,
        page_id: str,
        override_text: str | None = None,
        preview_html: str = "",
        summary: str = "",
        minor: bool = False,
    ) -> Response:
        norm_id = free_to_normal(page_id or cfg.home_page)
        err = valid_id(norm_id, cfg.page_name_limit)
        if err:
            return render_error(request, user, "Invalid Page Name", err, status_code=400)

        allowed, reason = auth.can_edit(norm_id, user)
        if not allowed:
            return render_error(request, user, "Edit Denied", reason, status_code=403)

        rev_param = params.get("revision", "")
        requested_rev = int(rev_param) if rev_param.isdigit() else None
        page, _ = storage.get_revision(norm_id, requested_rev)
        edit_text = override_text if override_text is not None else page.text

        return templates.TemplateResponse(
            request=request,
            name="edit.html",
            context={
                "config": cfg,
                "user": user,
                "base_url": get_base_url(request),
                "page": page,
                "display_title": normal_to_free(norm_id),
                "page_title": f"Editing {normal_to_free(norm_id)}",
                "edit_text": edit_text,
                "preview_html": preview_html,
                "summary": summary,
                "minor": minor,
                "can_upload": cfg.upload_allowed or user.is_admin,
                "message": "",
                "robots": "NOINDEX,NOFOLLOW",
                "search_query": "",
            },
        )

    def handle_rc(request: Request, params: dict[str, str], user: UserContext) -> Response:
        days_raw = params.get("days", "")
        days = int(days_raw) if days_raw.isdigit() and int(days_raw) > 0 else cfg.rc_default
        from_ts = int(params["from"]) if params.get("from", "").isdigit() else None
        upto_ts = int(params["upto"]) if params.get("upto", "").isdigit() else None
        show_edits = (params["showedit"] == "1") if "showedit" in params else None
        show_all = (params["all"] == "1") if "all" in params else None
        show_rollbacks = (params["rollback"] == "1") if "rollback" in params else None
        rc_filter_only = params.get("rcfilteronly", "")
        rc_id_only = params.get("rcidonly", "")
        rc_user_only = params.get("rcuseronly", "")
        rc_host_only = params.get("rchostonly", "")

        entries, start_ts, end_ts = filter_rc_entries(
            storage,
            cfg,
            days=days,
            from_ts=from_ts,
            upto_ts=upto_ts,
            show_edits=show_edits,
            show_all=show_all,
            show_rollbacks=show_rollbacks,
            rc_filter_only=rc_filter_only,
            rc_id_only=rc_id_only,
            rc_user_only=rc_user_only,
            rc_host_only=rc_host_only,
        )

        if params.get("raw") == "1":
            return PlainTextResponse(
                render_rc_raw(entries, cfg, get_full_url(request)),
                media_type="text/plain; charset=utf-8",
            )
        if params.get("rss") == "1":
            return Response(
                content=render_rss_xml(entries, cfg, get_full_url(request), storage),
                media_type="application/rss+xml; charset=utf-8",
            )

        # Group entries by YYYY-MM-DD
        grouped: dict[str, list[dict[str, Any]]] = {}
        for e in entries:
            day = format_day(e.ts)
            grouped.setdefault(day, []).append({
                "page_id": e.page_id,
                "title": normal_to_free(e.page_id),
                "time_str": format_hm(e.ts),
                "summary": e.summary,
                "author": e.username or e.host or "Anonymous",
                "minor": e.minor,
                "revision": e.revision,
            })

        window = max(1, end_ts - start_ts)
        prev_upto = start_ts
        prev_from = max(0, start_ts - window)

        return templates.TemplateResponse(
            request=request,
            name="rc.html",
            context={
                "config": cfg,
                "user": user,
                "base_url": get_base_url(request),
                "page_title": "RecentChanges",
                "days": days,
                "show_edits": cfg.show_edits if show_edits is None else show_edits,
                "show_all": cfg.show_all if show_all is None else show_all,
                "rc_filter_only": rc_filter_only,
                "grouped_entries": list(grouped.items()),
                "prev_from": prev_from,
                "prev_upto": prev_upto,
                "message": "",
                "robots": "NOINDEX,NOFOLLOW",
                "search_query": "",
            },
        )

    def handle_rss(request: Request, params: dict[str, str], user: UserContext) -> Response:
        days_raw = params.get("days", "")
        days = int(days_raw) if days_raw.isdigit() and int(days_raw) > 0 else cfg.rc_default
        entries, _, _ = filter_rc_entries(storage, cfg, days=days)
        xml = render_rss_xml(entries, cfg, get_full_url(request), storage)
        return Response(content=xml, media_type="application/rss+xml; charset=utf-8")

    def handle_history(request: Request, params: dict[str, str], user: UserContext, page_id: str) -> Response:
        norm_id = free_to_normal(page_id or cfg.home_page)
        err = valid_id(norm_id, cfg.page_name_limit)
        if err:
            return render_error(request, user, "Invalid Page Name", err, status_code=400)

        revs = storage.get_all_revisions(norm_id)
        if params.get("raw") == "1":
            lines = [f"title: {normal_to_free(norm_id)}", ""]
            for r in revs:
                lines.append(f"revision: {r.revision}")
                lines.append(f"last-modified: {format_w3c_time(r.ts)}")
                lines.append(f"generator: {r.username or 'Anonymous'}")
                lines.append(f"description: {r.summary}")
                lines.append("")
            return PlainTextResponse("\n".join(lines), media_type="text/plain; charset=utf-8")

        rev_views = [
            {
                "revision": r.revision,
                "ts": r.ts,
                "formatted_ts": _format_timestamp(r.ts),
                "username": r.username,
                "summary": r.summary,
                "minor": r.minor,
            }
            for r in revs
        ]
        return templates.TemplateResponse(
            request=request,
            name="history.html",
            context={
                "config": cfg,
                "user": user,
                "base_url": get_base_url(request),
                "page_id": norm_id,
                "display_title": normal_to_free(norm_id),
                "page_title": f"History of {normal_to_free(norm_id)}",
                "revisions": rev_views,
                "message": "",
                "robots": "NOINDEX,NOFOLLOW",
                "search_query": "",
            },
        )

    def handle_rollback(request: Request, params: dict[str, str], user: UserContext) -> Response:
        to_raw = params.get("to", "")
        if not to_raw.isdigit():
            return render_error(request, user, "Rollback Error", "Missing or invalid target timestamp 'to'.", status_code=400)
        target_ts = int(to_raw)
        page_id = free_to_normal(params.get("id", ""))
        targets = [page_id] if page_id else storage.all_pages()

        rolled_back: list[str] = []
        for pid in targets:
            allowed, reason = auth.can_edit(pid, user)
            if not allowed:
                if page_id:
                    return render_error(request, user, "Rollback Denied", reason, status_code=403)
                continue
            current = storage.open_page(pid)
            if not current.exists or current.ts <= target_ts:
                continue
            old_text, _, _ = storage.get_text_at_time(pid, target_ts)
            if old_text != current.text:
                storage.save_page(
                    page_id=pid,
                    new_text=old_text,
                    summary=f"Rollback to {_format_timestamp(target_ts)}",
                    username=user.username,
                    minor=False,
                    host=user.host,
                )
                rolled_back.append(pid)

        if page_id:
            return handle_browse(
                request,
                params,
                user,
                page_id,
                flash_msg=f"Rolled back {normal_to_free(page_id)}." if rolled_back else "No changes to roll back.",
            )
        return PlainTextResponse(
            f"Rolled back {len(rolled_back)} page(s): {', '.join(rolled_back)}\n",
            media_type="text/plain; charset=utf-8",
        )

    def handle_index(request: Request, params: dict[str, str], user: UserContext) -> Response:
        filter_str = params.get("filter", "")
        all_ids = storage.all_pages()
        if filter_str:
            try:
                pat = re.compile(filter_str, re.IGNORECASE)
            except re.error:
                pat = re.compile(re.escape(filter_str), re.IGNORECASE)
            all_ids = [p for p in all_ids if pat.search(p) or pat.search(normal_to_free(p))]

        if params.get("raw") == "1":
            return PlainTextResponse("\n".join(all_ids) + ("\n" if all_ids else ""), media_type="text/plain; charset=utf-8")

        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "config": cfg,
                "user": user,
                "base_url": get_base_url(request),
                "page_title": "All Pages",
                "pages": [{"id": p, "title": normal_to_free(p)} for p in all_ids],
                "filter_str": filter_str,
                "message": "",
                "robots": "NOINDEX,NOFOLLOW",
                "search_query": "",
            },
        )

    def handle_search(request: Request, params: dict[str, str], user: UserContext) -> Response:
        query = params.get("search", "")
        replace_val = params.get("replace")
        if replace_val is not None:
            if not user.is_admin:
                return render_error(
                    request,
                    user,
                    "Forbidden",
                    "Only administrators can perform global search and replace.",
                    status_code=403,
                )
            changed = search_and_replace(storage, query, replace_val, username=user.username, host=user.host)
            hits = [
                {"page_id": pid, "title": normal_to_free(pid), "extract_html": "Updated"}
                for pid in changed
            ]
            return templates.TemplateResponse(
                request=request,
                name="search.html",
                context={
                    "config": cfg,
                    "user": user,
                    "base_url": get_base_url(request),
                    "page_title": f"Replaced: {query}",
                    "search_query": query,
                    "replaced_with": replace_val,
                    "hits": hits,
                    "message": "",
                    "robots": "NOINDEX,NOFOLLOW",
                },
            )

        hits = search_pages(storage, query, title_only=(params.get("title_only") == "1"))
        return templates.TemplateResponse(
            request=request,
            name="search.html",
            context={
                "config": cfg,
                "user": user,
                "base_url": get_base_url(request),
                "page_title": f"Search for: {query}",
                "search_query": query,
                "replaced_with": None,
                "hits": hits,
                "message": "",
                "robots": "NOINDEX,NOFOLLOW",
            },
        )

    def handle_download(request: Request, params: dict[str, str], user: UserContext) -> Response:
        page_id = free_to_normal(params.get("id", ""))
        err = valid_id(page_id, cfg.page_name_limit)
        if err:
            return render_error(request, user, "Invalid Page Name", err, status_code=400)
        rev_param = params.get("revision", "")
        rev = int(rev_param) if rev_param.isdigit() else None
        page, _ = storage.get_revision(page_id, rev)
        decoded = storage.decode_upload(page)
        if decoded is None:
            return render_error(request, user, "Not Found", "This page does not contain an uploaded file.", status_code=404)
        mime_type, encoding, raw_bytes = decoded
        headers = {"ETag": f'"{page_id}-{page.revision}"'}
        if encoding == "gzip":
            headers["Content-Encoding"] = "gzip"
        return Response(content=raw_bytes, media_type=mime_type, headers=headers)

    def handle_contributors(request: Request, params: dict[str, str], user: UserContext) -> Response:
        page_id = free_to_normal(params.get("id", ""))
        authors: dict[str, int] = {}
        pages = [page_id] if page_id else storage.all_pages()
        for pid in pages:
            for r in storage.get_all_revisions(pid):
                name = r.username or "Anonymous"
                authors[name] = authors.get(name, 0) + 1
        lines = [f"{name}: {count}" for name, count in sorted(authors.items(), key=lambda kv: (-kv[1], kv[0]))]
        return PlainTextResponse("\n".join(lines) + ("\n" if lines else ""), media_type="text/plain; charset=utf-8")

    # --- Dispatch ---

    async def dispatch_get(request: Request, page_id: str = "") -> Response:
        params = parse_oddmuse_query(request.url.query)
        user = resolve_user(request, params)

        guard = check_request_guards(request, user)
        if guard is not None:
            return guard

        if "search" in params and not params.get("action"):
            return handle_search(request, params, user)

        action = params.get("action", "browse").lower()
        target_id = params.get("id") or page_id or cfg.home_page

        if action == "browse":
            return handle_browse(request, params, user, target_id)
        if action == "edit":
            return handle_edit(request, params, user, target_id)
        if action == "rc":
            return handle_rc(request, params, user)
        if action == "rss":
            return handle_rss(request, params, user)
        if action == "history":
            return handle_history(request, params, user, target_id)
        if action == "rollback":
            return handle_rollback(request, params, user)
        if action == "index":
            return handle_index(request, params, user)
        if action == "random":
            pages = storage.all_pages()
            choice = random.choice(pages) if pages else cfg.home_page
            return RedirectResponse(url=f"{get_base_url(request)}/{quote(choice)}", status_code=302)
        if action == "download":
            return handle_download(request, params, user)
        if action == "contrib":
            return handle_contributors(request, params, user)
        if action == "password":
            return templates.TemplateResponse(
                request=request,
                name="password.html",
                context={
                    "config": cfg,
                    "user": user,
                    "base_url": get_base_url(request),
                    "page_title": "Login & Preferences",
                    "message": "",
                    "robots": "NOINDEX,NOFOLLOW",
                    "search_query": "",
                },
            )
        if action == "admin":
            return templates.TemplateResponse(
                request=request,
                name="admin.html",
                context={
                    "config": cfg,
                    "user": user,
                    "base_url": get_base_url(request),
                    "page_title": "Administration",
                    "site_locked": storage.is_site_locked(),
                    "message": "",
                    "robots": "NOINDEX,NOFOLLOW",
                    "search_query": "",
                },
            )
        if action == "editlock":
            if not user.is_admin:
                return render_error(request, user, "Forbidden", "Only administrators can lock or unlock the site.", status_code=403)
            lock_state = params.get("set", "1") == "1"
            storage.set_site_lock(lock_state)
            return PlainTextResponse("Site locked.\n" if lock_state else "Site unlocked.\n")
        if action == "pagelock":
            if not user.is_admin:
                return render_error(request, user, "Forbidden", "Only administrators can lock or unlock pages.", status_code=403)
            norm_id = free_to_normal(target_id)
            lock_state = params.get("set", "1") == "1"
            storage.set_page_lock(norm_id, lock_state)
            return handle_browse(
                request,
                params,
                user,
                norm_id,
                flash_msg=f"Page {normal_to_free(norm_id)} {'locked' if lock_state else 'unlocked'}.",
            )
        if action == "unlock":
            if not user.is_admin:
                return render_error(request, user, "Forbidden", "Only administrators can force-release locks.", status_code=403)
            removed = storage.force_release_locks()
            return PlainTextResponse(f"Removed locks: {', '.join(removed) if removed else 'none'}\n")
        if action == "maintain":
            res = storage.run_maintenance()
            lines = [
                "Maintenance complete.",
                f"Deleted pages: {', '.join(res['deleted_pages']) if res['deleted_pages'] else 'none'}",
                f"Expired keep files: {res['expired_keeps']}",
                f"Moving part of the RecentChanges log file: Moving {res['moved_rc_entries']} log entries",
            ]
            return PlainTextResponse("\n".join(lines) + "\n")
        if action == "clear":
            storage.touch_index()
            return PlainTextResponse("Cache cleared.\n")
        if action == "version":
            return PlainTextResponse(f"Oddmuse Python 3.0.0 (FastAPI)\nSite: {cfg.site_name}\n")
        if action == "debug":
            if not user.is_admin:
                return render_error(request, user, "Forbidden", "Only administrators can view debug info.", status_code=403)
            return PlainTextResponse(
                f"DataDir: {cfg.data_dir}\nPages: {len(storage.all_pages())}\nSiteLocked: {storage.is_site_locked()}\n"
            )

        return render_error(request, user, "Unknown Action", f"Unknown action: {action}", status_code=400)

    async def dispatch_post(request: Request, page_id: str = "") -> Response:
        query_params = parse_oddmuse_query(request.url.query)
        form = await request.form()
        params = dict(query_params)
        upload_file = None
        for k, v in form.multi_items():
            if hasattr(v, "read") and hasattr(v, "filename"):
                if v.filename:
                    upload_file = v
            else:
                params[k] = str(v)

        user = resolve_user(request, params)
        guard = check_request_guards(request, user)
        if guard is not None:
            return guard

        action = params.get("action", "").lower()

        # Password / preferences POST
        if action == "password":
            resp = RedirectResponse(url=f"{get_base_url(request)}/?action=password", status_code=303)
            if "username" in params:
                resp.set_cookie("oddmuse_username", params["username"], httponly=True, samesite="lax")
            if "homepage" in params:
                resp.set_cookie("oddmuse_homepage", params["homepage"], httponly=True, samesite="lax")
            if "pwd" in params:
                resp.set_cookie("oddmuse_pwd", params["pwd"], httponly=True, samesite="lax")
            return resp

        # Search & Replace POST
        if "search" in params and "replace" in params:
            return handle_search(request, params, user)

        # Page edit / comment / upload POST
        raw_title = params.get("title") or params.get("id") or page_id
        norm_id = free_to_normal(raw_title)
        err = valid_id(norm_id, cfg.page_name_limit)
        if err:
            return render_error(request, user, "Invalid Page Name", err, status_code=400)

        is_comment = "aftertext" in params
        allowed, reason = auth.can_edit(norm_id, user, is_comment=is_comment)
        if not allowed:
            return render_error(request, user, "Edit Denied", reason, status_code=403)

        current = storage.open_page(norm_id)
        now = int(time.time())
        text_param = params.get("text")
        aftertext = params.get("aftertext")
        is_preview = bool(params.get("Preview"))

        # File upload handling
        is_upload = False
        if upload_file is not None:
            if not cfg.upload_allowed and not user.is_admin:
                return render_error(request, user, "Forbidden", "Only administrators can upload files.", status_code=403)
            content_type = upload_file.content_type or ""
            if not content_type:
                return render_error(request, user, "Unsupported Media Type", "Browser reports no file type.", status_code=415)
            if cfg.upload_types and content_type not in cfg.upload_types:
                return render_error(
                    request,
                    user,
                    "Unsupported Media Type",
                    f"Files of type {content_type} are not allowed.",
                    status_code=415,
                )
            raw_bytes = await upload_file.read()
            if len(raw_bytes) > cfg.max_post:
                return render_error(request, user, "Payload Too Large", "Uploaded file exceeds maximum post size.", status_code=413)
            new_text = storage.encode_upload(raw_bytes, content_type)
            is_upload = True
        else:
            if is_comment:
                comment_clean = (aftertext or "").replace("\r", "").replace(FS, "")
                if not comment_clean.strip():
                    return RedirectResponse(url=f"{get_base_url(request)}/{quote(norm_id)}", status_code=303)
                if is_preview:
                    renderer = MarkupRenderer(cfg, storage, base_url=get_base_url(request))
                    preview_html = renderer.render_text(comment_clean, page_id=norm_id)
                    return handle_browse(request, params, user, norm_id, flash_msg="Comment preview shown below.")
                base_text = current.text
                if cfg.deleted_page and base_text.startswith(cfg.deleted_page):
                    base_text = base_text[len(cfg.deleted_page):].lstrip()
                new_text = _append_comment(base_text, comment_clean, user, now)
            else:
                new_text = (text_param or "").replace("\r", "").replace(FS, "")
                if new_text.startswith("#FILE "):
                    if not cfg.upload_allowed and not user.is_admin:
                        return render_error(request, user, "Forbidden", "Only administrators can upload files.", status_code=403)
                    is_upload = True
                if not new_text.endswith("\n"):
                    new_text += "\n"

            if len(new_text.encode("utf-8")) > cfg.max_post:
                return render_error(request, user, "Payload Too Large", "Page content exceeds maximum post size.", status_code=413)

        summary = _build_summary(
            params.get("summary", ""),
            new_text,
            aftertext,
            is_new_page=(not current.exists),
            max_len=cfg.summary_default_length,
        )

        # BannedContent check (editors & admins bypass)
        if not user.is_editor:
            matched_rule = auth.match_banned_content(normal_to_free(norm_id), new_text, summary)
            if matched_rule:
                return render_error(
                    request,
                    user,
                    "Edit Denied",
                    "The page contains banned text.",
                    status_code=403,
                    detail=matched_rule,
                )

        if is_preview:
            renderer = MarkupRenderer(cfg, storage, base_url=get_base_url(request))
            preview_html = renderer.render_text(new_text, page_id=norm_id)
            return handle_edit(
                request,
                params,
                user,
                norm_id,
                override_text=new_text,
                preview_html=preview_html,
                summary=summary,
                minor=(params.get("recent_edit") == "on"),
            )

        # No-op check
        if current.exists and current.text == new_text:
            return RedirectResponse(url=f"{get_base_url(request)}/{quote(norm_id)}", status_code=303)
        if not current.exists and new_text == "\n":
            return render_error(request, user, "Bad Request", "No changes to be saved.", status_code=400)

        # Conflict detection & 3-way merge
        flash_msg = ""
        oldtime_str = params.get("oldtime", "")
        new_author = current.exists and (not current.username or current.username != user.username)
        if new_author and not is_comment and oldtime_str.isdigit() and int(oldtime_str) != current.ts:
            ancestor, _, _ = storage.get_text_at_time(norm_id, int(oldtime_str))
            if ancestor and ancestor != current.text:
                merged, has_conflict = merge_revisions(new_text, ancestor, current.text)
                new_text = merged
                if has_conflict:
                    flash_msg = "This page was changed by somebody else. The changes conflict. Please check the page again."

        minor = params.get("recent_edit") == "on"
        storage.save_page(
            page_id=norm_id,
            new_text=new_text,
            summary=summary,
            username=user.username,
            minor=minor,
            host=user.host,
            now=now,
            is_upload=is_upload,
        )

        target_url = f"{get_base_url(request)}/{quote(norm_id)}"
        if flash_msg:
            return handle_browse(request, params, user, norm_id, flash_msg=flash_msg)
        resp = RedirectResponse(url=target_url, status_code=303)
        if user.username:
            resp.set_cookie("oddmuse_username", user.username, httponly=True, samesite="lax")
        return resp

    # --- Routes ---

    @app.get("/")
    async def root_get(request: Request) -> Response:
        return await dispatch_get(request, "")

    @app.post("/")
    async def root_post(request: Request) -> Response:
        return await dispatch_post(request, "")

    @app.get("/wiki")
    async def wiki_root_get(request: Request) -> Response:
        return await dispatch_get(request, "")

    @app.post("/wiki")
    async def wiki_root_post(request: Request) -> Response:
        return await dispatch_post(request, "")

    @app.get("/wiki/{page_id:path}")
    async def wiki_page_get(request: Request, page_id: str) -> Response:
        return await dispatch_get(request, unquote(page_id))

    @app.post("/wiki/{page_id:path}")
    async def wiki_page_post(request: Request, page_id: str) -> Response:
        return await dispatch_post(request, unquote(page_id))

    @app.get("/{page_id:path}")
    async def page_get(request: Request, page_id: str) -> Response:
        return await dispatch_get(request, unquote(page_id))

    @app.post("/{page_id:path}")
    async def page_post(request: Request, page_id: str) -> Response:
        return await dispatch_post(request, unquote(page_id))

    return app
