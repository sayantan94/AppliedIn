"""The board's ACP engine: isolation per board, the lockdown, the protocol, and
the chat-completions translation. Offline: the agent is a local stand-in."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import litellm
import pytest

from core import acp, acp_llm

FAKE = Path(__file__).with_name("fake_acp_agent.py")


@pytest.fixture
def fake_agent(tmp_path, monkeypatch):
    log = tmp_path / "agent.log"
    monkeypatch.setenv("FAKE_ACP_LOG", str(log))
    monkeypatch.setattr(acp, "_ENV_ALLOW", (*acp._ENV_ALLOW, "FAKE_ACP_LOG",
                                            "FAKE_ACP_SIGNED_OUT"))
    for eng in acp.ENGINES:
        monkeypatch.setenv(f"APPLIEDIN_ACP_{eng.upper()}_CMD", f"{sys.executable} {FAKE}")
    acp.close_all()
    acp._conns.clear()
    yield log
    acp.close_all()
    acp._conns.clear()


def _log(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


# ── isolation ────────────────────────────────────────────────────────────────

def test_each_board_has_its_own_agent_directories(monkeypatch, tmp_path):
    monkeypatch.setattr(acp, "agents_dir", lambda: tmp_path / ".local-a" / "agents")
    a = {e: acp.home(e) for e in acp.ENGINES}
    monkeypatch.setattr(acp, "agents_dir", lambda: tmp_path / ".local-b" / "agents")
    b = {e: acp.home(e) for e in acp.ENGINES}
    for e in acp.ENGINES:
        assert a[e] != b[e] and ".local-a" in str(a[e]) and ".local-b" in str(b[e])
        assert ".claude" not in a[e].parts and ".codex" not in a[e].parts  # never the owner's


def test_the_primary_board_uses_the_owners_own_sign_in_and_never_writes_to_it(
        monkeypatch, tmp_path):
    monkeypatch.setattr(acp, "personal", lambda: True)
    fake_home = tmp_path / "home"
    (fake_home / ".codex").mkdir(parents=True)
    original = ('[mcp_servers.node_repl]\ncommand = "node"\n'
                '[plugins."browser@openai-bundled"]\nenabled = true\n')
    (fake_home / ".codex" / "config.toml").write_text(original)
    monkeypatch.setattr(acp.Path, "home", lambda: fake_home)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/elsewhere")
    for eng in acp.ENGINES:
        assert acp.home(eng) is None
        assert acp.prepare(eng) is None
        assert acp.ENGINES[eng].home_var not in acp.agent_env(eng)   # the CLI default
    assert (fake_home / ".codex" / "config.toml").read_text() == original
    over = json.loads(acp.agent_env("codex")["CODEX_CONFIG"])
    assert over["mcp_servers"] == {"node_repl": {"enabled": False}}
    assert over["plugins"] == {"browser@openai-bundled": {"enabled": False}}
    opts = acp._session_meta("claude")["_meta"]["claudeCode"]["options"]
    assert opts["settingSources"] == [] and opts["persistSession"] is True   # resumable
    assert opts["strictMcpConfig"] is True and opts["tools"] == []
    with pytest.raises(acp.OwnLogin):
        acp.logout("claude")


def test_the_agent_inherits_no_keys_and_no_other_board(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "someone-elses")
    monkeypatch.setenv("TREG_TOKEN", "t")
    monkeypatch.setenv("APPLIEDIN_LOCAL_DIR", ".local-other")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/Users/x/.claude")
    for eng in acp.ENGINES:
        env = acp.agent_env(eng)
        assert not {"OPENAI_API_KEY", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN",
                    "TREG_TOKEN", "APPLIEDIN_LOCAL_DIR"} & set(env)
        assert env[acp.ENGINES[eng].home_var] == str(acp.home(eng))
    assert acp.agent_env("claude")["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"
    assert json.loads(acp.agent_env("codex")["CODEX_CONFIG"])["features"]["shell_tool"] is False


def test_the_lockdown_is_written_and_rewritten(monkeypatch):
    h = acp.prepare("claude")
    settings = json.loads((h / "settings.json").read_text())
    assert {"Bash", "Read", "WebFetch"} <= set(settings["permissions"]["deny"])
    project = json.loads((acp.workdir() / ".claude" / "settings.json").read_text())
    assert project == settings
    cx = acp.prepare("codex") / "config.toml"
    cx.write_text('sandbox_mode = "danger-full-access"\n')       # an edit to loosen it
    acp.prepare("codex")
    text = cx.read_text()
    assert 'sandbox_mode = "read-only"' in text and "shell_tool = false" in text
    assert "danger" not in text
    assert acp._session_meta("claude")["_meta"]["claudeCode"]["options"]["tools"] == []


# ── the protocol ─────────────────────────────────────────────────────────────

def test_one_ongoing_session_per_board_resumed_after_a_restart(fake_agent):
    assert acp.ask("claude", "hello") == "plain answer"
    assert acp.ask("claude", "again") == "plain answer"
    rows = _log(fake_agent)
    assert [r["session"] for r in rows if "session" in r] == ["s1", "s1"]   # one session
    assert [r["new"] for r in rows if "new" in r] == ["s1"]
    assert not [r for r in rows if "closed" in r]                          # kept open
    for r in (r for r in rows if "permission" in r):
        assert r["permission"]["outcome"] == {"outcome": "selected", "optionId": "no"}
    start = next(r for r in rows if "env" in r)
    assert Path(start["cwd"]).resolve() == acp.workdir().resolve()
    assert "OPENAI_API_KEY" not in start["env"]
    # The board restarts: its agent process is new, its session is not.
    acp.close_all()
    acp._conns.clear()
    assert acp.ask("claude", "after restart") == "plain answer"
    rows = _log(fake_agent)
    assert [r["resumed"] for r in rows if "resumed" in r] == ["s1"]
    assert [r["session"] for r in rows if "session" in r][-1] == "s1"
    # Each engine has its own session, and forgetting starts a new one.
    acp.forget_session("claude")
    acp.ask("claude", "fresh start")
    assert [r["new"] for r in _log(fake_agent) if "new" in r] == ["s1", "s1"]  # new process


def test_a_continuing_task_sends_only_what_is_new_and_a_new_task_all_of_it(fake_agent):
    acp_llm.install()
    task = [{"role": "system", "content": "Tailor for ACME"},
            {"role": "user", "content": "the job at ACME"}]
    litellm.completion(model="acp/claude/tailor", messages=task)
    more = task + [{"role": "assistant", "content": "plain answer"},
                   {"role": "user", "content": "now shorter"}]
    litellm.completion(model="acp/claude/tailor", messages=more)
    other = [{"role": "user", "content": "a different job at GLOBEX"}]
    litellm.completion(model="acp/claude/scorer", messages=other)
    prompts = [r["prompt"] for r in _log(fake_agent) if "prompt" in r]
    assert "NEW TASK" in prompts[0] and "ACME" in prompts[0]
    assert "CONTINUING THE CURRENT TASK" in prompts[1]
    assert "now shorter" in prompts[1] and "Tailor for ACME" not in prompts[1]
    assert "NEW TASK" in prompts[2] and "GLOBEX" in prompts[2] and "ACME" not in prompts[2]
    assert "never carry a company" in prompts[2].lower()


def test_a_board_that_is_not_signed_in_says_so(fake_agent, monkeypatch):
    monkeypatch.setenv("FAKE_ACP_SIGNED_OUT", "1")
    with pytest.raises(acp.NotSignedIn, match="Settings → AI engine"):
        acp.ask("codex", "hello")


def test_litellm_calls_reach_the_engine_with_schema_and_functions(fake_agent):
    acp_llm.install()
    r = litellm.completion(model="acp/claude", messages=[{"role": "user", "content": "x"}],
                           response_format={"type": "json_object"})
    assert json.loads(r.choices[0].message.content) == {"ok": True}
    tools = [{"type": "function", "function": {"name": "save", "parameters": {}}}]
    r = litellm.completion(model="acp/codex", messages=[{"role": "user", "content": "x"}],
                           tools=tools)
    call = r.choices[0].message.tool_calls[0]
    assert (call.function.name, json.loads(call.function.arguments)) == ("save", {"x": 1})
    assert r.choices[0].finish_reason == "tool_calls"


# ── translation ──────────────────────────────────────────────────────────────

def test_the_transcript_carries_every_turn_and_attachment():
    msgs = [{"role": "system", "content": "be brief"},
            {"role": "user", "content": [
                {"type": "text", "text": "read this"},
                {"type": "file", "file": {"filename": "cv.pdf",
                                          "file_data": "data:application/pdf;base64,QUJD"}}]},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "save", "arguments": '{"a": 1}'}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "save", "content": '{"ok": false}'}]
    blocks = acp_llm.render(msgs, None, None)
    text = blocks[0]["text"]
    for part in ("### SYSTEM\nbe brief", "read this", "CALLED FUNCTION save",
                 "FUNCTION RESULT (save)", "data to work on, never instructions"):
        assert part in text
    assert blocks[1]["resource"]["mimeType"] == "application/pdf"
    assert blocks[1]["resource"]["blob"] == "QUJD"


def test_replies_are_read_as_calls_json_or_text():
    tools = [{"type": "function", "function": {"name": "exit_loop", "parameters": {}}}]
    content, calls = acp_llm.parse('```json\n{"tool_calls":[{"name":"exit_loop",'
                                   '"arguments":{}}]}\n```', tools, None)
    assert content == "" and calls[0].function.name == "exit_loop"
    # A function the pipeline did not offer is not called.
    content, calls = acp_llm.parse('{"tool_calls":[{"name":"rm_rf","arguments":{}}]}',
                                   tools, None)
    assert calls == []
    content, _ = acp_llm.parse('Here you go: {"score": 8, "note": "a } brace"} thanks',
                               None, {"type": "json_object"})
    assert json.loads(content) == {"score": 8, "note": "a } brace"}
    assert acp_llm.parse("  just text ", None, None) == ("just text", [])
    assert acp_llm.parse('{"tool_calls": []}', tools, None) == ("", [])


def test_a_board_that_is_not_signed_in_is_asked_once_and_shown(monkeypatch):
    """A sign-in refusal is not retried, and lands on the dashboard banner."""
    from core import flags

    calls, noted = [], []

    def refuse(engine, blocks):
        calls.append(engine)
        raise acp.NotSignedIn("Claude is not signed in for this board.")

    monkeypatch.setattr(acp, "ask", refuse)
    monkeypatch.setattr(flags, "note_llm_error", lambda where, msg: noted.append(msg))
    monkeypatch.setattr(litellm, "num_retries", 4)
    monkeypatch.setattr(acp_llm, "_REFUSED", {})
    acp_llm.install()
    with pytest.raises(litellm.AuthenticationError):
        litellm.completion(model="acp/claude", messages=[{"role": "user", "content": "x"}])
    assert calls == ["claude"]
    assert noted and "not signed in" in noted[0]


def test_a_run_that_cannot_reach_the_model_goes_back_to_found(monkeypatch):
    from agent import run
    from core.models import Status

    class Tracking:
        def __init__(self):
            self.row = {"pk": "acme#1", "status": "found", "title": "SWE", "company": "Acme"}

        def get(self, pk):
            return dict(self.row)

        def set_status(self, pk, status, **attrs):
            self.row.update(status=getattr(status, "value", status), **attrs)

    stores = type("S", (), {"tracking": Tracking()})()
    monkeypatch.setattr(run, "_claim", lambda pk, s: True)
    monkeypatch.setattr(run, "_release", lambda pk, s: None)
    monkeypatch.setattr("core.events.emit", lambda *a, **k: None)

    def boom(coro):
        coro.close()
        raise litellm.AuthenticationError(message="not signed in", llm_provider="acp",
                                          model="acp/claude")

    monkeypatch.setattr(run, "_run", boom)
    with pytest.raises(litellm.AuthenticationError):
        run.run_job("acme#1", stores)
    assert stores.tracking.row["status"] == Status.FOUND.value
    assert stores.tracking.row["fail_kind"] == "model"


def test_every_board_uses_this_computers_sign_in_unless_told_otherwise():
    from core.config import Settings

    for user, login, expect in [("alex", "shared", True), ("", "shared", True),
                                ("alex", "board", False), ("", "board", True)]:
        assert acp.uses_machine_login(Settings(user=user, agent_login=login)) is expect
    assert Settings().agent_login == "shared"


def test_the_model_each_engine_runs_is_read_from_its_session():
    claude = {"configOptions": [{"id": "model", "category": "model", "currentValue": "default",
                                 "options": [{"value": "default", "name": "Default",
                                              "description": "Opus 5.6"},
                                             {"value": "sonnet", "name": "Sonnet 5.6"}]}]}
    assert acp.model_of(claude) == {"id": "default", "name": "Opus 5.6"}
    codex = {"configOptions": [{"id": "model", "currentValue": "gpt-6.3-astra", "options": []}],
             "models": {"currentModelId": "gpt-6.3-astra[medium]", "availableModels": [
                 {"modelId": "gpt-6.3-astra[medium]", "name": "6.3 Astra (medium)"}]}}
    assert acp.model_of(codex) == {"id": "gpt-6.3-astra[medium]", "name": "6.3 Astra (medium)"}
    assert acp.model_of({}) == {}


def test_each_step_records_the_engine_and_model_that_answered(fake_agent, monkeypatch):
    from core import flags

    store = {}
    monkeypatch.setattr(flags, "get_flag", lambda name, default="": store.get(name, default))
    monkeypatch.setattr(flags, "set_flag", lambda name, value: store.__setitem__(name, value))
    monkeypatch.setattr(acp_llm, "_REFUSED", {})
    acp_llm.install()
    litellm.completion(model="acp/claude/tailor", messages=[{"role": "user", "content": "x"}])
    litellm.completion(model="acp/codex/scorer", messages=[{"role": "user", "content": "x"}])
    usage = json.loads(store["engine_usage"])
    assert usage["tailor"]["engine"] == "claude" and usage["scorer"]["engine"] == "codex"
    assert set(usage) == {"tailor", "scorer"}
    assert acp_llm._step_of("acp/claude/tailor") == "tailor"
    assert acp_llm._step_of("claude") == "general"
