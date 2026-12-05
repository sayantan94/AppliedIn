"""The one address AppliedIn is opened at.

Each user's board is a process of its own, with its own port, directory and
Redis database, and that isolation is worth keeping: one person's board cannot
see or dispatch another's. What was wrong was making people deal in ports.
"Whose board is 8788?" has no answer on the screen.

So there is one port, and this is what listens on it:

    /               who is applying: pick a person, or add one
    /u/<name>/...   that person's board, forwarded to their process as it came

Forwarding changes nothing about the request: the path, the Host and the body
arrive at the user's board exactly as the browser sent them, and the board
answers under the same path (see `server.StripPrefix`). A board that is not
running is started when someone opens it.

This process holds no application data and reads no user's files beyond the
registry. It cannot apply to anything.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.responses import StreamingResponse

from core import users

_WEB = Path(__file__).resolve().parents[1] / "web"
# Headers that describe one hop, not the message. Forwarding them breaks the
# next hop (a stale Content-Length on a stream, a second chunked encoding).
_HOP = frozenset({"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
                  "te", "trailers", "transfer-encoding", "upgrade", "content-length"})
_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _hostname(header: str) -> str:
    header = (header or "").strip().lower()
    if header.startswith("["):
        return header[1:].split("]", 1)[0]
    return header.rsplit(":", 1)[0] if ":" in header else header


def _unclaimed() -> dict | None:
    """The board from before users existed, if it holds anything and nobody has
    taken it. Offered once on the home page, so its history is not stranded."""
    home = Path(".local")
    if not home.is_dir() or any(Path(u.local_dir).resolve() == home.resolve()
                                for u in users.all_users()):
        return None
    if not any((home / name).exists() for name in ("facts.md", "artifacts", "secrets.json")):
        return None
    return {"label": "A board from before users were added"}


def _listing() -> dict:
    return {"users": [{"name": u.name, "running": users.is_running(u),
                       "has_resume": users.has_own_resume(u),
                       "url": f"{users.base_path(u)}/"} for u in users.all_users()],
            "unclaimed": _unclaimed()}


_STARTING = """<!doctype html><meta charset="utf-8"><title>Starting…</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/home.css">
<script>try { document.documentElement.dataset.theme =
  localStorage.getItem("appliedin.theme") === "dark" ? "dark" : "light"; }
  catch { document.documentElement.dataset.theme = "light"; }</script>
<main class="home"><div class="starting"><span class="spin"></span>
<div><strong>Starting NAME's board</strong>
<p id="note">The first start can take a few minutes.</p></div></div></main>
<script>
(async () => {
  const note = document.getElementById("note");
  try {
    const r = await fetch("/api/users/" + encodeURIComponent(NAME_JSON) + "/start",
                          {method: "POST"});
    const d = await r.json();
    if (!d.ok) { note.textContent = d.error || "It did not start."; return; }
  } catch { note.textContent = "Could not reach AppliedIn. Is it still running?"; return; }
  for (let i = 0; i < 120; i++) {
    try {
      const up = await fetch(location.pathname.replace(/\\/?$/, "/") + "stats");
      if (up.ok) { location.reload(); return; }
    }
    catch { /* not up yet */ }
    await new Promise((done) => setTimeout(done, 1000));
  }
  note.textContent = "It is taking longer than expected. Reload to try again.";
})();
</script>"""


def create_app() -> FastAPI:
    import httpx

    app = FastAPI(title="AppliedIn", docs_url=None, redoc_url=None, openapi_url=None)
    # No read timeout: the activity feed is a stream that stays open.
    client = httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=None), follow_redirects=False)

    @app.middleware("http")
    async def guard(request: Request, call_next):  # noqa: ANN001, ANN202
        # The same two checks every board makes, made here first: a page on
        # another site must not be able to add a user or start a board.
        if _hostname(request.headers.get("host", "")) not in _ALLOWED_HOSTS:
            return Response("unknown host refused", status_code=403)
        origin = request.headers.get("origin")
        if origin and request.method not in ("GET", "HEAD", "OPTIONS"):
            from urllib.parse import urlsplit

            if urlsplit(origin).netloc != request.headers.get("host", "") and \
                    not origin.startswith(("chrome-extension://", "moz-extension://")):
                return Response("cross-origin request refused", status_code=403)
        response = await call_next(request)
        if request.url.path in ("/", "/home.css", "/home.js"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/", include_in_schema=False)
    def home():  # noqa: ANN202
        return HTMLResponse((_WEB / "home.html").read_text(encoding="utf-8"))

    @app.get("/home.css", include_in_schema=False)
    def home_css():  # noqa: ANN202
        return Response((_WEB / "home.css").read_text(encoding="utf-8"), media_type="text/css")

    @app.get("/home.js", include_in_schema=False)
    def home_js():  # noqa: ANN202
        return Response((_WEB / "home.js").read_text(encoding="utf-8"),
                        media_type="application/javascript")

    @app.get("/api/users")
    def list_users() -> dict:
        return _listing()

    @app.post("/api/users")
    def add_user(body: dict) -> dict:
        """Add a person by name. Their résumé and preferences are asked for on
        their own board, which opens next."""
        body = body or {}
        try:
            if body.get("claim"):
                if _unclaimed() is None:
                    return {"ok": False, "error": "There is no earlier board to take over."}
                who = users.create(str(body.get("name") or ""), adopt_port=users.DEFAULT_PORT)
            else:
                who = users.create(str(body.get("name") or ""))
        except users.UserError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "user": who.name, "url": f"{users.base_path(who)}/?setup=1"}

    @app.post("/api/users/{name}/start")
    def start_user(name: str) -> dict:
        who = users.get(name)
        if who is None:
            return {"ok": False, "error": f"There is no user called {name!r}."}
        if users.is_running(who):
            return {"ok": True, "already": True}
        try:
            out = users.start(who)
        except users.UserError as exc:
            return {"ok": False, "error": str(exc)}
        if out.get("status") not in ("started", "already running"):
            return {"ok": False, "error": out.get("error") or f"It reported {out.get('status')!r}."}
        return {"ok": True}

    def _not_up(request: Request, who: users.User) -> Response:
        """A board that is not answering. Someone opening it gets a page that
        starts it and waits; a script asking it for data gets a plain refusal."""
        wants_page = request.method == "GET" and "text/html" in request.headers.get("accept", "")
        if wants_page:
            page = _STARTING.replace("NAME_JSON", json.dumps(who.name)).replace("NAME", who.name)
            return HTMLResponse(page, status_code=503)
        return JSONResponse({"ok": False, "error": f"{who.name}'s board is not running."},
                            status_code=503)

    @app.api_route("/u/{name}", methods=["GET"], include_in_schema=False)
    def bare(name: str, request: Request):  # noqa: ANN202
        # Relative links on the board (app.js, styles.css) resolve against the
        # directory, so the address has to end in a slash.
        query = f"?{request.url.query}" if request.url.query else ""
        return RedirectResponse(f"/u/{name}/{query}", status_code=307)

    @app.api_route("/u/{name}/{rest:path}", include_in_schema=False,
                   methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
    async def forward(name: str, rest: str, request: Request):  # noqa: ANN202, ARG001
        who = users.get(name)
        if who is None:
            return HTMLResponse(
                f"<p>There is no user called {name!r}. <a href='/'>Choose a board</a>.</p>",
                status_code=404) if request.method == "GET" else JSONResponse(
                    {"ok": False, "error": f"There is no user called {name!r}."}, status_code=404)
        if not users.is_running(who):
            return _not_up(request, who)
        # The path as the browser sent it, still percent-encoded. Decoded, an
        # artifact key (`company%23job`) turns its `#` into a URL fragment and
        # the board is asked for half a path.
        raw = (request.scope.get("raw_path") or request.url.path.encode()).decode("latin-1")
        url = f"http://127.0.0.1:{who.port}{raw}"
        if request.url.query and "?" not in raw:
            url += f"?{request.url.query}"
        headers = [(k, v) for k, v in request.headers.items() if k.lower() not in _HOP]
        try:
            upstream = await client.send(
                client.build_request(request.method, url, headers=headers,
                                     content=await request.body()),
                stream=True)
        except httpx.TransportError:
            # A pid without a listening port: still starting, or just stopped.
            return _not_up(request, who)

        async def body():  # noqa: ANN202
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            except (httpx.TransportError, asyncio.CancelledError):
                pass
            finally:
                await upstream.aclose()

        return StreamingResponse(
            body(), status_code=upstream.status_code,
            headers={k: v for k, v in upstream.headers.items() if k.lower() not in _HOP})

    return app


def serve(host: str = "127.0.0.1", port: int | None = None) -> None:
    import uvicorn

    uvicorn.run(create_app(), host=host, port=port or users.gateway_port(), log_level="warning")


if __name__ == "__main__":
    serve(port=int(os.environ.get("APPLIEDIN_GATEWAY_PORT") or users.DEFAULT_PORT))
