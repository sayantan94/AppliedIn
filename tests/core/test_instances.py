"""One checkout, several instances, each for a different person.

The port already gave an instance its own board, queue, answer bank and logins.
Three things were still shared by every instance on the machine, and each one
is wrong the moment two instances belong to two people:

- the résumé (`resume/base.tex`): both boards tailored from one person's;
- the `.env`: one GitHub profile, one apply mode, one set of models for all;
- the browser: an instance could not see another's application in the same
  Chrome, so its crawl opened tabs on top of a form being filled.
"""
import os

import pytest

from core import config
from tools import claude_chrome


@pytest.fixture
def instance(tmp_path, monkeypatch):
    local = tmp_path / ".local-9001"
    local.mkdir()
    shared = tmp_path / "resume"
    shared.mkdir()
    (shared / "base.tex").write_text("shared résumé")
    (tmp_path / "config").mkdir()
    monkeypatch.setenv("APPLIEDIN_LOCAL_DIR", str(local))
    monkeypatch.setenv("APPLIEDIN_CONFIG_DIR", str(tmp_path / "config"))
    config.get_settings.cache_clear()
    yield local
    monkeypatch.delenv("APPLIEDIN_LOCAL_DIR")
    config.load_instance_env()          # take this instance's settings back out
    config.get_settings.cache_clear()


def test_an_instance_without_its_own_resume_uses_the_shared_one(instance):
    assert config.base_resume_path().read_text() == "shared résumé"


def test_an_instance_with_its_own_resume_tailors_from_that(instance):
    (instance / "resume").mkdir()
    (instance / "resume" / "base.tex").write_text("this person's résumé")
    assert config.base_resume_path().read_text() == "this person's résumé"


def test_an_instance_env_overrides_the_shared_one(instance, monkeypatch):
    monkeypatch.setenv("APPLIEDIN_GITHUB", "https://github.com/shared")
    (instance / ".env").write_text("APPLIEDIN_GITHUB=https://github.com/this-person\n")
    assert config.load_instance_env() == ["APPLIEDIN_GITHUB"]
    config.get_settings.cache_clear()
    assert config.get_settings().github == "https://github.com/this-person"


def test_an_instance_env_cannot_move_the_instance(instance):
    """A file inside an instance's directory must not be able to point that
    instance at another one's board or database."""
    (instance / ".env").write_text(
        "APPLIEDIN_LOCAL_DIR=.local\nAPPLIEDIN_REDIS_URL=redis://localhost:6379/0\n"
        "APPLIEDIN_WEB_PORT=8787\n")
    assert config.load_instance_env() == []
    assert os.environ["APPLIEDIN_LOCAL_DIR"] == str(instance)


def test_switching_instances_takes_the_previous_ones_settings_back_out(
        instance, tmp_path, monkeypatch):
    monkeypatch.delenv("APPLIEDIN_APPLY_MODE", raising=False)
    (instance / ".env").write_text("APPLIEDIN_APPLY_MODE=auto\n")
    config.load_instance_env()
    assert os.environ["APPLIEDIN_APPLY_MODE"] == "auto"
    other = tmp_path / ".local-9002"
    other.mkdir()
    monkeypatch.setenv("APPLIEDIN_LOCAL_DIR", str(other))
    config.load_instance_env()
    # Otherwise the CLI, having looked at one instance, would start the next
    # one in the first one's apply mode.
    assert "APPLIEDIN_APPLY_MODE" not in os.environ


def test_an_application_in_another_instance_counts_as_running():
    assert claude_chrome.applies_running() == 0
    claude_chrome._mark(os.getppid(), "apply")      # a live process that is not ours
    assert claude_chrome.applies_running() == 1
    claude_chrome._unmark(os.getppid())
    assert claude_chrome.applies_running() == 0


def test_a_marker_whose_session_died_does_not_block_forever():
    claude_chrome._mark(2 ** 22 + 12345, "apply")   # no such process
    assert claude_chrome.applies_running() == 0
    assert not list(claude_chrome._LIVE_DIR.glob("*.apply"))


def test_another_instances_crawl_is_not_mistaken_for_an_application():
    claude_chrome._mark(os.getppid(), "crawl")
    assert claude_chrome.applies_running() == 0


def test_a_named_user_never_falls_back_to_somebody_elses_resume(instance, monkeypatch):
    """The shared file is a person's résumé. A user who has not uploaded theirs
    must have none, so tailoring refuses, rather than have another person's
    work history sent out under their name."""
    monkeypatch.setenv("APPLIEDIN_USER", "alex")
    config.get_settings.cache_clear()
    assert not config.base_resume_path().exists()
    (instance / "resume").mkdir()
    (instance / "resume" / "base.tex").write_text("alex's résumé")
    assert config.base_resume_path().read_text() == "alex's résumé"


def test_a_named_user_never_inherits_somebody_elses_github(instance, monkeypatch):
    from agent import run

    seen = []
    monkeypatch.setattr("tools.github.fetch_github_context", lambda url: seen.append(url) or "ctx")
    (instance.parent / "config" / "preferences.yaml").write_text(
        "github: https://github.com/shipped-default\n")
    monkeypatch.setenv("APPLIEDIN_GITHUB", "https://github.com/shared-env")
    monkeypatch.setenv("APPLIEDIN_USER", "alex")
    config.load_instance_env()
    config.get_settings.cache_clear()
    assert run._github_context() == "" and seen == []
    (instance / ".env").write_text("APPLIEDIN_GITHUB=https://github.com/alex\n")
    config.load_instance_env()
    config.get_settings.cache_clear()
    run._github_context()
    assert seen == ["https://github.com/alex"]
