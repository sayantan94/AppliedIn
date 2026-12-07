"""Reading one-time codes from the owner's mailbox. Offline: no IMAP server."""

from __future__ import annotations

import email.utils
import time
from email.message import EmailMessage

from core import mail_codes
from tools.render import sanitize_latex


def _msg(body: str, *, to: str = "me+acme@gmail.com", subject: str = "Your code",
         at: float | None = None, html: bool = False) -> EmailMessage:
    m = EmailMessage()
    m["To"], m["From"], m["Subject"] = to, "no-reply@portal.example", subject
    m["Date"] = email.utils.formatdate(at if at is not None else time.time())
    if html:
        m.set_content(body, subtype="html")
    else:
        m.set_content(body)
    return m


def test_finds_the_code_in_common_wordings():
    assert mail_codes.find_code("Your verification code is 482913.") == "482913"
    assert mail_codes.find_code("482913 is your one-time passcode") == "482913"
    assert mail_codes.find_code("Enter this code: 0042 to continue") == "0042"


def test_refuses_when_unclear():
    assert mail_codes.find_code("Thanks for applying to job 123456.") == ""
    assert mail_codes.find_code("Your code is 111111. Old code 222222.") == ""


def test_ignores_a_year_beside_the_word_confirm():
    assert mail_codes.find_code("Code: 731904 · © 2026 confirm your email") == "731904"


def test_html_mail_is_read():
    m = _msg("<p>Your security code</p><div><b>650021</b></div>", html=True)
    assert mail_codes.code_in(m, since=time.time() - 30) == "650021"


def test_only_mail_after_the_wait_began():
    old = _msg("Your code is 123456", at=time.time() - 3600)
    assert mail_codes.code_in(old, since=time.time() - 30) == ""


def test_must_be_addressed_to_the_application_address():
    m = _msg("Your code is 123456", to="me+other@gmail.com")
    assert mail_codes.code_in(m, since=time.time(), to_addr="me+acme@gmail.com") == ""
    assert mail_codes.code_in(m, since=time.time(), to_addr="ME+other@gmail.com") == "123456"


class _Secrets:
    def __init__(self):
        self.data = {}

    def get_json(self, name):
        return self.data.get(name)

    def put_json(self, name, obj):
        self.data[name] = obj


def test_password_never_shown_and_bad_login_not_saved(monkeypatch):
    s = _Secrets()

    def refuse(cfg):
        raise mail_codes.imaplib.IMAP4.error("AUTHENTICATIONFAILED")

    monkeypatch.setattr(mail_codes, "_connect", refuse)
    out = mail_codes.save(s, "me@gmail.com", "abcd efgh ijkl mnop")
    assert not out["ok"] and mail_codes.settings(s) is None

    class _Box:
        def logout(self):
            pass

    monkeypatch.setattr(mail_codes, "_connect", lambda cfg: _Box())
    out = mail_codes.save(s, "me@gmail.com", "abcd efgh ijkl mnop")
    assert out["ok"] and out["email"] == "me@gmail.com"
    assert "app_password" not in mail_codes.public(s)
    mail_codes.remove(s)
    assert mail_codes.public(s)["enabled"] is False


def test_latex_repair_extra_backslash_before_spacing():
    tex = "\\begin{document}\n{\\Huge NAME} \\\\\\[4pt]\nCity\n\\end{document}\n"
    assert "\\\\[4pt]" in sanitize_latex(tex) and "\\\\\\[" not in sanitize_latex(tex)


def test_latex_repair_drops_control_characters():
    tex = "\\begin{document}\n\\textbf{SDLC \x02Practices:} CI\n\\end{document}\n"
    assert "\x02" not in sanitize_latex(tex)


class _Box:
    """Just enough of an IMAP mailbox: messages oldest first."""

    def __init__(self, msgs):
        self.msgs, self.readonly = [m.as_bytes() for m in msgs], None

    def select(self, name, readonly=False):
        self.readonly = readonly

    def search(self, charset, *criteria):
        return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.msgs)))]

    def fetch(self, num, what):
        assert "PEEK" in what          # never marks anything read
        return "OK", [(b"1", self.msgs[int(num) - 1])]

    def logout(self):
        pass


def test_fetch_matches_each_wait_to_its_own_email(monkeypatch):
    now = time.time()
    box = _Box([_msg("Old code is 999999", at=now - 7200),
                _msg("Your code is 111111", to="me+acme@gmail.com", at=now - 20),
                _msg("Your code is 222222", to="me+beta@gmail.com", at=now - 10)])
    monkeypatch.setattr(mail_codes, "_connect", lambda cfg: box)
    got = mail_codes.fetch({}, [{"pk": "acme#1", "since": now - 60, "to": "me+acme@gmail.com"},
                                {"pk": "beta#2", "since": now - 60, "to": "me+beta@gmail.com"}])
    assert got == {"acme#1": "111111", "beta#2": "222222"}
    assert box.readonly is True
