from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Region(str, Enum):
    CN = "CN"
    AU = "AU"
    REMOTE = "REMOTE"
    OTHER = "OTHER"


class VisaStatus(str, Enum):
    SPONSORSHIP_MENTIONED = "SPONSORSHIP_MENTIONED"
    OPEN = "OPEN"
    UNKNOWN = "UNKNOWN"
    REJECTED_PR_CITIZEN = "REJECTED_PR_CITIZEN"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class JobStatus(str, Enum):
    NEW = "new"
    FILTERED_OUT = "filtered_out"
    SCORED = "scored"
    PUSHED = "pushed"
    INTERESTED = "interested"
    APPLIED = "applied"
    INTERVIEWING = "interviewing"
    IGNORED = "ignored"


class EmailCategory(str, Enum):
    INTERVIEW = "interview"
    RECRUITER = "recruiter"
    OA = "oa"
    OFFER = "offer"
    REJECTION = "rejection"
    APPLICATION_ACK = "application_ack"
    NON_JOB = "non_job"


class EmailDraftStatus(str, Enum):
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    SENT = "sent"
    CANCELLED = "cancelled"
    FAILED = "failed"


class CompanyTarget(BaseModel):
    id: int | None = None
    name: str
    provider: str  # greenhouse | lever | ashby | smartrecruiters | workday | custom
    token: str
    regions: list[str] = Field(default_factory=lambda: ["CN", "AU"])
    industry: str = ""
    mnc: bool = True
    visa_friendly: bool = True
    enabled: bool = True
    extra: dict[str, Any] = Field(default_factory=dict)


class RawJob(BaseModel):
    source: str
    external_id: str = ""
    company: str
    title: str
    location: str = ""
    url: str = ""
    description: str = ""
    department: str = ""
    salary: str = ""
    work_mode: str = ""  # remote | hybrid | onsite | unknown
    posted_at: str = ""
    mnc: bool = True
    company_visa_friendly: bool = False
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class JobRecord(BaseModel):
    id: int | None = None
    dedup_key: str
    source: str
    external_id: str = ""
    company: str
    title: str
    location: str = ""
    region: Region = Region.OTHER
    url: str = ""
    description: str = ""
    department: str = ""
    salary: str = ""
    work_mode: str = ""
    posted_at: str = ""
    mnc: bool = True
    visa_status: VisaStatus = VisaStatus.UNKNOWN
    visa_notes: str = ""
    rule_score: int = 0
    match_score: int = 0
    match_summary: str = ""
    match_highlights: list[str] = Field(default_factory=list)
    skill_gaps: list[str] = Field(default_factory=list)
    recommended_action: str = ""
    status: JobStatus = JobStatus.NEW
    feishu_message_id: str = ""
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class EmailRecord(BaseModel):
    id: int | None = None
    account_name: str
    account_address: str
    imap_uid: str
    message_id: str = ""
    sender: str
    subject: str
    received_at: str = ""
    body_text: str = ""
    category: EmailCategory = EmailCategory.NON_JOB
    ai_summary: str = ""
    needs_reply: bool = False
    status: str = "new"  # new | notified | drafted | replied | dismissed
    feishu_message_id: str = ""
    created_at: str = Field(default_factory=utc_now_iso)


class EmailDraft(BaseModel):
    id: int | None = None
    email_id: int
    account_name: str
    account_address: str
    to_addr: str
    cc_addr: str = ""
    subject: str
    body_text: str
    in_reply_to: str = ""
    status: EmailDraftStatus = EmailDraftStatus.PENDING_APPROVAL
    feishu_message_id: str = ""
    sent_at: str = ""
    error_message: str = ""
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class ChatMessage(BaseModel):
    id: int | None = None
    chat_id: str
    role: str  # user | assistant
    content: str
    active_job_id: int | None = None
    active_draft_id: int | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class CollectorRun(BaseModel):
    id: int | None = None
    source: str
    fetched_count: int = 0
    new_count: int = 0
    filtered_count: int = 0
    pushed_count: int = 0
    status: str = "ok"
    error_message: str = ""
    started_at: str = Field(default_factory=utc_now_iso)
    finished_at: str = ""
