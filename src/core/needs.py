"""What a "Needs you" item is really asking, so the same thing is asked once.

The applier stops with a paragraph: which company, which role, what happened and
what it needs. A board with 179 of those is 179 paragraphs to read, yet most are
a handful of situations repeated (an email to verify, a sign-in, a posting that
is the wrong role) and a few are the same form question from several employers.

This reads each paragraph and says two things about it:

  * its KIND, which only decides where the item is shown and which actions are
    offered next to it;
  * for a single form question, a GROUP: the question itself, normalised. Items
    in one group may take one answer.

The second is the one that matters. An answer given once is typed into several
real applications, so a group is the SAME question, word for word once case and
punctuation are set aside. Questions that merely resemble each other ("do you
hold a clearance?", "are you eligible for one?") stay apart: they are shown
side by side under one kind, and answered separately. Nothing here calls a
model, so what counts as "the same question" is decided in code and tested.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from core.ids import normalize_label

# Kinds, in the order the page shows them.
QUESTION = "question"        # one form question with no approved answer
SEVERAL = "several"          # more than one question in the same gate
VERIFY = "verify"            # an email to confirm before it can continue
ACCOUNT = "account"          # a sign-in, a password, an account to create
ELIGIBILITY = "eligibility"  # clearance, citizenship, export control
MISMATCH = "mismatch"        # the posting is not what the board thinks it is
OTHER = "other"

TITLES = {
    QUESTION: "Questions to answer",
    SEVERAL: "Several questions at once",
    VERIFY: "Verify an email",
    ACCOUNT: "Sign-in or account",
    ELIGIBILITY: "Eligibility and clearance",
    MISMATCH: "Posting looks wrong",
    OTHER: "Everything else",
}
HINTS = {
    QUESTION: "The same question from several employers is asked once. Your answer "
              "is saved to this board's answers and used from then on.",
    SEVERAL: "Each of these needs more than one answer, so they are answered one at a time.",
    VERIFY: "Click the link in the email each employer sent, then continue.",
    ACCOUNT: "The employer's site wants a sign-in before the form appears.",
    ELIGIBILITY: "These roles ask about clearance, citizenship or export control.",
    MISMATCH: "The link opened a different role, a closed posting, or one outside "
              "what this board is looking for. Usually these are skipped.",
    OTHER: "",
}
ORDER = [QUESTION, SEVERAL, VERIFY, ACCOUNT, ELIGIBILITY, MISMATCH, OTHER]

# A quoted span, straight or curly quotes, up to a long form question. The
# lookarounds keep an apostrophe inside a word ("don't") from opening a quote.
_QUOTED = re.compile(r"""(?<![^\W_])['‘]([^'‘’]{4,400})['’](?![^\W_])"""
                     r"""|(?<![^\W_])["“]([^"“”]{4,400})["”](?![^\W_])""")
# A question the site asks the PERSON, not a link or button that happens to end
# in a question mark.
_NOT_A_FIELD = re.compile(r"^(forgot|need help|already have|don.t have|not you)\b", re.I)

_VERIFY = re.compile(r"verif(y|ication)[^.]{0,80}(e-?mail|inbox|link|account|code)"
                     r"|(e-?mail|inbox)[^.]{0,80}verif|\b\d-digit (verification )?code\b", re.I)
_ACCOUNT = re.compile(r"\bpassword\b|\bsign(ing)? in\b|\blog ?in\b|account already exists"
                      r"|create (an|one|a new) account|\bno saved session\b", re.I)
_MISMATCH = re.compile(
    r"does(n.t| not) match|not a fit|no longer (available|accepting|open)|doesn.t exist"
    r"|does not exist|has been (closed|filled|removed)|is (closed|expired)"
    r"|must be located in|is located in|no (web )?application form|mailto:"
    r"|different (role|company|posting)|not a job at", re.I)
_ELIGIBILITY = re.compile(r"clearance|u\.?s\.? (citizen|person)|citizenship|export[- ]control"
                          r"|\bitar\b|\bts/sci\b", re.I)
_YES_NO = re.compile(r"\byes\s*/\s*no\b|\byes or no\b", re.I)


@dataclass(frozen=True)
class Need:
    kind: str
    # The form question, as the employer worded it. Empty unless kind is QUESTION.
    label: str = ""
    # What items must share to take one answer. Empty means "answer on its own".
    group: str = ""
    choices: tuple[str, ...] = field(default=())

    def as_dict(self) -> dict:
        return {"kind": self.kind, "label": self.label, "group": self.group,
                "choices": list(self.choices)}


def questions_in(text: str) -> list[str]:
    """Every distinct form question the gate quotes, in the order it quotes them."""
    seen: dict[str, str] = {}
    for m in _QUOTED.finditer(text or ""):
        span = (m.group(1) or m.group(2) or "").strip()
        if span.endswith("?") and not _NOT_A_FIELD.match(span):
            seen.setdefault(normalize_label(span), span)
    return list(seen.values())


def classify(text: str) -> Need:
    text = text or ""
    asked = questions_in(text)
    # Order matters. An email to verify or a sign-in is not answered by typing,
    # whatever the page quoted, so those are settled first.
    if _VERIFY.search(text):
        return Need(VERIFY)
    if not asked and _ACCOUNT.search(text):
        return Need(ACCOUNT)
    if len(asked) == 1:
        label = asked[0]
        return Need(QUESTION, label=label, group=normalize_label(label),
                    choices=("Yes", "No") if _YES_NO.search(text) else ())
    if len(asked) > 1:
        return Need(SEVERAL)
    if _ACCOUNT.search(text):
        return Need(ACCOUNT)
    if _MISMATCH.search(text):
        return Need(MISMATCH)
    if _ELIGIBILITY.search(text):
        return Need(ELIGIBILITY)
    return Need(OTHER)
