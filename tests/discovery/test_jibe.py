"""iCIMS Jibe career sites: detection and the /api/jobs feed. Offline."""

from __future__ import annotations

import httpx

from discovery.adapters import ADAPTERS
from discovery.resolver import resolve
from discovery.watchlist import CompanyConfig

ORIGIN = "https://careers.acme.example"
PAGE = "<html><script src='https://cdn.jibecdn.com/x.js'></script>Powered by Jibe</html>"


def _job(n: int) -> dict:
    return {"data": {"slug": str(n), "req_id": str(n), "title": f"Software Engineer {n}",
                     "description": "<p>Build &amp; ship.</p>", "qualifications": "<li>Python</li>",
                     "full_location": "Austin, Texas", "posted_date": "2026-12-01T00:00:00+0000"}}


def _client(total: int, page_html: str = PAGE, api: bool = True) -> httpx.Client:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/jobs" and api:
            page, limit = int(req.url.params["page"]), int(req.url.params["limit"])
            ids = range((page - 1) * limit + 1, min(page * limit, total) + 1)
            return httpx.Response(200, json={"jobs": [_job(i) for i in ids], "totalCount": total})
        if req.url.path == "/api/jobs":
            return httpx.Response(404)
        return httpx.Response(200, text=page_html)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_detected_from_the_page_and_its_api():
    m = resolve(f"{ORIGIN}/careers-home/jobs", _client(3), name="Acme")
    assert (m.ats, m.board) == ("jibe", ORIGIN)


def test_a_page_that_only_mentions_jibe_is_not_a_feed():
    m = resolve(f"{ORIGIN}/careers-home/jobs", _client(3, api=False), name="Acme")
    assert m.ats != "jibe"


def test_reads_every_page_with_its_description():
    company = CompanyConfig(name="Acme", careers_url=f"{ORIGIN}/careers-home/jobs",
                            ats="jibe", board=ORIGIN)
    jobs = ADAPTERS["jibe"].fetch(company, _client(230))
    assert len(jobs) == 230 and len({j.job_id for j in jobs}) == 230
    first = jobs[0]
    assert first.jd_url == f"{ORIGIN}/careers-home/jobs/1"
    assert "Build & ship." in first.jd_text and "Python" in first.jd_text
    assert first.location == "Austin, Texas" and first.posted_at.startswith("2026-12-01")
