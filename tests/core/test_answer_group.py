"""One answer for the same question from several employers.

The endpoint types one answer into several real applications, so what it
refuses matters more than what it does: an application that is not waiting, or
whose gate asks something else, is never answered, whatever the page sent.
"""
from types import SimpleNamespace

import pytest

import server
from core.config import get_settings
from core.models import AnswerScope

Q = "Have you ever been terminated or asked to resign from any previous employment?"


def gate(q):
    return {"question": f"A required Yes/No question on this application: '{q}' "
                        "It is not covered by any approved answer."}


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    rows = {
        "acme#1": {"pk": "acme#1", "company": "Acme", "status": "needs_human",
                   "gate_pending": gate(Q)},
        "globex#2": {"pk": "globex#2", "company": "Globex", "status": "needs_human",
                     "gate_pending": gate(Q)},
        "initech#3": {"pk": "initech#3", "company": "Initech", "status": "needs_human",
                      "gate_pending": gate("Are you open to travel?")},
        "hooli#4": {"pk": "hooli#4", "company": "Hooli", "status": "applied",
                    "gate_pending": gate(Q)},
    }
    banked, resumed = [], []
    stores = SimpleNamespace(
        tracking=SimpleNamespace(get=lambda pk: rows.get(pk)),
        answer_bank=SimpleNamespace(put=lambda q, a, scope, **kw: banked.append((q, a, scope, kw))))
    monkeypatch.setattr(server, "make_stores", lambda *a: stores)
    monkeypatch.setattr("agent.run.resume_job",
                        lambda pk, answer, **kw: resumed.append((pk, answer, kw)))
    routes = {(r.path, next(iter(r.methods))): r.endpoint
              for r in server.create_app().routes if hasattr(r, "endpoint") and r.methods}

    def send(body):
        tasks = SimpleNamespace(add_task=lambda fn, *a, **kw: fn(*a, **kw))
        return routes[("/actions/answer-group", "POST")](body, tasks)

    yield send, banked, resumed, rows
    get_settings.cache_clear()


def group_of(row):
    from core import needs

    return needs.classify(row["gate_pending"]["question"]).group


def test_one_answer_reaches_every_application_that_asked_and_is_saved_once(board):
    send, banked, resumed, rows = board
    got = send({"group": group_of(rows["acme#1"]), "answer": "No",
                "pks": ["acme#1", "globex#2"]})
    assert got["ok"] and got["answered"] == 2 and got["saved_as"] == Q
    assert banked == [(Q, "No", AnswerScope.GLOBAL, {"company": None, "source": "dashboard"})]
    assert resumed == [("acme#1", "No", {"bank": False}), ("globex#2", "No", {"bank": False})]


def test_an_application_that_asked_something_else_is_never_answered(board):
    send, banked, resumed, rows = board
    got = send({"group": group_of(rows["acme#1"]), "answer": "No",
                "pks": ["acme#1", "initech#3", "hooli#4", "nobody#9"]})
    assert got["answered"] == 1 and got["skipped"] == ["initech#3", "hooli#4", "nobody#9"]
    assert [pk for pk, *_ in resumed] == ["acme#1"]


def test_nothing_is_saved_when_no_application_still_asks_it(board):
    send, banked, resumed, rows = board
    got = send({"group": group_of(rows["acme#1"]), "answer": "No", "pks": ["hooli#4"]})
    assert got["ok"] is False and banked == [] and resumed == []


@pytest.mark.parametrize("answer", ["", "   ", "approved"])
def test_a_blank_answer_is_not_an_answer(board, answer):
    send, banked, resumed, rows = board
    got = send({"group": group_of(rows["acme#1"]), "answer": answer, "pks": ["acme#1"]})
    assert got["ok"] is False and banked == [] and resumed == []


def test_a_question_about_one_employer_stays_with_that_employer(board):
    send, banked, _, rows = board
    for pk in ("acme#1", "globex#2"):
        rows[pk]["company"] = "Acme"
        rows[pk]["gate_pending"] = gate("Is your current employer a customer of Acme?")
    send({"group": group_of(rows["acme#1"]), "answer": "No", "pks": ["acme#1", "globex#2"]})
    assert banked[0][2] == AnswerScope.COMPANY and banked[0][3]["company"] == "Acme"
