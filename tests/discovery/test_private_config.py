"""The tracked config is the shipped default; an instance overrides it privately.

`config/watchlist.yaml` and `config/preferences.yaml` are published with the
repository. The dashboard used to write into them, so one person's search
settings (a score bar, a list of employers) sat in a tracked file waiting to be
committed. These pin the replacement: a private copy under the instance's local
directory that is read instead when it exists, and is the only thing ever
written.
"""
from types import SimpleNamespace

import pytest

from discovery import handler, watchlist
from discovery.watchlist import load_preferences, load_watchlist


@pytest.fixture
def shipped(tmp_path):
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "preferences.yaml").write_text("min_match_score: 7\nmax_new_per_run: 15\n")
    (cfg / "watchlist.yaml").write_text("companies:\n  - name: Shipped\n")
    return cfg


def test_the_shipped_files_are_used_when_no_private_copy_exists(shipped):
    assert load_preferences(shipped / "preferences.yaml").min_match_score == 7
    assert [c.name for c in load_watchlist(shipped / "watchlist.yaml")] == ["Shipped"]


def test_a_private_copy_replaces_the_shipped_file_whole(shipped):
    own = watchlist.private_path(shipped / "preferences.yaml")
    own.parent.mkdir(parents=True)
    own.write_text("max_new_per_run: 150\n")
    prefs = load_preferences(shipped / "preferences.yaml")
    assert prefs.max_new_per_run == 150
    # Whole, not merged: the shipped 7 does not leak into a copy that omits it.
    assert prefs.min_match_score == watchlist.Preferences().min_match_score


def test_adding_a_company_writes_the_private_copy_and_never_the_tracked_file(
        shipped, monkeypatch):
    monkeypatch.setattr(handler, "get_settings",
                        lambda: SimpleNamespace(config_dir=str(shipped)))
    before = (shipped / "watchlist.yaml").read_text()
    assert handler.add_watchlist_company("Acme", "acme.com/careers")["ok"]
    assert (shipped / "watchlist.yaml").read_text() == before
    names = [c.name for c in load_watchlist(shipped / "watchlist.yaml")]
    # Seeded from the shipped list, so the first edit adds one company rather
    # than replacing the watchlist with it.
    assert names == ["Shipped", "Acme"]
