"""Prompts are code that nothing compiles, so a bad edit ships silently.

Each test here pins a defect that was live and that no other test noticed,
because every one of them produced a prompt that was still a valid string:

- The scorer's hard-constraints sentence had another block's heading spliced
  into the middle of it, so the dealbreaker rule read "…it is a WHAT THE
  CANDIDATE IS LOOKING FOR" and lost its subject.
- The scorer named two different ceilings for a dealbreaker in one prompt.
- The critic interpolated the whole résumé into the middle of a sentence
  ("If <the entire LaTeX> is empty…") and then again below it.
- The crawl brief cut the owner's hard constraints at 600 characters, which
  removed the exception at the end of the location rule.
- The apply task said a password is never the session's to type, in the same
  prompt that hands it a saved portal login and a Workday password to type.
- The extension's fill plan guarded sanctions answers but would still offer an
  affirmed protected characteristic or a placeholder as a value to enter.
"""
from types import SimpleNamespace

import pytest

import server
from agent import graph
from discovery import chrome_crawl
from tools import claude_chrome


def test_scorer_hard_constraint_sentence_is_in_one_piece():
    text = graph.scorer.instruction
    assert ("if the role violates ANY of these, it is a DEALBREAKER: score 1-2 "
            "and say which one:\n{prefs_notes}") in text
    assert text.index("{prefs_brief}") < text.index("CANDIDATE HARD CONSTRAINTS")


def test_scorer_names_one_ceiling_for_a_dealbreaker():
    text = graph.scorer.instruction
    assert "score 1-2" in text and "caps at 2" in text
    assert "caps at 3" not in text


def test_critic_shows_the_resume_once_and_not_inside_a_sentence():
    text = graph.critic.instruction
    assert text.count("{tailored?}") == 1
    assert "If {tailored?}" not in text


def test_crawl_brief_carries_the_owners_hard_constraints_in_full():
    ending = "an unclear listing is ACCEPTABLE and must not be rejected."
    notes = "Reject a role only if it is clearly elsewhere. " * 20 + ending
    assert len(notes) > 600
    brief = chrome_crawl._brief(SimpleNamespace(notes=notes))
    assert ending in brief


def test_apply_task_does_not_forbid_the_logins_it_hands_over():
    task = claude_chrome._task(
        "https://example.com/job/1", "Example",
        {"Email": "a@example.com", "Login password": "hunter2"}, "", "")
    assert "a password is never yours to type" not in task
    assert "Google password is never yours to type" in task
    assert "sign in with it" in task


@pytest.fixture
def plan(monkeypatch):
    facts = {
        "Disability status": "Yes, I have a disability",
        "Cover letter": "{{DRAFT_ESSAY_ANSWER}}",
        "Veteran status": "I am not a protected veteran",
        "Email": "a@example.com",
    }
    stores = SimpleNamespace(answer_bank=SimpleNamespace(all_facts=lambda company: facts))
    monkeypatch.setattr(server, "make_stores", lambda *a: stores)
    # The mapper is an LLM call; stand in for it with the identity mapping.
    monkeypatch.setattr("tools.browser_apply._map_fields",
                        lambda fields, facts, company, jd: {f["label"]: f["label"]
                                                            for f in fields})
    endpoints = {r.path: r.endpoint for r in server.create_app().routes
                 if hasattr(r, "endpoint")}
    return lambda labels: endpoints["/extension/plan"](
        {"company": "Example", "fields": [{"label": x} for x in labels]})


def test_extension_plan_never_offers_a_protected_affirmation_or_a_placeholder(plan):
    out = plan(["Disability status", "Cover letter", "Veteran status", "Email"])
    assert out["ok"]
    assert "Disability status" not in out["values"]
    assert "Cover letter" not in out["values"]
    assert {"Disability status", "Cover letter"} <= set(out["missing"])
    # The negative still goes through: refusing it would leave a required EEO
    # field blank instead of correctly declined.
    assert out["values"]["Veteran status"] == "I am not a protected veteran"
    assert out["values"]["Email"] == "a@example.com"
