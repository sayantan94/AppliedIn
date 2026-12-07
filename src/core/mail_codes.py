"""Read one-time codes out of the owner's mailbox, so nobody has to copy them.

Some portals (Oracle, Uber) email a code mid-application and will not go on
without it. The browser session waits for it on a page this process serves
(see core/verification.py), and until now the only way to answer was for the
owner to notice the bar on the board, find the email, and type the code in
within about nine minutes. Miss that window and the application is lost.

The code is sitting in the owner's own inbox, so this reads it from there:

  * READ ONLY. The mailbox is opened with EXAMINE and messages are fetched with
    BODY.PEEK, so nothing is marked read, moved or deleted.
  * Only mail that arrived AFTER the session began waiting counts. An older
    code belongs to an earlier attempt and would only be rejected.
  * When the application went out from a known address (a rotating alias, say),
    the message must be addressed to it. Two companies emailing codes at once
    cannot swap them.
  * A code is a 4-8 digit number standing next to words like "code" or
    "verification". Anything less certain is left for the owner, who can still
    type it into the bar as before.

The mailbox login is an app password the owner created for this, stored with
the other saved logins in the git-ignored secrets file.
"""

from __future__ import annotations

import email
import email.utils
import html
import imaplib
import re
import time
from email.message import Message
from typing import Any

from .logging import get_logger

log = get_logger(__name__)

SECRET = "mail/codes"
DEFAULT_HOST = "imap.gmail.com"
# How far back to look past the moment the wait began: the portal can send the
# email a little before the session reaches the wait page.
GRACE_S = 120
# Messages examined per check, newest first. A code arrives within minutes, so
# only the top of the inbox matters.
SCAN_LIMIT = 25

_WORD = r"(?:code|passcode|pin|otp|one[- ]time|verification|verify|security|confirm)"
# "Your verification code is 123456", "code: 123456", "123456 is your code".
_AFTER = re.compile(_WORD + r"[^0-9]{0,60}?\b(\d{4,8})\b", re.I)
_BEFORE = re.compile(r"\b(\d{4,8})\b[^0-9]{0,40}?" + _WORD, re.I)
_TAGS = re.compile(r"<(script|style)\b.*?</\1>|<[^>]+>", re.I | re.S)


# --- settings --------------------------------------------------------------
def settings(secrets: Any) -> dict | None:
    """The saved mailbox login, or None when reading codes is not set up."""
    got = secrets.get_json(SECRET) or {}
    if not got.get("email") or not got.get("app_password"):
        return None
    return {"email": got["email"], "app_password": got["app_password"],
            "host": got.get("host") or DEFAULT_HOST}


def public(secrets: Any) -> dict:
    """What the board may show: never the password."""
    got = settings(secrets)
    return {"enabled": bool(got), "email": got["email"] if got else "",
            "host": got["host"] if got else DEFAULT_HOST}


def _connect(cfg: dict) -> imaplib.IMAP4_SSL:
    box = imaplib.IMAP4_SSL(cfg["host"], timeout=20)
    # Google shows the app password in groups of four; the spaces are not part of it.
    box.login(cfg["email"], cfg["app_password"].replace(" ", ""))
    return box


def save(secrets: Any, address: str, app_password: str, host: str = "") -> dict:
    """Check the login works, then keep it. A login that fails is not saved:
    a box that silently never reads anything is worse than none."""
    address, app_password = (address or "").strip(), (app_password or "").strip()
    if "@" not in address or not app_password:
        return {"ok": False, "error": "Enter the email address and its app password."}
    cfg = {"email": address, "app_password": app_password,
           "host": (host or "").strip() or DEFAULT_HOST}
    try:
        box = _connect(cfg)
        box.logout()
    except (imaplib.IMAP4.error, OSError) as exc:
        detail = str(exc)[-160:]
        return {"ok": False, "error": "Could not sign in to that mailbox. For Gmail, use an "
                                      f"app password, not your normal password. ({detail})"}
    secrets.put_json(SECRET, cfg)
    log.info("reading verification codes from %s", address)
    return {"ok": True, **public(secrets)}


def remove(secrets: Any) -> None:
    secrets.put_json(SECRET, {})


# --- reading ---------------------------------------------------------------
def _text(msg: Message) -> str:
    """Subject plus every text part, HTML reduced to its words."""
    parts = [str(msg.get("Subject") or "")]
    for part in msg.walk() if msg.is_multipart() else [msg]:
        kind = part.get_content_type()
        if kind not in ("text/plain", "text/html"):
            continue
        try:
            raw = part.get_payload(decode=True) or b""
            body = raw.decode(part.get_content_charset() or "utf-8", "replace")
        except (LookupError, AttributeError):
            continue
        if kind == "text/html":
            body = html.unescape(_TAGS.sub(" ", body))
        parts.append(body)
    return re.sub(r"\s+", " ", " ".join(parts))


def find_code(text: str) -> str:
    """The one code in this text, or "" when there is none or it is unclear."""
    found = {m.group(1) for rx in (_AFTER, _BEFORE) for m in rx.finditer(text or "")}
    # Years and the like sit next to "confirm" in footers; a real code is the
    # one candidate. Two different numbers means we cannot tell which.
    found = {c for c in found if not re.fullmatch(r"(19|20)\d\d", c)}
    return found.pop() if len(found) == 1 else ""


def _recipients(msg: Message) -> set[str]:
    # Blank headers left in the list make the strict parser give up on all of them.
    heads = [str(v) for h in ("To", "Cc", "Delivered-To", "X-Original-To")
             for v in (msg.get_all(h) or []) if str(v).strip()]
    return {addr.lower() for _, addr in email.utils.getaddresses(heads) if addr}


def _sent_at(msg: Message) -> float:
    try:
        when = email.utils.parsedate_to_datetime(str(msg.get("Date")))
    except (TypeError, ValueError):
        return 0.0
    # "-0000" (no zone given) parses as a naive time, which .timestamp() would
    # read as LOCAL time: hours off, and a fresh code would look stale.
    if when.tzinfo is None:
        from datetime import UTC

        when = when.replace(tzinfo=UTC)
    return when.timestamp()


def code_in(msg: Message, since: float, to_addr: str = "") -> str:
    """The code this message carries for a wait that began at `since`, or ""."""
    if _sent_at(msg) < since - GRACE_S:
        return ""
    if to_addr and to_addr.lower() not in _recipients(msg):
        return ""
    return find_code(_text(msg))


def fetch(cfg: dict, waits: list[dict]) -> dict[str, str]:
    """Codes for these waits, keyed by pk. Each wait is {pk, since, to}.

    One mailbox session for all of them, and only the newest messages: a
    code for a wait that began a minute ago is at the top of the inbox."""
    if not waits:
        return {}
    earliest = min(w["since"] for w in waits) - GRACE_S
    out: dict[str, str] = {}
    box = _connect(cfg)
    try:
        box.select("INBOX", readonly=True)
        day = time.strftime("%d-%b-%Y", time.localtime(earliest - 86400))
        _, data = box.search(None, "SINCE", day)
        ids = (data[0] or b"").split()[-SCAN_LIMIT:]
        for num in reversed(ids):             # newest first: the latest code wins
            _, got = box.fetch(num, "(BODY.PEEK[])")
            raw = next((p[1] for p in got if isinstance(p, tuple)), b"")
            msg = email.message_from_bytes(raw)
            if _sent_at(msg) < earliest:
                break
            for w in waits:
                if w["pk"] in out:
                    continue
                code = code_in(msg, w["since"], w.get("to", ""))
                if code:
                    out[w["pk"]] = code
            if len(out) == len(waits):
                break
    finally:
        try:
            box.logout()
        except (imaplib.IMAP4.error, OSError):
            pass
    return out


def check_once(stores: Any) -> int:
    """Answer every session waiting on a code that has arrived. Returns how many."""
    from . import profiles
    from .verification import Verification

    cfg = settings(stores.secrets)
    if not cfg:
        return 0
    v = Verification(stores.tracking.r)
    waits = []
    for w in v.pending():
        if w["answered"]:
            continue
        prof = profiles.resolve_for(stores.tracking.get(w["pk"]) or {})
        waits.append({"pk": w["pk"], "since": time.time() - w["waiting_s"],
                      "to": prof.email if prof and prof.kind != "rotating" else ""})
    if not waits:
        return 0
    found = fetch(cfg, waits)
    for pk, code in found.items():
        v.give(pk, code)
        from .events import emit

        emit("running", pk=pk, agent="applier",
             detail="Verification code read from your email and handed to the browser.")
    return len(found)
