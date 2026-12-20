from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from collections import OrderedDict
from typing import Any

import lark_oapi as lark
from lark_oapi.api.im.v1 import (
    CreateMessageRequest,
    CreateMessageRequestBody,
    ReplyMessageRequest,
    ReplyMessageRequestBody,
)
from lark_oapi.event.callback.model.p2_card_action_trigger import (
    CallBackToast,
    P2CardActionTrigger,
    P2CardActionTriggerResponse,
)

from job_hunter.agent.coach import JobCoachAgent
from job_hunter.config import Settings
from job_hunter.storage.models import EmailDraft, EmailRecord, JobRecord

from .cards import build_email_card, build_job_card, build_text_card

logger = logging.getLogger(__name__)


class FeishuBotService:
    """
    Feishu self-built app bot using official WebSocket long-connection mode.
    Requires NO public domain or HTTPS webhook callback URL.
    """

    def __init__(self, settings: Settings, coach: JobCoachAgent) -> None:
        self.settings = settings
        self.coach = coach
        self._main_loop: asyncio.AbstractEventLoop | None = None
        self._ws_thread: threading.Thread | None = None
        self._seen_events: OrderedDict[str, None] = OrderedDict()
        self._seen_lock = threading.Lock()
        self._api_client: lark.Client | None = None

        if self.is_configured:
            self._api_client = (
                lark.Client.builder()
                .app_id(settings.feishu_app_id.strip())
                .app_secret(settings.feishu_app_secret.strip())
                .log_level(lark.LogLevel.WARNING)
                .build()
            )

    @property
    def is_configured(self) -> bool:
        return bool(
            self.settings.feishu_enabled
            and self.settings.feishu_app_id.strip()
            and self.settings.feishu_app_secret.strip()
        )

    def _is_duplicate_event(self, event_key: str) -> bool:
        if not event_key:
            return False
        with self._seen_lock:
            if event_key in self._seen_events:
                return True
            self._seen_events[event_key] = None
            if len(self._seen_events) > 500:
                self._seen_events.popitem(last=False)
            return False

    # ------------------------------------------------------------------
    # Outbound Push & Reply APIs
    # ------------------------------------------------------------------
    async def send_card_to_chat(self, card: dict[str, Any], chat_id: str | None = None) -> str | None:
        target_chat = (chat_id or self.settings.feishu_target_chat_id).strip()
        if not self._api_client or not target_chat:
            logger.debug("Feishu send_card skipped (configured=%s, target_chat=%s)", bool(self._api_client), bool(target_chat))
            return None
        return await asyncio.to_thread(self._send_card_sync, target_chat, card)

    def _send_card_sync(self, chat_id: str, card: dict[str, Any]) -> str | None:
        assert self._api_client is not None
        req = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(chat_id)
                .msg_type("interactive")
                .content(json.dumps(card, ensure_ascii=False))
                .build()
            )
            .build()
        )
        resp = self._api_client.im.v1.message.create(req)
        if not resp.success():
            logger.error("Feishu create message failed: code=%s msg=%s", resp.code, resp.msg)
            return None
        return resp.data.message_id if resp.data else None

    async def reply_card_to_message(self, message_id: str, title: str, markdown_body: str) -> str | None:
        if not self._api_client or not message_id:
            return None
        card = build_text_card(title, markdown_body)
        return await asyncio.to_thread(self._reply_card_sync, message_id, card)

    def _reply_card_sync(self, message_id: str, card: dict[str, Any]) -> str | None:
        assert self._api_client is not None
        req = (
            ReplyMessageRequest.builder()
            .message_id(message_id)
            .request_body(
                ReplyMessageRequestBody.builder()
                .msg_type("interactive")
                .content(json.dumps(card, ensure_ascii=False))
                .build()
            )
            .build()
        )
        resp = self._api_client.im.v1.message.reply(req)
        if not resp.success():
            logger.error("Feishu reply message failed: code=%s msg=%s", resp.code, resp.msg)
            return None
        return resp.data.message_id if resp.data else None

    async def push_job(self, job: JobRecord) -> str | None:
        card = build_job_card(job)
        return await self.send_card_to_chat(card)

    async def push_email_alert(self, email: EmailRecord, draft: EmailDraft | None) -> str | None:
        card = build_email_card(email, draft)
        return await self.send_card_to_chat(card)

    # ------------------------------------------------------------------
    # Inbound WebSocket Long-Connection Listener
    # ------------------------------------------------------------------
    def start_in_background(self, main_loop: asyncio.AbstractEventLoop) -> None:
        if not self.is_configured:
            logger.info("Feishu WebSocket listener disabled (set FEISHU_ENABLED=true + APP_ID/SECRET to enable).")
            return
        if self._ws_thread and self._ws_thread.is_alive():
            return
        self._main_loop = main_loop
        self._ws_thread = threading.Thread(
            target=self._run_ws_forever,
            name="feishu-ws-listener",
            daemon=True,
        )
        self._ws_thread.start()
        logger.info("Feishu WebSocket long-connection thread started.")

    def _run_ws_forever(self) -> None:
        # Give lark.ws its own dedicated asyncio event loop in this worker thread
        ws_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(ws_loop)

        event_handler = (
            lark.EventDispatcherHandler.builder("", "")
            .register_p2_im_message_receive_v1(self._on_message_receive)
            .register_p2_card_action_trigger(self._on_card_action)
            .build()
        )
        ws_client = lark.ws.Client(
            self.settings.feishu_app_id.strip(),
            self.settings.feishu_app_secret.strip(),
            event_handler=event_handler,
            log_level=lark.LogLevel.INFO,
            auto_reconnect=True,
        )
        try:
            ws_client.start()
        except Exception as exc:
            logger.error("Feishu WebSocket client stopped unexpectedly: %s", exc)

    @staticmethod
    def _extract_message_text(message_type: str, raw_content: str) -> str:
        content_obj = json.loads(raw_content or "{}")
        if message_type == "text":
            return str(content_obj.get("text") or "")
        if message_type == "post":
            # Feishu post JSON may be {"title": ..., "content": [[...]]} or wrapped by locale {"zh_cn": {...}}
            body = content_obj
            if "content" not in body:
                for val in body.values():
                    if isinstance(val, dict) and "content" in val:
                        body = val
                        break
            parts: list[str] = []
            title = str(body.get("title") or "").strip()
            if title:
                parts.append(title)
            for line in body.get("content") or []:
                if not isinstance(line, list):
                    continue
                line_chunks: list[str] = []
                for elem in line:
                    if not isinstance(elem, dict):
                        continue
                    tag = elem.get("tag")
                    if tag in ("text", "a", "code_block", "md"):
                        txt = str(elem.get("text") or "")
                        if txt:
                            line_chunks.append(txt)
                if line_chunks:
                    parts.append("".join(line_chunks))
            return "\n".join(parts)
        return ""

    def _on_message_receive(self, data: Any) -> None:
        """Triggered by Feishu WebSocket when a user sends a group or direct message."""
        try:
            event = data.event
            msg = event.message
            msg_id = msg.message_id or ""
            if self._is_duplicate_event(f"msg:{msg_id}"):
                return
            if msg.message_type not in ("text", "post"):
                return

            chat_id = msg.chat_id or self.settings.feishu_target_chat_id
            raw_text = self._extract_message_text(msg.message_type, msg.content or "{}")
            # Strip Feishu @mention placeholders like @_user_1
            cleaned_text = re.sub(r"@_user_\d+\s*", "", raw_text).strip()
            if not cleaned_text:
                return

            if self._main_loop:
                asyncio.run_coroutine_threadsafe(
                    self._handle_chat_async(chat_id, msg_id, cleaned_text),
                    self._main_loop,
                )
        except Exception as exc:
            logger.exception("Error processing Feishu incoming message: %s", exc)

    async def _handle_chat_async(self, chat_id: str, message_id: str, text: str) -> None:
        try:
            reply = await self.coach.handle_message(chat_id, text)
            if message_id:
                await self.reply_card_to_message(message_id, "🤖 Job Hunter Agent", reply)
            else:
                await self.send_card_to_chat(build_text_card("🤖 Job Hunter Agent", reply), chat_id=chat_id)
        except Exception as exc:
            logger.exception("Failed handling Feishu chat turn: %s", exc)

    def _on_card_action(self, data: P2CardActionTrigger) -> P2CardActionTriggerResponse:
        """Triggered when user clicks a button on a Job Card or Email Approval Card."""
        resp = P2CardActionTriggerResponse()
        toast = CallBackToast()
        try:
            action_val = (data.event.action.value or {}) if (data.event and data.event.action) else {}
            action = str(action_val.get("action") or "")
            chat_id = (
                data.event.context.open_chat_id
                if (data.event and data.event.context and data.event.context.open_chat_id)
                else self.settings.feishu_target_chat_id
            )
            prompt, forced_job_id, forced_draft_id, toast_msg = self.map_card_action(action_val)
            if prompt and self._main_loop:
                asyncio.run_coroutine_threadsafe(
                    self._handle_card_followup(chat_id, prompt, forced_job_id, forced_draft_id),
                    self._main_loop,
                )
            toast.type = "info"
            toast.content = toast_msg or f"正在处理：{action}"
            resp.toast = toast
        except Exception as exc:
            logger.exception("Error processing Feishu card action: %s", exc)
            toast.type = "error"
            toast.content = f"处理按钮事件失败: {exc}"
            resp.toast = toast
        return resp

    @staticmethod
    def map_card_action(action_val: dict[str, Any]) -> tuple[str, int | None, int | None, str]:
        action = str(action_val.get("action") or "")
        job_id = int(action_val["job_id"]) if action_val.get("job_id") else None
        draft_id = int(action_val["draft_id"]) if action_val.get("draft_id") else None

        if action == "analyze_job" and job_id:
            return (
                f"深度分析 #{job_id}：请分析该岗位的核心考察点、与我简历的契合与差距、以及中澳外企面试准备重点。",
                job_id,
                None,
                f"正在深度分析岗位 #{job_id}，稍后回复到群里...",
            )
        if action == "tailor_resume" and job_id:
            return (
                f"简历建议 #{job_id}：请基于我的 Pair Trading Agent / MarginRAG / 汇丰项目，给出 3 条针对此岗位的英文简历优化 Bullet 和一段简短英文 Cover Letter。",
                job_id,
                None,
                f"正在为你定制岗位 #{job_id} 的简历建议和求职信...",
            )
        if action == "mark_applied" and job_id:
            return (f"已投 #{job_id}", job_id, None, f"正在将岗位 #{job_id} 标记为已投递...")
        if action == "mark_ignored" and job_id:
            return (f"忽略 #{job_id}", job_id, None, f"正在忽略岗位 #{job_id}...")
        if action == "approve_draft" and draft_id:
            return (f"确认发送 #{draft_id}", None, draft_id, f"正在发送已确认的邮件草稿 #{draft_id}...")
        if action == "cancel_draft" and draft_id:
            return (f"取消发送 #{draft_id}", None, draft_id, f"正在取消邮件草稿 #{draft_id}...")
        return ("", job_id, draft_id, "未识别的操作")

    async def _handle_card_followup(
        self,
        chat_id: str,
        prompt: str,
        forced_job_id: int | None,
        forced_draft_id: int | None,
    ) -> None:
        reply = await self.coach.handle_message(
            chat_id,
            prompt,
            forced_job_id=forced_job_id,
            forced_draft_id=forced_draft_id,
        )
        await self.send_card_to_chat(build_text_card("🤖 Job Hunter Agent", reply), chat_id=chat_id)
