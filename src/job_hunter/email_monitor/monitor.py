from __future__ import annotations

import asyncio
import email
import imaplib
import logging
import smtplib
from email.header import decode_header
from email.message import EmailMessage, Message
from email.utils import parseaddr
from typing import Any, Awaitable, Callable

from job_hunter.agent.llm import UnifiedLLMClient
from job_hunter.collectors.base import html_to_text
from job_hunter.config import MailboxConfig, Settings
from job_hunter.storage.db import Database
from job_hunter.storage.models import (
    EmailCategory,
    EmailDraft,
    EmailDraftStatus,
    EmailRecord,
    utc_now_iso,
)

logger = logging.getLogger(__name__)

# Register RFC 2971 IMAP ID command required by NetEase 163/126 mailboxes
if "ID" not in imaplib.Commands:
    imaplib.Commands["ID"] = ("AUTH", "SELECTED")

EmailNotifyCallback = Callable[[EmailRecord, EmailDraft | None], Awaitable[str | None]]


def decode_mime_header(raw_val: str | None) -> str:
    if not raw_val:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(raw_val):
        if isinstance(chunk, bytes):
            enc = charset or "utf-8"
            try:
                parts.append(chunk.decode(enc, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("gb18030", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def extract_email_body(msg: Message) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("gb18030", errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(html_to_text(decoded))
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("gb18030", errors="replace")
            if msg.get_content_type() == "text/html":
                html_parts.append(html_to_text(decoded))
            else:
                plain_parts.append(decoded)
    text = "\n".join(plain_parts).strip() or "\n".join(html_parts).strip()
    return text[:8000]


def _fetch_recent_imap_messages(mb: MailboxConfig, max_messages: int = 20) -> list[dict[str, str]]:
    """Synchronous IMAP fetch executed inside a worker thread."""
    results: list[dict[str, str]] = []
    imap: imaplib.IMAP4 | None = None
    try:
        imap = imaplib.IMAP4_SSL(mb.imap_host, mb.imap_port, timeout=25)
        imap.login(mb.address, mb.password)

        # NetEase 163/126 require IMAP ID handshake before SELECT INBOX
        if mb.send_imap_id:
            try:
                imap._simple_command(
                    "ID",
                    '("name" "JobHunterAgent" "version" "1.0.0" "vendor" "JobHunter" "contact" "support@local")',
                )
            except Exception as exc:
                logger.warning("IMAP ID command warning for %s: %s", mb.address, exc)

        status, _ = imap.select("INBOX", readonly=True)
        if status != "OK":
            raise RuntimeError(f"IMAP SELECT INBOX failed for {mb.address}: {status}")

        # Fetch UNSEEN first; fall back to latest N messages so nothing is missed
        status, data = imap.uid("search", None, "UNSEEN")
        uids: list[bytes] = []
        if status == "OK" and data and data[0]:
            uids = data[0].split()
        if not uids:
            status, data = imap.uid("search", None, "ALL")
            if status == "OK" and data and data[0]:
                uids = data[0].split()[-max_messages:]
        else:
            uids = uids[-max_messages:]

        for uid_bytes in uids:
            uid_str = uid_bytes.decode("ascii", errors="ignore")
            typ, msg_data = imap.uid("fetch", uid_bytes, "(RFC822)")
            if typ != "OK" or not msg_data:
                continue
            raw_bytes = None
            for item in msg_data:
                if isinstance(item, tuple) and len(item) >= 2:
                    raw_bytes = item[1]
                    break
            if not raw_bytes:
                continue
            parsed = email.message_from_bytes(raw_bytes)
            sender = decode_mime_header(parsed.get("From"))
            reply_to = decode_mime_header(parsed.get("Reply-To"))
            subject = decode_mime_header(parsed.get("Subject")) or "(No Subject)"
            date_str = decode_mime_header(parsed.get("Date"))
            message_id = (parsed.get("Message-ID") or "").strip()
            body = extract_email_body(parsed)
            results.append(
                {
                    "imap_uid": uid_str,
                    "message_id": message_id,
                    "sender": reply_to or sender,
                    "from_header": sender,
                    "subject": subject,
                    "received_at": date_str,
                    "body_text": body,
                }
            )
    finally:
        if imap is not None:
            try:
                imap.logout()
            except Exception:
                pass
    return results


def _send_smtp_message(mb: MailboxConfig, draft: EmailDraft) -> None:
    """Synchronous SMTP send executed inside a worker thread ONLY after human approval."""
    msg = EmailMessage()
    msg["From"] = mb.address
    msg["To"] = draft.to_addr
    if draft.cc_addr:
        msg["Cc"] = draft.cc_addr
    msg["Subject"] = draft.subject
    if draft.in_reply_to:
        msg["In-Reply-To"] = draft.in_reply_to
        msg["References"] = draft.in_reply_to
    msg.set_content(draft.body_text)

    if mb.use_ssl:
        with smtplib.SMTP_SSL(mb.smtp_host, mb.smtp_port, timeout=25) as server:
            server.login(mb.address, mb.password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(mb.smtp_host, mb.smtp_port, timeout=25) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(mb.address, mb.password)
            server.send_message(msg)


class EmailMonitorService:
    """
    Multi-mailbox IMAP monitor + LLM job-email classifier + strict human-in-the-loop SMTP sender.
    NEVER sends any email automatically without explicit user approval.
    """

    def __init__(
        self,
        settings: Settings,
        db: Database,
        llm: UnifiedLLMClient,
    ) -> None:
        self.settings = settings
        self.db = db
        self.llm = llm

    def get_mailbox_by_address(self, address: str) -> MailboxConfig | None:
        for mb in self.settings.load_mailboxes():
            if mb.address.lower() == address.lower():
                return mb
        return None

    async def process_incoming_email(
        self,
        *,
        account_name: str,
        account_address: str,
        imap_uid: str,
        sender: str,
        subject: str,
        body_text: str,
        message_id: str = "",
        received_at: str = "",
        notify_callback: EmailNotifyCallback | None = None,
    ) -> tuple[EmailRecord | None, EmailDraft | None]:
        """Classify a single fetched email, persist it, draft a reply if needed, and notify Feishu."""
        if self.db.email_exists(account_address, imap_uid):
            return None, None

        profile = self.settings.load_candidate_profile()
        provisional = EmailRecord(
            account_name=account_name,
            account_address=account_address,
            imap_uid=imap_uid,
            message_id=message_id,
            sender=sender,
            subject=subject,
            received_at=received_at or utc_now_iso(),
            body_text=body_text,
        )
        analysis = await self.llm.classify_and_draft_email(provisional, profile)
        provisional.category = analysis["category"]
        provisional.ai_summary = analysis["ai_summary"]
        provisional.needs_reply = bool(analysis["needs_reply"])
        provisional.status = "drafted" if provisional.needs_reply else ("notified" if provisional.category != EmailCategory.NON_JOB else "dismissed")

        saved_email, is_new = self.db.insert_email(provisional)
        if not is_new:
            return None, None

        if saved_email.category == EmailCategory.NON_JOB:
            return saved_email, None

        draft: EmailDraft | None = None
        if saved_email.needs_reply and analysis.get("draft_body"):
            _, to_addr = parseaddr(sender)
            to_addr = to_addr or sender
            draft = self.db.create_draft(
                EmailDraft(
                    email_id=saved_email.id,  # type: ignore[arg-type]
                    account_name=account_name,
                    account_address=account_address,
                    to_addr=to_addr,
                    subject=analysis.get("draft_subject") or f"Re: {subject}",
                    body_text=analysis["draft_body"],
                    in_reply_to=message_id,
                    status=EmailDraftStatus.PENDING_APPROVAL,
                )
            )

        if notify_callback is not None:
            try:
                msg_id = await notify_callback(saved_email, draft)
                if msg_id:
                    self.db.update_email_status(saved_email.id, saved_email.status, feishu_message_id=msg_id)  # type: ignore[arg-type]
                    if draft and draft.id:
                        self.db.transition_draft_status(
                            draft.id,
                            draft.status,
                            feishu_message_id=msg_id,
                        )
            except Exception as exc:
                logger.error("Failed to notify Feishu for email #%s: %s", saved_email.id, exc)

        return saved_email, draft

    async def poll_all_mailboxes(
        self,
        *,
        notify_callback: EmailNotifyCallback | None = None,
    ) -> dict[str, Any]:
        mailboxes = self.settings.load_mailboxes()
        checked = 0
        new_emails = 0
        job_emails = 0
        drafts_created = 0
        errors: list[str] = []

        for mb in mailboxes:
            if not mb.password:
                logger.warning("Skipping mailbox %s (%s): password/auth code is empty.", mb.name, mb.address)
                continue
            checked += 1
            try:
                raw_messages = await asyncio.to_thread(_fetch_recent_imap_messages, mb)
            except Exception as exc:
                logger.error("IMAP poll failed for %s (%s): %s", mb.name, mb.address, exc)
                errors.append(f"{mb.address}: {exc}")
                continue

            for m in raw_messages:
                saved_email, draft = await self.process_incoming_email(
                    account_name=mb.name,
                    account_address=mb.address,
                    imap_uid=m["imap_uid"],
                    sender=m["sender"],
                    subject=m["subject"],
                    body_text=m["body_text"],
                    message_id=m["message_id"],
                    received_at=m["received_at"],
                    notify_callback=notify_callback,
                )
                if saved_email is not None:
                    new_emails += 1
                    if saved_email.category != EmailCategory.NON_JOB:
                        job_emails += 1
                if draft is not None:
                    drafts_created += 1

        return {
            "mailboxes_configured": len(mailboxes),
            "mailboxes_checked": checked,
            "new_emails": new_emails,
            "job_emails": job_emails,
            "drafts_created": drafts_created,
            "errors": errors,
        }

    async def approve_and_send_draft(self, draft_id: int) -> tuple[bool, str]:
        """
        Human-in-the-loop approval execution.
        Uses atomic DB transition so a draft can never be sent twice.
        """
        existing = self.db.get_draft(draft_id)
        if not existing:
            return False, f"未找到邮件草稿 #{draft_id}。"
        if existing.status == EmailDraftStatus.SENT:
            return False, f"草稿 #{draft_id} 已于 {existing.sent_at} 发送过，已阻止重复发信。"
        if existing.status == EmailDraftStatus.CANCELLED:
            return False, f"草稿 #{draft_id} 已被取消，无法发送。"

        locked = self.db.transition_draft_status(
            draft_id,
            EmailDraftStatus.APPROVED,
            expected_statuses=(EmailDraftStatus.PENDING_APPROVAL, EmailDraftStatus.FAILED),
        )
        if not locked:
            return False, f"草稿 #{draft_id} 状态冲突，请先检查最新状态。"

        if self.settings.email_send_dry_run:
            sent_ts = utc_now_iso()
            self.db.transition_draft_status(draft_id, EmailDraftStatus.SENT, sent_at=sent_ts)
            self.db.update_email_status(locked.email_id, "replied")
            return True, f"[DRY-RUN 模拟发送成功] 草稿 #{draft_id} 已模拟发送至 {locked.to_addr}（主题：{locked.subject}）。"

        mb = self.get_mailbox_by_address(locked.account_address)
        if not mb or not mb.password:
            self.db.transition_draft_status(
                draft_id,
                EmailDraftStatus.FAILED,
                error_message="Mailbox credentials not configured",
            )
            return False, f"未找到发信邮箱 {locked.account_address} 的配置或授权码，发信失败。"

        try:
            await asyncio.to_thread(_send_smtp_message, mb, locked)
        except Exception as exc:
            logger.error("SMTP send failed for draft #%s: %s", draft_id, exc)
            self.db.transition_draft_status(
                draft_id,
                EmailDraftStatus.FAILED,
                error_message=str(exc)[:300],
            )
            return False, f"SMTP 发信失败：{exc}（可排查配置后重新回复 `确认发送 #{draft_id}` 重试）"

        sent_ts = utc_now_iso()
        self.db.transition_draft_status(draft_id, EmailDraftStatus.SENT, sent_at=sent_ts)
        self.db.update_email_status(locked.email_id, "replied")
        return True, f"邮件草稿 #{draft_id} 已成功发送至 `{locked.to_addr}`（主题：{locked.subject}）！"

    async def cancel_draft(self, draft_id: int) -> tuple[bool, str]:
        existing = self.db.get_draft(draft_id)
        if not existing:
            return False, f"未找到邮件草稿 #{draft_id}。"
        if existing.status == EmailDraftStatus.SENT:
            return False, f"草稿 #{draft_id} 已经发出，无法取消。"
        updated = self.db.transition_draft_status(
            draft_id,
            EmailDraftStatus.CANCELLED,
            expected_statuses=(EmailDraftStatus.PENDING_APPROVAL, EmailDraftStatus.FAILED),
        )
        if not updated:
            return False, f"草稿 #{draft_id} 当前状态为 {existing.status.value}，无需取消。"
        self.db.update_email_status(existing.email_id, "dismissed")
        return True, f"已取消邮件草稿 #{draft_id}（发给 {existing.to_addr} 的草稿不会发出）。"
