"""The apply entry point.

`apply()` fills and submits one application. The work happens in the owner's own
Chrome (tools.claude_chrome); this module holds the parts that are true whichever
way that goes: the duplicate guard, the site-quirk rules, and the field mapper the
extension's assisted apply uses.
"""

from __future__ import annotations

import json

from core.logging import get_logger
from core.steering import messages

log = get_logger(__name__)

_APPLIED_STATUSES = ("applied", "applied_manual")


def _tracking_status(pk: str) -> str:
    """The tracking row's current status for pk, '' when unavailable.

    Best-effort by design: the callers in agent.run checked the row moments ago
    with the same store, so a transient store error here must not kill an apply
    — the portal-side "already applied" check still stands behind it.
    """
    if not pk:
        return ""
    try:
        from core.stores import make_stores
        return str((make_stores().tracking.get(pk) or {}).get("status") or "")
    except Exception:  # noqa: BLE001
        log.debug("could not read tracking row for %s", pk, exc_info=True)
        return ""


def _duplicate_refusal(pk: str, url: str = "") -> dict | None:
    """Refuse loudly when the tracking row already shows this job as applied.

    This is the guard for the incident that motivated it: a job the owner had
    applied to by hand was submitted again by the pipeline. A duplicate
    application under a real person's name is worse than a missed one, so the
    check sits in the tool layer where every engine passes through it — and it
    runs again immediately before every submit click.
    """
    status = _tracking_status(pk)
    if status in _APPLIED_STATUSES:
        detail = (f"REFUSED: this job is already marked '{status}' in tracking — "
                  "not submitting a duplicate application.")
        log.warning("duplicate guard: %s (pk=%s)", detail, pk)
        _emit(pk, "response", agent="applier", url=url, detail=f"🛑 {detail}")
        return {"status": "failed", "reason": "duplicate_application", "detail": detail}
    return None


async def apply(url: str, company: str, facts: dict, *, pk: str = "",
                resume_tex: str = "", resume_path: str = "",
                account: dict | None = None) -> dict:
    """Fill and SUBMIT this application. Returns one of:
      {status:'applied', confirmation}   {status:'gate', reason, question}
      {status:'failed', reason, detail}  {status:'unknown', detail}

    The application runs in the owner's own Chrome. A driven browser has no
    history and no sessions, so portals challenge it — a security code on one
    posting, "flagged as possible spam" on the next — and a form filled perfectly
    still does not go out. Their browser is not challenged the same way.
    """
    facts = dict(facts)
    full = (facts.get("Full name") or facts.get("Name") or "").strip()
    if full:
        first, *rest = full.split()
        facts.setdefault("First name", first)
        facts.setdefault("Last name", " ".join(rest) or first)

    from .claude_chrome import apply_chrome, available

    ready, why = available()
    if not ready:
        return {"status": "unknown", "detail": why}
    try:
        return await apply_chrome(url, company, facts, pk=pk, resume_tex=resume_tex,
                                  resume_path=resume_path, account=account)
    except Exception as exc:  # noqa: BLE001
        # The form may already have been filled and submitted, so re-running could
        # send a SECOND application. A duplicate under someone's real name is
        # worse than an unconfirmed one; never retry blind.
        log.exception("apply errored")
        return {"status": "uncertain",
                "detail": f"The browser session failed partway through ({exc}). It was "
                          "NOT retried — check the portal before applying again."}



def _site_rules(url: str, company: str) -> str:
    """Custom instructions for this site, if we've learned any. Never raises —
    a bad note must not stop an application."""
    try:
        from tools.company_skills import instructions_for

        return instructions_for(url, company)
    except Exception:  # noqa: BLE001
        log.debug("could not load company skills", exc_info=True)
        return ""


def _map_fields(fields: list, facts: dict, company: str, jd_text: str) -> dict:
    """ONE LLM call mapping each form label to a fact KEY, 'ESSAY', or 'SKIP'.
    Values are substituted in code, so the model can never invent an answer."""
    from litellm import completion

    from core.config import get_settings

    def _fline(f: dict) -> str:
        opts = f" (options: {' | '.join(f['options'][:8])})" if f.get("options") else ""
        req = " REQUIRED" if f.get("required") else ""
        return f"- {f.get('label')!r} [{f.get('type')}{opts}]{req}"

    flist = "\n".join(_fline(f) for f in fields
                      if f.get("label") and f.get("type") not in ("file", "submit", "button"))
    keys = "\n".join(f"- {k!r}" for k, v in facts.items() if v)
    # The role, which this prompt used to omit entirely. Several facts can answer
    # the same question truthfully — a preferred technical domain, a primary
    # language, which project to point at — and without knowing what the job IS
    # the mapper picked whichever came first, so a backend fact went to an ML
    # posting and read as a candidate who had not looked at the role. The JD is
    # only ever used to CHOOSE between the owner's own answers; values are still
    # substituted in code, so nothing here can invent one.
    role = (jd_text or "").strip()
    context = (f"THE ROLE — {company}:\n{role[:1500]}\n\n" if role
               else f"THE ROLE: a posting at {company}.\n\n")
    prompt = (
        "Map each job-application form field to the candidate fact that answers it.\n\n"
        + context +
        "FORM FIELDS — a [choice-group] is one QUESTION answered by picking one of "
        f"its options:\n{flist}\n\n"
        f"AVAILABLE FACT KEYS (the only permitted sources):\n{keys}\n\n"
        "Return ONLY a JSON object mapping EVERY field label to exactly one of:\n"
        "- a fact key (verbatim from the list) whose value answers it. For a "
        "choice-group, pick the fact whose value matches one of the options (e.g. a "
        "sponsorship question maps to the sponsorship fact whose value is 'Yes').\n"
        "- \"ESSAY\" for open-ended questions needing prose (tell us about…, why…, "
        "describe…).\n"
        "- \"SKIP\" for fields that are optional AND have no matching fact (EEO "
        "demographics with no fact value, marketing opt-ins), or don't apply.\n"
        "An open invitation to say something ('Additional information', 'Anything "
        "else you would like us to know', 'Additional comments', an optional cover "
        "letter or note) is ESSAY, never SKIP. It is optional to the form but it is "
        "free space to make the case, and leaving it blank forfeits that for nothing. "
        "SKIP still applies to demographics, opt ins and fields that genuinely do not "
        "apply to this candidate.\n"
        "When SEVERAL facts could answer the same field truthfully — a preferred "
        "technical domain, a project to cite, an area of expertise — choose the one "
        "closest to THE ROLE above. Relevance is the only tie-breaker; never pick a "
        "fact that is untrue of the candidate to make it fit.\n"
        "Never map a field to a fact that doesn't answer it."
    )
    model = get_settings().agent_model("") or "openai/gpt-4.1-mini"
    resp = completion(model=model, messages=messages(prompt),
                      response_format={"type": "json_object"})
    try:
        out = json.loads(resp["choices"][0]["message"]["content"])
        return out if isinstance(out, dict) else {}
    except Exception:
        return {}


def _emit(pk: str, kind: str, **fields: object) -> None:
    if not pk:
        return
    from core.events import emit
    emit(kind, pk=pk, **fields)
