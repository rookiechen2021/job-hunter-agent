from __future__ import annotations

import asyncio
import logging
from typing import Sequence

import httpx

from job_hunter.config import Settings
from job_hunter.storage.models import CollectorRun, CompanyTarget, RawJob, utc_now_iso

from .ats import ATS_COLLECTORS
from .base import BaseBoardCollector, DEFAULT_HEADERS
from .public_boards import (
    AdzunaAustraliaCollector,
    LinkedInPublicCollector,
    RemoteBoardsCollector,
    SeekAustraliaCollector,
)

logger = logging.getLogger(__name__)


class CollectorManager:
    """Orchestrates concurrent ATS company collectors and public board collectors."""

    def __init__(
        self,
        settings: Settings,
        extra_board_collectors: Sequence[BaseBoardCollector] | None = None,
        concurrency: int = 8,
    ) -> None:
        self.settings = settings
        self.concurrency = concurrency
        self.board_collectors: list[BaseBoardCollector] = list(extra_board_collectors or [])
        if settings.enable_seek_public:
            self.board_collectors.append(SeekAustraliaCollector())
        if settings.enable_linkedin_public:
            self.board_collectors.append(LinkedInPublicCollector())
        if settings.adzuna_app_id and settings.adzuna_app_key:
            self.board_collectors.append(
                AdzunaAustraliaCollector(settings.adzuna_app_id, settings.adzuna_app_key)
            )
        if settings.enable_remote_boards:
            self.board_collectors.append(RemoteBoardsCollector())

    async def collect_all(
        self,
        companies: Sequence[CompanyTarget],
        include_public_boards: bool = True,
        skip_companies: set[str] | None = None,
    ) -> tuple[list[RawJob], list[CollectorRun]]:
        sem = asyncio.Semaphore(self.concurrency)
        all_jobs: list[RawJob] = []
        runs: list[CollectorRun] = []
        skip_keys = skip_companies or set()

        async with httpx.AsyncClient(
            headers=DEFAULT_HEADERS,
            follow_redirects=True,
            timeout=httpx.Timeout(25.0, connect=10.0),
        ) as client:

            async def _run_company(comp: CompanyTarget) -> tuple[list[RawJob], CollectorRun]:
                started = utc_now_iso()
                comp_key = " ".join((comp.name or "").strip().lower().split())
                if comp_key in skip_keys:
                    return [], CollectorRun(
                        source=f"{comp.provider}:{comp.token}",
                        status="skipped",
                        error_message="Company in cooldown window",
                        started_at=started,
                        finished_at=utc_now_iso(),
                    )
                collector = ATS_COLLECTORS.get(comp.provider.lower())
                if not collector:
                    return [], CollectorRun(
                        source=f"{comp.provider}:{comp.token}",
                        status="skipped",
                        error_message=f"Unsupported provider: {comp.provider}",
                        started_at=started,
                        finished_at=utc_now_iso(),
                    )
                async with sem:
                    try:
                        jobs = await collector.fetch_company(client, comp)
                        return jobs, CollectorRun(
                            source=f"{comp.provider}:{comp.token}",
                            fetched_count=len(jobs),
                            status="ok",
                            started_at=started,
                            finished_at=utc_now_iso(),
                        )
                    except Exception as exc:
                        logger.warning("Collector %s:%s failed: %s", comp.provider, comp.token, exc)
                        return [], CollectorRun(
                            source=f"{comp.provider}:{comp.token}",
                            fetched_count=0,
                            status="error",
                            error_message=str(exc)[:300],
                            started_at=started,
                            finished_at=utc_now_iso(),
                        )

            async def _run_board(board: BaseBoardCollector) -> tuple[list[RawJob], CollectorRun]:
                started = utc_now_iso()
                async with sem:
                    try:
                        jobs = await board.fetch_jobs(client)
                        return jobs, CollectorRun(
                            source=board.source_name,
                            fetched_count=len(jobs),
                            status="ok",
                            started_at=started,
                            finished_at=utc_now_iso(),
                        )
                    except Exception as exc:
                        logger.warning("Board collector %s failed: %s", board.source_name, exc)
                        return [], CollectorRun(
                            source=board.source_name,
                            fetched_count=0,
                            status="error",
                            error_message=str(exc)[:300],
                            started_at=started,
                            finished_at=utc_now_iso(),
                        )

            tasks = [_run_company(c) for c in companies if c.enabled]
            if include_public_boards:
                tasks.extend(_run_board(b) for b in self.board_collectors)

            results = await asyncio.gather(*tasks)
            for jobs, run in results:
                all_jobs.extend(jobs)
                runs.append(run)

        return all_jobs, runs
