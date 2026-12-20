from __future__ import annotations

import logging
from typing import Any

import httpx

from job_hunter.storage.models import CompanyTarget, RawJob

from .base import BaseCompanyCollector, html_to_text

logger = logging.getLogger(__name__)


class GreenhouseCollector(BaseCompanyCollector):
    provider_name = "greenhouse"

    async def fetch_company(
        self, client: httpx.AsyncClient, company: CompanyTarget
    ) -> list[RawJob]:
        url = f"https://boards-api.greenhouse.io/v1/boards/{company.token}/jobs"
        resp = await client.get(url, params={"content": "true"}, timeout=20.0)
        resp.raise_for_status()
        payload = resp.json()
        jobs: list[RawJob] = []
        for item in payload.get("jobs", []):
            location = (item.get("location") or {}).get("name", "")
            departments = [d.get("name", "") for d in item.get("departments", []) if d.get("name")]
            content = html_to_text(item.get("content", ""))
            jobs.append(
                RawJob(
                    source=f"greenhouse:{company.token}",
                    external_id=str(item.get("id", "")),
                    company=company.name,
                    title=item.get("title", "").strip(),
                    location=location.strip(),
                    url=item.get("absolute_url", ""),
                    description=content,
                    department=", ".join(departments),
                    posted_at=item.get("updated_at") or item.get("first_published") or "",
                    mnc=company.mnc,
                    company_visa_friendly=company.visa_friendly,
                )
            )
        return jobs


class LeverCollector(BaseCompanyCollector):
    provider_name = "lever"

    async def fetch_company(
        self, client: httpx.AsyncClient, company: CompanyTarget
    ) -> list[RawJob]:
        url = f"https://api.lever.co/v0/postings/{company.token}"
        resp = await client.get(url, params={"mode": "json"}, timeout=20.0)
        resp.raise_for_status()
        items = resp.json()
        if not isinstance(items, list):
            return []
        jobs: list[RawJob] = []
        for item in items:
            categories = item.get("categories") or {}
            location = categories.get("location") or ""
            all_locations = categories.get("allLocations") or []
            if not location and all_locations:
                location = ", ".join(str(x) for x in all_locations)
            desc_parts = [
                html_to_text(item.get("descriptionPlain") or item.get("description") or ""),
            ]
            for lst in item.get("lists") or []:
                desc_parts.append(f"{lst.get('text', '')}\n{html_to_text(lst.get('content', ''))}")
            if item.get("additionalPlain") or item.get("additional"):
                desc_parts.append(html_to_text(item.get("additionalPlain") or item.get("additional") or ""))
            jobs.append(
                RawJob(
                    source=f"lever:{company.token}",
                    external_id=str(item.get("id", "")),
                    company=company.name,
                    title=(item.get("text") or "").strip(),
                    location=location.strip(),
                    url=item.get("hostedUrl") or item.get("applyUrl") or "",
                    description="\n\n".join(p for p in desc_parts if p)[:12000],
                    department=categories.get("team") or categories.get("department") or "",
                    work_mode=(item.get("workplaceType") or "").lower(),
                    posted_at=str(item.get("createdAt") or ""),
                    mnc=company.mnc,
                    company_visa_friendly=company.visa_friendly,
                )
            )
        return jobs


class AshbyCollector(BaseCompanyCollector):
    provider_name = "ashby"

    async def fetch_company(
        self, client: httpx.AsyncClient, company: CompanyTarget
    ) -> list[RawJob]:
        url = f"https://api.ashbyhq.com/posting-api/job-board/{company.token}"
        resp = await client.get(url, params={"includeCompensation": "true"}, timeout=20.0)
        resp.raise_for_status()
        payload = resp.json()
        jobs: list[RawJob] = []
        for item in payload.get("jobs", []):
            loc_parts = [item.get("location") or ""]
            for sec in item.get("secondaryLocations") or []:
                if isinstance(sec, dict) and sec.get("location"):
                    loc_parts.append(sec["location"])
            location = "; ".join(p for p in loc_parts if p)
            work_mode = "remote" if item.get("isRemote") else (item.get("workplaceType") or "").lower()
            comp_summary = ""
            comp = item.get("compensation") or {}
            if isinstance(comp, dict) and comp.get("compensationTierSummary"):
                comp_summary = str(comp["compensationTierSummary"])
            jobs.append(
                RawJob(
                    source=f"ashby:{company.token}",
                    external_id=str(item.get("id", "")),
                    company=company.name,
                    title=(item.get("title") or "").strip(),
                    location=location.strip(),
                    url=item.get("jobUrl") or item.get("applyUrl") or "",
                    description=html_to_text(
                        item.get("descriptionPlain") or item.get("descriptionHtml") or ""
                    ),
                    department=item.get("department") or item.get("team") or "",
                    salary=comp_summary,
                    work_mode=work_mode,
                    posted_at=item.get("publishedAt") or "",
                    mnc=company.mnc,
                    company_visa_friendly=company.visa_friendly,
                )
            )
        return jobs


class SmartRecruitersCollector(BaseCompanyCollector):
    provider_name = "smartrecruiters"

    async def fetch_company(
        self, client: httpx.AsyncClient, company: CompanyTarget
    ) -> list[RawJob]:
        url = f"https://api.smartrecruiters.com/v1/companies/{company.token}/postings"
        jobs: list[RawJob] = []
        for query in ("AI", "Python", "Java", "Machine Learning"):
            try:
                resp = await client.get(
                    url,
                    params={"q": query, "limit": 50},
                    timeout=20.0,
                )
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                logger.debug("SmartRecruiters query %s failed for %s: %s", query, company.token, exc)
                continue
            payload = resp.json()
            for item in payload.get("content", []):
                loc = item.get("location") or {}
                loc_str = ", ".join(
                    p for p in [loc.get("city"), loc.get("region"), loc.get("country")] if p
                )
                if loc.get("remote"):
                    loc_str = f"{loc_str} (Remote)".strip()
                posting_id = str(item.get("id", ""))
                apply_url = (
                    f"https://jobs.smartrecruiters.com/{company.token}/{posting_id}"
                    if posting_id
                    else ""
                )
                dept = (item.get("department") or {}).get("label", "")
                jobs.append(
                    RawJob(
                        source=f"smartrecruiters:{company.token}",
                        external_id=posting_id,
                        company=company.name,
                        title=(item.get("name") or "").strip(),
                        location=loc_str,
                        url=apply_url,
                        description=(
                            f"Department: {dept}\n"
                            f"Experience Level: {(item.get('experienceLevel') or {}).get('label', '')}\n"
                            f"Location: {loc_str}"
                        ),
                        department=dept,
                        work_mode="remote" if loc.get("remote") else "",
                        posted_at=item.get("releasedDate") or "",
                        mnc=company.mnc,
                        company_visa_friendly=company.visa_friendly,
                    )
                )
        # Deduplicate within company across queries
        deduped: dict[str, RawJob] = {}
        for j in jobs:
            key = j.external_id or f"{j.title}|{j.location}"
            deduped[key] = j
        return list(deduped.values())


class WorkdayCollector(BaseCompanyCollector):
    provider_name = "workday"

    SEARCH_TERMS = ("AI", "LLM", "Python", "Java", "Machine Learning")

    async def fetch_company(
        self, client: httpx.AsyncClient, company: CompanyTarget
    ) -> list[RawJob]:
        extra: dict[str, Any] = company.extra or {}
        host = extra.get("host")
        tenant = extra.get("tenant") or company.token
        site = extra.get("site")
        if not host or not site:
            logger.warning("Workday company %s missing extra.host or extra.site", company.name)
            return []

        endpoint = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
        deduped: dict[str, RawJob] = {}

        for term in self.SEARCH_TERMS:
            body = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": term}
            try:
                resp = await client.post(
                    endpoint,
                    json=body,
                    headers={"Content-Type": "application/json", "Accept": "application/json"},
                    timeout=20.0,
                )
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                logger.debug("Workday %s search '%s' failed: %s", company.name, term, exc)
                continue
            data = resp.json()
            for item in data.get("jobPostings", []):
                ext_path = item.get("externalPath") or ""
                job_url = f"https://{host}/en-US/{site}{ext_path}" if ext_path else f"https://{host}/{site}"
                bullet = " | ".join(str(x) for x in (item.get("bulletFields") or []))
                key = ext_path or f"{item.get('title', '')}|{item.get('locationsText', '')}"
                deduped[key] = RawJob(
                    source=f"workday:{company.token}",
                    external_id=ext_path,
                    company=company.name,
                    title=(item.get("title") or "").strip(),
                    location=(item.get("locationsText") or "").strip(),
                    url=job_url,
                    description=bullet,
                    posted_at=item.get("postedOn") or "",
                    mnc=company.mnc,
                    company_visa_friendly=company.visa_friendly,
                )
        return list(deduped.values())


from .domestic_boards import (
    MeituanCareersCollector,
    NetEaseCareersCollector,
    TencentCareersCollector,
)

ATS_COLLECTORS: dict[str, BaseCompanyCollector] = {
    "greenhouse": GreenhouseCollector(),
    "lever": LeverCollector(),
    "ashby": AshbyCollector(),
    "smartrecruiters": SmartRecruitersCollector(),
    "workday": WorkdayCollector(),
    "tencent": TencentCareersCollector(),
    "netease": NetEaseCareersCollector(),
    "meituan": MeituanCareersCollector(),
}
