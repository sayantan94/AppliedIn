"""The people this checkout runs for, and where each one's instance lives.

An instance used to be identified by its PORT: `--port 8788` meant "the board in
`.local-8788`, Redis database 14". That made the number the name. Nobody could
say whose board 8788 was, two ports fifteen apart silently shared a database,
and a `.env` that set the port without the directory started one person's board
on another's port.

So an instance is identified by a USER. The registry below maps a name to the
three things that make an instance that instance (a port, a directory, a Redis
database) and allocates them, so two users can never be handed the same one.
Everything about the person (résumé, preferences, watchlist, answers, logins,
their own `.env`) lives inside that directory; see `core.config`.

The registry is a small YAML file, git-ignored (`users.local.yaml`), because the
list of people someone runs this for is not the repository's to publish.
"""

from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_PORT = 8787
# A stock Redis serves databases 0-15. 0 is the original, unnamed board, and is
# never allocated: a new user must not be handed the one database that already
# holds somebody's applications.
REDIS_DBS = range(1, 16)
# How the dashboard addresses the original, unnamed board. Not a usable name.
DEFAULT_KEY = "default"
# Names that would collide with something that is not a person.
_RESERVED = frozenset({DEFAULT_KEY, "gateway", "api", "u"})
_NAME_RX = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")


class UserError(ValueError):
    """Something about a user that the person at the keyboard has to fix."""


@dataclass(frozen=True)
class User:
    name: str
    port: int
    local_dir: str
    redis_db: int

    @property
    def redis_url(self) -> str:
        return f"redis://localhost:6379/{self.redis_db}"


def base_path(who: User) -> str:
    """Where this user's board lives under the one address people open."""
    return f"/u/{who.name}" if who.name else ""


def gateway_port() -> int:
    return int(os.environ.get("APPLIEDIN_GATEWAY_PORT") or DEFAULT_PORT)


def dashboard_url(who: User) -> str:
    """The address to give a person for this board."""
    if not who.name:
        return f"http://127.0.0.1:{who.port}"
    return f"http://127.0.0.1:{gateway_port()}{base_path(who)}/"


def _registry_path() -> Path:
    return Path(os.environ.get("APPLIEDIN_USERS_FILE") or "users.local.yaml")


def _read() -> dict:
    import yaml

    path = _registry_path()
    if not path.is_file():
        return {"default": "", "users": []}
    data = yaml.safe_load(path.read_text()) or {}
    return {"default": str(data.get("default") or ""),
            "users": [u for u in (data.get("users") or []) if isinstance(u, dict)]}


def _write(data: dict) -> None:
    import yaml

    path = _registry_path()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        "# The people this checkout runs AppliedIn for. Git-ignored; managed by\n"
        "# `appliedin user add`. Each entry is one isolated instance.\n"
        + yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    tmp.replace(path)       # a reader never sees half a registry


def slug(name: str) -> str:
    """The name as it is stored: lower case, words joined by hyphens."""
    out = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    if not _NAME_RX.match(out) or out in _RESERVED:
        raise UserError(
            f"{name!r} is not a usable user name. Use letters, digits and hyphens, "
            "for example `alex` or `alex-kim`.")
    return out


def all_users() -> list[User]:
    out = []
    for row in _read()["users"]:
        try:
            out.append(User(name=str(row["name"]), port=int(row["port"]),
                            local_dir=str(row["local_dir"]), redis_db=int(row["redis_db"])))
        except (KeyError, TypeError, ValueError):
            continue        # a hand-edited row that is missing a field is skipped
    return out


def get(name: str) -> User | None:
    wanted = (name or "").strip().lower()
    return next((u for u in all_users() if u.name == wanted), None)


def by_port(port: int) -> User | None:
    return next((u for u in all_users() if u.port == int(port)), None)


def default_name() -> str:
    return _read()["default"]


def set_default(name: str) -> User:
    user = get(name)
    if user is None:
        raise UserError(f"There is no user called {name!r}. See `appliedin users`.")
    data = _read()
    data["default"] = user.name
    _write(data)
    return user


def legacy_db(port: int) -> int:
    """The database a bare `--port` instance has always used."""
    return 0 if int(port) == DEFAULT_PORT else 1 + (int(port) % 15)


def legacy(port: int) -> User:
    """The unnamed instance a bare `--port` has always meant, for boards that
    predate users and have not been adopted by one."""
    port = int(port)
    local = ".local" if port == DEFAULT_PORT else f".local-{port}"
    return User(name="", port=port, local_dir=local, redis_db=legacy_db(port))


def add(name: str, *, port: int | None = None, adopt: bool = False) -> User:
    """Register a user and allocate their instance.

    With `adopt`, `port` names an EXISTING port-based board (`.local-<port>` and
    its database) and the user takes it over as it stands: nothing is moved or
    copied, the board simply gets a name. Without it, a new directory and a
    database nobody else holds are allocated, so a new user can never be handed
    someone's applications.
    """
    name = slug(name)
    users = all_users()
    if any(u.name == name for u in users):
        raise UserError(f"There is already a user called {name!r}.")

    if adopt:
        if port is None:
            raise UserError("Adopting an existing board needs its --port.")
        new = legacy(port)
        if not Path(new.local_dir).is_dir():
            raise UserError(f"There is no existing board at {new.local_dir!r} to adopt.")
        # The original board sat on the port everyone opens. That port is the
        # gateway's now, so the board keeps its directory and its database and
        # moves to an internal port of its own.
        own_port = new.port
        if own_port == gateway_port():
            taken = {u.port for u in users} | {gateway_port()}
            own_port = next(p for p in range(DEFAULT_PORT + 1, DEFAULT_PORT + 1000)
                            if p not in taken and not Path(f".local-{p}").exists())
        new = User(name=name, port=own_port, local_dir=new.local_dir, redis_db=new.redis_db)
    else:
        taken_ports = {u.port for u in users} | {DEFAULT_PORT, gateway_port()}
        if port is None:
            port = next(p for p in range(DEFAULT_PORT + 1, DEFAULT_PORT + 1000)
                        if p not in taken_ports and not Path(f".local-{p}").exists())
        local = f".local-{name}"
        if Path(local).exists():
            raise UserError(f"{local!r} already exists. Choose another name, or remove it.")
        # Databases already in use: by a registered user, or by a port-based
        # board that still has a directory on disk and was never adopted.
        taken_dbs = {u.redis_db for u in users}
        for d in Path(".").glob(".local-*"):
            if d.is_dir() and d.name[len(".local-"):].isdigit():
                taken_dbs.add(legacy_db(int(d.name[len(".local-"):])))
        free = [db for db in REDIS_DBS if db not in taken_dbs]
        if not free:
            raise UserError(
                "All fifteen Redis databases are in use, so there is no room for "
                "another user on this machine.")
        new = User(name=name, port=int(port), local_dir=local, redis_db=free[0])

    for u in users:
        if u.port == new.port:
            raise UserError(f"Port {new.port} already belongs to {u.name!r}.")
        same_dir = Path(u.local_dir).resolve() == Path(new.local_dir).resolve()
        if u.redis_db == new.redis_db or same_dir:
            raise UserError(f"That board already belongs to {u.name!r}.")

    data = _read()
    # Deliberately not made the default. What a bare `appliedin start` means is
    # the owner's to choose (`appliedin user default`), never a side effect of
    # adding someone.
    data["users"].append(asdict(new))
    _write(data)
    Path(new.local_dir).mkdir(parents=True, exist_ok=True)
    return new


MAX_RESUME_CHARS = 200_000


def check_resume(tex: str) -> str:
    """A résumé worth keeping, or a UserError saying why it is not.

    It must compile. Everything a user's applications carry is rendered from
    this file, so one that does not build is found here, by the person who can
    fix it, rather than at the first tailoring run.
    """
    tex = tex or ""
    if not tex.strip():
        raise UserError("The résumé is empty.")
    if len(tex) > MAX_RESUME_CHARS:
        raise UserError("That file is too large to be a résumé's LaTeX source.")
    if "\\begin{document}" not in tex:
        raise UserError("The résumé has to be LaTeX source (a .tex file with "
                        "\\begin{document}), not a PDF or Word file.")
    from tools.render import render_pdf

    try:
        render_pdf(tex)
    except Exception as exc:  # noqa: BLE001
        raise UserError(f"The résumé does not compile: {str(exc)[-300:]}") from exc
    return tex


def write_resume(local_dir: str | Path, tex: str) -> Path:
    """Save a checked résumé as this instance's OWN. Never the shared file."""
    path = Path(local_dir) / "resume" / "base.tex"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tex.tmp")
    tmp.write_text(check_resume(tex))
    tmp.replace(path)
    return path


def create(name: str, *, resume_tex: str = "", github: str = "",
           port: int | None = None, adopt_port: int | None = None) -> User:
    """Register a user and lay down what is theirs alone.

    Everything is checked BEFORE the user exists, so a résumé that does not
    compile or a malformed link does not leave a half-made user behind.
    """
    slug(name)
    github = (github or "").strip()
    if github and not re.match(r"^https://github\.com/[A-Za-z0-9-]+/?$", github):
        raise UserError("The GitHub link should look like https://github.com/their-handle.")
    if resume_tex:
        check_resume(resume_tex)
    who = (add(name, port=adopt_port, adopt=True) if adopt_port is not None
           else add(name, port=port))
    if adopt_port is None:
        _start_paused(who)
    if resume_tex:
        write_resume(who.local_dir, resume_tex)
    elif adopt_port is not None:
        # A board that existed before it had a name has been tailoring from the
        # shared résumé and reading the shared GitHub setting. A named user
        # falls back to neither, so naming the board would otherwise take its
        # résumé away. It keeps both, as its own copies.
        import shutil

        shared, own = Path("resume") / "base.tex", Path(who.local_dir) / "resume" / "base.tex"
        if shared.is_file() and not own.is_file():
            own.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(shared, own)
        github = github or (os.environ.get("APPLIEDIN_GITHUB") or "").strip()
    if github:
        env = Path(who.local_dir) / ".env"
        kept = [ln for ln in (env.read_text().splitlines() if env.is_file() else [])
                if not ln.startswith("APPLIEDIN_GITHUB=")]
        env.write_text("\n".join([*kept, f"APPLIEDIN_GITHUB={github}"]) + "\n")
    return who


def _start_paused(who: User) -> None:
    """A new person's board does nothing on its own until they say so.

    It starts with no companies of its own, so it would search the shipped
    watchlist, which is somebody else's choice of employers, the moment it came
    up. Paused, it waits for them to set up and press the button. Only the
    automatic loops are held: anything they press still runs.
    """
    try:
        import redis

        from core.flags import _KEY

        redis.Redis.from_url(who.redis_url).hset(_KEY, "paused", "yes")
    except Exception:  # noqa: BLE001 — no Redis yet is not a reason to refuse a user
        pass


def is_running(who: User) -> bool:
    try:
        os.kill(int((Path(who.local_dir) / "daemon.pid").read_text().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


def has_own_resume(who: User) -> bool:
    return (Path(who.local_dir) / "resume" / "base.tex").is_file()


def _cli(action: str, who: User, timeout: int) -> dict:
    """Run one lifecycle command for another user, in a process of its own.

    A separate process because selecting an instance rewrites the environment,
    and doing that inside a running daemon would point this one at that user's
    board. The child starts from an environment with no instance in it.
    """
    import json
    import subprocess
    import sys

    from core.config import shared_env

    try:
        done = subprocess.run(  # noqa: S603 — our own CLI module
            # The unnamed board has no name to pass; its port is what it is.
            [sys.executable, "-m", "cli", action,
             *(["--user", who.name] if who.name else ["--port", str(who.port)])],
            env=shared_env(), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise UserError(f"{action} for {who.name or 'the default board'} did not "
                        f"finish in {timeout}s.") from exc
    out = done.stdout
    try:
        return json.loads(out[out.index("{"):])
    except ValueError as exc:
        tail = (done.stderr or out).strip()[-300:]
        raise UserError(f"Could not {action} {who.name or 'the default'} board: {tail}") from exc


def start(who: User) -> dict:
    """Start this user's instance. The first start installs their scanner, which
    needs the network, so it is given time."""
    return _cli("start", who, timeout=420)


def stop(who: User) -> dict:
    return _cli("stop", who, timeout=60)


def resolve(key: str) -> User | None:
    """A user by name, or the unnamed default board for `DEFAULT_KEY`."""
    if (key or "").strip().lower() == DEFAULT_KEY:
        # Once somebody has adopted that board it is theirs, under their name.
        return by_port(DEFAULT_PORT) or legacy(DEFAULT_PORT)
    return get(key)
