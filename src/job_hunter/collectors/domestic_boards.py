from __future__ import annotations

import logging
from typing import Any

import httpx

from job_hunter.storage.models import CompanyTarget, RawJob

from .base import BaseCompanyCollector, html_to_text

logger = logging.getLogger(__name__)

# Mapping of common Chinese city names to Tencent Careers cityId codes
TENCENT_CITY_CODES: dict[str, str] = {
    "深圳": "1",
    "北京": "2",
    "上海": "3",
    "成都": "4",
    "广州": "5",
    "杭州": "8",
    "香港": "7",
    "武汉": "21",
    "南京": "22",
    "厦门": "23",
    "西安": "24",
    "苏州": "25",
}

INTERN_EXCLUDE_KEYWORDS = ("实习", "校招", "应届", "北斗计划", "青云计划", "intern")


def _parse_target_cities(raw: Any) -> list[str]:
    if isinstance(raw, list):
        cities = [str(c).strip().rstrip("市") for c in raw if str(c).strip()]
    else:
        cities = [c.strip().rstrip("市") for c in str(raw or "").split(",") if c.strip()]
    return cities or ["广州", "深圳"]


def _is_intern_or_campus(title: str) -> bool:
    lower = (title or "").lower()
    return any(k in lower for k in INTERN_EXCLUDE_KEYWORDS)


def _matches_target_city(locations: list[str], target_cities: list[str]) -> bool:
    if not target_cities:
        return True
    joined = " ".join(locations)
    return any(city in joined for city in target_cities)


class TencentCareersCollector(BaseCompanyCollector):
    """
    Config-driven direct JSON collector for Tencent Social Recruitment (careers.tencent.com).
    Configured via config/companies.yaml (provider: tencent).
    """

    provider_name = "tencent"
    ENDPOINT = "https://careers.tencent.com/tencentcareer/api/post/Query"
    DEFAULT_QUERIES = ["Agent", "大模型", "RAG", "AI应用", "Python", "Java微服务"]

    async def fetch_company(
        self, client: httpx.AsyncClient, company: CompanyTarget
    ) -> list[RawJob]:
        target_cities = _parse_target_cities(company.extra.get("cities", "广州,深圳"))
        queries = company.extra.get("queries") or self.DEFAULT_QUERIES
        page_size = int(company.extra.get("page_size", 15))

        city_ids = [
            TENCENT_CITY_CODES[c]
            for c in target_cities
            if c in TENCENT_CITY_CODES
        ]
        city_param = ",".join(city_ids) if city_ids else "1,5"

        jobs: list[RawJob] = []
        seen_ids: set[str] = set()

        for kw in queries:
            try:
                resp = await client.get(
                    self.ENDPOINT,
                    params={
                        "keyword": kw,
                        "cityId": city_param,
                        "pageIndex": 1,
                        "pageSize": page_size,
                        "language": "zh-cn",
                        "area": "cn",
                    },
                    timeout=18.0,
                )
                if resp.status_code != 200:
                    continue
                payload = resp.json()
            except Exception as exc:
                logger.debug("Tencent query '%s' failed: %s", kw, exc)
                continue

            posts = (payload.get("Data") or {}).get("Posts") or []
            for item in posts:
                post_id = str(item.get("PostId") or item.get("RecruitPostId") or "").strip()
                title = (item.get("RecruitPostName") or "").strip()
                if not post_id or not title or post_id in seen_ids:
                    continue
                if _is_intern_or_campus(title):
                    continue

                location = (item.get("LocationName") or "").strip()
                if location and not _matches_target_city([location], target_cities):
                    continue

                seen_ids.add(post_id)
                bg = (item.get("BGName") or "").strip()
                product = (item.get("ProductName") or "").strip()
                years = (item.get("RequireWorkYearsName") or "").strip()
                category = (item.get("CategoryName") or "").strip()
                resp_text = html_to_text(item.get("Responsibility") or "")

                meta_parts = [p for p in [bg, product, category, years] if p]
                description = (
                    f"[腾讯社招 | {' / '.join(meta_parts)}]\n{resp_text}"
                    if meta_parts
                    else resp_text
                )
                post_url = (item.get("PostURL") or "").strip()
                if post_url.startswith("http://"):
                    post_url = "https://" + post_url[len("http://") :]
                if not post_url:
                    post_url = f"https://careers.tencent.com/jobdesc.html?postId={post_id}"

                jobs.append(
                    RawJob(
                        source=f"tencent:{company.token}",
                        external_id=post_id,
                        company=company.name,
                        title=title,
                        location=f"{location}, China" if location else "深圳/广州, China",
                        url=post_url,
                        description=description,
                        department=bg,
                        posted_at=str(item.get("LastUpdateTime") or ""),
                        mnc=company.mnc,
                        company_visa_friendly=company.visa_friendly,
                    )
                )

        return jobs


class NetEaseCareersCollector(BaseCompanyCollector):
    """
    Config-driven direct JSON collector for NetEase Social Recruitment (hr.163.com).
    Configured via config/companies.yaml (provider: netease).
    """

    provider_name = "netease"
    ENDPOINT = "https://hr.163.com/api/hr163/position/queryPage"
    DEFAULT_QUERIES = ["大模型", "Agent", "AI开发", "Python", "Java"]

    async def fetch_company(
        self, client: httpx.AsyncClient, company: CompanyTarget
    ) -> list[RawJob]:
        target_cities = _parse_target_cities(company.extra.get("cities", "广州,深圳"))
        queries = company.extra.get("queries") or self.DEFAULT_QUERIES
        page_size = int(company.extra.get("page_size", 30))

        jobs: list[RawJob] = []
        seen_ids: set[str] = set()

        for kw in queries:
            try:
                resp = await client.post(
                    self.ENDPOINT,
                    json={
                        "currentPage": 1,
                        "pageSize": page_size,
                        "keyword": kw,
                        "workType": "0",
                    },
                    timeout=18.0,
                )
                if resp.status_code != 200:
                    continue
                payload = resp.json()
            except Exception as exc:
                logger.debug("NetEase query '%s' failed: %s", kw, exc)
                continue

            rows = (payload.get("data") or {}).get("list") or []
            for item in rows:
                job_id = str(item.get("id") or "").strip()
                title = (item.get("name") or "").strip()
                if not job_id or not title or job_id in seen_ids:
                    continue
                if _is_intern_or_campus(title):
                    continue

                places = [str(p) for p in (item.get("workPlaceNameList") or []) if p]
                if not _matches_target_city(places, target_cities):
                    continue

                seen_ids.add(job_id)
                dep = (item.get("firstDepName") or "").strip()
                years = (item.get("reqWorkYearsName") or "").strip()
                edu = (item.get("reqEducationName") or "").strip()
                desc_body = html_to_text(item.get("description") or "")
                req_body = html_to_text(item.get("requirement") or "")

                header_parts = [p for p in [dep, years, edu] if p]
                sections = []
                if header_parts:
                    sections.append(f"[网易社招 | {' / '.join(header_parts)}]")
                if desc_body:
                    sections.append(f"岗位职责：\n{desc_body}")
                if req_body:
                    sections.append(f"任职要求：\n{req_body}")

                location_str = " / ".join(places) if places else "广州/深圳"
                jobs.append(
                    RawJob(
                        source=f"netease:{company.token}",
                        external_id=job_id,
                        company=company.name,
                        title=title,
                        location=f"{location_str}, China",
                        url=f"https://hr.163.com/job-detail.html?id={job_id}",
                        description="\n\n".join(sections),
                        department=dep,
                        posted_at=str(item.get("updateTime") or ""),
                        mnc=company.mnc,
                        company_visa_friendly=company.visa_friendly,
                    )
                )

        return jobs


class MeituanCareersCollector(BaseCompanyCollector):
    """
    Config-driven direct JSON collector for Meituan Social Recruitment (zhaopin.meituan.com).
    Configured via config/companies.yaml (provider: meituan).
    """

    provider_name = "meituan"
    ENDPOINT = "https://zhaopin.meituan.com/api/official/job/getJobList"
    DEFAULT_QUERIES = ["Agent", "大模型", "Python", "Java"]

    async def fetch_company(
        self, client: httpx.AsyncClient, company: CompanyTarget
    ) -> list[RawJob]:
        target_cities = _parse_target_cities(company.extra.get("cities", "广州,深圳"))
        queries = company.extra.get("queries") or self.DEFAULT_QUERIES
        page_size = int(company.extra.get("page_size", 30))

        jobs: list[RawJob] = []
        seen_ids: set[str] = set()

        for kw in queries:
            try:
                resp = await client.post(
                    self.ENDPOINT,
                    json={
                        "page": {"pageNo": 1, "pageSize": page_size},
                        "keywords": kw,
                        "jobShareType": "1",
                        "cityList": [],
                    },
                    timeout=18.0,
                )
                if resp.status_code != 200:
                    continue
                payload = resp.json()
            except Exception as exc:
                logger.debug("Meituan query '%s' failed: %s", kw, exc)
                continue

            rows = (payload.get("data") or {}).get("list") or []
            for item in rows:
                job_id = str(item.get("jobUnionId") or item.get("id") or "").strip()
                title = (item.get("name") or "").strip()
                if not job_id or not title or job_id in seen_ids:
                    continue
                if _is_intern_or_campus(title):
                    continue

                city_objs: list[dict[str, Any]] = item.get("cityList") or []
                places = [
                    str(c.get("name"))
                    for c in city_objs
                    if isinstance(c, dict) and c.get("name")
                ]
                if not _matches_target_city(places, target_cities):
                    continue

                seen_ids.add(job_id)
                duty = html_to_text(item.get("jobDuty") or "")
                req = html_to_text(item.get("jobRequirement") or "")
                raw_dept = item.get("department") or item.get("firstDepartment") or ""
                if isinstance(raw_dept, list):
                    dept = " / ".join(
                        str(d.get("name") if isinstance(d, dict) else d)
                        for d in raw_dept
                        if d
                    ).strip()
                elif isinstance(raw_dept, dict):
                    dept = str(raw_dept.get("name") or "").strip()
                else:
                    dept = str(raw_dept).strip()

                sections = []
                if dept:
                    sections.append(f"[美团社招 | {dept}]")
                if duty:
                    sections.append(f"岗位职责：\n{duty}")
                if req:
                    sections.append(f"任职要求：\n{req}")

                location_str = " / ".join(places) if places else "广州/深圳"
                jobs.append(
                    RawJob(
                        source=f"meituan:{company.token}",
                        external_id=job_id,
                        company=company.name,
                        title=title,
                        location=f"{location_str}, China",
                        url=f"https://zhaopin.meituan.com/web/position/detail?jobUnionId={job_id}&highlightType=social",
                        description="\n\n".join(sections),
                        department=dept,
                        posted_at=str(item.get("firstPostTime") or ""),
                        mnc=company.mnc,
                        company_visa_friendly=company.visa_friendly,
                    )
                )

        return jobs
