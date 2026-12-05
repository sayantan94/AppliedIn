"""An instance belongs to a USER, not to a port.

The port used to be the identity: `--port 8788` meant a directory and a Redis
database derived from the number. Nobody could say whose board that was, ports
fifteen apart shared a database, and a new instance could be handed a database
that already held someone's applications. These pin the registry that replaced
it, and the one property that matters most: two users never get the same board.
"""
import json
from types import SimpleNamespace

import pytest

import cli
from core import users


@pytest.fixture(autouse=True)
def _in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    yield
    cli.get_settings.cache_clear()


def test_each_new_user_gets_a_directory_port_and_database_of_their_own():
    a, b = users.add("Alex"), users.add("Sam Lee")
    assert (a.name, b.name) == ("alex", "sam-lee")
    assert a.local_dir == ".local-alex" and b.local_dir == ".local-sam-lee"
    assert len({a.port, b.port}) == 2 and users.DEFAULT_PORT not in (a.port, b.port)
    assert len({a.redis_db, b.redis_db}) == 2
    # Never database 0: that is the original board, with real applications in it.
    assert 0 not in (a.redis_db, b.redis_db)


def test_a_new_user_is_never_handed_an_unadopted_boards_database(tmp_path):
    (tmp_path / ".local-8788").mkdir()      # an old port-based board, never adopted
    taken = users.legacy_db(8788)
    for name in ("a", "b", "c"):
        assert users.add(name).redis_db != taken
    assert all(u.port != 8788 for u in users.all_users())


def test_an_existing_board_is_adopted_where_it_stands(tmp_path):
    (tmp_path / ".local-8788").mkdir()
    (tmp_path / ".local-8788" / "facts.md").write_text("answers")
    who = users.add("alex", port=8788, adopt=True)
    assert (who.local_dir, who.port, who.redis_db) == (".local-8788", 8788, users.legacy_db(8788))
    assert (tmp_path / ".local-8788" / "facts.md").read_text() == "answers"


def test_two_users_cannot_share_a_board(tmp_path):
    (tmp_path / ".local-8788").mkdir()
    users.add("alex", port=8788, adopt=True)
    with pytest.raises(users.UserError):
        users.add("sam", port=8788, adopt=True)
    with pytest.raises(users.UserError):
        users.add("alex")
    with pytest.raises(users.UserError):
        users.add("pat", port=8788)


def test_the_sixteenth_user_is_refused_rather_than_doubled_up():
    for i in range(15):
        users.add(f"user{i}")
    with pytest.raises(users.UserError, match="fifteen"):
        users.add("one-too-many")


def test_adding_a_user_does_not_change_who_a_bare_command_means():
    users.add("alex")
    assert users.default_name() == ""
    assert cli._select() is None
    users.set_default("alex")
    assert cli._select().name == "alex"


def test_a_command_is_pointed_at_the_named_users_instance(monkeypatch):
    for key in ("APPLIEDIN_USER", "APPLIEDIN_WEB_PORT", "APPLIEDIN_LOCAL_DIR",
                "APPLIEDIN_REDIS_URL"):
        monkeypatch.setenv(key, "leftover")     # restored when the test ends
    alex, sam = users.add("alex"), users.add("sam")
    out = cli._apply_instance(cli._select(user="sam"))
    s = cli.get_settings()
    assert out["user"] == "sam" and s.user == "sam"
    assert s.local_dir == sam.local_dir != alex.local_dir
    assert s.redis_url == sam.redis_url != alex.redis_url


def test_a_port_still_finds_its_user_or_the_old_unnamed_board(tmp_path):
    (tmp_path / ".local-8788").mkdir()
    assert cli._select(port=8788).name == ""            # unadopted: as before
    users.add("alex", port=8788, adopt=True)
    assert cli._select(port=8788).name == "alex"


def test_an_unknown_user_is_refused_with_how_to_add_them(capsys):
    cli.main(["status", "--user", "nobody"])
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "refused" and "appliedin user add" in out["error"]


def test_user_add_lays_down_their_resume_and_github(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("tools.render.render_pdf", lambda tex: b"%PDF")
    tex = "\\documentclass{article}\\begin{document}their résumé\\end{document}"
    (tmp_path / "cv.tex").write_text(tex)
    cli.main(["user", "add", "Alex", "--resume", str(tmp_path / "cv.tex"),
              "--github", "https://github.com/alex"])
    out = json.loads(capsys.readouterr().out)
    assert out["user"] == "alex"
    assert (tmp_path / ".local-alex" / "resume" / "base.tex").read_text() == tex
    assert "APPLIEDIN_GITHUB=https://github.com/alex" in (tmp_path / ".local-alex" / ".env").read_text()


def test_a_bad_resume_path_does_not_leave_a_half_made_user(capsys):
    cli.main(["user", "add", "alex", "--resume", "/no/such/file.tex"])
    assert json.loads(capsys.readouterr().out)["status"] == "refused"
    assert users.get("alex") is None


def test_fresh_will_not_empty_the_original_board(tmp_path, monkeypatch):
    (tmp_path / ".local").mkdir()
    monkeypatch.setattr(cli, "_running_pid", lambda: None)
    monkeypatch.setattr(cli, "_port_pid", lambda: None)
    for key in ("APPLIEDIN_USER", "APPLIEDIN_WEB_PORT", "APPLIEDIN_LOCAL_DIR",
                "APPLIEDIN_REDIS_URL"):
        monkeypatch.setenv(key, "leftover")
    out = cli._apply_instance(users.legacy(users.DEFAULT_PORT), fresh=True)
    assert "refused" in out["wiped"]
    assert (tmp_path / ".local").is_dir()


def test_fresh_clears_the_history_and_keeps_the_person(tmp_path, monkeypatch):
    import redis

    flushed = []
    monkeypatch.setattr(redis.Redis, "from_url", classmethod(
        lambda cls, url: SimpleNamespace(flushdb=lambda: flushed.append(url))))
    monkeypatch.setattr(cli, "_running_pid", lambda: None)
    monkeypatch.setattr(cli, "_port_pid", lambda: None)
    who = users.add("alex")
    home = tmp_path / ".local-alex"
    (home / "resume").mkdir()
    (home / "resume" / "base.tex").write_text("their résumé")
    (home / "config").mkdir()
    (home / "config" / "preferences.yaml").write_text("titles: [Analyst]\n")
    (home / ".env").write_text("APPLIEDIN_GITHUB=https://github.com/alex\n")
    (home / "facts.md").write_text("old answers")
    (home / "output").mkdir()
    (home / "output" / "old.pdf").write_text("x")

    out = cli._apply_instance(who, fresh=True)["wiped"]

    assert out["kept"] == [".env", "config", "resume"] and flushed == [who.redis_url]
    assert (home / "resume" / "base.tex").read_text() == "their résumé"
    assert (home / "config" / "preferences.yaml").is_file() and (home / ".env").is_file()
    assert not (home / "facts.md").exists() and not (home / "output").exists()


def test_a_new_board_starts_paused_and_an_adopted_one_is_left_as_it_was(tmp_path, monkeypatch):
    monkeypatch.setattr("tools.render.render_pdf", lambda tex: b"%PDF")
    users.create("alex")
    (tmp_path / ".local-8795").mkdir()
    users.create("sam", adopt_port=8795)
    assert users._paused_in_tests == ["alex"]
