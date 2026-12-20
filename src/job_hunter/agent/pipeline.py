from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from job_hunter.collectors import CollectorManager
from job_hunter.config import Settings
from job_hunter.storage.db import Database
from job_hunter.storage.models import CollectorRun, JobRecord, JobStatus, RawJob, utc_now_iso

from .filters import pre_filter_and_score
from .llm import UnifiedLLMClient

logger = logging.getLogger(__name__)

JobPushCallback = Callable[[JobRecord], Awaitable[str | None]]


class JobPipelineService:
    """End-to-end job ingestion, Stage-1 filtering, Stage-2 LLM scoring, and Feishu push pipeline."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        llm: UnifiedLLMClient,
        collector_manager: CollectorManager,
    ) -> None:
        self.settings = settings
        self.db = db
        self.llm = llm
        self.collector_manager = collector_manager

    async def ingest_raw_jobs(
        self,
        raw_jobs: list[RawJob],
        *,
        push_callback: JobPushCallback | None = None,
        max_llm_score: int | None = None,
    ) -> dict[str, Any]:
        profile = self.settings.load_candidate_profile()
        new_passed: list[JobRecord] = []
        filtered_out_count = 0
        duplicate_count = 0

        for raw in raw_jobs:
            passed, _reason, candidate_record = pre_filter_and_score(raw, profile)
            if self.db.job_exists(candidate_record.dedup_key):
                duplicate_count += 1
                continue
            if not passed:
                # Keep dedup_key/metadata for dedup & stats, drop bulky JD body to save disk space
                candidate_record.description = ""
            saved, is_new = self.db.upsert_job(candidate_record)
            if not is_new:
                duplicate_count += 1
                continue
            if not passed:
                filtered_out_count += 1
            else:
                new_passed.append(saved)

        # Rank Stage-1 passed jobs by rule_score descending and LLM-score the top N
        # Skip LLM scoring for companies already in cooldown window to save tokens
        cooled_down = self.db.get_cooled_down_companies(self.settings.company_cooldown_days)
        new_passed.sort(key=lambda j: j.rule_score, reverse=True)
        llm_limit = max_llm_score if max_llm_score is not None else self.settings.max_llm_score_per_run

        scored_jobs: list[JobRecord] = []
        llm_scored_count = 0
        for job in new_passed:
            in_cooldown = self.db.normalize_company_key(job.company) in cooled_down
            if not in_cooldown and llm_scored_count < llm_limit:
                llm_scored_count += 1
                result = await self.llm.score_job(job, profile)
                updated = self.db.update_job_scoring(
                    job.id,  # type: ignore[arg-type]
                    match_score=result["match_score"],
                    match_summary=result["match_summary"],
                    match_highlights=result["match_highlights"],
                    skill_gaps=result["skill_gaps"],
                    recommended_action=result["recommended_action"],
                    visa_status=result["visa_status"],
                    visa_notes=result["visa_notes"],
                    status=JobStatus.SCORED,
                )
            else:
                updated = self.db.update_job_scoring(
                    job.id,  # type: ignore[arg-type]
                    match_score=job.rule_score,
                    match_summary=job.match_summary,
                    match_highlights=job.match_highlights,
                    skill_gaps=job.skill_gaps,
                    recommended_action=job.recommended_action,
                    status=JobStatus.SCORED,
                )
            if updated:
                scored_jobs.append(updated)

        pushed_jobs: list[JobRecord] = []
        if push_callback is not None:
            to_push = self.db.get_unpushed_high_score_jobs(
                min_score=self.settings.min_push_score,
                limit=self.settings.max_push_per_batch,
                cooldown_days=self.settings.company_cooldown_days,
            )
            for job in to_push:
                try:
                    msg_id = await push_callback(job)
                    updated = self.db.update_job_status(
                        job.id,  # type: ignore[arg-type]
                        JobStatus.PUSHED,
                        feishu_message_id=msg_id or "",
                    )
                    if updated:
                        pushed_jobs.append(updated)
                except Exception as exc:
                    logger.error("Failed to push job #%s to Feishu: %s", job.id, exc)

        return {
            "fetched": len(raw_jobs),
            "duplicates": duplicate_count,
            "filtered_out": filtered_out_count,
            "new_candidates": len(new_passed),
            "scored": len(scored_jobs),
            "pushed": len(pushed_jobs),
            "pushed_job_ids": [j.id for j in pushed_jobs],
        }

    async def run_scheduled_crawl(
        self,
        *,
        push_callback: JobPushCallback | None = None,
        include_public_boards: bool = True,
    ) -> dict[str, Any]:
        started = utc_now_iso()
        companies = self.db.list_companies(enabled_only=True)
        cooled_down = self.db.get_cooled_down_companies(self.settings.company_cooldown_days)
        raw_jobs, runs = await self.collector_manager.collect_all(
            companies,
            include_public_boards=include_public_boards,
            skip_companies=cooled_down,
        )
        for run in runs:
            self.db.record_collector_run(run)

        summary = await self.ingest_raw_jobs(raw_jobs, push_callback=push_callback)
        self.db.record_collector_run(
            CollectorRun(
                source="pipeline_total",
                fetched_count=summary["fetched"],
                new_count=summary["new_candidates"],
                filtered_count=summary["filtered_out"],
                pushed_count=summary["pushed"],
                status="ok",
                started_at=started,
                finished_at=utc_now_iso(),
            )
        )
        summary["sources_ok"] = sum(1 for r in runs if r.status == "ok")
        summary["sources_error"] = sum(1 for r in runs if r.status == "error")
        return summary
