from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from .models import (
    ChatMessage,
    CollectorRun,
    CompanyTarget,
    EmailCategory,
    EmailDraft,
    EmailDraftStatus,
    EmailRecord,
    JobRecord,
    JobStatus,
    Region,
    VisaStatus,
    utc_now_iso,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    provider TEXT NOT NULL,
    token TEXT NOT NULL,
    regions_json TEXT NOT NULL DEFAULT '["CN","AU"]',
    industry TEXT NOT NULL DEFAULT '',
    mnc INTEGER NOT NULL DEFAULT 1,
    visa_friendly INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    extra_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE(provider, token)
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    region TEXT NOT NULL DEFAULT 'OTHER',
    url TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    department TEXT NOT NULL DEFAULT '',
    salary TEXT NOT NULL DEFAULT '',
    work_mode TEXT NOT NULL DEFAULT '',
    posted_at TEXT NOT NULL DEFAULT '',
    mnc INTEGER NOT NULL DEFAULT 1,
    visa_status TEXT NOT NULL DEFAULT 'UNKNOWN',
    visa_notes TEXT NOT NULL DEFAULT '',
    rule_score INTEGER NOT NULL DEFAULT 0,
    match_score INTEGER NOT NULL DEFAULT 0,
    match_summary TEXT NOT NULL DEFAULT '',
    match_highlights_json TEXT NOT NULL DEFAULT '[]',
    skill_gaps_json TEXT NOT NULL DEFAULT '[]',
    recommended_action TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'new',
    feishu_message_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_region_score ON jobs(region, match_score DESC);

CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_name TEXT NOT NULL,
    account_address TEXT NOT NULL,
    imap_uid TEXT NOT NULL,
    message_id TEXT NOT NULL DEFAULT '',
    sender TEXT NOT NULL,
    subject TEXT NOT NULL,
    received_at TEXT NOT NULL DEFAULT '',
    body_text TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'non_job',
    ai_summary TEXT NOT NULL DEFAULT '',
    needs_reply INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'new',
    feishu_message_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(account_address, imap_uid)
);

CREATE TABLE IF NOT EXISTS email_drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email_id INTEGER NOT NULL,
    account_name TEXT NOT NULL,
    account_address TEXT NOT NULL,
    to_addr TEXT NOT NULL,
    cc_addr TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL,
    body_text TEXT NOT NULL,
    in_reply_to TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending_approval',
    feishu_message_id TEXT NOT NULL DEFAULT '',
    sent_at TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(email_id) REFERENCES emails(id)
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    active_job_id INTEGER,
    active_draft_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_chat ON chat_messages(chat_id, id DESC);

CREATE TABLE IF NOT EXISTS collector_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    fetched_count INTEGER NOT NULL DEFAULT 0,
    new_count INTEGER NOT NULL DEFAULT 0,
    filtered_count INTEGER NOT NULL DEFAULT 0,
    pushed_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ok',
    error_message TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT ''
);
"""


class Database:
    """Thread-safe SQLite repository with WAL mode for the Job Hunter Agent."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=30.0,
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(SCHEMA_SQL)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Cursor]:
        with self._lock:
            cur = self._conn.cursor()
            try:
                yield cur
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    # ------------------------------------------------------------------
    # Companies
    # ------------------------------------------------------------------
    def sync_companies_from_list(self, companies: list[dict[str, Any]]) -> int:
        inserted = 0
        now = utc_now_iso()
        with self._tx() as cur:
            for item in companies:
                cur.execute(
                    """
                    INSERT OR IGNORE INTO companies
                        (name, provider, token, regions_json, industry, mnc, visa_friendly, enabled, extra_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item["name"],
                        item["provider"].lower().strip(),
                        item["token"].strip(),
                        json.dumps(item.get("regions", ["CN", "AU"])),
                        item.get("industry", ""),
                        1 if item.get("mnc", True) else 0,
                        1 if item.get("visa_friendly", True) else 0,
                        1 if item.get("enabled", True) else 0,
                        json.dumps(item.get("extra", {})),
                        now,
                    ),
                )
                if cur.rowcount > 0:
                    inserted += 1
        return inserted

    def add_company(self, company: CompanyTarget) -> CompanyTarget:
        now = utc_now_iso()
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO companies
                    (name, provider, token, regions_json, industry, mnc, visa_friendly, enabled, extra_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider, token) DO UPDATE SET
                    name=excluded.name,
                    regions_json=excluded.regions_json,
                    industry=excluded.industry,
                    mnc=excluded.mnc,
                    visa_friendly=excluded.visa_friendly,
                    enabled=excluded.enabled,
                    extra_json=excluded.extra_json
                """,
                (
                    company.name,
                    company.provider.lower().strip(),
                    company.token.strip(),
                    json.dumps(company.regions),
                    company.industry,
                    1 if company.mnc else 0,
                    1 if company.visa_friendly else 0,
                    1 if company.enabled else 0,
                    json.dumps(company.extra),
                    now,
                ),
            )
            cur.execute(
                "SELECT * FROM companies WHERE provider=? AND token=?",
                (company.provider.lower().strip(), company.token.strip()),
            )
            row = cur.fetchone()
        return self._row_to_company(row)

    def list_companies(self, enabled_only: bool = False) -> list[CompanyTarget]:
        sql = "SELECT * FROM companies"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY name ASC"
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return [self._row_to_company(r) for r in rows]

    def delete_company(self, company_id: int | None = None, name: str | None = None) -> bool:
        with self._tx() as cur:
            if company_id is not None:
                cur.execute("DELETE FROM companies WHERE id = ?", (company_id,))
            elif name:
                cur.execute("DELETE FROM companies WHERE lower(name) = lower(?) OR lower(token) = lower(?)", (name, name))
            else:
                return False
            return cur.rowcount > 0

    @staticmethod
    def _row_to_company(row: sqlite3.Row) -> CompanyTarget:
        return CompanyTarget(
            id=row["id"],
            name=row["name"],
            provider=row["provider"],
            token=row["token"],
            regions=json.loads(row["regions_json"]),
            industry=row["industry"],
            mnc=bool(row["mnc"]),
            visa_friendly=bool(row["visa_friendly"]),
            enabled=bool(row["enabled"]),
            extra=json.loads(row["extra_json"]),
        )

    # ------------------------------------------------------------------
    # Jobs
    # ------------------------------------------------------------------
    def job_exists(self, dedup_key: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM jobs WHERE dedup_key = ?", (dedup_key,)
            ).fetchone()
        return row is not None

    def upsert_job(self, job: JobRecord) -> tuple[JobRecord, bool]:
        """Insert a job if dedup_key is unseen. Returns (record, is_new)."""
        with self._tx() as cur:
            existing = cur.execute(
                "SELECT * FROM jobs WHERE dedup_key = ?", (job.dedup_key,)
            ).fetchone()
            if existing:
                return self._row_to_job(existing), False

            now = utc_now_iso()
            cur.execute(
                """
                INSERT INTO jobs (
                    dedup_key, source, external_id, company, title, location, region,
                    url, description, department, salary, work_mode, posted_at, mnc,
                    visa_status, visa_notes, rule_score, match_score, match_summary,
                    match_highlights_json, skill_gaps_json, recommended_action,
                    status, feishu_message_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.dedup_key,
                    job.source,
                    job.external_id,
                    job.company,
                    job.title,
                    job.location,
                    job.region.value,
                    job.url,
                    job.description,
                    job.department,
                    job.salary,
                    job.work_mode,
                    job.posted_at,
                    1 if job.mnc else 0,
                    job.visa_status.value,
                    job.visa_notes,
                    job.rule_score,
                    job.match_score,
                    job.match_summary,
                    json.dumps(job.match_highlights, ensure_ascii=False),
                    json.dumps(job.skill_gaps, ensure_ascii=False),
                    job.recommended_action,
                    job.status.value,
                    job.feishu_message_id,
                    now,
                    now,
                ),
            )
            job_id = cur.lastrowid
            row = cur.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row_to_job(row), True

    def update_job_scoring(
        self,
        job_id: int,
        *,
        match_score: int,
        match_summary: str,
        match_highlights: list[str],
        skill_gaps: list[str],
        recommended_action: str,
        visa_status: VisaStatus | None = None,
        visa_notes: str | None = None,
        status: JobStatus = JobStatus.SCORED,
    ) -> JobRecord | None:
        now = utc_now_iso()
        with self._tx() as cur:
            row = cur.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if not row:
                return None
            new_visa = visa_status.value if visa_status is not None else row["visa_status"]
            new_visa_notes = visa_notes if visa_notes is not None else row["visa_notes"]
            cur.execute(
                """
                UPDATE jobs SET
                    match_score = ?,
                    match_summary = ?,
                    match_highlights_json = ?,
                    skill_gaps_json = ?,
                    recommended_action = ?,
                    visa_status = ?,
                    visa_notes = ?,
                    status = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    match_score,
                    match_summary,
                    json.dumps(match_highlights, ensure_ascii=False),
                    json.dumps(skill_gaps, ensure_ascii=False),
                    recommended_action,
                    new_visa,
                    new_visa_notes,
                    status.value,
                    now,
                    job_id,
                ),
            )
            updated = cur.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row_to_job(updated)

    def update_job_status(
        self, job_id: int, status: JobStatus, feishu_message_id: str | None = None
    ) -> JobRecord | None:
        now = utc_now_iso()
        with self._tx() as cur:
            if feishu_message_id is not None:
                cur.execute(
                    "UPDATE jobs SET status = ?, feishu_message_id = ?, updated_at = ? WHERE id = ?",
                    (status.value, feishu_message_id, now, job_id),
                )
            else:
                cur.execute(
                    "UPDATE jobs SET status = ?, updated_at = ? WHERE id = ?",
                    (status.value, now, job_id),
                )
            row = cur.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row_to_job(row) if row else None

    def get_job(self, job_id: int) -> JobRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row_to_job(row) if row else None

    def list_jobs(
        self,
        *,
        region: str | None = None,
        status: str | None = None,
        min_score: int = 0,
        company: str | None = None,
        limit: int = 50,
    ) -> list[JobRecord]:
        clauses = ["match_score >= ?"]
        params: list[Any] = [min_score]
        if region:
            clauses.append("region = ?")
            params.append(region.upper())
        if status:
            clauses.append("status = ?")
            params.append(status)
        else:
            clauses.append("status != 'filtered_out'")
        if company:
            clauses.append("lower(company) LIKE ?")
            params.append(f"%{company.lower()}%")

        sql = f"SELECT * FROM jobs WHERE {' AND '.join(clauses)} ORDER BY match_score DESC, id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_job(r) for r in rows]

    @staticmethod
    def normalize_company_key(company: str) -> str:
        return " ".join((company or "").strip().lower().split())

    def get_cooled_down_companies(self, cooldown_days: int = 30) -> set[str]:
        """Return normalized company names that already had an active/pushed job within cooldown_days."""
        if cooldown_days <= 0:
            return set()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=cooldown_days)).replace(
            microsecond=0
        ).isoformat()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT DISTINCT company FROM jobs
                WHERE status IN ('pushed', 'interested', 'applied', 'interviewing')
                  AND updated_at >= ?
                """,
                (cutoff,),
            ).fetchall()
        return {
            self.normalize_company_key(r["company"])
            for r in rows
            if r["company"]
        }

    def get_unpushed_high_score_jobs(
        self,
        min_score: int,
        limit: int,
        *,
        one_per_company: bool = True,
        cooldown_days: int = 30,
    ) -> list[JobRecord]:
        excluded_companies = (
            self.get_cooled_down_companies(cooldown_days) if one_per_company else set()
        )
        with self._lock:
            fetch_limit = max(limit * 30, 300) if one_per_company else limit
            rows = self._conn.execute(
                """
                SELECT * FROM jobs
                WHERE status = 'scored'
                  AND match_score >= ?
                  AND visa_status != 'REJECTED_PR_CITIZEN'
                ORDER BY match_score DESC, id DESC
                LIMIT ?
                """,
                (min_score, fetch_limit),
            ).fetchall()

        selected: list[JobRecord] = []
        for r in rows:
            job = self._row_to_job(r)
            if one_per_company:
                comp_key = self.normalize_company_key(job.company)
                if comp_key in excluded_companies:
                    continue
                excluded_companies.add(comp_key)
            selected.append(job)
            if len(selected) >= limit:
                break
        return selected

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> JobRecord:
        return JobRecord(
            id=row["id"],
            dedup_key=row["dedup_key"],
            source=row["source"],
            external_id=row["external_id"],
            company=row["company"],
            title=row["title"],
            location=row["location"],
            region=Region(row["region"]),
            url=row["url"],
            description=row["description"],
            department=row["department"],
            salary=row["salary"],
            work_mode=row["work_mode"],
            posted_at=row["posted_at"],
            mnc=bool(row["mnc"]),
            visa_status=VisaStatus(row["visa_status"]),
            visa_notes=row["visa_notes"],
            rule_score=row["rule_score"],
            match_score=row["match_score"],
            match_summary=row["match_summary"],
            match_highlights=json.loads(row["match_highlights_json"]),
            skill_gaps=json.loads(row["skill_gaps_json"]),
            recommended_action=row["recommended_action"],
            status=JobStatus(row["status"]),
            feishu_message_id=row["feishu_message_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    # ------------------------------------------------------------------
    # Emails & Human-in-the-Loop Drafts
    # ------------------------------------------------------------------
    def email_exists(self, account_address: str, imap_uid: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM emails WHERE account_address = ? AND imap_uid = ?",
                (account_address, imap_uid),
            ).fetchone()
        return row is not None

    def insert_email(self, email: EmailRecord) -> tuple[EmailRecord, bool]:
        with self._tx() as cur:
            existing = cur.execute(
                "SELECT * FROM emails WHERE account_address = ? AND imap_uid = ?",
                (email.account_address, email.imap_uid),
            ).fetchone()
            if existing:
                return self._row_to_email(existing), False
            now = utc_now_iso()
            cur.execute(
                """
                INSERT INTO emails (
                    account_name, account_address, imap_uid, message_id, sender,
                    subject, received_at, body_text, category, ai_summary,
                    needs_reply, status, feishu_message_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    email.account_name,
                    email.account_address,
                    email.imap_uid,
                    email.message_id,
                    email.sender,
                    email.subject,
                    email.received_at,
                    email.body_text,
                    email.category.value,
                    email.ai_summary,
                    1 if email.needs_reply else 0,
                    email.status,
                    email.feishu_message_id,
                    now,
                ),
            )
            row = cur.execute("SELECT * FROM emails WHERE id = ?", (cur.lastrowid,)).fetchone()
        return self._row_to_email(row), True

    def update_email_status(self, email_id: int, status: str, feishu_message_id: str | None = None) -> None:
        with self._tx() as cur:
            if feishu_message_id is not None:
                cur.execute(
                    "UPDATE emails SET status = ?, feishu_message_id = ? WHERE id = ?",
                    (status, feishu_message_id, email_id),
                )
            else:
                cur.execute("UPDATE emails SET status = ? WHERE id = ?", (status, email_id))

    def get_email(self, email_id: int) -> EmailRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM emails WHERE id = ?", (email_id,)).fetchone()
        return self._row_to_email(row) if row else None

    def list_emails(self, job_only: bool = True, limit: int = 50) -> list[EmailRecord]:
        sql = "SELECT * FROM emails"
        if job_only:
            sql += " WHERE category != 'non_job'"
        sql += " ORDER BY id DESC LIMIT ?"
        with self._lock:
            rows = self._conn.execute(sql, (limit,)).fetchall()
        return [self._row_to_email(r) for r in rows]

    @staticmethod
    def _row_to_email(row: sqlite3.Row) -> EmailRecord:
        return EmailRecord(
            id=row["id"],
            account_name=row["account_name"],
            account_address=row["account_address"],
            imap_uid=row["imap_uid"],
            message_id=row["message_id"],
            sender=row["sender"],
            subject=row["subject"],
            received_at=row["received_at"],
            body_text=row["body_text"],
            category=EmailCategory(row["category"]),
            ai_summary=row["ai_summary"],
            needs_reply=bool(row["needs_reply"]),
            status=row["status"],
            feishu_message_id=row["feishu_message_id"],
            created_at=row["created_at"],
        )

    def create_draft(self, draft: EmailDraft) -> EmailDraft:
        now = utc_now_iso()
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO email_drafts (
                    email_id, account_name, account_address, to_addr, cc_addr,
                    subject, body_text, in_reply_to, status, feishu_message_id,
                    sent_at, error_message, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    draft.email_id,
                    draft.account_name,
                    draft.account_address,
                    draft.to_addr,
                    draft.cc_addr,
                    draft.subject,
                    draft.body_text,
                    draft.in_reply_to,
                    draft.status.value,
                    draft.feishu_message_id,
                    draft.sent_at,
                    draft.error_message,
                    now,
                    now,
                ),
            )
            row = cur.execute("SELECT * FROM email_drafts WHERE id = ?", (cur.lastrowid,)).fetchone()
        return self._row_to_draft(row)

    def get_draft(self, draft_id: int) -> EmailDraft | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM email_drafts WHERE id = ?", (draft_id,)).fetchone()
        return self._row_to_draft(row) if row else None

    def list_drafts(self, status: str | None = None, limit: int = 50) -> list[EmailDraft]:
        if status:
            sql = "SELECT * FROM email_drafts WHERE status = ? ORDER BY id DESC LIMIT ?"
            params: tuple[Any, ...] = (status, limit)
        else:
            sql = "SELECT * FROM email_drafts ORDER BY id DESC LIMIT ?"
            params = (limit,)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_draft(r) for r in rows]

    def update_draft_body(self, draft_id: int, subject: str | None = None, body_text: str | None = None) -> EmailDraft | None:
        now = utc_now_iso()
        with self._tx() as cur:
            row = cur.execute("SELECT * FROM email_drafts WHERE id = ?", (draft_id,)).fetchone()
            if not row:
                return None
            if row["status"] == EmailDraftStatus.SENT.value:
                raise ValueError(f"Draft #{draft_id} has already been sent and cannot be edited.")
            new_subject = subject if subject is not None else row["subject"]
            new_body = body_text if body_text is not None else row["body_text"]
            cur.execute(
                """
                UPDATE email_drafts
                SET subject = ?, body_text = ?, status = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_subject, new_body, EmailDraftStatus.PENDING_APPROVAL.value, now, draft_id),
            )
            updated = cur.execute("SELECT * FROM email_drafts WHERE id = ?", (draft_id,)).fetchone()
        return self._row_to_draft(updated)

    def transition_draft_status(
        self,
        draft_id: int,
        new_status: EmailDraftStatus,
        *,
        expected_statuses: tuple[EmailDraftStatus, ...] | None = None,
        feishu_message_id: str | None = None,
        error_message: str = "",
        sent_at: str = "",
    ) -> EmailDraft | None:
        """Atomic, idempotent status transition for email drafts."""
        now = utc_now_iso()
        with self._tx() as cur:
            row = cur.execute("SELECT * FROM email_drafts WHERE id = ?", (draft_id,)).fetchone()
            if not row:
                return None
            if expected_statuses is not None:
                allowed = {s.value for s in expected_statuses}
                if row["status"] not in allowed:
                    return None
            msg_id = feishu_message_id if feishu_message_id is not None else row["feishu_message_id"]
            cur.execute(
                """
                UPDATE email_drafts
                SET status = ?, feishu_message_id = ?, sent_at = ?, error_message = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_status.value,
                    msg_id,
                    sent_at or row["sent_at"],
                    error_message,
                    now,
                    draft_id,
                ),
            )
            updated = cur.execute("SELECT * FROM email_drafts WHERE id = ?", (draft_id,)).fetchone()
        return self._row_to_draft(updated)

    @staticmethod
    def _row_to_draft(row: sqlite3.Row) -> EmailDraft:
        return EmailDraft(
            id=row["id"],
            email_id=row["email_id"],
            account_name=row["account_name"],
            account_address=row["account_address"],
            to_addr=row["to_addr"],
            cc_addr=row["cc_addr"],
            subject=row["subject"],
            body_text=row["body_text"],
            in_reply_to=row["in_reply_to"],
            status=EmailDraftStatus(row["status"]),
            feishu_message_id=row["feishu_message_id"],
            sent_at=row["sent_at"],
            error_message=row["error_message"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    # ------------------------------------------------------------------
    # Chat History & Context
    # ------------------------------------------------------------------
    def add_chat_message(
        self,
        chat_id: str,
        role: str,
        content: str,
        active_job_id: int | None = None,
        active_draft_id: int | None = None,
    ) -> ChatMessage:
        now = utc_now_iso()
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO chat_messages (chat_id, role, content, active_job_id, active_draft_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (chat_id, role, content, active_job_id, active_draft_id, now),
            )
            row = cur.execute("SELECT * FROM chat_messages WHERE id = ?", (cur.lastrowid,)).fetchone()
        return ChatMessage(
            id=row["id"],
            chat_id=row["chat_id"],
            role=row["role"],
            content=row["content"],
            active_job_id=row["active_job_id"],
            active_draft_id=row["active_draft_id"],
            created_at=row["created_at"],
        )

    def get_recent_chat_messages(self, chat_id: str, limit: int = 12) -> list[ChatMessage]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM chat_messages WHERE chat_id = ? ORDER BY id DESC LIMIT ?",
                (chat_id, limit),
            ).fetchall()
        msgs = [
            ChatMessage(
                id=r["id"],
                chat_id=r["chat_id"],
                role=r["role"],
                content=r["content"],
                active_job_id=r["active_job_id"],
                active_draft_id=r["active_draft_id"],
                created_at=r["created_at"],
            )
            for r in reversed(rows)
        ]
        return msgs

    def get_last_chat_context(self, chat_id: str) -> tuple[int | None, int | None]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT active_job_id, active_draft_id
                FROM chat_messages
                WHERE chat_id = ? AND (active_job_id IS NOT NULL OR active_draft_id IS NOT NULL)
                ORDER BY id DESC LIMIT 1
                """,
                (chat_id,),
            ).fetchone()
        if not row:
            return None, None
        return row["active_job_id"], row["active_draft_id"]

    # ------------------------------------------------------------------
    # Collector Runs & Stats
    # ------------------------------------------------------------------
    def record_collector_run(self, run: CollectorRun) -> CollectorRun:
        finished = run.finished_at or utc_now_iso()
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO collector_runs
                    (source, fetched_count, new_count, filtered_count, pushed_count, status, error_message, started_at, finished_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.source,
                    run.fetched_count,
                    run.new_count,
                    run.filtered_count,
                    run.pushed_count,
                    run.status,
                    run.error_message,
                    run.started_at,
                    finished,
                ),
            )
            run.id = cur.lastrowid
            run.finished_at = finished
        return run

    def get_stats(self) -> dict[str, Any]:
        with self._lock:
            total_jobs = self._conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
            active_jobs = self._conn.execute("SELECT COUNT(*) FROM jobs WHERE status != 'filtered_out'").fetchone()[0]
            by_region = {
                r["region"]: r["cnt"]
                for r in self._conn.execute(
                    "SELECT region, COUNT(*) AS cnt FROM jobs WHERE status != 'filtered_out' GROUP BY region"
                ).fetchall()
            }
            by_status = {
                r["status"]: r["cnt"]
                for r in self._conn.execute("SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status").fetchall()
            }
            companies_count = self._conn.execute("SELECT COUNT(*) FROM companies WHERE enabled = 1").fetchone()[0]
            job_emails = self._conn.execute("SELECT COUNT(*) FROM emails WHERE category != 'non_job'").fetchone()[0]
            pending_drafts = self._conn.execute(
                "SELECT COUNT(*) FROM email_drafts WHERE status = 'pending_approval'"
            ).fetchone()[0]
        return {
            "total_jobs_seen": total_jobs,
            "active_jobs": active_jobs,
            "jobs_by_region": by_region,
            "jobs_by_status": by_status,
            "enabled_companies": companies_count,
            "job_emails_detected": job_emails,
            "pending_email_drafts": pending_drafts,
        }
