"""iCIMS "Jibe" career sites (careers.<company>.com/careers-home/jobs).

The page renders its listings in the browser, so a plain fetch finds nothing and
the company used to fall back to a slow browser crawl of every listing. The page
reads them from a public JSON endpoint on the same host, ``<origin>/api/jobs``,
paginated by ``page``/``limit`` and carrying the full description. The board
token is the site's origin.
"""

from __future__ import annotations

import html
import re

import httpx

from core.models import JobRecord

from ..watchlist import CompanyConfig

PAGE_SIZE = 100
MAX_PAGES = 50          # 5,000 postings: far past any one company's board
_TAGS = re.compile(r"<[^>]+>")


def _text(*parts: str) -> str:
    joined = "\n\n".join(p for p in parts if p)
    joined = re.sub(r"<(br|/p|/li|/div)\s*/?>", "\n", joined, flags=re.I)
    return re.sub(r"[ \t]+", " ", html.unescape(_TAGS.sub(" ", joined))).strip()


class JibeAdapter:
    ats = "jibe"

    def fetch(self, company: CompanyConfig, client: httpx.Client) -> list[JobRecord]:
        origin = company.board.rstrip("/")
        jobs: list[JobRecord] = []
        for page in range(1, MAX_PAGES + 1):
            resp = client.get(f"{origin}/api/jobs", params={"page": page, "limit": PAGE_SIZE},
                              timeout=30)
            resp.raise_for_status()
            payload = resp.json()
            batch = payload.get("jobs") or []
            for item in batch:
                j = item.get("data", item)
                slug = str(j.get("slug") or j.get("req_id") or "")
                if not slug or not j.get("title"):
                    continue
                jobs.append(JobRecord(
                    company=company.name,
                    job_id=slug,
                    title=str(j.get("title", "")),
                    # The company's own page for the posting; its Apply button
                    # leads into the iCIMS form.
                    jd_url=f"{origin}/careers-home/jobs/{slug}",
                    jd_text=_text(j.get("description", ""), j.get("responsibilities", ""),
                                  j.get("qualifications", "")) or str(j.get("title", "")),
                    location=str(j.get("full_location") or j.get("location_name") or ""),
                    ats=self.ats,
                    posted_at=str(j.get("posted_date") or ""),
                ))
            if not batch or len(jobs) >= int(payload.get("totalCount") or 0):
                break
        return jobs
