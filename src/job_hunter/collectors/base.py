from __future__ import annotations

import html
import re
from abc import ABC, abstractmethod

import httpx
from bs4 import BeautifulSoup

from job_hunter.storage.models import CompanyTarget, RawJob

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
}


def html_to_text(raw_html: str) -> str:
    """Convert HTML job descriptions into clean, readable plain text."""
    if not raw_html:
        return ""
    unescaped = html.unescape(raw_html)
    if "<" in unescaped and ">" in unescaped:
        soup = BeautifulSoup(unescaped, "lxml")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        text = soup.get_text(separator="\n")
    else:
        text = unescaped
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return cleaned[:12000]


class BaseCompanyCollector(ABC):
    """Plugin interface for direct company ATS collectors."""

    provider_name: str = ""

    @abstractmethod
    async def fetch_company(
        self, client: httpx.AsyncClient, company: CompanyTarget
    ) -> list[RawJob]:
        """Fetch open roles from a single company's career portal."""


class BaseBoardCollector(ABC):
    """Plugin interface for multi-company public job boards or custom scrapers."""

    source_name: str = ""

    @abstractmethod
    async def fetch_jobs(self, client: httpx.AsyncClient) -> list[RawJob]:
        """Fetch jobs from an external job board or API."""
