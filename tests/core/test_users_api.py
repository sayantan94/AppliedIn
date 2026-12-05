"""Users are added, set up and started from the dashboard.

The endpoints behind that, with the two things that must never happen pinned:
a résumé that does not compile is not saved, and one person's upload never
lands in the file another person's applications are tailored from.
"""
from types import SimpleNamespace

import pytest

import server
from core import users
from core.config import get_settings

TEX = "\\documentclass{article}\\begin{document}Hi\\end{document}"


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "resume").mkdir()
    (tmp_path / "resume" / "base.tex").write_text("the shared résumé")
    (tmp_path / "config").mkdir()
    (tmp_path / ".local").mkdir()
    monkeypatch.setenv("APPLIEDIN_LOCAL_DIR", ".local")
    monkeypatch.setenv("APPLIEDIN_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("APPLIEDIN_WEB_PORT", "8787")
    get_settings.cache_clear()
    monkeypatch.setattr("tools.render.render_pdf", lambda tex: b"%PDF")
    monkeypatch.setattr("core.events.emit", lambda *a, **kw: None)
    monkeypatch.setattr(server, "make_stores", lambda *a: SimpleNamespace())
    started = []
    monkeypatch.setattr(users, "start",
                        lambda who: started.append(who.name) or {"status": "started"})
    monkeypatch.setattr(users, "stop", lambda who: started.append(f"stop:{who.name}") or {})
    routes = {(r.path, next(iter(r.methods))): r.endpoint
              for r in server.create_app().routes if hasattr(r, "endpoint") and r.methods}
    yield routes, started, tmp_path
    get_settings.cache_clear()


def test_with_nobody_added_the_dashboard_is_the_default_instance(api):
    routes, _, _ = api
    got = routes[("/users", "GET")]()
    assert got["current"] == "" and got["users"] == []
    assert got["resume"] == {"own": False, "present": True}


def test_adding_a_user_gives_them_their_own_resume_and_github(api):
    routes, _, tmp = api
    out = routes[("/users", "POST")]({"name": "Alex", "github": "https://github.com/alex",
                                      "resume_tex": TEX})
    assert out["ok"] and out["user"] == "alex"
    assert (tmp / ".local-alex" / "resume" / "base.tex").read_text() == TEX
    assert "APPLIEDIN_GITHUB=https://github.com/alex" in (tmp / ".local-alex" / ".env").read_text()
    # Their upload is theirs: the file everyone else falls back to is untouched.
    assert (tmp / "resume" / "base.tex").read_text() == "the shared résumé"
    listed = routes[("/users", "GET")]()["users"]
    assert [(u["name"], u["running"], u["own_resume"]) for u in listed] == [("alex", False, True)]


def test_a_resume_that_does_not_compile_creates_nobody(api, monkeypatch):
    routes, _, tmp = api

    def broken(tex):
        raise RuntimeError("LaTeX compile failed: Undefined control sequence")

    monkeypatch.setattr("tools.render.render_pdf", broken)
    out = routes[("/users", "POST")]({"name": "alex", "resume_tex": TEX})
    assert not out["ok"] and "does not compile" in out["error"]
    assert users.get("alex") is None and not (tmp / ".local-alex").exists()


@pytest.mark.parametrize("body", [
    {"name": ""}, {"name": "../.."}, {"name": "alex", "github": "https://evil.example/x"},
    {"name": "alex", "resume_tex": "this is not LaTeX"},
])
def test_bad_input_is_refused_and_creates_nobody(api, body):
    routes, _, _ = api
    assert not routes[("/users", "POST")](body)["ok"]
    assert users.all_users() == []


def test_starting_a_user_launches_their_instance_once(api):
    routes, started, _ = api
    routes[("/users", "POST")]({"name": "alex"})
    out = routes[("/users/{name}/start", "POST")]("alex")
    assert out["ok"] and out["dashboard"].startswith("http://127.0.0.1:")
    assert started == ["alex"]
    assert not routes[("/users/{name}/start", "POST")]("nobody")["ok"]


def test_this_board_can_be_given_to_a_user_and_then_cannot_be_given_again(api, monkeypatch):
    routes, started, tmp = api
    (tmp / ".local-8788").mkdir()
    (tmp / ".local-8788" / "facts.md").write_text("answers")
    monkeypatch.setenv("APPLIEDIN_WEB_PORT", "8788")
    monkeypatch.setenv("APPLIEDIN_LOCAL_DIR", ".local-8788")
    monkeypatch.setenv("APPLIEDIN_REDIS_URL", users.legacy(8788).redis_url)
    get_settings.cache_clear()
    routes = {(r.path, next(iter(r.methods))): r.endpoint
              for r in server.create_app().routes if hasattr(r, "endpoint") and r.methods}
    out = routes[("/users", "POST")]({"name": "alex", "adopt_current": True})
    assert out["ok"]
    assert users.get("alex").local_dir == ".local-8788"
    assert (tmp / ".local-8788" / "facts.md").read_text() == "answers"
    # It keeps the résumé it has been tailoring from, as its own copy: a named
    # user does not fall back to the shared file.
    assert (tmp / ".local-8788" / "resume" / "base.tex").read_text() == "the shared résumé"
    # Named without a restart, and it cannot be handed to a second person.
    assert routes[("/users", "GET")]()["current"] == "alex"
    assert not routes[("/users", "POST")]({"name": "sam", "adopt_current": True})["ok"]
    # Nor stopped from its own page: that would cut off the reply.
    assert not routes[("/users/{name}/stop", "POST")]("alex")["ok"]
    assert started == []


def test_replacing_the_resume_writes_this_instances_own_copy(api):
    routes, _, tmp = api
    assert routes[("/resume", "POST")]({"tex": TEX})["ok"]
    assert (tmp / ".local" / "resume" / "base.tex").read_text() == TEX
    assert (tmp / "resume" / "base.tex").read_text() == "the shared résumé"
    assert not routes[("/resume", "POST")]({"tex": "not latex"})["ok"]
    assert (tmp / ".local" / "resume" / "base.tex").read_text() == TEX


# ── the guided "add a person" window ────────────────────────────────────────

GOOD = ("\\documentclass{article}\\begin{document}\\section{Experience}\n"
        "\\resumeSubheading{SWE}{2020}{Acme}{NYC}\n\\resumeItem{Built it.}\n"
        "\\section{Education}\\end{document}")


def test_a_new_person_searches_with_their_own_preferences_not_the_shipped_ones(api):
    routes, _, tmp = api
    (tmp / "config" / "preferences.yaml").write_text("titles: [Staff Engineer]\n")
    got = routes[("/users", "POST")]({"name": "alex", "preferences": {
        "titles": ["Data Analyst"], "locations": ["Austin"], "min_match_score": 8,
        "github": "https://github.com/someone-else"}})
    assert got["ok"]
    import yaml

    own = yaml.safe_load((tmp / ".local-alex" / "config" / "preferences.yaml").read_text())
    assert own["titles"] == ["Data Analyst"] and own["min_match_score"] == 8
    assert not own.get("github")            # theirs lives in their own .env
    assert "Staff" in (tmp / "config" / "preferences.yaml").read_text()   # untouched


def test_bad_preferences_do_not_leave_a_half_made_user(api):
    routes, _, tmp = api
    got = routes[("/users", "POST")]({"name": "alex",
                                      "preferences": {"min_match_score": "high"}})
    assert got["ok"] is False
    assert users.get("alex") is None and not (tmp / ".local-alex").exists()


def test_a_pdf_becomes_a_resume_to_look_at_and_nothing_is_saved(api, monkeypatch):
    routes, _, tmp = api
    import base64

    monkeypatch.setattr("tools.resume_import._transcribe", lambda pdf: f"```latex\n{GOOD}\n```")
    got = routes[("/resume/draft", "POST")](
        {"pdf_b64": base64.b64encode(b"%PDF-1.7 fake").decode()})
    assert got["ok"] and got["converted"] and got["tex"].strip() == GOOD
    assert base64.b64decode(got["pdf_b64"]) == b"%PDF"
    assert (tmp / "resume" / "base.tex").read_text() == "the shared résumé"
    assert not (tmp / ".local" / "resume").exists()


def test_a_conversion_the_guard_could_not_read_is_refused(api, monkeypatch):
    routes, _, _ = api
    import base64

    monkeypatch.setattr("tools.resume_import._transcribe", lambda pdf: TEX)
    got = routes[("/resume/draft", "POST")](
        {"pdf_b64": base64.b64encode(b"%PDF-1.7 fake").decode()})
    assert got["ok"] is False and "Experience" in got["error"]


def test_a_file_that_is_not_a_pdf_never_reaches_the_model(api, monkeypatch):
    routes, _, _ = api
    import base64

    def boom(pdf):
        raise AssertionError("the model was called")

    monkeypatch.setattr("tools.resume_import._transcribe", boom)
    got = routes[("/resume/draft", "POST")]({"pdf_b64": base64.b64encode(b"MZ exe").decode()})
    assert got == {"ok": False, "error": "That file is not a PDF."}


# ── switching boards ────────────────────────────────────────────────────────

def test_the_default_board_is_listed_so_there_is_a_way_back_to_it(api):
    routes, started, _ = api
    routes[("/users", "POST")]({"name": "alex"})
    got = routes[("/users", "GET")]()
    assert got["default"]["current"] is True and got["default"]["running"] is True
    # Asking for the board you are on starts nothing.
    assert routes[("/users/{name}/start", "POST")]("default")["already"] is True
    assert started == []
    assert routes[("/users/{name}/stop", "POST")]("default")["ok"] is False


def test_nobody_can_be_named_default(api):
    routes, _, _ = api
    assert routes[("/users", "POST")]({"name": "Default"})["ok"] is False
    assert users.get("default") is None


def test_the_default_board_is_started_by_its_port_not_by_a_name(monkeypatch, tmp_path):
    import subprocess

    seen = {}

    def run(cmd, **kw):
        seen["cmd"] = cmd
        return SimpleNamespace(stdout='{"status": "started"}', stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    assert users.start(users.resolve("default")) == {"status": "started"}
    assert seen["cmd"][-2:] == ["--port", "8787"] and "--user" not in seen["cmd"]


def test_setting_up_your_profile_names_this_board_and_keeps_what_it_had(api, monkeypatch):
    """The first-run window: the board in front of you gets a name, the résumé
    and preferences given, and stays where it is."""
    routes, started, tmp = api
    # A board served on its own port, as they all were before the gateway.
    monkeypatch.setenv("APPLIEDIN_GATEWAY_PORT", "9999")
    (tmp / ".local" / "facts.md").write_text("answers from before")
    got = routes[("/users", "POST")]({
        "name": "Sam", "adopt_current": True, "resume_tex": GOOD,
        "preferences": {"titles": ["Platform Engineer"], "exclude_keywords": ["intern"]}})
    assert got["ok"] and got["user"] == "sam" and started == []
    who = users.get("sam")
    assert who.local_dir == ".local" and who.redis_db == 0
    assert (tmp / ".local" / "resume" / "base.tex").read_text() == GOOD
    assert (tmp / ".local" / "facts.md").read_text() == "answers from before"
    import yaml

    own = yaml.safe_load((tmp / ".local" / "config" / "preferences.yaml").read_text())
    assert own["titles"] == ["Platform Engineer"] and own["exclude_keywords"] == ["intern"]
    assert routes[("/users", "GET")]()["current"] == "sam"
