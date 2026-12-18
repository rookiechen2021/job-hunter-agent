from __future__ import annotations

import logging
import re
from urllib.parse import quote_plus

import httpx
from bs4 import BeautifulSoup

from job_hunter.storage.models import RawJob

from .base import BaseBoardCollector, html_to_text

logger = logging.getLogger(__name__)


class SeekAustraliaCollector(BaseBoardCollector):
    """Best-effort public collector for SEEK Australia search API."""

    source_name = "seek_au"

    QUERIES = (
        ("AI Agent Engineer", "All Sydney NSW"),
        ("LLM Engineer Python", "All Melbourne VIC"),
        ("Generative AI Engineer", "All Australia"),
        ("Java Spring AI Engineer", "All Sydney NSW"),
    )

    async def fetch_jobs(self, client: httpx.AsyncClient) -> list[RawJob]:
        url = "https://www.seek.com.au/api/chalice-search/v4/search"
        deduped: dict[str, RawJob] = {}
        for keywords, where in self.QUERIES:
            try:
                resp = await client.get(
                    url,
                    params={
                        "siteKey": "AU-Main",
                        "keywords": keywords,
                        "where": where,
                        "page": 1,
                        "pageSize": 20,
                        "sortmode": "ListedDate",
                    },
                    headers={"Accept": "application/json", "Referer": "https://www.seek.com.au/"},
                    timeout=18.0,
                )
                resp.raise_for_status()
                payload = resp.json()
            except Exception as exc:
                logger.info("SEEK AU collector skipped for '%s': %s", keywords, exc)
                continue

            for item in payload.get("data", []):
                job_id = str(item.get("id") or "")
                advertiser = (item.get("advertiser") or {}).get("description") or "Unknown Employer"
                loc = item.get("location") or where
                teaser = item.get("teaser") or ""
                bullets = "\n".join(f"- {b}" for b in (item.get("bulletPoints") or []))
                desc = f"{teaser}\n{bullets}".strip()
                work_types = item.get("workTypes") or []
                deduped[job_id or f"{advertiser}|{item.get('title')}"] = RawJob(
                    source=self.source_name,
                    external_id=job_id,
                    company=advertiser.strip(),
                    title=(item.get("title") or "").strip(),
                    location=f"{loc}, Australia",
                    url=f"https://www.seek.com.au/job/{job_id}" if job_id else "",
                    description=desc,
                    salary=item.get("salary") or "",
                    work_mode=", ".join(work_types).lower() if isinstance(work_types, list) else "",
                    posted_at=item.get("listingDate") or "",
                    mnc=False,
                    company_visa_friendly=False,
                )
        return list(deduped.values())


class LinkedInPublicCollector(BaseBoardCollector):
    """Best-effort public LinkedIn guest jobs collector for China & Australia."""

    source_name = "linkedin_public"

    SEARCHES = (
        ("AI Agent Engineer", "Shanghai, China"),
        ("LLM Engineer", "Shenzhen, China"),
        ("AI Engineer Python", "Sydney, New South Wales, Australia"),
        ("Generative AI Engineer", "Melbourne, Victoria, Australia"),
    )

    async def fetch_jobs(self, client: httpx.AsyncClient) -> list[RawJob]:
        base = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobs"
        deduped: dict[str, RawJob] = {}
        for keywords, location in self.SEARCHES:
            try:
                resp = await client.get(
                    base,
                    params={
                        "keywords": keywords,
                        "location": location,
                        "f_TPR": "r604800",  # Past week
                        "start": 0,
                    },
                    timeout=18.0,
                )
                if resp.status_code != 200:
                    logger.info("LinkedIn public returned HTTP %s for %s / %s", resp.status_code, keywords, location)
                    continue
            except Exception as exc:
                logger.info("LinkedIn public collector skipped for %s: %s", keywords, exc)
                continue

            soup = BeautifulSoup(resp.text, "lxml")
            for card in soup.select("li"):
                title_el = card.select_one("h3.base-search-card__title")
                company_el = card.select_one("h4.base-search-card__subtitle")
                loc_el = card.select_one("span.job-search-card__location")
                link_el = card.select_one("a.base-card__full-link")
                time_el = card.select_one("time")
                if not title_el or not company_el:
                    continue
                url = (link_el.get("href") or "").split("?")[0] if link_el else ""
                m = re.search(r"-(\d+)/?$", url)
                ext_id = m.group(1) if m else url
                title = title_el.get_text(strip=True)
                company = company_el.get_text(strip=True)
                loc_text = loc_el.get_text(strip=True) if loc_el else location
                deduped[ext_id or f"{company}|{title}"] = RawJob(
                    source=self.source_name,
                    external_id=ext_id,
                    company=company,
                    title=title,
                    location=loc_text,
                    url=url,
                    description=f"LinkedIn public listing for {title} at {company} ({loc_text}).",
                    posted_at=time_el.get("datetime", "") if time_el else "",
                    mnc=False,
                    company_visa_friendly=False,
                )
        return list(deduped.values())


class AdzunaAustraliaCollector(BaseBoardCollector):
    """Official Adzuna Australia API collector (enabled when ADZUNA_APP_ID & KEY are set)."""

    source_name = "adzuna_au"

    QUERIES = ("AI Agent Engineer", "LLM Python Engineer", "Generative AI", "Java Spring Engineer")

    def __init__(self, app_id: str, app_key: str) -> None:
        self.app_id = app_id
        self.app_key = app_key

    async def fetch_jobs(self, client: httpx.AsyncClient) -> list[RawJob]:
        if not self.app_id or not self.app_key:
            return []
        deduped: dict[str, RawJob] = {}
        for query in self.QUERIES:
            url = "https://api.adzuna.com/v1/api/jobs/au/search/1"
            try:
                resp = await client.get(
                    url,
                    params={
                        "app_id": self.app_id,
                        "app_key": self.app_key,
                        "results_per_page": 20,
                        "what": query,
                        "sort_by": "date",
                    },
                    timeout=18.0,
                )
                resp.raise_for_status()
                payload = resp.json()
            except Exception as exc:
                logger.warning("Adzuna AU query '%s' failed: %s", query, exc)
                continue

            for item in payload.get("results", []):
                job_id = str(item.get("id") or "")
                company = (item.get("company") or {}).get("display_name") or "Unknown"
                location = (item.get("location") or {}).get("display_name") or "Australia"
                sal_min = item.get("salary_min")
                sal_max = item.get("salary_max")
                salary = f"AUD {int(sal_min):,} - {int(sal_max):,}" if sal_min and sal_max else ""
                deduped[job_id or f"{company}|{item.get('title')}"] = RawJob(
                    source=self.source_name,
                    external_id=job_id,
                    company=company.strip(),
                    title=(item.get("title") or "").strip(),
                    location=f"{location}, Australia",
                    url=item.get("redirect_url") or "",
                    description=html_to_text(item.get("description") or ""),
                    salary=salary,
                    posted_at=item.get("created") or "",
                    mnc=False,
                    company_visa_friendly=False,
                )
        return list(deduped.values())


class RemoteBoardsCollector(BaseBoardCollector):
    """Public JSON remote AI job boards (Remotive + Himalayas) filtered for APAC/AU/Global."""

    source_name = "remote_boards"

    async def fetch_jobs(self, client: httpx.AsyncClient) -> list[RawJob]:
        jobs: list[RawJob] = []
        # 1. Remotive public API
        try:
            resp = await client.get(
                "https://remotive.com/api/remote-jobs",
                params={"search": "AI", "limit": 40},
                timeout=18.0,
            )
            resp.raise_for_status()
            for item in resp.json().get("jobs", []):
                loc = item.get("candidate_required_location") or "Worldwide"
                jobs.append(
                    RawJob(
                        source="remotive",
                        external_id=str(item.get("id") or ""),
                        company=(item.get("company_name") or "").strip(),
                        title=(item.get("title") or "").strip(),
                        location=loc,
                        url=item.get("url") or "",
                        description=html_to_text(item.get("description") or ""),
                        salary=item.get("salary") or "",
                        work_mode="remote",
                        posted_at=item.get("publication_date") or "",
                        mnc=True,
                        company_visa_friendly=False,
                    )
                )
        except Exception as exc:
            logger.info("Remotive collector skipped: %s", exc)

        # 2. Himalayas public API
        try:
            resp = await client.get(
                "https://himalayas.app/jobs/api",
                params={"limit": 40},
                timeout=18.0,
            )
            resp.raise_for_status()
            for item in resp.json().get("jobs", []):
                restrictions = item.get("locationRestrictions") or []
                loc = ", ".join(restrictions) if restrictions else "Worldwide Remote"
                jobs.append(
                    RawJob(
                        source="himalayas",
                        external_id=str(item.get("guid") or item.get("applicationLink") or ""),
                        company=(item.get("companyName") or "").strip(),
                        title=(item.get("title") or "").strip(),
                        location=loc,
                        url=item.get("applicationLink") or item.get("guid") or "",
                        description=html_to_text(item.get("description") or item.get("excerpt") or ""),
                        work_mode="remote",
                        posted_at=str(item.get("pubDate") or ""),
                        mnc=True,
                        company_visa_friendly=False,
                    )
                )
        except Exception as exc:
            logger.info("Himalayas collector skipped: %s", exc)

        return jobs
