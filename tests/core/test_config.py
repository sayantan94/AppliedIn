"""What a fresh clone gets, and that the environment can change it.

These pin the SHIPPED defaults — the experience of someone who clones the repo
and runs it — so a change to what the product does out of the box has to be
deliberate rather than incidental.
"""

from core.config import Settings


def test_shipped_defaults(monkeypatch):
    monkeypatch.delenv("APPLIEDIN_ENGINE")
    s = Settings()
    assert s.mode == "local"                    # runs on your machine, not a cloud
    assert s.chrome_model == "claude-sonnet-5"  # the hands
    assert s.apply_mode == "gated"              # never applies to anything unasked
    assert s.engine == "claude"                 # the board's own signed-in agent, no key
    assert s.litellm_model == "acp/claude"


def test_the_api_engine_uses_the_api_models():
    s = Settings(engine="api")
    assert s.litellm_model == "openai/gpt-5-mini"


def test_a_signed_in_engine_answers_every_stage(monkeypatch):
    """One switch moves every model call, whatever per-stage API model is set."""
    monkeypatch.setenv("APPLIEDIN_TAILOR_MODEL", "openai/gpt-5")
    monkeypatch.setenv("APPLIEDIN_ORCHESTRATOR_MODEL", "openai/gpt-5-mini")
    s = Settings(engine="codex")
    for stage in ("scorer", "tailor", "critic", "relevance", "writer", ""):
        assert s.agent_model(stage) == "acp/codex"
    assert s.litellm_model == "acp/codex"
    assert Settings(engine="api").agent_model("tailor") == "openai/gpt-5"


def test_the_dashboard_choice_wins_and_nonsense_falls_back(monkeypatch):
    from core import flags

    monkeypatch.setattr(flags, "get_flag", lambda name, default="": "codex")
    assert Settings(engine="claude").active_engine() == "codex"
    monkeypatch.setattr(flags, "get_flag", lambda name, default="": "gpt-9")
    assert Settings(engine="claude").active_engine() == "api"


def test_cloud_mode_never_uses_a_signed_in_agent():
    assert Settings(mode="cloud", engine="claude").litellm_model.startswith("bedrock/")


def test_no_headless_browser_setting_survives():
    """The headless engines are gone: an application goes out through the owner's
    real Chrome or not at all. A `browser_headless` knob would imply a driven
    browser is still an option, and it is not."""
    s = Settings()
    assert not hasattr(s, "browser_headless")
    # Nor an engine to choose, nor a model for a driver that no longer exists:
    # a setting nothing reads is a lie in the interface.
    assert not hasattr(s, "apply_engine")
    assert not hasattr(s, "browser_model")


def test_the_environment_overrides_a_default(monkeypatch):
    monkeypatch.setenv("APPLIEDIN_CHROME_MODEL", "claude-opus-5")
    s = Settings()
    assert s.chrome_model == "claude-opus-5"


def test_gated_is_the_default_so_nothing_applies_unasked():
    """The one default that must never drift: applying is opt-in."""
    assert Settings().apply_mode == "gated"
