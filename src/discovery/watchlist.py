"""Load the watchlist and preferences: a shipped default, and a private override.

`config/watchlist.yaml` and `config/preferences.yaml` are tracked, so they are
what the repository ships: the author's defaults, and public. They used to be
the ONLY copy, and the dashboard wrote straight into them, so running the
product for yourself (or setting it up for someone else) left personal search
settings sitting in a tracked file one `git add -A` away from being published.

So each instance may have its own copy under `<local_dir>/config/`, which is
git-ignored and per instance. When it exists it is used INSTEAD of the shipped
file, whole, not merged: a half-overridden watchlist is harder to reason about
than "this instance has its own". It is created the first time the dashboard
saves, seeded from the shipped file, so nothing changes until someone edits.
Every reader goes through `load_watchlist` / `load_preferences`, so none of
them needs to know which copy it got.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel

from core.models import ApplyMode, DiscoveryMode


class CompanyConfig(BaseModel):
    name: str
    careers_url: str = ""  # the seed: a company's career-page URL
    # ats/board are DERIVED from careers_url by the resolver; set them only to
    # override detection. discovery is likewise resolved (feed vs crawl).
    ats: str = ""
    board: str = ""  # board URL or token, adapter-specific
    login_secret: str = ""  # Secrets Manager name for portal creds
    mode: ApplyMode = ApplyMode.GATED
    discovery: DiscoveryMode = DiscoveryMode.FEED
    requires_cover_letter: bool = False
    residential_proxy: bool = False

    @property
    def needs_resolution(self) -> bool:
        """True when ats/board must be derived from careers_url at runtime."""
        return not self.ats or (self.ats != "custom" and not self.board)


class Preferences(BaseModel):
    include_keywords: list[str] = []
    exclude_keywords: list[str] = []
    titles: list[str] = []
    locations: list[str] = []
    remote_only: bool = False
    seniority: list[str] = []
    min_match_score: int = 7
    # How many NEW postings one company run may hand to the pipeline. The
    # relevance screen returns them best-first, so this keeps a run to the top few
    # rather than tailoring dozens of marginal roles (a big board can match 85).
    # 0 = no cap.
    max_new_per_run: int = 5
    github: str = ""  # candidate's GitHub profile — extra context for tailoring
    notes: str = ""   # free-text hard constraints, read by BOTH the title screen
                      # and the JD scorer (e.g. no clearance, WA/CA only)


def _private_dir() -> Path:
    """Where this instance keeps its own copies. Git-ignored, never shipped."""
    from core.config import get_settings

    return Path(get_settings().local_dir) / "config"


def private_path(path: str | Path) -> Path:
    """This instance's own copy of a shipped config file (it may not exist)."""
    return _private_dir() / Path(path).name


def effective_path(path: str | Path) -> Path:
    """The file to READ: the private copy when there is one, else the shipped one."""
    try:
        own = private_path(path)
        if own.exists():
            return own
    except Exception:  # noqa: BLE001 — no settings, no override: read what was asked for
        pass
    return Path(path)


def writable_path(path: str | Path) -> Path:
    """The file to WRITE: always the private copy, never the tracked one.

    Seeded from the shipped file on first use, so the first save changes one
    thing rather than starting from empty.
    """
    own = private_path(path)
    if not own.exists():
        own.parent.mkdir(parents=True, exist_ok=True)
        shipped = Path(path)
        own.write_text(shipped.read_text() if shipped.exists() else "")
    return own


def load_watchlist(path: str | Path) -> list[CompanyConfig]:
    data = yaml.safe_load(effective_path(path).read_text()) or {}
    return [CompanyConfig(**c) for c in data.get("companies", [])]


def load_preferences(path: str | Path) -> Preferences:
    data = yaml.safe_load(effective_path(path).read_text()) or {}
    return Preferences(**data)
