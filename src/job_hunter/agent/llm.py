from __future__ import annotations

import json
import logging
import re
from typing import Any

from openai import AsyncOpenAI

from job_hunter.config import Settings
from job_hunter.storage.models import EmailCategory, EmailRecord, JobRecord, VisaStatus

logger = logging.getLogger(__name__)


def _extract_json_block(text: str) -> dict[str, Any]:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    return json.loads(text)


class UnifiedLLMClient:
    """
    OpenAI-compatible LLM client supporting Gemini, DeepSeek, Qwen, OpenAI, OpenRouter, Ollama.
    Gracefully falls back to deterministic local logic when LLM_API_KEY is unset.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: AsyncOpenAI | None = None
        if settings.llm_api_key.strip():
            self._client = AsyncOpenAI(
                api_key=settings.llm_api_key.strip(),
                base_url=settings.llm_base_url.strip() or None,
                timeout=settings.llm_timeout_seconds,
            )

    @property
    def enabled(self) -> bool:
        return self._client is not None

    async def _complete(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        max_tokens: int = 2500,
        *,
        json_mode: bool = False,
        reasoning_effort: str | None = "low",
    ) -> str:
        assert self._client is not None
        payload_messages = [{"role": "system", "content": system_prompt}, *messages]
        model_lower = self.settings.llm_model.lower()
        effective_max_tokens = max_tokens
        if any(k in model_lower for k in ("reasoner", "v4-pro", "-r1", "thinking")):
            effective_max_tokens = max(max_tokens, 8192)
        kwargs: dict[str, Any] = {
            "model": self.settings.llm_model,
            "messages": payload_messages,
            "temperature": self.settings.llm_temperature,
            "max_tokens": effective_max_tokens,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if reasoning_effort and "googleapis.com" in self.settings.llm_base_url.lower():
            kwargs["reasoning_effort"] = reasoning_effort
        resp = await self._client.chat.completions.create(**kwargs)
        msg = resp.choices[0].message
        content = (msg.content or "").strip()
        if not content:
            reasoning = (getattr(msg, "reasoning_content", None) or "").strip()
            if reasoning:
                raise RuntimeError(
                    f"Model '{self.settings.llm_model}' exhausted max_tokens={effective_max_tokens} during reasoning with empty content"
                )
        return content

    async def score_job(self, job: JobRecord, profile: dict[str, Any]) -> dict[str, Any]:
        """Stage-2 LLM semantic evaluation of a job against the candidate profile."""
        if not self.enabled:
            return {
                "match_score": job.rule_score,
                "match_summary": job.match_summary,
                "match_highlights": job.match_highlights,
                "skill_gaps": job.skill_gaps,
                "recommended_action": job.recommended_action,
                "visa_status": job.visa_status,
                "visa_notes": job.visa_notes,
            }

        cand = profile.get("candidate") or {}
        prefs = profile.get("job_preferences") or {}
        system_prompt = (
            "You are a sharp technical career advisor evaluating China & Australia MNC jobs "
            "for candidate 陈恩铭 (Enming Chen). Always respond with valid JSON ONLY."
        )
        user_prompt = f"""
Candidate Profile:
- Name: {cand.get('name', '陈恩铭')} ({cand.get('years_of_experience', 3)} years experience)
- Education: Guangxi University (211 Master CS), SCAU (Double First-Class Bachelor CS)
- Language: IELTS 6.5, CET-6, cross-border HSBC delivery experience
- Core Skills: {json.dumps(cand.get('core_skills', {}), ensure_ascii=False)}
- Signature Projects: {json.dumps(cand.get('signature_projects', []), ensure_ascii=False)}
- Preferences: {prefs.get('focus_summary', '')}
- Australia Visa Constraint: Needs 482 Visa Sponsorship! If an AU JD requires Australian Citizenship, PR, NV1/NV2 clearance, or says no sponsorship, mark visa_status as REJECTED_PR_CITIZEN and set match_score <= 20.

Job to Evaluate:
- Company: {job.company} (MNC={job.mnc})
- Title: {job.title}
- Location: {job.location} (Classified Region: {job.region.value})
- Work Mode: {job.work_mode}
- Salary: {job.salary}
- Current Rule Visa Assessment: {job.visa_status.value} ({job.visa_notes})
- JD Content:
{job.description[:5000]}

Return STRICT JSON with keys:
{{
  "match_score": <integer 0-100>,
  "match_summary": "<concise 2-sentence Chinese summary of role & fit>",
  "match_highlights": ["<3-4 concise Chinese bullets connecting candidate's exact experience to this JD>"],
  "skill_gaps": ["<1-3 concise Chinese bullets of gaps or risks, e.g., visa/years/stack>"],
  "recommended_action": "<short Chinese recommendation>",
  "visa_status": "<SPONSORSHIP_MENTIONED | OPEN | UNKNOWN | REJECTED_PR_CITIZEN | NOT_APPLICABLE>",
  "visa_notes": "<short Chinese note on visa friendliness>"
}}
"""
        try:
            raw = await self._complete(
                system_prompt,
                [{"role": "user", "content": user_prompt}],
                max_tokens=2500,
                json_mode=True,
                reasoning_effort="low",
            )
            data = _extract_json_block(raw)
            visa_val = str(data.get("visa_status") or job.visa_status.value)
            try:
                visa_enum = VisaStatus(visa_val)
            except ValueError:
                visa_enum = job.visa_status
            return {
                "match_score": max(0, min(100, int(data.get("match_score", job.rule_score)))),
                "match_summary": str(data.get("match_summary") or job.match_summary),
                "match_highlights": [str(x) for x in (data.get("match_highlights") or job.match_highlights)][:5],
                "skill_gaps": [str(x) for x in (data.get("skill_gaps") or job.skill_gaps)][:4],
                "recommended_action": str(data.get("recommended_action") or job.recommended_action),
                "visa_status": visa_enum,
                "visa_notes": str(data.get("visa_notes") or job.visa_notes),
            }
        except Exception as exc:
            logger.warning("LLM job scoring failed for %s - %s, using rule fallback: %s", job.company, job.title, exc)
            return {
                "match_score": job.rule_score,
                "match_summary": job.match_summary,
                "match_highlights": job.match_highlights,
                "skill_gaps": job.skill_gaps,
                "recommended_action": job.recommended_action,
                "visa_status": job.visa_status,
                "visa_notes": job.visa_notes,
            }

    async def classify_and_draft_email(
        self,
        email: EmailRecord,
        profile: dict[str, Any],
    ) -> dict[str, Any]:
        """Classify an incoming email for job-search relevance and draft a reply if needed."""
        fallback = self._rule_classify_and_draft_email(email, profile)
        if not self.enabled:
            return fallback

        cand = profile.get("candidate") or {}
        system_prompt = (
            "You are the personal job-search email assistant for 陈恩铭 (Enming Chen). "
            "Classify whether an incoming email is job-search related, summarize it in Chinese, "
            "and if a human reply is appropriate (e.g., interview scheduling, recruiter outreach, OA follow-up, offer discussion), "
            "draft a polite, concise, natural reply matching the sender's language (English or Chinese). "
            "Never fabricate unavailable dates/offers; use clear placeholders like [周X 上午/下午] if scheduling is needed. "
            "Return STRICT JSON ONLY."
        )
        user_prompt = f"""
Candidate: {cand.get('name', '陈恩铭')} / {cand.get('english_name', 'Enming Chen')}
Background: 3 YoE AI Agent (Python/LangChain/LangGraph/MCP/RAG) + Java Microservices at HSBC business line, 211 CS Master, IELTS 6.5.
Australia Visa Note: Needs 482 sponsorship for Australia roles (only mention if asked).

Incoming Email:
- From: {email.sender}
- Subject: {email.subject}
- Received: {email.received_at}
- Body:
{email.body_text[:4500]}

Return STRICT JSON:
{{
  "category": "<interview | recruiter | oa | offer | rejection | application_ack | non_job>",
  "ai_summary": "<concise 2-sentence Chinese summary>",
  "needs_reply": <true or false>,
  "draft_subject": "<reply subject, e.g. Re: ...>",
  "draft_body": "<full ready-to-send email reply text, or empty string if needs_reply is false>"
}}
"""
        try:
            raw = await self._complete(
                system_prompt,
                [{"role": "user", "content": user_prompt}],
                max_tokens=2500,
                json_mode=True,
                reasoning_effort="low",
            )
            data = _extract_json_block(raw)
            cat_str = str(data.get("category") or fallback["category"].value)
            try:
                cat = EmailCategory(cat_str)
            except ValueError:
                cat = fallback["category"]
            return {
                "category": cat,
                "ai_summary": str(data.get("ai_summary") or fallback["ai_summary"]),
                "needs_reply": bool(data.get("needs_reply", fallback["needs_reply"])),
                "draft_subject": str(data.get("draft_subject") or fallback["draft_subject"]),
                "draft_body": str(data.get("draft_body") or fallback["draft_body"]),
            }
        except Exception as exc:
            logger.warning("LLM email classification failed, using rule fallback: %s", exc)
            return fallback

    def _rule_classify_and_draft_email(
        self, email: EmailRecord, profile: dict[str, Any]
    ) -> dict[str, Any]:
        combined = f"{email.sender}\n{email.subject}\n{email.body_text[:2000]}".lower()
        is_english = len(re.findall(r"[\u4e00-\u9fff]", f"{email.subject}{email.body_text[:400]}")) < 8

        # Quick check for no-reply / newsletters
        if any(k in combined for k in ("unsubscribe", "newsletter", "verification code", "验证码", "账单", "信用卡", "促销", "优惠券")) and not any(
            k in combined for k in ("interview", "面试", "recruiter", "offer", "application", "candidate", "position", "hire")
        ):
            return {
                "category": EmailCategory.NON_JOB,
                "ai_summary": "非求职相关邮件（通知/营销/验证码）",
                "needs_reply": False,
                "draft_subject": "",
                "draft_body": "",
            }

        subj_reply = email.subject if email.subject.lower().startswith("re:") else f"Re: {email.subject}"

        if any(k in combined for k in ("interview invitation", "invite you to interview", "schedule an interview", "technical interview", "面试邀请", "预约面试", "一面", "二面")):
            body = (
                "Hi,\n\nThank you very much for the interview invitation! I am very excited about this opportunity.\n"
                "I am available at the following time slots (GMT+8 / AEST — please let me know which works best):\n"
                "- [请补充方便的时间段 1]\n- [请补充方便的时间段 2]\n\n"
                "Looking forward to speaking with the team.\n\nBest regards,\nEnming Chen (陈恩铭)"
                if is_english
                else "您好，\n\n非常感谢贵司的面试邀请，我对这个岗位非常感兴趣！\n"
                "我近期方便参加面试的时间段如下（如不合适也可配合调整）：\n"
                "- [请补充时间段 1]\n- [请补充时间段 2]\n\n期待与面试官进一步交流！\n\n祝好，\n陈恩铭"
            )
            return {
                "category": EmailCategory.INTERVIEW,
                "ai_summary": f"收到面试相关邮件（发件人: {email.sender}，主题: {email.subject}），建议尽快确认面试时间。",
                "needs_reply": True,
                "draft_subject": subj_reply,
                "draft_body": body,
            }

        if any(k in combined for k in ("hackerrank", "codility", "codesignal", "online assessment", "coding challenge", "笔试", "在线测评")):
            return {
                "category": EmailCategory.OA,
                "ai_summary": f"收到在线笔试/技术测评通知（主题: {email.subject}），请注意截止时间。",
                "needs_reply": False,
                "draft_subject": subj_reply,
                "draft_body": "",
            }

        if any(k in combined for k in ("offer letter", "pleased to offer", "录用通知", "正式offer")):
            body = (
                "Hi,\n\nThank you very much for extending the offer! I am thrilled to receive this news. "
                "I will carefully review the details and get back to you shortly.\n\nBest regards,\nEnming Chen"
                if is_english
                else "您好，\n\n非常感谢贵司的录用通知！我会仔细阅读 Offer 细节，如有问题会及时与您沟通并尽快给您正式回复。\n\n祝好，\n陈恩铭"
            )
            return {
                "category": EmailCategory.OFFER,
                "ai_summary": f"收到 Offer/录用相关邮件（主题: {email.subject}）！",
                "needs_reply": True,
                "draft_subject": subj_reply,
                "draft_body": body,
            }

        if any(k in combined for k in ("unfortunately", "not moving forward", "other candidates", "regret to inform", "很遗憾", "不太匹配", "感谢您的投递，但")):
            return {
                "category": EmailCategory.REJECTION,
                "ai_summary": f"求职进度更新（疑似婉拒/未通过，主题: {email.subject}）。",
                "needs_reply": False,
                "draft_subject": "",
                "draft_body": "",
            }

        if any(k in combined for k in ("recruiter", "talent acquisition", "hiring manager", "reaching out", "opportunity", "role at", "猎头", "招聘", "岗位机会", "聊聊机会")):
            body = (
                "Hi,\n\nThanks for reaching out! I'm currently exploring AI Agent / LLM Engineering (Python) and FinTech backend opportunities. "
                "I have 3 years of experience on the HSBC business line building multi-agent (LangGraph/MCP/A2A), RAG, and Java microservices systems.\n"
                "I'd love to learn more about the role and team—could you share the full JD and let me know a good time to chat?\n\n"
                "Best regards,\nEnming Chen (陈恩铭)"
                if is_english
                else "您好，\n\n感谢您的联系！我目前有 3 年汇丰业务线经验，主攻 AI Agent（LangGraph/MCP/A2A）、RAG 与 Python/Java 后端开发，正在看中澳外企的相关机会。\n"
                "方便的话麻烦发一下详细 JD，我们可以约个时间进一步沟通！\n\n祝好，\n陈恩铭"
            )
            return {
                "category": EmailCategory.RECRUITER,
                "ai_summary": f"收到 HR/猎头主动联系邮件（发件人: {email.sender}，主题: {email.subject}）。",
                "needs_reply": True,
                "draft_subject": subj_reply,
                "draft_body": body,
            }

        if any(k in combined for k in ("thank you for applying", "application received", "we received your application", "投递成功", "已收到您的简历")):
            return {
                "category": EmailCategory.APPLICATION_ACK,
                "ai_summary": f"求职投递自动确认回执（主题: {email.subject}），无需回复。",
                "needs_reply": False,
                "draft_subject": "",
                "draft_body": "",
            }

        return {
            "category": EmailCategory.NON_JOB,
            "ai_summary": "未识别为求职相关邮件",
            "needs_reply": False,
            "draft_subject": "",
            "draft_body": "",
        }

    async def chat_coach(
        self,
        system_prompt: str,
        history: list[dict[str, str]],
        fallback_reply: str,
    ) -> str:
        if not self.enabled:
            return fallback_reply
        try:
            return await self._complete(system_prompt, history, max_tokens=3000, reasoning_effort="low")
        except Exception as exc:
            logger.warning("LLM chat_coach failed: %s", exc)
            return f"{fallback_reply}\n\n（注：LLM 接口调用暂时异常：{exc}）"
