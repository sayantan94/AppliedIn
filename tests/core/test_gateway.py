"""One address for everyone: the gateway and the path each board lives under.

The gateway forwards; it must never forward to the wrong person, start a board
for a page on another site, or hand a script a web page where it asked for data.
"""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import gateway
import server
from core import users


@pytest.fixture
def gw(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("tools.render.render_pdf", lambda tex: b"%PDF")
    started = []
    monkeypatch.setattr(users, "start",
                        lambda who: started.append(who.name) or {"status": "started"})
    monkeypatch.setattr(users, "is_running", lambda who: False)
    client = TestClient(gateway.create_app(), base_url="http://127.0.0.1:8787")
    return client, started, tmp_path


def test_with_nobody_added_the_home_page_lists_no_one(gw):
    client, _, _ = gw
    assert client.get("/").status_code == 200
    assert client.get("/api/users").json() == {"users": [], "unclaimed": None}


def test_adding_a_person_sends_you_to_their_board_to_finish(gw):
    client, started, tmp = gw
    got = client.post("/api/users", json={"name": "Alex Kim"}).json()
    assert got == {"ok": True, "user": "alex-kim", "url": "/u/alex-kim/?setup=1"}
    assert users.get("alex-kim").port != users.gateway_port()
    assert started == []                     # it starts when it is opened
    assert client.get("/api/users").json()["users"][0]["url"] == "/u/alex-kim/"
    assert client.post("/api/users", json={"name": "gateway"}).json()["ok"] is False


def test_the_board_from_before_users_is_offered_once_and_keeps_its_history(gw):
    client, _, tmp = gw
    (tmp / ".local").mkdir()
    (tmp / ".local" / "facts.md").write_text("answers from before")
    assert client.get("/api/users").json()["unclaimed"]
    got = client.post("/api/users", json={"name": "sam", "claim": True}).json()
    assert got["ok"]
    who = users.get("sam")
    # Same directory and database; a port of its own, since the old one is the
    # address everyone opens now.
    assert (who.local_dir, who.redis_db) == (".local", 0) and who.port != 8787
    assert (tmp / ".local" / "facts.md").read_text() == "answers from before"
    assert client.get("/api/users").json()["unclaimed"] is None
    assert client.post("/api/users", json={"name": "pat", "claim": True}).json()["ok"] is False


def test_a_board_that_is_not_running_says_so_in_the_callers_language(gw):
    client, started, _ = gw
    client.post("/api/users", json={"name": "alex"})
    page = client.get("/u/alex/", headers={"accept": "text/html"})
    assert page.status_code == 503 and "Starting alex" in page.text
    data = client.get("/u/alex/stats", headers={"accept": "application/json"})
    assert data.status_code == 503 and data.json()["ok"] is False
    assert started == []                     # opening the page asks; nothing starts unasked
    assert client.post("/api/users/alex/start").json() == {"ok": True}
    assert started == ["alex"]


def test_nobody_is_reached_by_a_name_that_is_not_theirs(gw):
    client, _, _ = gw
    assert client.get("/u/nobody/stats").status_code == 404
    assert client.post("/api/users/nobody/start").json()["ok"] is False
    assert client.get("/u/alex", follow_redirects=False).headers["location"] == "/u/alex/"


def test_another_site_cannot_add_a_person_or_start_a_board(gw):
    client, started, _ = gw
    refused = client.post("/api/users", json={"name": "alex"},
                          headers={"origin": "https://evil.example"})
    assert refused.status_code == 403 and users.get("alex") is None
    rebound = client.get("/api/users", headers={"host": "evil.example:8787"})
    assert rebound.status_code == 403


def test_a_board_answers_under_its_own_path_and_at_the_root():
    seen = []

    async def inner(scope, receive, send):
        seen.append((scope["path"], scope.get("raw_path")))

    app = server.StripPrefix(inner, "/u/alex")
    for path in ("/u/alex/artifact/a%23b.pdf", "/u/alex", "/stats", "/u/alexander/stats"):
        asyncio.run(app({"type": "http", "path": path.replace("%23", "#"),
                         "raw_path": path.encode()}, None, None))
    assert seen == [("/artifact/a#b.pdf", b"/artifact/a%23b.pdf"), ("/", b"/"),
                    ("/stats", b"/stats"), ("/u/alexander/stats", b"/u/alexander/stats")]


def test_links_a_board_hands_out_are_under_its_path(monkeypatch):
    monkeypatch.setattr(server, "get_settings", lambda: SimpleNamespace(base_path="/u/alex"))
    artifacts = SimpleNamespace(version=lambda key: 0, exists=lambda key: True)
    row = {"pk": "acme#1", "status": "tailored", "resume_s3_key": "resumes/acme#1.pdf"}
    assert server._to_ui(row, artifacts)["resume_url"] == "/u/alex/artifact/resumes/acme%231.pdf"
