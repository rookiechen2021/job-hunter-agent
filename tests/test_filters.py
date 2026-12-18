from __future__ import annotations

import yaml
from pathlib import Path

from job_hunter.agent.filters import classify_region, evaluate_au_visa, pre_filter_and_score
from job_hunter.storage.models import RawJob, Region, VisaStatus

PROFILE = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "config" / "candidate_profile.yaml").read_text(encoding="utf-8")
)


def test_classify_region_cn_au_remote_other():
    assert classify_region("Shanghai, China") == Region.CN
    assert classify_region("深圳 - 南山区") == Region.CN
    assert classify_region("Sydney, NSW, Australia") == Region.AU
    assert classify_region("Melbourne, VIC") == Region.AU
    assert classify_region("Remote - APAC") == Region.REMOTE
    assert classify_region("Remote (US Only)") == Region.OTHER
    assert classify_region("London, United Kingdom") == Region.OTHER


def test_au_visa_hard_reject_citizen_pr_nv1():
    status, note = evaluate_au_visa(
        "AI Engineer",
        "Candidates must be an Australian Citizen and hold NV1 Security Clearance.",
    )
    assert status == VisaStatus.REJECTED_PR_CITIZEN
    assert "citizen" in note.lower() or "nv1" in note.lower()

    status2, _ = evaluate_au_visa(
        "Senior Backend Engineer",
        "Please note we are unable to provide visa sponsorship for this position.",
    )
    assert status2 == VisaStatus.REJECTED_PR_CITIZEN

    status3, _ = evaluate_au_visa(
        "LLM Application Engineer",
        "Must have full unrestricted working rights in Australia.",
    )
    assert status3 == VisaStatus.REJECTED_PR_CITIZEN


def test_au_visa_positive_sponsorship_and_open():
    status, _ = evaluate_au_visa(
        "AI Agent Engineer",
        "We offer Subclass 482 visa sponsorship and relocation assistance to Sydney.",
    )
    assert status == VisaStatus.SPONSORSHIP_MENTIONED

    status2, _ = evaluate_au_visa(
        "Software Engineer - AI Platform",
        "Build LangGraph and RAG pipelines with Python and FastAPI.",
        company_visa_friendly=True,
    )
    assert status2 == VisaStatus.OPEN


def test_pre_filter_and_score_high_match_au_mnc():
    raw = RawJob(
        source="greenhouse:airwallex",
        company="Airwallex",
        title="AI Agent Engineer (Python / LangGraph / RAG)",
        location="Sydney, Australia",
        description=(
            "We are hiring an AI Engineer (3+ years experience) to build multi-agent LLM systems "
            "using LangChain, LangGraph, MCP, Milvus vector search, FastAPI, Redis, and FinTech risk compliance pipelines. "
            "Visa sponsorship and relocation support provided for strong international candidates."
        ),
        mnc=True,
        company_visa_friendly=True,
    )
    passed, reason, job = pre_filter_and_score(raw, PROFILE)
    assert passed is True
    assert reason == "ok"
    assert job.region == Region.AU
    assert job.visa_status == VisaStatus.SPONSORSHIP_MENTIONED
    assert job.rule_score >= 85


def test_pre_filter_rejects_au_pr_only_and_senior_director():
    pr_only = RawJob(
        source="seek_au",
        company="Some AU Bank",
        title="GenAI Engineer",
        location="Melbourne, Australia",
        description="Permanent Residency or Citizenship required. No visa sponsorship available.",
    )
    passed, _, job = pre_filter_and_score(pr_only, PROFILE)
    assert passed is False
    assert job.visa_status == VisaStatus.REJECTED_PR_CITIZEN

    director = RawJob(
        source="greenhouse:stripe",
        company="Stripe",
        title="Director of AI Engineering",
        location="Sydney, Australia",
        description="Lead a 100-person org.",
    )
    passed_dir, _, _ = pre_filter_and_score(director, PROFILE)
    assert passed_dir is False

    too_senior = RawJob(
        source="greenhouse:stripe",
        company="Stripe",
        title="AI Platform Engineer",
        location="Shanghai, China",
        description="Minimum 10+ years of software engineering experience required.",
    )
    passed_sr, _, _ = pre_filter_and_score(too_senior, PROFILE)
    assert passed_sr is False
