from __future__ import annotations

import json
import re
from typing import Any, Awaitable, Callable

from job_hunter.config import Settings
from job_hunter.storage.db import Database
from job_hunter.storage.models import (
    CompanyTarget,
    EmailDraft,
    EmailDraftStatus,
    JobRecord,
    JobStatus,
    RawJob,
)

from .llm import UnifiedLLMClient
from .pipeline import JobPipelineService

ApproveDraftCallback = Callable[[int], Awaitable[tuple[bool, str]]]
CancelDraftCallback = Callable[[int], Awaitable[tuple[bool, str]]]
TriggerCrawlCallback = Callable[[], Awaitable[dict[str, Any]]]
TriggerEmailPollCallback = Callable[[], Awaitable[dict[str, Any]]]


class JobCoachAgent:
    """
    Conversational Feishu Job Hunter Agent.
    Handles structured commands, card actions, email draft revisions/approvals,
    raw JD analysis, company watchlist updates, and multi-turn career coaching.
    """

    def __init__(
        self,
        settings: Settings,
        db: Database,
        llm: UnifiedLLMClient,
        pipeline: JobPipelineService,
        *,
        approve_draft_cb: ApproveDraftCallback | None = None,
        cancel_draft_cb: CancelDraftCallback | None = None,
        trigger_crawl_cb: TriggerCrawlCallback | None = None,
        trigger_email_poll_cb: TriggerEmailPollCallback | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.llm = llm
        self.pipeline = pipeline
        self.approve_draft_cb = approve_draft_cb
        self.cancel_draft_cb = cancel_draft_cb
        self.trigger_crawl_cb = trigger_crawl_cb
        self.trigger_email_poll_cb = trigger_email_poll_cb

    async def handle_message(
        self,
        chat_id: str,
        user_text: str,
        *,
        forced_job_id: int | None = None,
        forced_draft_id: int | None = None,
    ) -> str:
        text = user_text.strip()
        if not text:
            return self._help_text()

        # Resolve context references (#123, 岗位123, 草稿5, etc.)
        last_job_id, last_draft_id = self.db.get_last_chat_context(chat_id)
        active_job_id = forced_job_id or self._extract_job_id(text) or last_job_id
        active_draft_id = forced_draft_id or self._extract_draft_id(text) or last_draft_id

        self.db.add_chat_message(
            chat_id, "user", text, active_job_id=active_job_id, active_draft_id=active_draft_id
        )

        reply = await self._dispatch(chat_id, text, active_job_id, active_draft_id)

        self.db.add_chat_message(
            chat_id, "assistant", reply, active_job_id=active_job_id, active_draft_id=active_draft_id
        )
        return reply

    async def _dispatch(
        self,
        chat_id: str,
        text: str,
        active_job_id: int | None,
        active_draft_id: int | None,
    ) -> str:
        lower = text.lower()

        # 1. Help & Stats
        if lower in ("help", "帮助", "/help", "菜单", "指令"):
            return self._help_text()

        if lower in ("状态", "统计", "/stats", "stats"):
            return self._format_stats()

        # 2. Email draft approval / cancellation / listing / revision
        if re.match(r"^(确认发送|批准发送|同意发送|发送草稿|approve)\b", lower):
            draft_id = self._extract_draft_id(text) or self._extract_any_id(text) or active_draft_id
            if not draft_id:
                return "请指定要发送的邮件草稿编号，例如：`确认发送 #1`（可先发送 `待审批` 查看列表）。"
            if not self.approve_draft_cb:
                return "邮件发送服务尚未挂载。"
            ok, msg = await self.approve_draft_cb(draft_id)
            return f"{'✅' if ok else '❌'} {msg}"

        if re.match(r"^(取消发送|取消草稿|拒绝发送|暂不回复|cancel)\b", lower):
            draft_id = self._extract_draft_id(text) or self._extract_any_id(text) or active_draft_id
            if not draft_id:
                return "请指定要取消的草稿编号，例如：`取消发送 #1`。"
            if not self.cancel_draft_cb:
                return "邮件草稿服务尚未挂载。"
            ok, msg = await self.cancel_draft_cb(draft_id)
            return f"{'🗑️' if ok else '❌'} {msg}"

        if lower in ("待审批", "草稿", "邮件草稿", "/drafts", "drafts"):
            return self._format_pending_drafts()

        if re.match(r"^(修改草稿|改草稿|重写草稿|修改邮件)\b", lower):
            draft_id = self._extract_draft_id(text) or self._extract_any_id(text) or active_draft_id
            if not draft_id:
                return "请指定草稿编号，例如：`修改草稿 #1 语气更简短一点，加上我下周二下午方便面试`。"
            return await self._revise_draft(draft_id, text)

        # 3. Manual triggers (crawl / email poll)
        if re.match(r"^(抓取|立即抓取|刷新岗位|crawl|/crawl)$", lower):
            if not self.trigger_crawl_cb:
                return "采集调度器尚未就绪。"
            res = await self.trigger_crawl_cb()
            return (
                f"🚀 手动岗位抓取完成！\n"
                f"- 抓取总数：{res.get('fetched', 0)}（成功源 {res.get('sources_ok', 0)}，异常源 {res.get('sources_error', 0)}）\n"
                f"- 去重跳过：{res.get('duplicates', 0)}，硬过滤剔除：{res.get('filtered_out', 0)}\n"
                f"- 新增候选：{res.get('new_candidates', 0)}，本次推送飞书：{res.get('pushed', 0)}"
            )

        if re.match(r"^(查邮件|检查邮箱|刷新邮件|check mail|/mail)$", lower):
            if not self.trigger_email_poll_cb:
                return "邮箱监控服务尚未就绪。"
            res = await self.trigger_email_poll_cb()
            return (
                f"📬 邮箱检查完成！\n"
                f"- 检查邮箱数：{res.get('mailboxes_checked', 0)}\n"
                f"- 新读取邮件：{res.get('new_emails', 0)}，识别求职邮件：{res.get('job_emails', 0)}\n"
                f"- 新生成待审批草稿：{res.get('drafts_created', 0)}"
            )

        # 4. Company watchlist management
        if lower in ("公司列表", "外企列表", "/companies", "companies"):
            return self._format_companies()

        add_comp_match = re.match(
            r"^(?:添加公司|新增公司|add\s+company)\s+(\S+)\s+(greenhouse|lever|ashby|smartrecruiters)\s+(\S+)(?:\s+(\S+))?",
            text,
            re.IGNORECASE,
        )
        if add_comp_match:
            name, provider, token, regions_raw = add_comp_match.groups()
            regions = [r.strip().upper() for r in (regions_raw or "CN,AU").split(",") if r.strip()]
            saved = self.db.add_company(
                CompanyTarget(name=name, provider=provider.lower(), token=token, regions=regions)
            )
            return f"✅ 已添加/更新目标外企：**{saved.name}**（`{saved.provider}:{saved.token}`，地区: {', '.join(saved.regions)}）。下次抓取或发送 `立即抓取` 即可生效！"

        del_comp_match = re.match(r"^(?:删除公司|移除公司|remove\s+company)\s+(.+)$", text, re.IGNORECASE)
        if del_comp_match:
            target_name = del_comp_match.group(1).strip()
            deleted = self.db.delete_company(name=target_name)
            return f"✅ 已从监控清单移除 `{target_name}`。" if deleted else f"⚠️ 未找到公司 `{target_name}`。"

        # 5. Job status updates
        status_patterns = [
            (r"^(已投|已投递|标记已投|applied)\b", JobStatus.APPLIED, "已投递"),
            (r"^(收藏|感兴趣|interested)\b", JobStatus.INTERESTED, "感兴趣/待投递"),
            (r"^(面试|面试中|interviewing)\b", JobStatus.INTERVIEWING, "面试中"),
            (r"^(忽略|跳过|不看|ignore)\b", JobStatus.IGNORED, "已忽略"),
        ]
        for pattern, status_enum, label in status_patterns:
            if re.match(pattern, lower):
                job_id = self._extract_job_id(text) or self._extract_any_id(text) or active_job_id
                if not job_id:
                    return f"请指明岗位编号，例如：`{label} #12`。"
                updated = self.db.update_job_status(job_id, status_enum)
                if not updated:
                    return f"⚠️ 未找到岗位 #{job_id}。"
                return f"✅ 已将岗位 #{updated.id}（{updated.company} - {updated.title}）标记为 **{label}**。"

        # 6. Top jobs listing
        if re.match(r"^(推荐|最新岗位|看岗位|jobs|/jobs)(\s+(cn|au|remote))?$", lower):
            parts = lower.split()
            region = parts[1].upper() if len(parts) > 1 else None
            return self._format_top_jobs(region)

        # 7. Raw pasted JD parsing (from Boss直聘 / 猎聘 / LinkedIn manual paste)
        if lower.startswith(("分析jd", "解析jd", "贴jd")) or (len(text) >= 220 and ("\n" in text) and any(k in lower for k in ("responsibilities", "requirements", "任职要求", "岗位职责", "qualifications"))):
            return await self._analyze_pasted_jd(text)

        # 8. Specialized job coaching actions (deep analysis, resume bullets, cover letter, recruiter outreach)
        if active_job_id and any(k in lower for k in ("深度分析", "深挖", "分析岗位", "分析", "简历建议", "改简历", "求职信", "cover letter", "打招呼", "话术", "面试准备")):
            job = self.db.get_job(active_job_id)
            if job:
                return await self._coach_on_job(chat_id, job, text)

        # 9. General multi-turn conversation with Agent
        return await self._general_chat(chat_id, text, active_job_id, active_draft_id)

    async def _revise_draft(self, draft_id: int, instruction: str) -> str:
        draft = self.db.get_draft(draft_id)
        if not draft:
            return f"⚠️ 未找到邮件草稿 #{draft_id}。"
        if draft.status == EmailDraftStatus.SENT:
            return f"⚠️ 草稿 #{draft_id} 已经发送，无法修改。"
        email = self.db.get_email(draft.email_id)
        profile = self.settings.load_candidate_profile()

        fallback_body = f"{draft.body_text}\n\n[按你的要求补充备注：{instruction}]"
        system_prompt = (
            "You are revising a job-search email reply draft for 陈恩铭 (Enming Chen). "
            "Output ONLY the revised email body text (no markdown fences, no commentary)."
        )
        user_prompt = f"""
Original incoming email:
From: {email.sender if email else draft.to_addr}
Subject: {email.subject if email else draft.subject}
Body snippet: {(email.body_text[:1500] if email else '')}

Current draft body:
{draft.body_text}

User's revision instruction:
{instruction}

Candidate name: {profile.get('candidate', {}).get('name', '陈恩铭')} / Enming Chen
Please rewrite the draft body cleanly according to the user's instruction.
"""
        new_body = await self.llm.chat_coach(
            system_prompt, [{"role": "user", "content": user_prompt}], fallback_body
        )
        updated = self.db.update_draft_body(draft_id, body_text=new_body)
        if not updated:
            return f"⚠️ 更新草稿 #{draft_id} 失败。"
        return (
            f"✏️ 已更新邮件草稿 **#{updated.id}**（尚未发送，等待你确认）：\n"
            f"- **收件人**：{updated.to_addr}\n"
            f"- **主题**：{updated.subject}\n"
            f"---\n{updated.body_text}\n---\n"
            f"如果没问题，请回复 `确认发送 #{updated.id}`；如需继续调整请回复 `修改草稿 #{updated.id} ...`。"
        )

    async def _analyze_pasted_jd(self, raw_text: str) -> str:
        cleaned = re.sub(r"^(分析jd|解析jd|贴jd)[:：\s]*", "", raw_text, flags=re.IGNORECASE).strip()
        first_line = cleaned.splitlines()[0][:80] if cleaned else "Manual JD"
        raw_job = RawJob(
            source="feishu_manual",
            company="手动投喂公司",
            title=first_line,
            location="Shanghai / Sydney" if "sydney" in cleaned.lower() or "australia" in cleaned.lower() else "China",
            description=cleaned,
            mnc=True,
        )
        res = await self.pipeline.ingest_raw_jobs([raw_job], push_callback=None, max_llm_score=1)
        latest = self.db.list_jobs(limit=1)
        if not latest:
            return f"已收到你粘贴的 JD，但触发了硬过滤条件（剔除数：{res['filtered_out']}）。如果你仍想深度分析，可以告诉我具体要求。"
        job = latest[0]
        return await self._coach_on_job(
            "manual",
            job,
            "请全面分析这份手动粘贴的 JD，给出匹配度评分、澳洲/外企风险点、以及针对我简历的投递策略和简历修改建议。",
        )

    async def _coach_on_job(self, chat_id: str, job: JobRecord, user_request: str) -> str:
        profile = self.settings.load_candidate_profile()
        cand = profile.get("candidate") or {}
        fallback = (
            f"📌 **岗位 #{job.id} 深度分析：{job.company} - {job.title}**\n"
            f"- **地区 / 签证**：{job.region.value} ({job.location}) | {job.visa_status.value}（{job.visa_notes}）\n"
            f"- **匹配分**：{job.match_score}/100\n"
            f"- **核心亮点**：" + ("；".join(job.match_highlights) or "契合 AI/后端方向") + "\n"
            f"- **主要 Gap**：" + ("；".join(job.skill_gaps) or "暂无明显硬伤") + "\n"
            f"- **简历建议**：重点突出你在汇丰业务线的 `Pair Trading Agent（A2A+MCP+LangGraph）`、`MarginRAG（100QPS 混合检索）` 与跨国英文交付经验。\n"
            f"- **投递链接**：{job.url or '无'}\n"
            f"（提示：配置 `LLM_API_KEY` 后可生成完整中英文定制简历 Bullet、Cover Letter 和面试预测题）"
        )
        req_lower = user_request.lower()
        is_english_role = job.region.value == "AU" or job.mnc
        if any(k in req_lower for k in ("简历建议", "改简历", "bullet")):
            lang_hint = (
                "Output resume bullets in natural English (since this is an AU/MNC role), with a 1-line Chinese tip."
                if is_english_role
                else "Output resume bullets in concise Chinese."
            )
            task_instruction = (
                "TASK: Resume Tailoring ONLY (keep total output under 600 Chinese chars / 350 English words).\n"
                f"- {lang_hint}\n"
                "- Provide 3 to 5 ready-to-paste resume bullets grounded strictly in the candidate's real projects (Pair Trading Agent, MarginRAG, HSBC Java microservices).\n"
                "- Provide 3 high-priority JD keywords to weave into the resume.\n"
                "- Do NOT write a Cover Letter, interview questions, or long general commentary."
            )
        elif any(k in req_lower for k in ("求职信", "cover letter")):
            lang_hint = "English (150-200 words)" if is_english_role else "Chinese (250-350 characters)"
            task_instruction = (
                f"TASK: Write ONE concise, ready-to-send Cover Letter in {lang_hint}.\n"
                "- Connect 2 real projects directly to the JD's top needs. No filler or extra commentary."
            )
        elif any(k in req_lower for k in ("打招呼", "话术")):
            lang_hint = "English (for LinkedIn/recruiter)" if is_english_role else "Chinese (for Boss直聘/猎头)"
            task_instruction = (
                f"TASK: Write 2 short recruiter outreach messages in {lang_hint} (Version A: ultra-brief; Version B: technical highlight).\n"
                "- Keep each version under 80 words/characters, ready to copy-paste."
            )
        elif "面试准备" in req_lower:
            task_instruction = (
                "TASK: Interview Prep ONLY (keep total output under 700 Chinese chars).\n"
                "- List 5 high-probability technical/behavioral interview questions tailored to this JD.\n"
                "- Under each question, give a 1-sentence answer angle grounded in the candidate's real projects."
            )
        else:
            task_instruction = (
                "TASK: Concise Deep-Dive Analysis ONLY (keep total output under 500 Chinese chars).\n"
                "- 3 key strengths matching this JD\n"
                "- 2 main gaps/risks (including AU 482 visa if applicable)\n"
                "- 1 concrete application recommendation + which project to lead with."
            )

        system_prompt = (
            "You are a concise, sharp career coach for 陈恩铭 (Enming Chen), a 3-YoE AI Agent (Python/LangChain/LangGraph/MCP/RAG) "
            "and Java Microservices engineer from HSBC business line targeting China & Australia tech/MNC roles (needs AU 482 sponsorship). "
            "Be crisp, structured for Feishu mobile reading, strictly grounded in his real projects, and NEVER exceed the requested scope."
        )
        user_prompt = f"""
Candidate Resume Summary:
{json.dumps(cand, ensure_ascii=False)}

Target Job (#{job.id}):
- Company: {job.company}
- Title: {job.title}
- Location: {job.location} ({job.region.value})
- Visa Assessment: {job.visa_status.value} ({job.visa_notes})
- Match Score: {job.match_score}/100
- URL: {job.url}
- JD:
{job.description[:3000]}

User Request:
{user_request}

{task_instruction}
"""
        return await self.llm.chat_coach(system_prompt, [{"role": "user", "content": user_prompt}], fallback)

    async def _general_chat(
        self,
        chat_id: str,
        user_text: str,
        active_job_id: int | None,
        active_draft_id: int | None,
    ) -> str:
        profile = self.settings.load_candidate_profile()
        context_parts: list[str] = []
        if active_job_id:
            job = self.db.get_job(active_job_id)
            if job:
                context_parts.append(
                    f"Active Job #{job.id}: {job.company} - {job.title} ({job.location}, score={job.match_score}, visa={job.visa_status.value})\nJD snippet: {job.description[:2500]}"
                )
        if active_draft_id:
            draft = self.db.get_draft(active_draft_id)
            if draft:
                context_parts.append(
                    f"Active Email Draft #{draft.id} (status={draft.status.value}): To={draft.to_addr}, Subject={draft.subject}\nBody:\n{draft.body_text}"
                )

        recent = self.db.get_recent_chat_messages(chat_id, limit=8)
        history = [{"role": m.role, "content": m.content} for m in recent]
        if not history or history[-1]["content"] != user_text:
            history.append({"role": "user", "content": user_text})

        system_prompt = (
            "You are Job Hunter Agent in Feishu group chat, assisting 陈恩铭 (Enming Chen) with China & Australia MNC job search. "
            "Be concise, pragmatic, and action-oriented. Never claim you sent an email unless the user explicitly ran 确认发送.\n"
            f"Candidate profile: {json.dumps(profile.get('candidate', {}), ensure_ascii=False)[:2200]}\n"
            + ("\nCurrent Context:\n" + "\n\n".join(context_parts) if context_parts else "")
        )
        fallback = (
            "收到你的消息！当前未配置 `LLM_API_KEY`，我处于轻量规则模式。\n"
            "你可以直接使用以下命令：\n"
            "- `推荐` / `推荐 au` / `推荐 cn`：查看高匹配外企岗位\n"
            "- `分析 #岗位ID`、`已投 #岗位ID`、`忽略 #岗位ID`\n"
            "- `待审批`、`确认发送 #草稿ID`、`取消发送 #草稿ID`\n"
            "- `立即抓取`、`查邮件`、`公司列表`、`状态`、`帮助`"
        )
        return await self.llm.chat_coach(system_prompt, history, fallback)

    def _format_stats(self) -> str:
        s = self.db.get_stats()
        return (
            "📊 **Job Hunter Agent 运行状态**\n"
            f"- 监控外企数：{s['enabled_companies']} 家\n"
            f"- 累计发现岗位：{s['total_jobs_seen']}（有效候选：{s['active_jobs']}）\n"
            f"- 地区分布：{json.dumps(s['jobs_by_region'], ensure_ascii=False)}\n"
            f"- 状态分布：{json.dumps(s['jobs_by_status'], ensure_ascii=False)}\n"
            f"- 识别求职邮件：{s['job_emails_detected']} 封 | 待审批回复草稿：{s['pending_email_drafts']} 封\n"
            f"- 大模型状态：{'已启用 (' + self.settings.llm_model + ')' if self.llm.enabled else '规则降级模式（未填 LLM_API_KEY）'}"
        )

    def _format_top_jobs(self, region: str | None = None) -> str:
        jobs = self.db.list_jobs(region=region, limit=8)
        if not jobs:
            return "暂时还没有符合条件的候选岗位，发送 `立即抓取` 即可马上拉取最新中澳外企岗位！"
        lines = [f"🎯 **精选岗位 Top {len(jobs)}**{f' ({region})' if region else ''}："]
        for j in jobs:
            visa_tag = f" | 签证:{j.visa_status.value}" if j.region.value == "AU" else ""
            lines.append(
                f"- **#{j.id}** [{j.region.value}] **{j.match_score}分** | {j.company} - {j.title} ({j.location}{visa_tag}) [{j.status.value}]"
            )
        lines.append("\n回复 `分析 #编号`、`简历建议 #编号` 或 `已投 #编号` 继续操作。")
        return "\n".join(lines)

    def _format_companies(self) -> str:
        companies = self.db.list_companies(enabled_only=True)
        lines = [f"🏢 **当前监控中澳外企清单（共 {len(companies)} 家）**："]
        for c in companies[:30]:
            lines.append(f"- {c.name} (`{c.provider}:{c.token}` | {','.join(c.regions)})")
        if len(companies) > 30:
            lines.append(f"... 其余 {len(companies) - 30} 家可通过 `/api/companies` 查看。")
        lines.append("\n新增示例：`添加公司 Canva smartrecruiters Canva AU,CN`")
        return "\n".join(lines)

    def _format_pending_drafts(self) -> str:
        drafts = self.db.list_drafts(status=EmailDraftStatus.PENDING_APPROVAL.value, limit=10)
        if not drafts:
            return "📭 当前没有待审批的邮件回复草稿。"
        lines = [f"✉️ **待你确认发送的邮件草稿（{len(drafts)} 封）**："]
        for d in drafts:
            preview = d.body_text.replace("\n", " ")[:90]
            lines.append(f"- **草稿 #{d.id}** → `{d.to_addr}` | 主题：{d.subject}\n  预览：{preview}...")
        lines.append("\n回复 `确认发送 #编号`、`修改草稿 #编号 <修改意见>` 或 `取消发送 #编号`。")
        return "\n".join(lines)

    @staticmethod
    def _help_text() -> str:
        return (
            "🤖 **Job Hunter Agent 飞书指令速查**\n"
            "- **岗位检索**：`推荐` / `推荐 au` / `推荐 cn` / `立即抓取`\n"
            "- **岗位深聊**：`分析 #编号` / `简历建议 #编号` / `求职信 #编号` / 直接粘贴一段 JD\n"
            "- **进度追踪**：`收藏 #编号` / `已投 #编号` / `面试 #编号` / `忽略 #编号`\n"
            "- **邮箱审批**：`查邮件` / `待审批` / `确认发送 #编号` / `修改草稿 #编号 <意见>` / `取消发送 #编号`\n"
            "- **公司管理**：`公司列表` / `添加公司 <名> <greenhouse|lever|ashby|smartrecruiters> <token> [CN,AU]` / `删除公司 <名>`\n"
            "- **系统信息**：`状态` / `帮助`（也可以直接用自然语言和我聊任何岗位！）"
        )

    @staticmethod
    def _extract_job_id(text: str) -> int | None:
        m = re.search(r"(?:岗位|职位|job)\s*#?(\d+)", text, re.IGNORECASE)
        if m:
            return int(m.group(1))
        if not re.search(r"(草稿|邮件|draft|发送)", text, re.IGNORECASE):
            m2 = re.search(r"#(\d+)", text)
            if m2:
                return int(m2.group(1))
        return None

    @staticmethod
    def _extract_draft_id(text: str) -> int | None:
        m = re.search(r"(?:草稿|邮件|draft)\s*#?(\d+)", text, re.IGNORECASE)
        if m:
            return int(m.group(1))
        if re.search(r"(发送|draft|草稿|邮件|approve|cancel)", text, re.IGNORECASE):
            m2 = re.search(r"#(\d+)", text)
            if m2:
                return int(m2.group(1))
        return None

    @staticmethod
    def _extract_any_id(text: str) -> int | None:
        m = re.search(r"#?(\d+)", text)
        return int(m.group(1)) if m else None
