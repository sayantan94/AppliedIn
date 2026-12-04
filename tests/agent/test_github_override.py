"""The shipped GitHub profile is a default, and the person running this overrides it.

`config/preferences.yaml` is tracked, so its `github:` line is whatever the
repository ships with. The tailor is told that profile is "the candidate's public
GitHub" and may surface projects from it, so someone running the repo with their
own résumé and the shipped line was having another person's projects offered up
as their own. The fix is not to edit the tracked file (that changes what is
published): a private setting, APPLIEDIN_GITHUB in .env, wins over it.
"""
import pytest

from agent import run
from core.config import get_settings


@pytest.fixture
def seen(monkeypatch, tmp_path):
    (tmp_path / "preferences.yaml").write_text("github: https://github.com/shipped-default\n")
    monkeypatch.setenv("APPLIEDIN_CONFIG_DIR", str(tmp_path))
    urls = []
    monkeypatch.setattr("tools.github.fetch_github_context",
                        lambda url: urls.append(url) or "ctx")
    get_settings.cache_clear()
    yield urls
    get_settings.cache_clear()


def test_the_shipped_profile_is_used_when_nothing_overrides_it(seen, monkeypatch):
    monkeypatch.delenv("APPLIEDIN_GITHUB", raising=False)
    get_settings.cache_clear()
    assert run._github_context() == "ctx"
    assert seen == ["https://github.com/shipped-default"]


def test_the_private_setting_wins_over_the_tracked_file(seen, monkeypatch):
    monkeypatch.setenv("APPLIEDIN_GITHUB", "https://github.com/the-owner")
    get_settings.cache_clear()
    run._github_context()
    assert seen == ["https://github.com/the-owner"]
