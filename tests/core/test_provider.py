"""Which agent each stage runs: every AI step goes over ACP, never an API key."""

from core.config import Settings

STAGES = ("scorer", "tailor", "critic", "writer", "relevance", "fields", "crawler", "import")


def test_a_fresh_clone_runs_every_stage_on_claude_over_acp():
    s = Settings()
    assert s.litellm_model == "acp/claude/general"
    for stage in STAGES:
        assert s.agent_model(stage) == f"acp/claude/{stage}", stage


def test_one_switch_moves_every_stage_to_codex():
    s = Settings(engine="codex")
    for stage in STAGES:
        assert s.agent_model(stage) == f"acp/codex/{stage}", stage


def test_there_is_no_api_key_route():
    """No setting reaches a provider by key: the model settings are gone."""
    s = Settings()
    for gone in ("openai_model", "bedrock_model", "orchestrator_model", "tailor_model",
                 "scorer_model", "critic_model", "relevance_model", "writer_model"):
        assert not hasattr(s, gone), gone
    assert Settings(engine="api").active_engine() == "claude"   # not an option
    assert Settings(mode="cloud").litellm_model.startswith("acp/")
