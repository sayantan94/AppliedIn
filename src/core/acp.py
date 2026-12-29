"""The board's AI engine, reached over ACP (the Agent Client Protocol).

Every model call the pipeline makes (scoring, tailoring, the critic, relevance,
written answers, résumé import, the crawler) goes to a coding agent signed in on
this machine: Claude Code or Codex, each behind its published ACP adapter. There
is no API-key path.

ONE ONGOING SESSION PER USER. Each user's board runs its own agent process and
keeps a single session per engine that every task on that board continues, so
the agent remembers that user's earlier jobs and answers. The session id is
saved in the board's own directory and resumed after a restart; turns take
their place one at a time. Boards never share a process, a session, or a
working directory:

  <local_dir>/agents/work/                 the board's working directory
  <local_dir>/agents/<engine>-session.json the board's session, resumed on start
  <local_dir>/agents/{claude,codex}/       a sign-in of the board's own, only
                                           with APPLIEDIN_AGENT_LOGIN=board

By default every board signs in with the Claude Code and Codex already signed in
on this machine. Sessions load none of the account's settings, hooks, MCP
servers or plugins, and nothing here writes into ``~/.claude`` or ``~/.codex``
config. The agent process gets an environment built from an allowlist (no API
keys, no paths to other boards), and its own tools are switched off in its
config and refused again here at every permission request. The agent is a
model, not a worker with a shell.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .logging import get_logger

log = get_logger(__name__)

PROTOCOL_VERSION = 1
# One answer may be a whole tailored résumé; a tailor turn on a busy
# subscription has taken minutes.
PROMPT_TIMEOUT_S = 600
START_TIMEOUT_S = 120


@dataclass(frozen=True)
class Engine:
    name: str          # claude | codex
    label: str         # shown to people
    package: str       # the ACP adapter on npm, pinned
    home_var: str      # the env var that points the CLI at a config directory
    cli: str           # the CLI that signs in


ENGINES: dict[str, Engine] = {
    "claude": Engine("claude", "Claude", "@agentclientprotocol/claude-agent-acp@0.120.1",
                     "CLAUDE_CONFIG_DIR", "claude"),
    "codex": Engine("codex", "Codex", "@agentclientprotocol/codex-acp@2.18.0",
                    "CODEX_HOME", "codex"),
}

# What the agent process may inherit. Everything else (API keys, tokens, the
# board's own APPLIEDIN_* settings, other boards' paths) stays out.
_ENV_ALLOW = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE",
              "TMPDIR", "TERM", "NVM_DIR", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE",
              "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy")

# Claude Code: every built-in tool denied, nothing remembered between sessions.
_CLAUDE_SETTINGS = {
    "permissions": {
        "deny": ["Bash", "Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "Glob",
                 "Grep", "LS", "WebFetch", "WebSearch", "Task", "Agent", "TodoWrite",
                 "BashOutput", "KillShell", "Skill", "SlashCommand"],
        "defaultMode": "default",
    },
    "autoMemoryEnabled": False,
    "includeCoAuthoredBy": False,
    "cleanupPeriodDays": 1,
}

# Codex: no shell, no code runner, no apps, browser, image tools or web search,
# and a read-only sandbox that asks before any write (and every ask is refused).
# Written to the board's config.toml and passed again as CODEX_CONFIG, which the
# adapter merges over whatever config it finds, so the lockdown holds either way.
_CODEX_CONFIG = {
    "sandbox_mode": "read-only",
    "approval_policy": "on-request",
    "web_search": "disabled",
    "mcp_servers": {},
    "features": {"shell_tool": False, "unified_exec": False, "code_mode_host": False,
                 "apps": False, "browser_use": False, "computer_use": False,
                 "goals": False, "image_generation": False, "multi_agent": False,
                 "auth_elicitation": False},
}


def _toml(cfg: dict) -> str:
    def val(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        return json.dumps(v)
    top = [f"{k} = {val(v)}" for k, v in cfg.items() if not isinstance(v, dict)]
    tables = [f"\n[{k}]\n" + "\n".join(f"{a} = {val(b)}" for a, b in v.items())
              for k, v in cfg.items() if isinstance(v, dict) and v]
    return ("# Written by AppliedIn on every start. This board's Codex answers in "
            "text; it runs nothing.\n" + "\n".join(top) + "\n" + "\n".join(tables) + "\n")


class NotSignedIn(RuntimeError):
    """The board's agent has no login. The owner signs in once per board."""


class EngineUnavailable(RuntimeError):
    """The adapter could not be started (no Node, no network for the first install)."""


# ---------------------------------------------------------------------------
# Where a board's agents live


def agents_dir() -> Path:
    from .config import get_settings

    return (Path(get_settings().local_dir) / "agents").resolve()


def personal() -> bool:
    """True when this board answers with the Claude Code and Codex already
    signed in on this machine, which is every board unless
    APPLIEDIN_AGENT_LOGIN=board gives named boards a sign-in of their own.

    Sharing the sign-in shares nothing else: each board has its own agent
    process and its own ongoing session in its own directory, loading none of
    the account's settings, hooks, MCP servers or plugins. One board's résumé or
    jobs never reach another board's agent."""
    from .config import get_settings

    return uses_machine_login(get_settings())


def uses_machine_login(s: Any) -> bool:
    if (getattr(s, "agent_login", "") or "").strip().lower() != "board":
        return True
    return not (getattr(s, "user", "") or "").strip()


def home(engine: str) -> Path | None:
    """The board's own config directory for `engine`, or None on the primary
    board, which uses the CLI's default (the owner's own sign-in)."""
    return None if personal() else agents_dir() / engine


def workdir() -> Path:
    return agents_dir() / "work"


def prepare(engine: str) -> Path | None:
    """Create the working directory and, on a named board, its own config
    directory with the locked-down config. Idempotent; the config is rewritten
    each time so an edit cannot loosen it. Never writes into the owner's
    ``~/.claude`` or ``~/.codex``: the primary board's lockdown travels with each
    session instead (`_session_meta`, CODEX_CONFIG)."""
    workdir().mkdir(parents=True, exist_ok=True)
    locked = json.dumps(_CLAUDE_SETTINGS, indent=2) + "\n"
    if engine == "claude":
        (workdir() / ".claude").mkdir(exist_ok=True)
        (workdir() / ".claude" / "settings.json").write_text(locked)
    h = home(engine)
    if h is None:
        return None
    h.mkdir(parents=True, exist_ok=True)
    if engine == "claude":
        (h / "settings.json").write_text(locked)
    elif engine == "codex":
        (h / "config.toml").write_text(_toml(_CODEX_CONFIG))
    return h


def _codex_overrides() -> dict:
    """The Codex lockdown, plus every MCP server and plugin the config in use
    declares switched off. On the primary board that is the owner's own
    ``~/.codex/config.toml``, read and left exactly as it is."""
    cfg = json.loads(json.dumps(_CODEX_CONFIG))
    h = home("codex")
    # The adapter's environment never carries CODEX_HOME through, so the primary
    # board's Codex reads the default ~/.codex.
    path = (h if h is not None else Path.home() / ".codex") / "config.toml"
    try:
        import tomllib

        declared = tomllib.loads(path.read_text())
    except (OSError, ValueError):
        declared = {}
    cfg["mcp_servers"] = {name: {"enabled": False}
                          for name in (declared.get("mcp_servers") or {})}
    cfg["plugins"] = {name: {"enabled": False} for name in (declared.get("plugins") or {})}
    cfg["notify"] = []
    return cfg


def _base_env(engine: str) -> dict[str, str]:
    """An allowlist of the environment plus the board's own config directory."""
    env = {k: v for k, v in os.environ.items() if k in _ENV_ALLOW}
    h = home(engine)
    if h is not None:
        env[ENGINES[engine].home_var] = str(h)
    return env


def agent_env(engine: str) -> dict[str, str]:
    """The adapter's whole environment."""
    env = _base_env(engine)
    if engine == "claude":
        # The account's claude.ai connectors (mail, drive, calendars) are the
        # person's, not the pipeline's: a job description must never be able to
        # reach them.
        env["ENABLE_CLAUDEAI_MCP_SERVERS"] = "false"
        env["DISABLE_TELEMETRY"] = "1"
        env["DISABLE_AUTOUPDATER"] = "1"
    if engine == "codex":
        env["INITIAL_AGENT_MODE"] = "read-only"
        env["NO_BROWSER"] = "1"
        env["CODEX_CONFIG"] = json.dumps(_codex_overrides())
    return env


def _adapter_cmd(engine: str) -> list[str]:
    override = os.environ.get(f"APPLIEDIN_ACP_{engine.upper()}_CMD", "").strip()
    if override:
        return override.split()
    npx = shutil.which("npx")
    if not npx:
        raise EngineUnavailable("Node.js is not installed (npx not found). Install Node 20+.")
    return [npx, "-y", ENGINES[engine].package]


# ---------------------------------------------------------------------------
# Sign-in, per board


def status(engine: str) -> dict:
    """Whether this board's `engine` is signed in. Cheap: runs the CLI's own
    status command against the board's config directory."""
    spec = ENGINES[engine]
    prepare(engine)
    out = {"engine": engine, "label": spec.label, "installed": bool(shutil.which(spec.cli)),
           "signed_in": False, "account": "", "own_login": personal()}
    if not out["installed"]:
        return out
    env = _base_env(engine)
    try:
        if engine == "claude":
            r = subprocess.run([spec.cli, "--setting-sources", "", "auth", "status", "--json"],
                               env=env, capture_output=True, text=True, timeout=20)
            data = json.loads(r.stdout or "{}")
            out["signed_in"] = bool(data.get("loggedIn"))
            if out["signed_in"]:
                out["account"] = str(data.get("email") or data.get("authMethod") or "")
        else:
            r = subprocess.run([spec.cli, "login", "status"], env=env,
                               capture_output=True, text=True, timeout=20)
            text = (r.stdout + r.stderr).strip()
            out["signed_in"] = r.returncode == 0 and "not logged in" not in text.lower()
            out["account"] = text.splitlines()[0] if out["signed_in"] and text else ""
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        out["error"] = str(exc)
    if out["signed_in"]:
        from . import acp_llm

        acp_llm._REFUSED.pop(engine, None)
    return out


def login_cmd(engine: str) -> list[str]:
    spec = ENGINES[engine]
    return [spec.cli, "auth", "login"] if engine == "claude" else [spec.cli, "login"]


def start_login(engine: str) -> subprocess.Popen:
    """Start the CLI's browser sign-in for this board. It opens the sign-in page
    on this machine and finishes on its own; the caller polls `status`."""
    prepare(engine)
    log_path = agents_dir() / f"{engine}-login.log"
    fh = log_path.open("w")
    return subprocess.Popen(login_cmd(engine), env=_base_env(engine), cwd=str(workdir()),
                            stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                            start_new_session=True)


class OwnLogin(RuntimeError):
    """The primary board uses the owner's own sign-in; it is not the board's to end."""


def logout(engine: str) -> None:
    spec = ENGINES[engine]
    if personal():
        raise OwnLogin(f"This board uses your own {spec.label} sign-in. Sign out in "
                       f"{spec.label} itself if you mean to.")
    cmd = [spec.cli, "auth", "logout"] if engine == "claude" else [spec.cli, "logout"]
    subprocess.run(cmd, env=_base_env(engine), capture_output=True, timeout=30)
    close_all()


# ---------------------------------------------------------------------------
# The ACP connection


class _Conn:
    """One adapter process and its JSON-RPC stream, on its own event loop."""

    def __init__(self, engine: str, loop: asyncio.AbstractEventLoop):
        self.engine = engine
        self.loop = loop
        self.proc: asyncio.subprocess.Process | None = None
        self.next_id = 0
        self.pending: dict[int, asyncio.Future] = {}
        self.chunks: dict[str, list[str]] = {}
        # ONE ongoing session per board and engine: every task continues it, so
        # the agent remembers this user's earlier work. One prompt at a time.
        self.turn = asyncio.Lock()
        self.sid: str | None = None
        self.sent: list[str] = []    # fingerprints of the task already in context
        self.compacted = False       # the agent summarised its context since
        self.ready = False
        self.stderr_tail: list[str] = []
        self.model: dict = {}   # what the agent said it runs: {"id", "name"}

    async def start(self) -> None:
        prepare(self.engine)
        cmd = _adapter_cmd(self.engine)
        self.proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=agent_env(self.engine), cwd=str(workdir()),
            limit=64 * 1024 * 1024)
        self.loop.create_task(self._read())
        self.loop.create_task(self._drain_stderr())
        res = await asyncio.wait_for(self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False},
                                   "terminal": False},
            "clientInfo": {"name": "appliedin", "version": "1"},
        }), START_TIMEOUT_S)
        self.agent_info = res
        self.ready = True

    def alive(self) -> bool:
        return bool(self.proc and self.proc.returncode is None and self.ready)

    async def _drain_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        while line := await self.proc.stderr.readline():
            self.stderr_tail = (self.stderr_tail + [line.decode(errors="replace").rstrip()])[-20:]

    async def _send(self, msg: dict) -> None:
        assert self.proc and self.proc.stdin
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        await self.proc.stdin.drain()

    async def request(self, method: str, params: dict) -> Any:
        self.next_id += 1
        rid = self.next_id
        fut = self.loop.create_future()
        self.pending[rid] = fut
        await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        return await fut

    async def _read(self) -> None:
        assert self.proc and self.proc.stdout
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                break
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "method" in msg and "id" in msg:          # the agent asks the client
                await self._answer(msg)
            elif "method" in msg:                         # a notification
                self._notify(msg)
            elif msg.get("id") in self.pending:           # a reply to us
                fut = self.pending.pop(msg["id"])
                if fut.done():
                    continue
                if "error" in msg:
                    fut.set_exception(_rpc_error(self.engine, msg["error"]))
                else:
                    fut.set_result(msg.get("result"))
        err = EngineUnavailable(f"{ENGINES[self.engine].label} agent exited: "
                                + " | ".join(self.stderr_tail[-3:]))
        for fut in self.pending.values():
            if not fut.done():
                fut.set_exception(err)
        self.pending.clear()
        self.ready = False

    def _notify(self, msg: dict) -> None:
        if msg.get("method") != "session/update":
            return
        p = msg.get("params") or {}
        upd = p.get("update") or {}
        if upd.get("sessionUpdate") != "agent_message_chunk":
            # A compaction summarises what the session held: the next turn must
            # carry its task in full again rather than only what is new.
            if p.get("sessionId") == self.sid and "compact" in json.dumps(upd).lower():
                self.compacted = True
            return
        content = upd.get("content") or {}
        if content.get("type") == "text" and p.get("sessionId") in self.chunks:
            self.chunks[p["sessionId"]].append(content.get("text") or "")

    async def _answer(self, msg: dict) -> None:
        """Requests from the agent. Every permission is refused and nothing on
        disk or in a terminal is offered: the agent only ever answers in text."""
        method, rid = msg["method"], msg["id"]
        if method == "session/request_permission":
            opts = (msg.get("params") or {}).get("options") or []
            reject = next((o for o in opts if str(o.get("kind", "")).startswith("reject")), None)
            outcome = ({"outcome": "selected", "optionId": reject["optionId"]} if reject
                       else {"outcome": "cancelled"})
            log.warning("%s agent asked to use a tool; refused (%s)", self.engine,
                        ((msg.get("params") or {}).get("toolCall") or {}).get("title", "?"))
            await self._send({"jsonrpc": "2.0", "id": rid, "result": {"outcome": outcome}})
            return
        await self._send({"jsonrpc": "2.0", "id": rid,
                          "error": {"code": -32601, "message": f"{method} is not offered"}})

    async def _session(self) -> str:
        """This board's ongoing session: resumed from disk after a restart when
        the agent supports it, else a new one (whose id is then saved)."""
        if self.sid:
            return self.sid
        caps = (getattr(self, "agent_info", None) or {}).get("agentCapabilities") or {}
        saved = _saved_session(self.engine)
        params = {"cwd": str(workdir()), "mcpServers": [], **_session_meta(self.engine)}
        if saved:
            for method, ok in (("session/resume", (caps.get("sessionCapabilities") or {})
                                .get("resume") is not None),
                               ("session/load", bool(caps.get("loadSession")))):
                if not ok:
                    continue
                try:
                    res = await asyncio.wait_for(
                        self.request(method, {"sessionId": saved, **params}), START_TIMEOUT_S)
                    self.sid = saved
                    self.model = model_of(res or {}) or self.model
                    log.info("%s: resumed this board's session %s", self.engine, saved)
                    return saved
                except (NotSignedIn, TimeoutError):
                    raise
                except Exception as exc:  # gone or unsupported: start a new one
                    log.info("%s: could not resume session %s (%s)", self.engine, saved, exc)
        sess = await asyncio.wait_for(self.request("session/new", params), START_TIMEOUT_S)
        self.sid = sess["sessionId"]
        self.model = model_of(sess) or self.model
        self.sent = []
        _save_session(self.engine, self.sid)
        return self.sid

    async def describe(self) -> dict:
        """Open (or resume) the session without prompting, to learn the model."""
        async with self.turn:
            await self._session()
        return dict(self.model)

    async def ask(self, build: Any) -> str:
        """One turn in this board's ongoing session. `build(sent, fresh)` returns
        (blocks, fingerprints): it sees what the session already holds of the
        current task, so a continuing task sends only what is new."""
        async with self.turn:
            sid = await self._session()
            blocks, fps = build(list(self.sent), self.compacted)
            self.compacted = False
            self.chunks[sid] = []
            try:
                res = await asyncio.wait_for(self.request("session/prompt", {
                    "sessionId": sid, "prompt": blocks}), PROMPT_TIMEOUT_S)
                text = "".join(self.chunks[sid])
                stop = (res or {}).get("stopReason", "")
                if stop == "refusal":
                    raise RuntimeError(f"{ENGINES[self.engine].label} refused the request")
                if not text.strip() and stop not in ("end_turn", ""):
                    raise RuntimeError(f"{ENGINES[self.engine].label} stopped: {stop}")
                self.sent = fps
                return text
            except TimeoutError:
                self.sent = []
                await self._send({"jsonrpc": "2.0", "method": "session/cancel",
                                  "params": {"sessionId": sid}})
                raise TimeoutError(f"{ENGINES[self.engine].label} took over "
                                   f"{PROMPT_TIMEOUT_S}s to answer") from None
            except NotSignedIn:
                raise
            except Exception as exc:
                self.sent = []
                if "session" in str(exc).lower() and "not found" in str(exc).lower():
                    self.sid = None        # the agent lost it: the next turn opens one
                    _save_session(self.engine, "")
                raise
            finally:
                self.chunks.pop(sid, None)

    async def close(self) -> None:
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except TimeoutError:
                self.proc.kill()


def model_of(session: dict) -> dict:
    """The model a new session runs, as the adapter reports it: the `model`
    config option (Claude: "default" described as e.g. "Opus 5.6"), refined by
    Codex's `models.currentModelId`, which also carries the reasoning effort."""
    out: dict = {}
    for opt in session.get("configOptions") or []:
        if opt.get("id") != "model" and opt.get("category") != "model":
            continue
        cur = str(opt.get("currentValue") or "")
        chosen = next((o for o in opt.get("options") or [] if o.get("value") == cur), {})
        name = str(chosen.get("name") or cur)
        if cur == "default" and chosen.get("description"):
            name = str(chosen["description"])
        out = {"id": cur, "name": name}
        break
    models = session.get("models") or {}
    cur = models.get("currentModelId")
    if cur:
        named = next((m for m in models.get("availableModels") or []
                      if m.get("modelId") == cur), {})
        out = {"id": str(cur), "name": str(named.get("name") or cur)}
    return out


def model_info(engine: str) -> dict:
    """The model this board's `engine` last reported, or {} before any call."""
    c = _conns.get(engine)
    return dict(c.model) if c else {}


def _session_meta(engine: str) -> dict:
    """Per-engine session options. Claude's adapter hands `_meta.claudeCode.options`
    to the Agent SDK: an empty tool list leaves the model with no tools at all,
    which is stronger than any deny list."""
    if engine == "claude":
        return {"_meta": {"claudeCode": {"options": {
            "tools": [], "promptSuggestions": False,
            # None of the account's own settings, hooks or MCP servers. The
            # session itself IS kept (persistSession), so the board's agent can
            # resume it after a restart; it is filed under the board's own
            # working directory, apart from every other board's.
            "settingSources": [], "strictMcpConfig": True, "persistSession": True}}}}
    # Codex: a normal (saved) thread, so it can be resumed, under the board's cwd.
    return {}


def _session_file(engine: str) -> Path:
    return agents_dir() / f"{engine}-session.json"


def _saved_session(engine: str) -> str:
    try:
        return str(json.loads(_session_file(engine).read_text()).get("id") or "")
    except (OSError, ValueError):
        return ""


def _save_session(engine: str, sid: str) -> None:
    try:
        f = _session_file(engine)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"id": sid}) + "\n")
    except OSError:
        log.warning("could not save the %s session id", engine)


def session_state() -> dict:
    """This board's ongoing session per engine: its id, and if one is open."""
    out = {}
    for name in ENGINES:
        c = _conns.get(name)
        out[name] = {"id": (c.sid if c and c.sid else _saved_session(name)) or "",
                     "open": bool(c and c.sid and c.alive())}
    return out


def forget_session(engine: str) -> None:
    """Start this board's next turn in a new session (the agent forgets)."""
    _save_session(engine, "")
    c = _conns.get(engine)
    if c is not None:
        c.sid, c.sent = None, []


def _rpc_error(engine: str, err: dict) -> Exception:
    text = f"{err.get('message', '')} {json.dumps(err.get('data') or '')}".lower()
    if err.get("code") == -32000 or "auth" in text or "login" in text or "sign in" in text:
        return NotSignedIn(f"{ENGINES[engine].label} is not signed in for this board. "
                           "Sign in under Settings → AI engine.")
    return RuntimeError(f"{ENGINES[engine].label}: {err.get('message', 'error')}")


# One background loop per process serves every caller, sync or async.
_loop: asyncio.AbstractEventLoop | None = None
_conns: dict[str, _Conn] = {}
_lock = threading.Lock()


def _get_loop() -> asyncio.AbstractEventLoop:
    global _loop
    with _lock:
        if _loop is None or _loop.is_closed():
            _loop = asyncio.new_event_loop()
            threading.Thread(target=_loop.run_forever, daemon=True, name="acp").start()
        return _loop


async def _conn(engine: str) -> _Conn:
    c = _conns.get(engine)
    if c is None or not c.alive():
        if c is not None:
            await c.close()
        c = _Conn(engine, asyncio.get_running_loop())
        _conns[engine] = c
        try:
            await c.start()
        except Exception:
            _conns.pop(engine, None)
            await c.close()
            raise
    return c


def _builder(prompt: Any) -> Any:
    """A plain prompt (text or blocks) is a turn of its own, not part of a task."""
    if callable(prompt):
        return prompt
    blocks = [{"type": "text", "text": prompt}] if isinstance(prompt, str) else prompt
    return lambda sent, fresh: (blocks, [])


async def _ask(engine: str, build: Any) -> str:
    c = await _conn(engine)
    return await c.ask(build)


def ask(engine: str, prompt: Any) -> str:
    """A turn in this board's ongoing `engine` session; returns its reply.
    `prompt` is text, ACP blocks, or a builder (see _Conn.ask)."""
    if engine not in ENGINES:
        raise ValueError(f"unknown engine {engine!r}")
    fut = asyncio.run_coroutine_threadsafe(_ask(engine, _builder(prompt)), _get_loop())
    return fut.result()


async def aask(engine: str, prompt: Any) -> str:
    fut = asyncio.run_coroutine_threadsafe(_ask(engine, _builder(prompt)), _get_loop())
    return await asyncio.wrap_future(fut)


async def _describe(engine: str) -> dict:
    c = await _conn(engine)
    return await c.describe()


def describe(engine: str, timeout: float = 60) -> dict:
    """The model this board's `engine` session runs, opening the session if
    needed (no prompt is sent)."""
    fut = asyncio.run_coroutine_threadsafe(_describe(engine), _get_loop())
    return fut.result(timeout)


def close_all() -> None:
    if _loop is None:
        return
    for c in list(_conns.values()):
        asyncio.run_coroutine_threadsafe(c.close(), _loop)
    _conns.clear()
