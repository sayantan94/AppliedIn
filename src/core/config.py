"""Environment-driven settings.

Every deployable reads configuration from ``APPLIEDIN_*`` env vars set by the
CDK stack. Nothing here is hardcoded to a resource name so the same code runs
in tests (moto) and prod unchanged.
"""

from __future__ import annotations

import os
from functools import lru_cache

from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

# Load .env into the environment so both APPLIEDIN_* settings and the raw
# provider keys (read by LiteLLM) are available from one file.
# Remember a shell override before dotenv and model clients copy file values into
# os.environ. Treg reads the file on each request so a saved or removed key is live.
TREG_ENV_TOKEN = os.environ.get("TREG_TOKEN")
load_dotenv()

# What makes an instance THAT instance. An instance's own .env may change any
# setting except these: they are how the instance was found in the first place,
# and a file inside `.local-8788` that redirected its own directory or database
# would point one instance at another's board.
_IDENTITY_KEYS = frozenset({"APPLIEDIN_USER", "APPLIEDIN_WEB_PORT", "APPLIEDIN_LOCAL_DIR",
                            "APPLIEDIN_REDIS_URL", "APPLIEDIN_BASE_PATH"})
# What the last instance .env put in the environment, and what was there before,
# so switching instances inside one process (the CLI does) takes it back out
# rather than carrying one instance's settings into the next.
_instance_env: dict[str, str | None] = {}


def load_instance_env() -> list[str]:
    """Layer `<local_dir>/.env` over the repository's `.env`. Returns the keys set.

    The root `.env` is shared by every instance on the machine, which is right
    for an API key and wrong for anything about a person: two instances run for
    two people need two GitHub profiles, perhaps two models or apply modes. So
    each instance may keep its own `.env` beside its board, and it wins.
    """
    from pathlib import Path

    from dotenv import dotenv_values

    for key, before in _instance_env.items():
        if before is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = before
    _instance_env.clear()

    path = Path(os.environ.get("APPLIEDIN_LOCAL_DIR") or ".local") / ".env"
    if not path.is_file():
        return []
    for key, value in dotenv_values(path).items():
        if key in _IDENTITY_KEYS or value is None:
            continue
        _instance_env[key] = os.environ.get(key)
        os.environ[key] = value
    return sorted(_instance_env)


load_instance_env()


def shared_env() -> dict[str, str]:
    """The environment as it was before THIS instance was selected.

    For launching a different user's instance from inside a running one: the
    child must not inherit whose instance this is, nor any setting this
    instance's own .env put in place, or one person's GitHub profile or apply
    mode would quietly become the next person's.
    """
    env = dict(os.environ)
    for key, before in _instance_env.items():
        if before is None:
            env.pop(key, None)
        else:
            env[key] = before
    for key in _IDENTITY_KEYS:
        env.pop(key, None)
    return env

# This product runs on the owner's machine and says so. Any library that reads
# this at import time gets the answer the product already gives: no phoning home.
os.environ.setdefault("ANONYMIZED_TELEMETRY", "false")

# Let LiteLLM silently drop sampling params a model rejects instead of 400ing.
# Reasoning models (gpt-5*, o-series) only accept temperature=1 and reject
# frequency_penalty/top_p; ADK + browser-use send those defaults. This one flag
# covers every completion() call and the ADK LiteLlm path alike.
try:
    import litellm

    litellm.drop_params = True
    # A token-per-minute limit is a queue, not a verdict: OpenAI answers "try
    # again in 59ms" and we were treating it as a failed screen, degrading to the
    # keyword filter and telling the owner that scoring and applying would fail.
    # litellm honours the retry-after it is given, so the wait is the API's, not
    # a guess of ours. Set here because it covers every completion() call and the
    # ADK path alike, the same way drop_params does.
    litellm.num_retries = 4

    # And a brake shared by every caller. Retrying inside one call does not help
    # against a per-minute budget the whole process shares: four lanes each
    # retrying independently hit the same ceiling four times over. A rate limit
    # anywhere now pauses everyone, and the pause doubles while limits keep
    # arriving and decays once they stop.
    from .throttle import install as _install_throttle

    _install_throttle()

    # `acp/claude` and `acp/codex`: the board's own signed-in agent (core.acp).
    from .acp_llm import install as _install_acp

    _install_acp()
except Exception:  # litellm always present in practice; never block startup on it
    pass


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="APPLIEDIN_", extra="ignore")

    # ONE product, two modes. Same code; the factory (core.stores) swaps backends:
    #   local -> Redis (tracking/queue) + filesystem (artifacts)
    #   cloud -> DynamoDB + SQS + S3
    mode: str = "local"  # local | cloud

    # Whose instance this is (see core.users). Empty for a board from before
    # users existed. Set by the CLI when it selects an instance; shown on the
    # dashboard so two open tabs can be told apart.
    user: str = ""
    # Where this instance is reached from the outside. AppliedIn is opened at
    # ONE address (the gateway, `core.gateway`); each user's board is a path
    # under it, `/u/<name>`, and this is that path. Every link the server
    # hands the dashboard is written under it. Empty for a board that is
    # served on its own port, as all of them were before users existed.
    base_path: str = ""
    # The one port people open. A user's own port is internal.
    gateway_port: int = 8787

    # Local-mode backends
    redis_url: str = "redis://localhost:6379/0"
    local_dir: str = ".local"  # artifacts on disk

    # Resource names / URLs (cloud mode; injected by CDK)
    applications_table: str = "applications"
    answer_bank_table: str = "answer_bank"
    artifacts_bucket: str = "appliedin-artifacts"
    tailor_queue_url: str = "tailor"
    apply_queue_url: str = "apply"

    # Which AI answers every model call (scoring, tailoring, the critic,
    # relevance, written answers, import, the crawler):
    #   claude — the board's own Claude Code login, over ACP (no API key)
    #   codex  — the board's own Codex login, over ACP (no API key)
    #   api    — the API-key models below (openai_model, the *_model overrides)
    # Each board signs its agent in once, in its own config directory, so one
    # board never sees another's account or history (core.acp). The dashboard
    # can switch it live (Settings → AI engine). Env: APPLIEDIN_ENGINE.
    engine: str = "claude"
    # Whose sign-in the engine uses. "shared" (default): the Claude Code and
    # Codex already signed in on this machine, for every board, with nothing to
    # set up. "board": each named board signs in on its own (core.acp).
    # Env: APPLIEDIN_AGENT_LOGIN.
    agent_login: str = "shared"

    # LLM, when engine is "api". Every stage runs OpenAI by default — one key to
    # get started, and one model that is cheap enough to score and tailor a whole backlog. Any stage
    # can be pointed elsewhere with its own env var (see agent_model below);
    # LiteLLM handles the provider prefix, so "anthropic/claude-…" or
    # "openrouter/…" work without code changes.
    openai_model: str = "openai/gpt-5-mini"
    # Cloud mode reaches the same class of model through Bedrock.
    bedrock_model: str = "us.anthropic.claude-haiku-4-5-20251001-v1:0"

    # Which Claude model drives the browser. Orchestration — discovery, scoring,
    # tailoring, the writer — stays on OpenAI; this is only the hands, and the
    # hands are the part that has to read a form nobody wrote a rule for.
    # There is no engine setting: the owner's own Chrome, through a
    # `claude --chrome` subprocess, is the only way an application is filled.
    # The earlier headless engines were deleted — a driven browser has no history
    # and no sessions, so portals challenge it and a perfectly filled form still
    # does not go out.
    chrome_model: str = "claude-sonnet-5"

    def active_engine(self) -> str:
        """The engine in force: the dashboard's choice, else APPLIEDIN_ENGINE.
        Cloud mode has no signed-in agent and always uses the API models."""
        if self.mode != "local":
            return "api"
        try:
            from .flags import get_flag

            chosen = get_flag("engine", "") or self.engine
        except Exception:
            chosen = self.engine
        chosen = (chosen or "").strip().lower()
        return chosen if chosen in ("claude", "codex", "api") else "api"

    def _acp_model(self) -> str:
        eng = self.active_engine()
        return f"acp/{eng}" if eng in ("claude", "codex") else ""

    @property
    def llm_model(self) -> str:
        """The mode's default model, already a full LiteLLM string."""
        if acp_model := self._acp_model():
            return acp_model
        return self.openai_model if self.mode == "local" else f"bedrock/{self.bedrock_model}"

    @property
    def litellm_model(self) -> str:
        """Base model for ADK/LiteLLM. The configured orchestrator model wins, so
        EVERY path — the agent fallback and direct users like the discovery
        crawler — follows one setting; the mode default is only the fallback.
        A signed-in engine (claude, codex) wins over every API model string."""
        return self._acp_model() or self.orchestrator_model or self.llm_model

    # Base model for ALL orchestration agents (a full LiteLLM string, e.g.
    # "openai/gpt-4.1-mini"). Empty => the mode default (litellm_model). The
    # per-agent overrides below win over this. Env: APPLIEDIN_ORCHESTRATOR_MODEL.
    orchestrator_model: str = ""

    # Per-agent model overrides — mix & match, since each component has different
    # needs. Full LiteLLM strings (e.g. "openai/gpt-4.1-mini",
    # "anthropic/claude-haiku-4-5-20251001"). Empty => the orchestrator base.
    # Env: APPLIEDIN_SCORER_MODEL / _TAILOR_MODEL / _CRITIC_MODEL / _RELEVANCE_MODEL.
    scorer_model: str = ""
    tailor_model: str = ""
    critic_model: str = ""
    relevance_model: str = ""
    # The "writer": drafts free-text application answers (why this role, essays)
    # from the résumé + GitHub + JD. Its own knob so you can spend on writing.
    writer_model: str = ""

    def agent_model(self, agent: str) -> str:
        """The LiteLLM model string for one orchestration agent: its own override,
        else the orchestrator base, else the mode default. `agent` is
        scorer | tailor | critic | relevance | writer (empty = applier / default)."""
        override = {
            "scorer": self.scorer_model, "tailor": self.tailor_model,
            "critic": self.critic_model, "relevance": self.relevance_model,
            "writer": self.writer_model,
        }.get(agent, "")
        if acp_model := self._acp_model():
            return acp_model
        return override or self.orchestrator_model or self.litellm_model

    # Apply mode default (runtime-overridable from the dashboard — core.flags):
    # "gated" = approve each apply; "auto" = jobs scoring ≥ auto_min_score apply
    # themselves (find-and-apply while you sleep).
    apply_mode: str = "gated"
    auto_min_score: int = 8

    # Whose GitHub the tailor reads for context. Empty means the `github:` line
    # in config/preferences.yaml, which is tracked and ships with the repo's
    # default. That file is public, and the profile it names is described to
    # the tailor as the candidate's own work, so the person running this sets
    # theirs privately here (APPLIEDIN_GITHUB in .env) instead of editing a
    # tracked file — or inheriting someone else's projects on their résumé.
    github: str = ""

    # Filesystem: where bundled config (watchlist/preferences) lives at runtime.
    config_dir: str = "config"

    aws_region: str = "us-east-1"


@lru_cache
def get_settings() -> Settings:
    return Settings()


def base_resume_path():
    """The résumé this instance tailors from.

    `<local_dir>/resume/base.tex` when the instance has its own. One file used to
    serve every instance, so two boards run for two people tailored from the
    same person's résumé.

    Only an UNNAMED instance falls back to the machine-wide `resume/base.tex`.
    A named user never does: that file is somebody's résumé, and a new user who
    has not uploaded theirs yet must get "no résumé" (and a refusal to tailor),
    not applications built from another person's work history.
    """
    from pathlib import Path

    s = get_settings()
    own = Path(s.local_dir) / "resume" / "base.tex"
    if own.is_file() or s.user:
        return own
    return Path(s.config_dir).parent / "resume" / "base.tex"


def own_setting(key: str) -> bool:
    """Whether this instance's OWN .env set `key`, as opposed to the shared one."""
    return key in _instance_env
