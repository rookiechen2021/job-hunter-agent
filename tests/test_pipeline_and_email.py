from __future__ import annotations

import pytest
import respx
import httpx

from job_hunter.agent.coach import JobCoachAgent
from job_hunter.agent.llm import UnifiedLLMClient
from job_hunter.agent.pipeline import JobPipelineService
from job_hunter.collectors.ats import GreenhouseCollector, LeverCollector, AshbyCollector
from job_hunter.collectors.manager import CollectorManager
from job_hunter.config import Settings
from job_hunter.email_monitor.monitor import EmailMonitorService
from job_hunter.feishu.bot import FeishuBotService
from job_hunter.feishu.cards import build_email_card, build_job_card
from job_hunter.storage.db import Database
from job_hunter.storage.models import (
    CompanyTarget,
    EmailCategory,
    EmailDraftStatus,
    JobStatus,
    RawJob,
)


def _test_settings(tmp_path) -> Settings:
    return Settings(
        database_path=str(tmp_path / "test.db"),
        candidate_profile_path="config/candidate_profile.yaml",
        companies_config_path="config/companies.yaml",
        llm_api_key="",  # Force zero-cost rule fallback in unit tests
        feishu_enabled=False,
        enable_scheduler=False,
        email_send_dry_run=True,
        min_push_score=60,
    )


@pytest.mark.asyncio
async def test_pipeline_dedup_scoring_and_push(tmp_path):
    settings = _test_settings(tmp_path)
    db = Database(settings.database_path)
    llm = UnifiedLLMClient(settings)
    collectors = CollectorManager(settings)
    pipeline = JobPipelineService(settings, db, llm, collectors)

    pushed_ids: list[int] = []

    async def fake_push(job):
        pushed_ids.append(job.id)
        return f"om_fake_{job.id}"

    jobs = [
        RawJob(
            source="greenhouse:airwallex",
            company="Airwallex",
            title="AI Agent Engineer (Python / LangGraph)",
            location="Shanghai, China",
            url="https://jobs.example.com/1",
            description="Build LangGraph, MCP, RAG, FastAPI and FinTech AI agents. 3+ years experience.",
            mnc=True,
        ),
        # Exact duplicate from another platform should be deduplicated
        RawJob(
            source="linkedin_public",
            company="Airwallex",
            title="AI Agent Engineer (Python / LangGraph)",
            location="Shanghai, China",
            url="https://linkedin.com/jobs/1",
            description="Duplicate listing.",
            mnc=True,
        ),
        # AU PR-only job should be filtered out
        RawJob(
            source="seek_au",
            company="Local Gov",
            title="AI Engineer",
            location="Canberra, Australia",
            description="Must be an Australian Citizen with NV1 clearance.",
        ),
    ]

    summary = await pipeline.ingest_raw_jobs(jobs, push_callback=fake_push)
    assert summary["fetched"] == 3
    assert summary["duplicates"] == 1
    assert summary["filtered_out"] == 1
    assert summary["new_candidates"] == 1
    assert summary["pushed"] == 1
    assert len(pushed_ids) == 1

    saved = db.get_job(pushed_ids[0])
    assert saved is not None
    assert saved.status == JobStatus.PUSHED
    assert saved.feishu_message_id == f"om_fake_{saved.id}"

    card = build_job_card(saved)
    assert card["header"]["title"]["content"]
    assert any(el.get("tag") == "action" for el in card["elements"])
    db.close()


@pytest.mark.asyncio
async def test_email_human_in_the_loop_approval_and_idempotency(tmp_path):
    settings = _test_settings(tmp_path)
    db = Database(settings.database_path)
    llm = UnifiedLLMClient(settings)
    monitor = EmailMonitorService(settings, db, llm)

    notified = []

    async def fake_notify(email_rec, draft):
        notified.append((email_rec, draft))
        return "om_mail_card_1"

    email_rec, draft = await monitor.process_incoming_email(
        account_name="163_primary",
        account_address="15011618015@163.com",
        imap_uid="1001",
        sender="Sarah Talent <sarah@atlassian.com>",
        subject="Interview Invitation - AI Agent Engineer (Sydney, 482 Sponsored)",
        body_text="Hi Enming, we would love to invite you to interview for our AI Agent Engineer role in Sydney. Please share your available time slots.",
        message_id="<msg-1001@atlassian.com>",
        notify_callback=fake_notify,
    )

    assert email_rec is not None
    assert email_rec.category == EmailCategory.INTERVIEW
    assert email_rec.needs_reply is True
    assert draft is not None
    assert draft.status == EmailDraftStatus.PENDING_APPROVAL
    assert draft.to_addr == "sarah@atlassian.com"
    assert len(notified) == 1

    # Verify Feishu card contains approval button
    card = build_email_card(email_rec, draft)
    action_blocks = [e for e in card["elements"] if e.get("tag") == "action"]
    assert len(action_blocks) == 1
    assert action_blocks[0]["actions"][0]["value"]["action"] == "approve_draft"

    # First approval succeeds (dry-run)
    ok, msg = await monitor.approve_and_send_draft(draft.id)
    assert ok is True
    assert "模拟发送成功" in msg
    assert db.get_draft(draft.id).status == EmailDraftStatus.SENT

    # Second approval MUST be blocked (idempotency guard!)
    ok2, msg2 = await monitor.approve_and_send_draft(draft.id)
    assert ok2 is False
    assert "阻止重复发信" in msg2

    # Newsletter should be classified as NON_JOB with no draft
    non_job, non_draft = await monitor.process_incoming_email(
        account_name="163_primary",
        account_address="15011618015@163.com",
        imap_uid="1002",
        sender="promo@shop.com",
        subject="双十二大促优惠券",
        body_text="点击退订 unsubscribe 领取促销优惠券",
    )
    assert non_job is not None
    assert non_job.category == EmailCategory.NON_JOB
    assert non_draft is None
    db.close()


@pytest.mark.asyncio
async def test_coach_agent_commands_and_card_mapping(tmp_path):
    settings = _test_settings(tmp_path)
    db = Database(settings.database_path)
    llm = UnifiedLLMClient(settings)
    collectors = CollectorManager(settings)
    pipeline = JobPipelineService(settings, db, llm, collectors)
    monitor = EmailMonitorService(settings, db, llm)
    coach = JobCoachAgent(
        settings,
        db,
        llm,
        pipeline,
        approve_draft_cb=monitor.approve_and_send_draft,
        cancel_draft_cb=monitor.cancel_draft,
    )

    # Add company via Feishu command
    r1 = await coach.handle_message("chat_1", "添加公司 Canva smartrecruiters Canva AU,CN")
    assert "Canva" in r1
    assert any(c.name == "Canva" for c in db.list_companies())

    # Ingest a job and update status via Feishu command
    await pipeline.ingest_raw_jobs(
        [
            RawJob(
                source="greenhouse:stripe",
                company="Stripe",
                title="AI Platform Engineer (Python/Java)",
                location="Sydney, Australia",
                description="Build LLM agents with Python, FastAPI, Java. Visa sponsorship provided.",
                mnc=True,
                company_visa_friendly=True,
            )
        ]
    )
    job = db.list_jobs()[0]
    r2 = await coach.handle_message("chat_1", f"深度分析 #{job.id}")
    assert "Stripe" in r2

    r3 = await coach.handle_message("chat_1", f"已投 #{job.id}")
    assert "已投递" in r3
    assert db.get_job(job.id).status == JobStatus.APPLIED

    # Card action mapping
    prompt, jid, did, toast = FeishuBotService.map_card_action({"action": "approve_draft", "draft_id": "7"})
    assert prompt == "确认发送 #7"
    assert jid is None
    assert did == 7
    assert "7" in toast
    db.close()


@pytest.mark.asyncio
@respx.mock
async def test_ats_collectors_mocked_http():
    respx.get("https://boards-api.greenhouse.io/v1/boards/airwallex/jobs").mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 999,
                        "title": "Senior AI Agent Engineer",
                        "location": {"name": "Melbourne, Australia"},
                        "absolute_url": "https://boards.greenhouse.io/airwallex/jobs/999",
                        "content": "<p>Build LangGraph agents. Visa sponsorship available.</p>",
                        "departments": [{"name": "AI Engineering"}],
                        "updated_at": "2026-12-17T00:00:00Z",
                    }
                ]
            },
        )
    )
    respx.get("https://api.lever.co/v0/postings/atlassian").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": "lev-1",
                    "text": "GenAI Engineer",
                    "categories": {"location": "Sydney, Australia", "team": "AI"},
                    "hostedUrl": "https://jobs.lever.co/atlassian/lev-1",
                    "descriptionPlain": "Python LLM engineering.",
                    "workplaceType": "hybrid",
                }
            ],
        )
    )
    respx.get("https://api.ashbyhq.com/posting-api/job-board/langchain").mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": "ash-1",
                        "title": "Applied AI Engineer",
                        "location": "Remote - APAC",
                        "isRemote": True,
                        "jobUrl": "https://jobs.ashbyhq.com/langchain/ash-1",
                        "descriptionPlain": "Build LangGraph & MCP tools.",
                    }
                ]
            },
        )
    )

    async with httpx.AsyncClient() as client:
        gh_jobs = await GreenhouseCollector().fetch_company(
            client, CompanyTarget(name="Airwallex", provider="greenhouse", token="airwallex")
        )
        assert len(gh_jobs) == 1
        assert gh_jobs[0].company == "Airwallex"
        assert "LangGraph" in gh_jobs[0].description

        lv_jobs = await LeverCollector().fetch_company(
            client, CompanyTarget(name="Atlassian", provider="lever", token="atlassian")
        )
        assert len(lv_jobs) == 1
        assert lv_jobs[0].work_mode == "hybrid"

        ash_jobs = await AshbyCollector().fetch_company(
            client, CompanyTarget(name="LangChain", provider="ashby", token="langchain")
        )
        assert len(ash_jobs) == 1
        assert ash_jobs[0].work_mode == "remote"
