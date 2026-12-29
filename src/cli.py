"""AppliedIn CLI — the one entrypoint, both modes.

    APPLIEDIN_MODE=local  appliedin start   # Mac (AI: Claude Code or Codex over ACP)
    APPLIEDIN_MODE=cloud                          (EventBridge + SQS drive it)

Daemon lifecycle (local):
    start [--user NAME] [--no-discover] [--fresh]
               Launch the daemon in the background (scheduled discovery + queue
               workers + dashboard). --no-discover turns the crawler off.
    stop       Stop the running daemon.
    status     Is the daemon up? + the pipeline board (what's in each state).
    logs       Tail the background daemon's log (Ctrl-C to stop following).

One instance per person (--user):
    Each user is a SEPARATE instance: their own directory (board, answer bank,
    résumé, preferences, watchlist, logins, their own .env) and their own Redis
    database, so one user's instance cannot see or dispatch another's
    applications. Several can run at once. The user is the instance's identity,
    so every command takes it:

        appliedin user add alex --resume ~/alex.tex --github https://github.com/alex
        appliedin start  --user alex
        appliedin status --user alex
        appliedin stop   --user alex
        appliedin users                      # who exists, and who is running
        appliedin user default alex          # who a bare command means

    A board from before users existed is adopted, not moved:

        appliedin user add alex --adopt-port 8788

    --fresh empties that user's instance first. It refuses to wipe the original
    unnamed board (`.local`), which holds the real history.

    --port still works for boards that have not been adopted by a user.

One-shot commands:
    discover   Find new jobs across the watchlist and enqueue them.
    work       Drain the queue and run the pipeline for each job.
    run        discover, then work.
    resume     Answer a gated job:  appliedin resume <pk> "<answer>"

Portal sign-ins (Apple, Google, Workday and other 2FA walls) need no command:
applies run in your OWN Chrome, so signing in there once in the ordinary way is
all it takes. There used to be an `appliedin login` for exactly this, back when
applies ran in a separate Playwright browser with its own cookie jar. That
browser is gone, and the command outlived it by calling a function deleted with
it, so every invocation raised NameError.

Cloud uses the same code: discovery runs as a Lambda (cron), and the queue is
consumed by an SQS event source calling agent.run.handler — no CLI loop needed.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
from pathlib import Path

from core.config import TREG_ENV_TOKEN, get_settings
from core.logging import get_logger
from core.models import Status
from core.stores import make_stores

log = get_logger(__name__)


from core import users  # noqa: E402
from core.users import DEFAULT_PORT  # noqa: E402


def _select(user: str | None = None, port: int | None = None) -> users.User | None:
    """Which instance a command is about. None means "whatever .env says".

    In order: the user named on the command line; a port named on the command
    line (the user who owns it, or the unnamed board that port has always
    meant); APPLIEDIN_USER; the registry's default user.
    """
    if user:
        found = users.get(users.slug(user))
        if found is None:
            raise users.UserError(
                f"There is no user called {user!r}. Add them with "
                f"`appliedin user add {user}`, or see `appliedin users`.")
        return found
    if port is not None:
        return users.by_port(port) or users.legacy(port)
    named = (os.environ.get("APPLIEDIN_USER") or users.default_name()).strip()
    return users.get(named) if named else None


def _apply_instance(who: users.User | None, *, fresh: bool = False) -> dict:
    """Point this process at one user's instance. Returns what it decided.

    Called before anything reads settings, and it clears the settings cache so a
    value read earlier cannot outlive the switch.
    """
    out: dict = {}
    if who is not None:
        # Set UNCONDITIONALLY. An earlier version deferred to an existing
        # APPLIEDIN_LOCAL_DIR "so an explicit value wins" — but .env already sets
        # one, so the isolation silently did nothing while --fresh went on to
        # delete what it believed was a scratch directory. It was the real one.
        # The user IS the instance; nothing inherited may redirect it.
        os.environ["APPLIEDIN_USER"] = who.name
        os.environ["APPLIEDIN_WEB_PORT"] = str(who.port)
        os.environ["APPLIEDIN_LOCAL_DIR"] = who.local_dir
        os.environ["APPLIEDIN_REDIS_URL"] = who.redis_url
        # A named user's board is reached through the one address, under their
        # name. An unnamed board from before users has no such path.
        if who.name:
            os.environ["APPLIEDIN_BASE_PATH"] = users.base_path(who)
        else:
            os.environ.pop("APPLIEDIN_BASE_PATH", None)
        out["user"] = who.name or "(unnamed)"
    # After the directory is settled and before anything reads a setting: this
    # instance's own .env (if it has one) wins over the shared one.
    from core.config import load_instance_env

    if (own := load_instance_env()):
        out["instance_env"] = own
    get_settings.cache_clear()
    out["port"] = int(os.environ.get("APPLIEDIN_WEB_PORT") or DEFAULT_PORT)
    out["local_dir"] = get_settings().local_dir
    out["redis"] = get_settings().redis_url
    if fresh:
        out["wiped"] = _wipe_instance(who)
    return out


# What in an instance's directory is the person rather than their history.
_PROFILE = frozenset({"resume", "config", ".env"})


def _wipe_instance(who: users.User | None = None) -> dict:
    """Empty this instance's state so it starts with no history at all.

    Refuses to touch the original unnamed board: `--fresh` there would delete the
    real board, the answer bank and every tailored résumé, and no flag should be
    one keystroke away from that.
    """
    import shutil

    if who is None:
        return {"refused": "--fresh needs to know whose instance to empty: give it "
                           "a --user (or the --port of an unadopted board)"}
    # Checked before anything is deleted. `start --fresh` on an instance that
    # was already up used to wipe its directory and flush its Redis database
    # underneath the running daemon, and only then report "already running".
    if (pid := (_running_pid() or _port_pid())) is not None:
        return {"refused": f"this instance is running (pid {pid}); "
                           "stop it before starting it fresh"}
    s = get_settings()
    done: dict = {"local_dir": s.local_dir, "redis": s.redis_url}
    local = Path(s.local_dir)

    # The name has to prove it is this instance's own directory before anything
    # is deleted. Deriving the path and trusting it is what destroyed a real
    # `.local`: every check upstream passed, the path was simply wrong. A delete
    # gets its own check, at the point of deletion: the directory the settings
    # resolved to must be the one this user is registered with, and it must be a
    # `.local-…` directory, never `.local` itself.
    expected = Path(who.local_dir).name
    if local.name != expected or not expected.startswith(".local-"):
        return {"refused": f"expected this instance's directory to be "
                           f"{who.local_dir!r} (a `.local-…` directory), but it "
                           f"resolved to {str(local)!r}. Nothing was deleted.",
                "local_dir": str(local)}
    if s.redis_url.rstrip("/").endswith("/0"):
        return {"refused": "this instance resolved to Redis db 0, which is the "
                           "original board. Nothing was deleted.",
                "redis": s.redis_url}
    # History goes; the person stays. Their résumé, preferences, companies and
    # own settings are what makes this instance theirs, and "start with no
    # history" must not mean "upload your résumé again".
    local.mkdir(parents=True, exist_ok=True)
    kept = []
    for entry in local.iterdir():
        if entry.name in _PROFILE:
            kept.append(entry.name)
        elif entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    done["removed"] = str(local)
    done["kept"] = sorted(kept)
    try:
        import redis

        redis.Redis.from_url(s.redis_url).flushdb()
        done["flushed"] = True
    except Exception as exc:  # noqa: BLE001 — a missing Redis is not a reason to stop
        done["flushed"] = False
        done["redis_error"] = str(exc)
    return done


def _dashboard() -> str:
    # A named user's board is opened through the one address, under their name.
    who = users.get(os.environ.get("APPLIEDIN_USER") or "")
    if who is not None:
        return users.dashboard_url(who)
    return f"http://127.0.0.1:{os.environ.get('APPLIEDIN_WEB_PORT', '8787')}"


# ── the gateway: the one address everything is opened at ────────────────────
# Its pid and log live in a directory of its own, beside the users' (and
# ignored by Git the same way). It holds no application data.
_GATEWAY_DIR = Path(".local-gateway")


def _gateway_home() -> str:
    return f"http://127.0.0.1:{users.gateway_port()}/"


def _listening_pid(port: int) -> int | None:
    import subprocess

    try:
        out = subprocess.run(  # noqa: S603,S607
            ["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"],
            capture_output=True, text=True, timeout=5).stdout.strip()
        return int(out.splitlines()[0]) if out else None
    except Exception:  # noqa: BLE001
        return None


def _gateway_pid() -> int | None:
    try:
        pid = int((_GATEWAY_DIR / "gateway.pid").read_text().strip())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def start_gateway() -> dict:
    """Make sure the one address is being served. Safe to call every time."""
    import subprocess
    import sys

    from core.config import shared_env

    if (pid := _gateway_pid()) is not None:
        return {"status": "already running", "pid": pid, "open": _gateway_home()}
    port = users.gateway_port()
    if (other := _listening_pid(port)) is not None:
        # Something else holds the port: most likely the original board from
        # before users, started by an older version. It is not ours to kill.
        return {"status": "port in use", "pid": other, "port": port,
                "error": f"Port {port} is held by another process (pid {other}). If it is "
                         f"an older AppliedIn board, stop it with "
                         f"`appliedin stop --port {port}` and start again."}
    _GATEWAY_DIR.mkdir(exist_ok=True)
    # No instance in its environment: it serves everyone and is nobody's board.
    env = {**shared_env(), "APPLIEDIN_GATEWAY_PORT": str(port)}
    with open(_GATEWAY_DIR / "gateway.log", "a") as fh:
        proc = subprocess.Popen(  # noqa: S603 - our own module
            [sys.executable, "-m", "gateway"], stdout=fh, stderr=subprocess.STDOUT,
            start_new_session=True, env=env)
    (_GATEWAY_DIR / "gateway.pid").write_text(str(proc.pid))
    return {"status": "started", "pid": proc.pid, "open": _gateway_home()}


def stop_gateway() -> dict:
    pid = _gateway_pid()
    if pid is None:
        return {"status": "not running"}
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    (_GATEWAY_DIR / "gateway.pid").unlink(missing_ok=True)
    return {"status": "stopped", "pid": pid}


def stop_everything() -> dict:
    """A bare `appliedin stop`: every user's board, then the address itself."""
    stopped = []
    for u in users.all_users():
        if users.is_running(u):
            try:
                users.stop(u)
                stopped.append(u.name)
            except users.UserError as exc:
                stopped.append(f"{u.name}: {exc}")
    return {"status": "stopped", "users": stopped, "gateway": stop_gateway()}


def _pid_file() -> Path:
    return Path(get_settings().local_dir) / "daemon.pid"


def _log_file() -> Path:
    return Path(get_settings().local_dir) / "daemon.log"


def logs() -> None:
    """Follow the background daemon's log (like tail -f). Ctrl-C to stop."""
    import subprocess

    logfile = _log_file()
    if not logfile.exists():
        print(f"no daemon log yet at {logfile} — run `appliedin start` first")
        return
    running = _running_pid()
    print(f"# tailing {logfile} (daemon "
          f"{'running, pid ' + str(running) if running else 'NOT running'}) — Ctrl-C to stop\n")
    try:
        subprocess.run(["tail", "-n", "200", "-f", str(logfile)])  # noqa: S603,S607
    except KeyboardInterrupt:
        pass


def _running_pid() -> int | None:
    """The live daemon PID, or None. Clears a stale pid file."""
    f = _pid_file()
    if not f.exists():
        return None
    try:
        pid = int(f.read_text().strip())
        os.kill(pid, 0)  # signal 0 → just check the process exists
        return pid
    except (ValueError, OSError):
        f.unlink(missing_ok=True)
        return None


def _port_pid() -> int | None:
    """PID of whatever is serving the web port — catches a daemon that isn't in
    the pid file (e.g. one launched by hand or orphaned from a past session)."""
    import subprocess

    port = os.environ.get("APPLIEDIN_WEB_PORT", "8787")
    try:
        out = subprocess.run(  # noqa: S603,S607
            ["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        return int(out.splitlines()[0]) if out else None
    except Exception:
        return None


def _live_pid() -> int | None:
    """A running daemon by pid file OR by port (adopts an untracked one)."""
    pid = _running_pid() or _port_pid()
    if pid is not None:
        _pid_file().write_text(str(pid))
    return pid


def start(no_discover: bool = False) -> dict:
    """Launch the daemon detached, in the background. With no_discover=True the
    crawler/discovery is off — just the dashboard + queue worker (handy for
    testing the approval workflow without the crawler churning)."""
    from discovery.career_ops_setup import ensure_checkout

    # Instance selection and --fresh have already run. Repair this instance even
    # if its daemon is already running, without touching another port's data.
    try:
        ensure_checkout(Path(get_settings().local_dir))
    except Exception as exc:
        return {"status": "setup failed", "error": f"Career Ops: {exc}",
                "dashboard": _dashboard()}
    if (pid := _live_pid()) is not None:
        return {"status": "already running", "pid": pid, "dashboard": _dashboard(),
                "hint": "use `appliedin stop` first to restart"}

    import subprocess
    import sys

    local = Path(get_settings().local_dir)
    local.mkdir(parents=True, exist_ok=True)
    logfile = local / "daemon.log"
    env = {**os.environ, "APPLIEDIN_MODE": os.environ.get("APPLIEDIN_MODE", "local")}
    # Only an explicitly exported Treg key should override the live .env in the child.
    if TREG_ENV_TOKEN is None:
        env.pop("TREG_TOKEN", None)
    if no_discover:
        env["APPLIEDIN_DISCOVERY"] = "off"
    with open(logfile, "a") as fh:
        proc = subprocess.Popen(  # noqa: S603 - our own daemon module
            [sys.executable, "-m", "daemon"],
            stdout=fh, stderr=subprocess.STDOUT,
            start_new_session=True,  # detach so it outlives this CLI
            env=env,
        )
    _pid_file().write_text(str(proc.pid))
    return {"status": "started", "pid": proc.pid, "dashboard": _dashboard(),
            "discovery": "off" if no_discover else "on", "log": str(logfile)}


def stop() -> dict:
    """Stop the running daemon (and its detached process group). Escalates to
    SIGKILL if it lingers — a half-dead worker thread must never keep writing
    state (a zombie run once clobbered a job row minutes after 'stop')."""
    import time

    pid = _running_pid() or _port_pid()
    if pid is None:
        return {"status": "not running"}
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)  # the whole detached group
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    for _ in range(20):  # up to 2s for a graceful exit
        time.sleep(0.1)
        try:
            os.kill(pid, 0)
        except OSError:
            break  # gone
    else:  # still alive — kill hard
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except OSError:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    _pid_file().unlink(missing_ok=True)
    return {"status": "stopped", "pid": pid}


def status() -> dict:
    """Daemon liveness + the pipeline board (counts per state)."""
    pid = _running_pid()
    stores = make_stores()
    board = {st.value: n for st in Status if (n := len(stores.tracking.query_status(st)))}
    return {
        "daemon": {"running": pid is not None, "pid": pid, "dashboard": _dashboard()},
        "board": board,
    }


def discover() -> dict:
    from pipeline import find

    return find()


def work() -> list[dict]:
    """Drain the queue and run the pipeline per job. Local mode (Redis queue)."""
    from pipeline import apply_queued

    return apply_queued()


def resume(pk: str, answer: str) -> dict:
    from agent.run import resume_job

    return resume_job(pk, answer)



def list_users() -> dict:
    """Everyone this checkout runs for, and whether their instance is up."""
    rows = [{"user": u.name, "running": users.is_running(u),
             "dashboard": users.dashboard_url(u),
             "local_dir": u.local_dir, "redis_db": u.redis_db,
             "own_resume": users.has_own_resume(u)} for u in users.all_users()]
    return {"default": users.default_name() or None, "users": rows}


def add_user(name: str, *, port: int | None = None, adopt_port: int | None = None,
             resume: str = "", github: str = "") -> dict:
    """Register a user and lay down what is theirs alone."""
    tex = ""
    if resume:
        src = Path(resume).expanduser()
        if not src.is_file():
            raise users.UserError(f"There is no résumé at {resume!r}.")
        tex = src.read_text()
    who = users.create(name, resume_tex=tex, github=github, port=port, adopt_port=adopt_port)
    local = Path(who.local_dir)
    out: dict = {"status": "added", "user": who.name, "local_dir": who.local_dir,
                 "dashboard": users.dashboard_url(who), "redis_db": who.redis_db}
    if tex:
        out["resume"] = str(local / "resume" / "base.tex")
    if github:
        out["github"] = github
    out["next"] = [
        *([] if tex else [f"put their résumé at {local / 'resume' / 'base.tex'}"]),
        f"appliedin start --user {who.name}",
        "then set their preferences and companies in the dashboard",
    ]
    return out


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="appliedin", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("start")
    st.add_argument("--no-discover", action="store_true",
                    help="dashboard + queue worker only, no crawler")
    st.add_argument("--fresh", action="store_true",
                    help="wipe this user's instance first, so it starts with no "
                         "history. Requires a --user; it refuses to wipe the "
                         "original unnamed board.")
    r = sub.add_parser("resume")
    r.add_argument("pk")
    r.add_argument("answer")
    # Every command that touches an instance takes --user, because the user is
    # how an instance is identified: `stop` without it would stop whichever one
    # a bare command means instead.
    lg = sub.add_parser("login", help="sign this user's board in to Claude or Codex "
                                      "(its own login, never shared with another board)")
    lg.add_argument("--engine", choices=("claude", "codex"), default="claude")
    lg.add_argument("--logout", action="store_true")
    lg.add_argument("--status", action="store_true", help="only report the sign-in")
    for parser in (st, r, lg, *[sub.add_parser(n) for n in
                            ("stop", "status", "logs", "discover", "work", "run")]):
        parser.add_argument("--user", default=None,
                            help="whose instance this is about (see `appliedin users`). "
                                 "Each user has their own board, résumé, preferences, "
                                 "answers and logins.")
        parser.add_argument("--port", type=int, default=None,
                            help="a board from before users existed, by its web port. "
                                 "Prefer --user; adopt the board with "
                                 "`appliedin user add NAME --adopt-port N`.")
    sub.add_parser("users", help="list the users and whether each is running")
    u = sub.add_parser("user", help="add a user, or choose the default one")
    usub = u.add_subparsers(dest="user_cmd", required=True)
    ua = usub.add_parser("add")
    ua.add_argument("name")
    ua.add_argument("--resume", default="", help="their LaTeX résumé, copied into their instance")
    ua.add_argument("--github", default="", help="their GitHub profile URL")
    ua.add_argument("--port", type=int, default=None, help="web port (allocated if omitted)")
    ua.add_argument("--adopt-port", type=int, default=None,
                    help="take over an existing port-based board as it stands")
    ud = usub.add_parser("default")
    ud.add_argument("name")

    args = p.parse_args(argv)
    try:
        if args.cmd == "users":
            print(json.dumps(list_users(), indent=2))
            return
        if args.cmd == "user":
            if args.user_cmd == "add":
                out = add_user(args.name, port=args.port, adopt_port=args.adopt_port,
                               resume=args.resume, github=args.github)
            else:
                out = {"status": "default set", "user": users.set_default(args.name).name}
            print(json.dumps(out, indent=2))
            return
        who = _select(getattr(args, "user", None), getattr(args, "port", None))
        if who is not None and not who.name and who.port == users.gateway_port() \
                and args.cmd == "start":
            raise users.UserError(
                f"Port {who.port} is the address everything is opened at now, so the "
                "board that used to sit on it cannot be started there. Run "
                f"`appliedin start`, open {_gateway_home()} and give that board a name: "
                "it keeps its history.")
    except users.UserError as exc:
        print(json.dumps({"status": "refused", "error": str(exc)}, indent=2))
        return
    # Switch instances BEFORE any command reads a setting: the pid file, the log,
    # the artifacts and the Redis connection all hang off this choice.
    instance = None
    if who is not None or getattr(args, "fresh", False):
        instance = _apply_instance(who, fresh=getattr(args, "fresh", False))
        # `--fresh` with nobody named would mean "wipe the real board". It is
        # refused rather than partly honoured: starting anyway, having ignored
        # the flag, is how someone ends up believing they are on a clean instance.
        if (instance.get("wiped") or {}).get("refused"):
            print(json.dumps({"status": "refused",
                              "error": instance["wiped"]["refused"],
                              "hint": "appliedin start --user NAME --fresh"},
                             indent=2))
            return
    # With nobody named, the command is about the service as a whole: the one
    # address, and everyone behind it.
    if who is None and not instance and args.cmd in ("start", "stop", "status"):
        if args.cmd == "start":
            out = {**start_gateway(), "users": [u.name for u in users.all_users()],
                   "next": "open the address above; each person's board starts "
                           "when it is opened"}
        elif args.cmd == "stop":
            out = stop_everything()
        else:
            out = {"gateway": {"running": _gateway_pid() is not None,
                               "open": _gateway_home()}, **list_users()}
        print(json.dumps(out, indent=2, default=str))
        return
    if args.cmd == "logs":  # streams to the terminal, not JSON
        logs()
        return
    if args.cmd == "login":
        import subprocess

        from core import acp

        if args.logout:
            try:
                acp.logout(args.engine)
            except acp.OwnLogin as exc:
                print(json.dumps({"status": "refused", "error": str(exc)}, indent=2))
                return
        elif not args.status:
            acp.prepare(args.engine)
            # Interactive: the CLI opens the browser and may ask to paste a code.
            subprocess.run(acp.login_cmd(args.engine), env=acp._base_env(args.engine),
                           cwd=str(acp.workdir()))
        out = {**acp.status(args.engine),
               "config_dir": str(acp.home(args.engine) or f"your own {args.engine} sign-in")}
        if instance:
            out["instance"] = instance
        print(json.dumps(out, indent=2, default=str))
        return
    if args.cmd == "start":
        out = start(no_discover=args.no_discover)
        if who is not None and who.name:
            out["gateway"] = start_gateway()
    elif args.cmd == "stop":
        out = stop()
    elif args.cmd == "status":
        out = status()
    elif args.cmd == "discover":
        out = discover()
    elif args.cmd == "work":
        out = work()
    elif args.cmd == "run":
        from pipeline import run_once

        out = run_once()
    elif args.cmd == "resume":
        out = resume(args.pk, args.answer)
    if instance and isinstance(out, dict):
        out["instance"] = instance      # whose board this answer is about
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()
