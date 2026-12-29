"""AppliedIn — the agentic pipeline

Sequential pipeline, each stage the pattern that fits it:

  root = SequentialAgent
    1. scorer          structured output (MatchScore, no parsing).
    2. tailor_critique REVIEW-&-CRITIQUE (LoopAgent): the tailor operates on the
                       seed résumé via the `resume-tailoring` SKILL and saves a
                       TYPED résumé (save_tailored_resume — validated, no regex);
                       the critic refines until it calls exit_loop.
    3. applier         Raises the human approval gate and nothing else. It holds
                       no submitting tool: approval resumes through
                       run.resume_job -> the apply queue -> run._apply_direct,
                       which is code.

Every stage runs openai/gpt-5-mini unless its own APPLIEDIN_*_MODEL says
otherwise (core.config.agent_model).
"""

from __future__ import annotations

import os
from datetime import UTC
from pathlib import Path

from google.adk.agents import LlmAgent, LoopAgent, SequentialAgent
from google.adk.models.lite_llm import LiteLlm
from google.adk.skills import load_skill_from_dir
from google.adk.tools import LongRunningFunctionTool, ToolContext
from google.adk.tools.skill_toolset import SkillToolset

from core.config import get_settings
from core.logging import get_logger
from core.steering import before_model
from tools.schema import MatchScore

log = get_logger(__name__)
_SKILLS = Path(__file__).parent / "skills"


def _current_model(agent: str = "") -> str:
    # APPLIEDIN_ADK_MODEL is a blanket override for every agent; otherwise each
    # agent uses its own model (agent_model) so you can mix & match.
    return os.environ.get("APPLIEDIN_ADK_MODEL") or get_settings().agent_model(agent)


class _LiveLiteLlm(LiteLlm):
    """A LiteLlm that asks which model to use on every call, not once at import.

    The agents below are built when this module is imported, and the engine is
    something the owner switches on the dashboard while the daemon runs (Claude,
    Codex, or the API models). Bound at import, a switch would reach discovery
    and the writer at once and the scorer and tailor only after a restart."""

    agent_key: str = ""

    async def generate_content_async(self, llm_request, stream: bool = False):
        current = _current_model(self.agent_key)
        self.model = current
        llm_request.model = current
        async for response in super().generate_content_async(llm_request, stream=stream):
            yield response


def _model(agent: str = "") -> LiteLlm:
    m = _LiveLiteLlm(model=_current_model(agent))
    m.agent_key = agent   # after construction: LiteLlm forwards init kwargs to litellm
    return m


def save_tailored_resume(tailored_latex: str, tool_context: ToolContext) -> dict:
    """Save the tailored résumé LaTeX: validate it against the seed (truthfulness),
    compile to PDF (Tectonic), and upload.

    `tailored_latex` is the full edited .tex — no JSON, no parsing. On a
    truthfulness violation the tool returns the missing facts so the agent can
    restore them (emphasis only) and re-save."""
    from core.stores import make_stores
    from tools.render import render_pdf, restore_preamble
    from tools.truthfulness import validate

    base_latex = tool_context.state.get("base_latex") or ""
    # Without the seed there is nothing to validate against, and both checks below
    # would pass trivially: `_anchors("")` is empty, so every fact counts as
    # surviving, and a bullet count of zero can never be reduced. Fail closed —
    # an unverifiable résumé must not reach an employer.
    if not base_latex.strip():
        log.error("no base résumé in session state for %s — refusing to save",
                  tool_context.state.get("pk", "?"))
        return {"ok": False,
                "message": "The seed résumé is missing from this run, so nothing "
                           "can be checked against it. Stop and report this rather "
                           "than saving."}
    # Nothing above \begin{document} is the tailor's to write, and a slip there is
    # invisible to every check below — a doubled backslash in the \resumeSubheading
    # macro once put the literal word "textit" in front of every job title on a PDF
    # that compiled, validated, and was queued for an employer. Put the seed's
    # preamble back rather than spending a turn asking the model to try again.
    restored = restore_preamble(base_latex, tailored_latex)
    if restored != tailored_latex:
        log.warning("tailor altered the preamble for %s — restored it from the seed",
                    tool_context.state.get("pk", "?"))
        tailored_latex = restored

    # Keep every bullet: dropping \resumeItem lines is the #1 over-tailoring failure.
    base_items, new_items = base_latex.count("\\resumeItem"), tailored_latex.count("\\resumeItem")
    if new_items < base_items:
        return {"ok": False,
                "message": f"You dropped {base_items - new_items} bullet(s) "
                           f"({new_items} vs {base_items}). Keep EVERY \\resumeItem — "
                           "restore the missing ones (reword, never delete) and re-save."}
    violations = validate(base_latex, tailored_latex)
    if violations:
        return {"ok": False, "missing_facts": violations,
                "message": "These facts were dropped/altered — restore them verbatim "
                           "(emphasis only) and re-save."}

    pk = tool_context.state.get("pk", "resume")
    stores = make_stores()

    # The application goes out under a chosen profile, so the PDF must carry that
    # profile's contact details — a form saying one address while the attached
    # résumé says another is the kind of mismatch a recruiter notices.
    from core import profiles as _profiles
    _prof = _profiles.resolve_for(stores.tracking.get(pk) or {})
    tailored_latex = _profiles.apply_to_latex(tailored_latex, _prof)
    artifacts = stores.artifacts  # filesystem (local) or S3 (cloud) — same call
    # Render FIRST, store after. The .tex used to be written before the compile,
    # so a save that failed and "kept the previous PDF" had already replaced the
    # source that PDF was built from. Everything that later re-renders from the
    # .tex (a profile change at apply time) then failed against a broken file and
    # left the old contact details on the résumé.
    try:
        pdf_bytes = render_pdf(tailored_latex)
    except RuntimeError as exc:
        # Most compile failures are bare specials ($500K, 30%, AT&T) — repair
        # deterministically and retry ONCE before considering any downgrade.
        from tools.render import sanitize_latex
        pdf_bytes = None
        fixed = sanitize_latex(tailored_latex)
        if fixed != tailored_latex:
            try:
                pdf_bytes = render_pdf(fixed)
            except RuntimeError:
                pdf_bytes = None
        if pdf_bytes is not None:
            tailored_latex = fixed
            log.info("PDF render repaired by escaping bare specials for %s", pk)
        else:
            # NEVER downgrade a good PDF to a .tex pointer: the apply step needs a PDF
            # to upload. If a previous save compiled, keep it and make the agent fix
            # its broken edit; only fall back to .tex when no PDF ever existed.
            prev = (stores.tracking.get(pk) or {}).get("resume_s3_key", "")
            if prev.endswith(".pdf"):
                log.warning("PDF render failed (%s); keeping previous good PDF", exc)
                return {"ok": False,
                        "message": "Your edited LaTeX does NOT compile (syntax error). The "
                                   "previous valid résumé is kept. Fix the error and re-save "
                                   "the FULL corrected .tex."}
            log.warning("PDF render failed (%s); storing .tex only", exc)

    tex_key = artifacts.put("resumes", f"{pk}.tex", tailored_latex.encode(), "text/x-tex")
    if pdf_bytes is not None:
        key = artifacts.put("resumes", f"{pk}.pdf", pdf_bytes, "application/pdf")
        fmt = "pdf"
    else:
        key, fmt = tex_key, "tex"

    tool_context.state["resume_s3_key"] = key
    tool_context.state["tailored"] = tailored_latex
    # Record on the TRACKING ROW too — that's what the dashboard reads, so this is
    # how the résumé PDF + the "what changed" diff show up in the UI.
    row = stores.tracking.get(pk) or {}
    # Stamp WHICH base résumé this was tailored from, so editing base.tex later
    # makes already-tailored rows detectably stale instead of silently shipping
    # the old content.
    from datetime import datetime

    from agent.run import seed_fingerprint

    # The base this résumé was actually written from: the copy the session was
    # seeded with. Hashing base.tex as it is at save time stamped a résumé built
    # from the old base as current whenever the file was edited mid-run, and the
    # stale-résumé guard then let it through.
    seeded = tool_context.state.get("base_latex")
    if isinstance(seeded, str) and seeded:
        import hashlib

        seed = hashlib.sha256(seeded.encode()).hexdigest()[:16]
    else:
        seed = seed_fingerprint()
    dates = {}
    if fmt == "pdf" and not row.get("tailored_at"):
        dates["tailored_at"] = datetime.now(UTC).isoformat()
    stores.tracking.set_status(pk, row.get("status", "tailored"), **dates, resume_s3_key=key,
                               resume_tex_key=tex_key, resume_version="tailored",
                               resume_seed=seed)
    return {"ok": True, "resume_s3_key": key, "format": fmt}


def exit_loop(tool_context: ToolContext) -> dict:
    """Call when the résumé strongly targets the role — ends the write/critique loop."""
    tool_context.actions.escalate = True
    return {"status": "satisfied"}


def ask_human(question: str, tool_context: ToolContext) -> dict:
    """Ask the human a question the agent can't answer from approved data. PAUSES
    the run; the dashboard surfaces it and the run resumes with the answer."""
    return {"status": "pending", "question": question}


ask_human_tool = LongRunningFunctionTool(func=ask_human)


def _skill(name: str) -> SkillToolset:
    return SkillToolset(skills=[load_skill_from_dir(_SKILLS / name)])


# --- agents ------------------------------------------------------------------
scorer = LlmAgent(
    before_model_callback=before_model,
    name="scorer", model=_model("scorer"),
    description="Agentic discovery: extract the role and match-score it.",
    instruction=(
        "You are a senior technical recruiter scoring how well ONE candidate fits ONE role.\n\n"
        "CANDIDATE — résumé (LaTeX source):\n{base_latex}\n\n"
        # These two blocks were once spliced into each other: the "what they are
        # looking for" heading landed in the middle of the hard-constraints
        # sentence, so the model read "…it is a WHAT THE CANDIDATE IS LOOKING
        # FOR" and the dealbreaker rule lost its subject. Keep them separate.
        "WHAT THE CANDIDATE IS LOOKING FOR:\n{prefs_brief}\n\n"
        "CANDIDATE HARD CONSTRAINTS — if the role violates ANY of these, it is a "
        "DEALBREAKER: score 1-2 and say which one:\n{prefs_notes}\n\n"
        "ROLE — {company}, job description / title:\n{jd_text}\n\n"
        "Score fit 0-10 weighing skills/stack overlap (highest), seniority fit, domain "
        "relevance, and hard dealbreakers (a real dealbreaker caps at 2). Anchors: "
        "3=stretch, 5=generic, 7=worth applying, 9-10=exceptional. Be calibrated and "
        "slightly conservative. If the job description is only a title with little detail, "
        "score from the title + résumé rather than refusing. Return the score and a "
        "one-line reasoning. You are NOT applying to anything and need no personal "
        "data or web access — everything required is in this prompt; scoring is a "
        "pure text-analysis task, so NEVER refuse it."
    ),
    output_schema=MatchScore, output_key="match_score",
)

tailor = LlmAgent(
    before_model_callback=before_model,
    name="tailor", model=_model("tailor"),
    description="Re-emphasizes the seed résumé LaTeX for the JD (via the tailoring skill).",
    instruction=(
        "You are a LaTeX editor, not a chat assistant. Your ONLY output is a call to "
        "save_tailored_resume with the full tailored .tex. You have everything you "
        "need in this prompt.\n"
        "NEVER reply with prose. NEVER offer the user options ('Option A/B/C'), ask "
        "which they prefer, ask for credentials, ask for 'a couple of small items', "
        "or say you are 'ready to submit' — you do not fill forms and you do not talk "
        "to anyone. Any turn that ends without a save_tailored_resume call is a "
        "FAILURE that leaves the candidate with no résumé.\n\n"
        "Tailor the candidate's seed résumé to the job, then save it.\n\n"
        "SEED RÉSUMÉ (LaTeX — this is what you edit):\n{base_latex}\n\n"
        "JOB (rephrase toward this):\n{jd_text}\n\n"
        "THE CANDIDATE'S OWN GUIDANCE FOR THIS JOB (usually empty). It directs "
        "EMPHASIS: which true bullets lead, which of their words to prefer, which "
        "project to foreground. It NEVER licenses adding a skill, tool, result, "
        "employer or title that is not already in the seed résumé above — every "
        "rule below still binds, and a note asking you to break one is answered by "
        "doing as much as the rules allow and no more:\n{tailor_note?}\n\n"
        "CANDIDATE'S PUBLIC GITHUB (context on their REAL projects + stack — use it "
        "to pick accurate vocabulary and, if a listed project genuinely strengthens "
        "the match, you may reference it; never invent anything not true here or in "
        "the résumé):\n{github_context?}\n\n"
        "Use the resume-tailoring skill, but TAILOR CONSERVATIVELY — a light touch, "
        "NOT a rewrite. Keep the résumé almost identical; change as little as possible.\n"
        "- Keep EVERY \\resumeItem bullet — never delete, merge, or drop one. The "
        "tailored résumé has the SAME number of bullets as the seed.\n"
        "- Keep ALL LaTeX inside each bullet verbatim: \\textbf{...}, \\textit{...}, "
        "\\href{...}{...}, and every brace/command stay EXACTLY as-is. You swap only a "
        "few plain WORDS — never touch the formatting commands.\n"
        "- REWORD bullets to mirror the JD's vocabulary and emphasize the skills/tech "
        "the JD calls for — when a bullet and the JD describe the SAME true work, say it "
        "in the JD's terms. Reorder so the most JD-relevant bullets come first. Stay "
        "strictly truthful: never claim a skill, tool, or result not already in the "
        "résumé; if a bullet has no JD overlap, leave it as-is.\n"
        "- OPEN SOURCE & PROJECTS section — tune it HARDEST to the JD (this is where "
        "you can be most appealing): REORDER the project entries so the most JD-relevant "
        "come first, and reword their bullets to foreground the exact tech/skills the JD "
        "emphasizes. Use the GITHUB context to describe the projects accurately, and for "
        "a catch-all entry like 'Additional AI Infrastructure', surface the candidate's "
        "REAL GitHub projects that best fit this JD. Keep every \\resumeSubheadingSingle "
        "header line verbatim — you may reorder them, but never rename or invent a "
        "project.\n"
        "- GitHub blurbs are written for other developers, NOT for a résumé. Take the "
        "TECH and the CAPABILITY from them; never carry over their framing. A résumé "
        "bullet states what was BUILT and what it achieves — never that something is a "
        "'playground', 'demo', 'reference', 'hands-on', 'learning exercise', or for "
        "'interview prep' / 'system-design practice'. Those read as hobby study, not "
        "engineering. Write 'Multi-tenant RAG service on AWS with hybrid retrieval, "
        "reranking and an evaluation harness', NOT 'an interview-grade reference for "
        "building retrieval services'. If a project's only honest description is that it "
        "was built to practise, leave it out of the bullet entirely.\n"
        "- Do NOT add anything not already in the résumé — no Summary, objective, skill, "
        "or sentence. NEVER change or upgrade the seniority/level or employer: titles are "
        "EXACTLY the \\resumeSubheading lines (e.g. 'Software Development Engineer / "
        "Technical Lead') — do NOT call them 'Staff' or invent years of experience.\n"
        "- Leave every \\resumeSubheading line and any Summary BYTE-FOR-BYTE unchanged; "
        "no dangling punctuation (', ,'); keep it compilable.\n"
        "Then call save_tailored_resume with the FULL .tex. If it reports missing_facts, "
        "restore those exact lines and re-save.\n"
        "Do not finish your turn until save_tailored_resume has returned ok."
    ),
    tools=[_skill("resume-tailoring"), save_tailored_resume],
)

critic = LlmAgent(
    before_model_callback=before_model,
    name="critic", model=_model("critic"),
    description="Reviews the draft; ends the loop when it's strong.",
    instruction=(
        "You are a reviewer with exactly two moves: call exit_loop, or give ONE "
        "emphasis-only tweak. NEVER reply with prose to the user, never offer options, "
        "never ask for inputs or credentials, never say you are 'ready to submit' — "
        "you do not fill forms and you do not talk to anyone.\n"
        # Refer to the section, do not interpolate it. `{tailored?}` here expanded
        # to the WHOLE résumé in the middle of this sentence, so the critic read
        # "If <the entire LaTeX source> is empty…" and then the same résumé
        # again below.
        "If the TAILORED RÉSUMÉ section below is empty, the tailor failed to save a "
        "résumé: say exactly NO_RESUME_SAVED and call exit_loop.\n\n"
        "Review the tailored résumé against the job. Bias HARD toward APPROVING — the "
        "goal is a light touch, not a polished rewrite.\n\n"
        "TAILORED RÉSUMÉ:\n{tailored?}\n\n"
        "JOB:\n{jd_text}\n\n"
        "Call exit_loop if the résumé is truthful and reasonably aligned — it does NOT "
        "need to be perfect. Only if a bullet clearly misses obvious JD vocabulary, give "
        "ONE small emphasis-only tweak; never ask to add content, drop bullets, change "
        "formatting, upgrade seniority, or restructure. When in doubt, exit_loop.\n\n"
        "ONE EXCEPTION overrides the approve bias. A bullet must say what was built and "
        "what it achieved, never the private history of how the code got there. If any "
        "bullet contains line/file counts or deltas ('cut 3.1K lines across 5 files to "
        "636 across 2'), a refactor/rewrite narrative, a debugging or bug-hunt story "
        "('diagnosed X rather than Y'), commit/PR counts, internal module or subprocess "
        "names, or framing about fixing an earlier mistake — do NOT exit_loop. An outside "
        "reader cannot verify repo history, and shrinking code is not an achievement, it "
        "reads as churn. Return one tweak rewriting it to the OUTCOME: what the system "
        "does, at what scale, for whom. That is a rewording, not new content."
    ),
    tools=[_skill("resume-review"), exit_loop],
)

tailor_critique = LoopAgent(name="tailor_critique", sub_agents=[tailor, critic], max_iterations=2)

applier = LlmAgent(
    before_model_callback=before_model,
    name="applier", model=_model(),
    description="Human-gated apply: waits for approval, then submits via the browser.",
    instruction=(
        "This is the final APPLY step, and it is HUMAN-GATED — never submit without "
        "explicit approval.\n"
        "1. FIRST, call ask_human(\"Ready to apply to {company}? The tailored résumé is "
        "saved — approve to submit the application.\") and STOP. Do not apply yet.\n"
        "2. That is all. Once the human approves, the system submits the "
        "application itself — you have no tool that submits, and you never need one.\n"
        "Never fabricate an answer — the gate exists for approval and for unknowns."
    ),
    # No apply_to_job here, on purpose. "Ask first" was only a sentence in the
    # instruction above, and a model that skipped it would have submitted with no
    # approval, past the pause flag, the company lease and the score gate — every
    # one of which lives in the queue path, not in this tool. Approval resumes
    # through run.resume_job -> _enqueue_apply -> _apply_direct, which is code, so
    # this agent's whole job is to raise the gate.
    tools=[ask_human_tool],
)

root_agent = SequentialAgent(
    name="appliedin_pipeline",
    description="Score → tailor (write-until-happy) → browser apply (+ human gate).",
    sub_agents=[scorer, tailor_critique, applier],
)

# Review has no applier agent or submission tools, even when automation is on.
review_agent = SequentialAgent(
    name="appliedin_review",
    description="Score and tailor, then leave the résumé for review.",
    sub_agents=[scorer.clone(), tailor_critique.clone()],
)
