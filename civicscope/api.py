"""The web application: a JSON API, two Atom feeds and the static interface."""

import hmac
import json
import logging
import mimetypes
import threading
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

from fastapi import Body, Cookie, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, HttpUrl
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import alerts, curation, queries
from .config import LOCAL_HOSTS, ROOT, Settings
from .db import connect, get_meta, now, transaction
from .refresh import BUSY, RefreshBusy, in_progress, refresh, start_schedule, today_for

# On Windows these come from the registry, where .js is sometimes "text/plain". Browsers
# refuse to run a script served that way.
for _type, _ending in (("text/javascript", ".js"), ("text/css", ".css"), ("image/svg+xml", ".svg"), ("font/woff2", ".woff2")):
    mimetypes.add_type(_type, _ending)

log = logging.getLogger("civicscope")
COOKIE = "cs_follower"
Text = Annotated[str, Field(max_length=2000)]
Short = Annotated[str, Field(max_length=300)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NewProject(Input):
    title: Annotated[str, Field(min_length=3, max_length=200)]
    facility: Short = ""
    address: Short = ""
    project_type: Short = "other"
    owner: Short | None = None
    scope: Text | None = None
    lat: Annotated[float, Field(ge=-90, le=90)] | None = None
    lon: Annotated[float, Field(ge=-180, le=180)] | None = None
    force: bool = False


class ProjectEdit(Input):
    title: Annotated[str, Field(min_length=3, max_length=200)] | None = None
    project_type: Short | None = None
    owner: Short | None = None
    scope: Text | None = None
    address: Short | None = None
    lat: Annotated[float, Field(ge=-90, le=90)] | None = None
    lon: Annotated[float, Field(ge=-180, le=180)] | None = None
    note: Text = ""


class Evidence(Input):
    publisher: Annotated[str, Field(min_length=2, max_length=200)]
    role: Short
    title: Annotated[str, Field(min_length=3, max_length=300)]
    url: HttpUrl
    published: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")] | None = None
    quote: Annotated[str, Field(min_length=8, max_length=1200)]
    milestone: Short
    modality: Literal["actual", "planned"]
    date: Short | None = None
    date_kind: Literal["on", "by"] = "on"
    detail: Short | None = None


class Verdict(Input):
    verdict: Literal["confirmed", "rejected"] | None
    note: Text = ""


class Answer(Input):
    answer: Literal["assign", "create", "ignore", "accept", "reject", "dismiss"]
    project_id: int | None = None
    note: Text = ""


class Move(Input):
    subject: Short = ""
    from_project: int
    to_project: int
    note: Text = ""


class Merge(Input):
    into: int
    note: Text = ""


class Follow(Input):
    project_id: int | None = None
    filter: dict | None = None


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    stop = threading.Event()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if settings.refresh_hours > 0:
            start_schedule(lambda: connect(settings.db_path), settings, stop)
        yield
        stop.set()

    app = FastAPI(title="CivicScope", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[*LOCAL_HOSTS, *settings.allowed_hosts])
    tile_origin = "{0.scheme}://{0.netloc}".format(urlsplit(settings.tile_url.replace("{s}", "*")))

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.method not in ("GET", "HEAD"):
            # A page on another site must not be able to act through this browser.
            origin = request.headers.get("origin")
            if origin and urlsplit(origin).netloc != request.headers.get("host"):
                return JSONResponse({"detail": "Requests from other sites are not accepted."}, 403)
            if "json" not in request.headers.get("content-type", "json"):
                return JSONResponse({"detail": "Send JSON."}, 415)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Content-Security-Policy"] = (
            f"default-src 'self'; img-src 'self' data: {tile_origin}; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if request.url.path.startswith("/static/") or request.url.path == "/":
            response.headers["Cache-Control"] = "no-cache"
        return response

    def db():
        conn = connect(settings.db_path)
        try:
            yield conn
        finally:
            conn.close()

    Db = Annotated[object, Depends(db)]

    def is_editor(request: Request) -> bool:
        if settings.editor_key:
            return hmac.compare_digest(request.headers.get("x-editor-key", "").encode(), settings.editor_key.encode())
        # No key: only this computer, and not through a proxy that hides who is asking.
        forwarded = any(h in request.headers for h in ("x-forwarded-for", "forwarded", "x-real-ip"))
        return bool(settings.local_only and request.client and request.client.host in LOCAL_HOSTS and not forwarded)

    def editor(request: Request) -> str:
        if not is_editor(request):
            raise HTTPException(403, "Only an editor can do this.")
        return "editor"

    Editor = Annotated[str, Depends(editor)]

    @app.exception_handler(curation.Duplicate)
    async def duplicate(_request, exc: curation.Duplicate):
        return JSONResponse({"detail": str(exc), "candidates": exc.candidates}, 409)

    @app.exception_handler(curation.CurationError)
    async def refused(_request, exc: curation.CurationError):
        return JSONResponse({"detail": str(exc)}, 400)

    # --- reading ----------------------------------------------------------------------

    @app.get("/api/meta")
    def meta(request: Request, conn: Db):
        run = conn.execute("SELECT finished_at, status FROM runs WHERE kind = 'refresh' AND finished_at IS NOT NULL "
                           "ORDER BY id DESC LIMIT 1").fetchone()
        return {
            "region": get_meta(conn, "region_name"), "view": json.loads(get_meta(conn, "view", "{}")),
            "demo": bool(get_meta(conn, "demo")), "today": today_for(conn).isoformat(),
            "demo_step": int(get_meta(conn, "demo_step", "-1")),
            "editor": is_editor(request), "key_required": bool(settings.editor_key),
            "tiles": {"url": settings.tile_url, "attribution": settings.tile_attribution},
            "counts": queries.stage_counts(conn), "last_refresh": dict(run) if run else None,
            "open_reviews": conn.execute("SELECT COUNT(*) FROM review_items WHERE status = 'open'").fetchone()[0],
            "vocabulary": queries.vocabulary(),
        }

    @app.get("/api/projects")
    def projects(conn: Db, q: str = "", bbox: str = "", type: str = "", group: str = ""):
        box = None
        if bbox:
            try:
                west, south, east, north = box = tuple(float(v) for v in bbox.split(","))
            except ValueError:
                raise HTTPException(400, "The map area should be west,south,east,north.") from None
            if not (west < east and south < north):
                raise HTTPException(400, "The map area is not valid.")
        return queries.list_projects(conn, today_for(conn), q=q[:200], bbox=box, project_type=type, group=group)

    def project_or_404(conn, slug: str):
        row = queries.find_project(conn, slug)
        if row is None:
            raise HTTPException(404, "No project has that address.")
        return row

    @app.get("/api/projects/{slug}")
    def project(slug: str, conn: Db, cs_follower: Annotated[str | None, Cookie()] = None):
        row = project_or_404(conn, slug)
        me = alerts.find_follower(conn, cs_follower)
        following = me and conn.execute("SELECT id FROM follows WHERE follower_id = ? AND project_id = ?",
                                        (me["id"], row["id"])).fetchone()
        return queries.profile(conn, settings, row["id"], today_for(conn)) | {
            "follow_id": following["id"] if following else None}

    @app.get("/api/documents/{document_id}")
    def document(document_id: int, conn: Db):
        found = queries.document(conn, document_id)
        if found is None:
            raise HTTPException(404, "No such document.")
        return found

    @app.get("/api/changes")
    def changes(conn: Db):
        return queries.recent_changes(conn)

    @app.get("/api/sources")
    def sources(conn: Db):
        return queries.sources(conn)

    # --- following --------------------------------------------------------------------

    @app.get("/api/follows")
    def follows(conn: Db, cs_follower: Annotated[str | None, Cookie()] = None):
        me = alerts.find_follower(conn, cs_follower)
        if me is None:
            return {"follows": [], "alerts": [], "unread": 0, "feed": None}
        items = [dict(r) for r in conn.execute(
            "SELECT a.id, a.headline, a.body, a.created_at, a.read_at, p.title, p.slug, f.name AS facility "
            "FROM alerts a JOIN projects p ON p.id = a.project_id LEFT JOIN facilities f ON f.id = p.facility_id "
            "WHERE a.follower_id = ? ORDER BY a.id DESC LIMIT 100", (me["id"],))]
        for item in items:
            item["body"] = json.loads(item["body"])
        return {
            "follows": [dict(r) for r in conn.execute(
                "SELECT w.id, w.label, w.created_at, p.slug FROM follows w LEFT JOIN projects p ON p.id = w.project_id "
                "WHERE w.follower_id = ? ORDER BY w.id DESC", (me["id"],))],
            "alerts": items, "unread": sum(1 for i in items if not i["read_at"]),
            "feed": f"/feeds/{me['feed_token']}.xml"}

    @app.post("/api/follows", status_code=201)
    def follow(data: Follow, request: Request, response: Response, conn: Db,
               cs_follower: Annotated[str | None, Cookie()] = None):
        if (data.project_id is None) == (data.filter is None):
            raise HTTPException(400, "Follow either a project or a filter.")
        wanted = None
        if data.filter is not None:
            try:
                wanted = alerts.clean_filter(data.filter)
            except (ValueError, TypeError) as exc:
                raise HTTPException(400, str(exc)) from None
            label = alerts.filter_label(wanted)
        else:
            row = conn.execute("SELECT p.title, f.name FROM projects p LEFT JOIN facilities f ON f.id = p.facility_id "
                               "WHERE p.id = ? AND p.merged_into IS NULL", (data.project_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "That project no longer exists.")
            label = f"{row['title']}, {row['name']}" if row["name"] and row["name"] not in row["title"] else row["title"]
        with transaction(conn):
            me = alerts.find_follower(conn, cs_follower)
            follower_id = me["id"] if me else None
            if follower_id is None:
                follower_id, token = alerts.create_follower(conn)
                response.set_cookie(COOKIE, token, max_age=365 * 86400, httponly=True, samesite="lax",
                                    secure=request.url.scheme == "https")
            stored = json.dumps(wanted, sort_keys=True) if wanted else None
            conn.execute("INSERT OR IGNORE INTO follows (follower_id, project_id, filter, label, created_at) "
                         "VALUES (?,?,?,?,?)", (follower_id, data.project_id, stored, label, now()))
            row = conn.execute("SELECT id, label FROM follows WHERE follower_id = ? AND project_id IS ? AND filter IS ?",
                               (follower_id, data.project_id, stored)).fetchone()
        return dict(row)

    @app.delete("/api/follows/{follow_id}")
    def unfollow(follow_id: int, conn: Db, cs_follower: Annotated[str | None, Cookie()] = None):
        me = alerts.find_follower(conn, cs_follower)
        if me:
            conn.execute("DELETE FROM follows WHERE id = ? AND follower_id = ?", (follow_id, me["id"]))
        return {"ok": True}

    @app.post("/api/alerts/read")
    def mark_read(conn: Db, cs_follower: Annotated[str | None, Cookie()] = None):
        me = alerts.find_follower(conn, cs_follower)
        if me:
            conn.execute("UPDATE alerts SET read_at = ? WHERE follower_id = ? AND read_at IS NULL", (now(), me["id"]))
        return {"ok": True}

    def atom(request: Request, title: str, path: str, entries: list[dict]) -> Response:
        base = str(request.base_url).rstrip("/")
        updated = entries[0]["at"] if entries else now()
        items = "".join(
            f"<entry><id>{escape(base + path)}#{e['id']}</id><title>{escape(e['title'])}</title>"
            f"<updated>{e['at']}</updated><link href=\"{escape(base)}/#/project/{escape(e['slug'])}\"/>"
            f"<content type=\"text\">{escape(e['text'])}</content></entry>" for e in entries)
        return Response(
            f'<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom">'
            f"<id>{escape(base + path)}</id><title>{escape(title)}</title><updated>{updated}</updated>"
            f"<author><name>CivicScope</name></author>{items}</feed>", media_type="application/atom+xml")

    @app.get("/feeds/{token}.xml")
    def follower_feed(token: str, request: Request, conn: Db):
        me = conn.execute("SELECT id FROM followers WHERE feed_token = ?", (token,)).fetchone()
        if me is None:
            raise HTTPException(404, "No such feed.")
        rows = conn.execute("SELECT a.*, p.title, p.slug FROM alerts a JOIN projects p ON p.id = a.project_id "
                            "WHERE a.follower_id = ? ORDER BY a.id DESC LIMIT 50", (me["id"],))
        return atom(request, "CivicScope: projects you follow", f"/feeds/{token}.xml", [
            {"id": r["id"], "at": r["created_at"], "slug": r["slug"], "title": f"{r['title']}: {r['headline']}",
             "text": "\n".join([r["headline"], *json.loads(r["body"])])} for r in rows])

    @app.get("/projects/{slug}/feed.xml")
    def project_feed(slug: str, request: Request, conn: Db):
        row = project_or_404(conn, slug)
        rows = conn.execute("SELECT * FROM changes WHERE project_id = ? AND material = 1 AND baseline = 0 "
                            "ORDER BY id DESC LIMIT 50", (row["id"],))
        return atom(request, f"CivicScope: {row['title']}", f"/projects/{row['slug']}/feed.xml", [
            {"id": r["id"], "at": r["created_at"], "slug": row["slug"], "title": r["summary"], "text": r["summary"]}
            for r in rows])

    # --- editing ----------------------------------------------------------------------

    @app.post("/api/editor/check")
    def check_editor(_who: Editor):
        return {"ok": True}

    @app.post("/api/projects", status_code=201)
    def add_project(data: NewProject, who: Editor, conn: Db):
        fields = data.model_dump(exclude={"force"})
        project_id = curation.add_project(conn, who, fields, force=data.force)
        return {"slug": conn.execute("SELECT slug FROM projects WHERE id = ?", (project_id,)).fetchone()["slug"]}

    @app.patch("/api/projects/{project_id}")
    def edit_project(project_id: int, data: ProjectEdit, who: Editor, conn: Db):
        curation.edit_project(conn, who, project_id, data.model_dump(exclude_unset=True, exclude={"note"}), data.note)
        return {"ok": True}

    @app.post("/api/projects/{project_id}/evidence", status_code=201)
    def add_evidence(project_id: int, data: Evidence, who: Editor, conn: Db):
        curation.add_evidence(conn, who, project_id, data.model_dump(mode="json"))
        return {"ok": True}

    @app.post("/api/projects/{project_id}/merge")
    def merge(project_id: int, data: Merge, who: Editor, conn: Db):
        curation.merge_projects(conn, who, project_id, data.into, data.note)
        return {"ok": True}

    @app.post("/api/events/{event_id}/verdict")
    def verdict(event_id: int, data: Verdict, who: Editor, conn: Db):
        curation.judge_event(conn, who, event_id, data.verdict, data.note)
        return {"ok": True}

    @app.post("/api/claims/{claim_id}/restore")
    def restore(claim_id: int, who: Editor, conn: Db):
        curation.restore_claim(conn, who, claim_id)
        return {"ok": True}

    @app.post("/api/documents/{document_id}/move")
    def move(document_id: int, data: Move, who: Editor, conn: Db):
        curation.move_document(conn, who, document_id, data.subject, data.from_project, data.to_project, data.note)
        return {"ok": True}

    @app.get("/api/review")
    def review(_who: Editor, conn: Db):
        return {"items": queries.review_queue(conn), "corrections": queries.corrections(conn)}

    @app.post("/api/review/{item_id}")
    def answer(item_id: int, data: Answer, who: Editor, conn: Db):
        curation.answer_review(conn, who, item_id, data.answer, data.project_id, data.note)
        return {"ok": True}

    @app.post("/api/refresh", status_code=202)
    def refresh_now(_who: Editor, conn: Db, _body: Annotated[dict | None, Body()] = None):
        if in_progress(conn):
            raise HTTPException(409, BUSY)

        def work() -> None:
            own = connect(settings.db_path)
            try:
                refresh(own, settings)
            except RefreshBusy:
                pass
            except Exception:
                log.exception("Refresh failed")
            finally:
                own.close()

        threading.Thread(target=work, daemon=True, name="civicscope-refresh-now").start()
        return {"ok": True}

    @app.get("/api/refresh")
    def refresh_state(conn: Db):
        row = conn.execute("SELECT id, started_at, finished_at, status, stats FROM runs WHERE kind = 'refresh' "
                           "ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) | {"stats": json.loads(row["stats"] or "{}")} if row else None

    # --- interface --------------------------------------------------------------------

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(ROOT / "static" / "index.html")

    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
    return app
