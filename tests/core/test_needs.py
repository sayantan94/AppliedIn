"""Grouping "Needs you": one answer may only ever reach the SAME question.

An answer typed once is entered into several real applications. So the test
that matters is the negative one: questions that resemble each other are not
merged, and anything that is not a single form question is never groupable.
"""
from core import needs


def gate(q, extra=""):
    return f"Acme's Workday application has a required Yes/No question: '{q}' {extra}"


def test_the_same_question_from_two_employers_is_one_group():
    a = needs.classify(gate("Have you ever been terminated or asked to resign?"))
    b = needs.classify('Globex asks: "have you ever been terminated, or asked to resign?" '
                       "This is not covered by any approved answer.")
    assert a.kind == b.kind == needs.QUESTION
    assert a.group == b.group != ""
    assert a.label == "Have you ever been terminated or asked to resign?"
    assert a.choices == ("Yes", "No") and b.choices == ()


def test_questions_that_only_resemble_each_other_stay_apart():
    a = needs.classify(gate("Do you currently hold an active U.S. security clearance?"))
    b = needs.classify(gate("Are you eligible for a U.S. security clearance?"))
    c = needs.classify(gate("Do you have experience with C++?"))
    d = needs.classify(gate("Do you have experience with C#?"))
    assert len({a.group, b.group, c.group, d.group}) == 4


def test_two_questions_in_one_gate_are_never_groupable():
    got = needs.classify("The form asks 'Are you authorized to work in the US?' "
                         "and 'What is your notice period?' and I have neither.")
    assert got.kind == needs.SEVERAL and got.group == ""


def test_a_long_question_is_still_read_as_one_question():
    q = ("Are you currently bound by any agreements with a current or former employer "
         "that may restrict your ability to work for Scale AI or perform the duties of "
         "the position for which you are applying?")
    got = needs.classify(gate(q))
    assert got.kind == needs.QUESTION and got.label == q


def test_situations_that_typing_cannot_answer_are_not_questions():
    verify = needs.classify(
        "Workday created a new account but requires email verification before sign-in "
        "is allowed ('Verify your account before you sign in?'). Please click the link.")
    account = needs.classify("An account already exists for this email and requires a "
                             "password. I won't reset one. 'Forgot your password?'")
    wrong = needs.classify("The URL opens a posting for Product Designer. This does not "
                           "match the stated company.")
    clearance = needs.classify("The role requires a current Top Secret clearance and US "
                               "citizenship, which conflicts with the approved profile.")
    assert [verify.kind, account.kind, wrong.kind, clearance.kind] == [
        needs.VERIFY, needs.ACCOUNT, needs.MISMATCH, needs.ELIGIBILITY]
    assert not any(n.group for n in (verify, account, wrong, clearance))


def test_an_apostrophe_inside_a_word_does_not_open_a_quote():
    got = needs.classify("The form doesn't load and I can't continue. What should I do?")
    assert got.kind == needs.OTHER and got.group == ""


def test_every_kind_has_a_title_and_a_place_in_the_order():
    kinds = {needs.QUESTION, needs.SEVERAL, needs.VERIFY, needs.ACCOUNT,
             needs.ELIGIBILITY, needs.MISMATCH, needs.OTHER}
    assert kinds == set(needs.TITLES) == set(needs.HINTS) == set(needs.ORDER)
