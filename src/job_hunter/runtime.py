from __future__ import annotations

import asyncio
import logging
from typing import Any
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from job_hunter.agent.coach import JobCoachAgent
from job_hunter.agent.llm import UnifiedLLMClient
from job_hunter.agent.pipeline import JobPipelineService
from job_hunter.collectors.manager import CollectorManager
from job_hunter.config import Settings
from job_hunter.email_monitor.monitor import EmailMonitorService
from job_hunter.feishu.bot import FeishuBotService
from job_hunter.storage.db import Database

logger = logging.getLogger(__name__)


class AgentRuntime:
    """Wires all services, scheduler jobs, and Feishu WebSocket bot into a single lifecycle."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self.db = Database(self.settings.resolved_path(self.settings.database_path))
        self.db.sync_companies_from_list(self.settings.load_companies_yaml())

        self.llm = UnifiedLLMClient(self.settings)
        self.collectors = CollectorManager(self.settings)
        self.pipeline = JobPipelineService(self.settings, self.db, self.llm, self.collectors)
        self.email_monitor = EmailMonitorService(self.settings, self.db, self.llm)

        self.coach = JobCoachAgent(
            self.settings,
            self.db,
            self.llm,
            self.pipeline,
            approve_draft_cb=self.email_monitor.approve_and_send_draft,
            cancel_draft_cb=self.email_monitor.cancel_draft,
            trigger_crawl_cb=self.run_crawl_and_push,
            trigger_email_poll_cb=self.run_email_poll_and_notify,
        )
        self.feishu = FeishuBotService(self.settings, self.coach)
        self.scheduler: AsyncIOScheduler | None = None

    async def run_crawl_and_push(self, include_public_boards: bool = True) -> dict[str, Any]:
        push_cb = self.feishu.push_job if self.feishu.is_configured else None
        return await self.pipeline.run_scheduled_crawl(
            push_callback=push_cb,
            include_public_boards=include_public_boards,
        )

    async def run_email_poll_and_notify(self) -> dict[str, Any]:
        notify_cb = self.feishu.push_email_alert if self.feishu.is_configured else None
        return await self.email_monitor.poll_all_mailboxes(notify_callback=notify_cb)

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self.feishu.start_in_background(loop)

        if self.settings.enable_scheduler:
            tz = ZoneInfo(self.settings.tz)
            self.scheduler = AsyncIOScheduler(timezone=tz)

            for idx, (hour, minute) in enumerate(self.settings.parse_crawl_times()):
                self.scheduler.add_job(
                    self.run_crawl_and_push,
                    CronTrigger(hour=hour, minute=minute, timezone=tz),
                    id=f"job_crawl_{idx}",
                    replace_existing=True,
                    max_instances=1,
                )
                logger.info("Scheduled daily job crawl #%d at %02d:%02d (%s)", idx + 1, hour, minute, self.settings.tz)

            self.scheduler.add_job(
                self.run_email_poll_and_notify,
                IntervalTrigger(minutes=max(1, self.settings.email_poll_interval_minutes), timezone=tz),
                id="email_poll",
                replace_existing=True,
                max_instances=1,
            )
            logger.info("Scheduled mailbox poll every %d minutes", self.settings.email_poll_interval_minutes)
            self.scheduler.start()

    async def stop(self) -> None:
        if self.scheduler and self.scheduler.running:
            self.scheduler.shutdown(wait=False)
        self.db.close()
