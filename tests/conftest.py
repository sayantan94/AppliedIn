"""Repo-wide test isolation.

Tests exercise real pipeline functions, and those functions are wired to the
owner's live state: the activity feed, the seen-URL ledger, the memory diary.
Without this, running the suite writes fixture data into the running product —
"Engineer @ Acme" appeared 435 times in the live event feed, and an earlier
version recorded the fixtures' placeholder URL in the real seen ledger, which
then made two tests fail forever.

Nothing here is about making tests pass. It is about a test run never being
visible in, or destructive to, the thing the owner is using.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_owner_config(monkeypatch):
    """Tests must describe the SHIPPED defaults, not this machine's .env.

    Settings reads APPLIEDIN_* from the environment, so a developer who has
    pointed a stage at a different model, or raised their daily cap, silently
    changes what the suite asserts — four tests were failing for exactly that
    reason, describing config nobody else would ever see.
    """
    import os

    for key in [k for k in os.environ if k.startswith("APPLIEDIN_")]:
        monkeypatch.delenv(key, raising=False)
    # The suite is offline: no test may start a signed-in agent (core.acp), and
    # no test may read the engine a live board chose on its dashboard. Tests
    # that are about the engine choice set it themselves.
    monkeypatch.setenv("APPLIEDIN_ENGINE", "claude")
    try:
        from core import acp as _acp

        _real_cmd = _acp._adapter_cmd

        def _offline(engine):
            # Only a test's own stand-in agent may start (APPLIEDIN_ACP_*_CMD).
            import os as _os
            if _os.environ.get(f"APPLIEDIN_ACP_{engine.upper()}_CMD"):
                return _real_cmd(engine)
            raise _acp.EngineUnavailable("tests are offline: no real ACP agent")

        monkeypatch.setattr(_acp, "_adapter_cmd", _offline)
        from core import flags as _flags

        _real_get_flag = _flags.get_flag
        monkeypatch.setattr(_flags, "get_flag", lambda name, default="":
                            default if name == "engine" else _real_get_flag(name, default))
    except Exception:  # noqa: BLE001
        pass
    # get_settings() is cached, so a stale instance would outlive the cleanup.
    try:
        from core.config import get_settings

        get_settings.cache_clear()
    except Exception:  # noqa: BLE001
        pass
    yield
    try:
        from core.config import get_settings

        get_settings.cache_clear()
    except Exception:  # noqa: BLE001
        pass


@pytest.fixture(autouse=True)
def _isolate_private_config(tmp_path, monkeypatch):
    """Tests read the SHIPPED watchlist and preferences, never this machine's own.

    An instance may keep a private copy of either under its local directory, and
    the loaders prefer it. The owner's private copy is exactly what a test must
    not depend on (or write to), so the suite is pointed at an empty directory:
    no override exists unless a test creates one.
    """
    try:
        from discovery import watchlist

        monkeypatch.setattr(watchlist, "_private_dir", lambda: tmp_path / "private-config")
    except Exception:  # noqa: BLE001 — never block a run on the isolation itself
        pass


@pytest.fixture(autouse=True)
def _isolate_user_registry(tmp_path, monkeypatch):
    """The suite has no users unless a test adds one.

    The registry of people this checkout runs for is a file in the working
    directory. A test that read the owner's would behave differently on every
    machine, and one that wrote to it would add a fixture name to a real list.
    """
    try:
        from core import users

        monkeypatch.setattr(users, "_registry_path", lambda: tmp_path / "users.local.yaml")
    except Exception:  # noqa: BLE001 — never block a run on the isolation itself
        pass


@pytest.fixture(autouse=True)
def _isolate_browser_markers(tmp_path, monkeypatch):
    """A test must not see, or be seen by, an instance running on this machine.

    Browser sessions leave marker files in a shared directory so separate
    instances can yield to each other's applications. A daemon applying in the
    background would otherwise make "no application is running" false inside
    the suite, and a test's fake session would make a real crawl wait.
    """
    try:
        from tools import claude_chrome

        monkeypatch.setattr(claude_chrome, "_LIVE_DIR", tmp_path / "live-markers")
    except Exception:  # noqa: BLE001 — never block a run on the isolation itself
        pass


@pytest.fixture(autouse=True)
def _isolate_owner_state(tmp_path, monkeypatch):
    # 1) Activity feed — emit() publishes to Redis and appends to the history the
    #    dashboard renders. Point it at an in-memory server instead.
    try:
        import fakeredis

        from core import events

        fake = fakeredis.FakeRedis(decode_responses=True)
        monkeypatch.setattr(events, "_redis", lambda: fake)
    except Exception:  # noqa: BLE001 — never block a run on the isolation itself
        pass

    # A new user's board is paused by writing to ITS Redis database. A test
    # that adds one must not reach a real database on this machine.
    try:
        from core import users

        paused = []
        monkeypatch.setattr(users, "_start_paused", lambda who: paused.append(who.name))
        monkeypatch.setattr(users, "_paused_in_tests", paused, raising=False)
    except Exception:  # noqa: BLE001
        pass

    from types import SimpleNamespace

    from core import steering

    monkeypatch.setattr(steering, "get_settings", lambda: SimpleNamespace(local_dir=tmp_path))

    # 2) Memory diary — a durable markdown log of real outcomes.
    try:
        from core import memory

        monkeypatch.setattr(memory, "_path", lambda: tmp_path / "memory.md")
    except Exception:  # noqa: BLE001
        pass

    # 3) Seen-URL ledger — discovery marks every enqueued URL here, and a fixture
    #    URL written into it silently filters real jobs on later runs.
    try:
        from tools import seen

        monkeypatch.setattr(seen, "_path", lambda: tmp_path / "seen.json")
    except Exception:  # noqa: BLE001
        pass

    yield


@pytest.fixture(autouse=True)
def _isolate_agent_dirs(tmp_path, monkeypatch):
    """A board's agent sign-ins live under its local directory (core.acp). No
    test may create, read or sign out of a real board's agent directory."""
    try:
        from core import acp

        monkeypatch.setattr(acp, "agents_dir", lambda: tmp_path / "agents")
        # A named board by default: the primary board uses the owner's own
        # ~/.claude and ~/.codex, which no test may read or sign out of.
        monkeypatch.setattr(acp, "personal", lambda: False)
    except Exception:  # noqa: BLE001
        pass


@pytest.fixture(autouse=True)
def _isolate_job_output(tmp_path, monkeypatch):
    """Job output folders go under a board's own directory; a test run writes
    them to a temp directory, never into a real board's."""
    try:
        from tools import output

        monkeypatch.setattr(output, "_root", lambda: tmp_path / "output")
    except Exception:  # noqa: BLE001
        pass
