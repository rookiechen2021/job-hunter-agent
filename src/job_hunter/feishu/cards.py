from __future__ import annotations

from typing import Any

from job_hunter.storage.models import EmailCategory, EmailDraft, EmailRecord, JobRecord, Region, VisaStatus

VISA_BADGES = {
    VisaStatus.SPONSORSHIP_MENTIONED: "🟢 明确提及签证担保/搬迁",
    VisaStatus.OPEN: "🟢 外企482担保较友好",
    VisaStatus.UNKNOWN: "🟡 未写明担保政策（建议沟通确认）",
    VisaStatus.REJECTED_PR_CITIZEN: "🔴 要求PR/Citizen",
    VisaStatus.NOT_APPLICABLE: "⚪ 中国/远程不涉及澳洲工签",
}

REGION_LABELS = {
    Region.AU: "🇦🇺 澳洲外企",
    Region.CN: "🇨🇳 中国外企",
    Region.REMOTE: "🌏 APAC/全球远程",
    Region.OTHER: "🌐 其他地区",
}

EMAIL_CATEGORY_META = {
    EmailCategory.INTERVIEW: ("📅 面试邀请", "red"),
    EmailCategory.OFFER: ("🎉 Offer / 录用通知", "green"),
    EmailCategory.RECRUITER: ("💬 HR / 猎头主动联系", "blue"),
    EmailCategory.OA: ("🧪 在线笔试 / 技术测评", "orange"),
    EmailCategory.REJECTION: ("📄 求职进度更新（婉拒）", "grey"),
    EmailCategory.APPLICATION_ACK: ("✅ 投递确认回执", "wathet"),
    EmailCategory.NON_JOB: ("📩 邮件通知", "grey"),
}


def build_job_card(job: JobRecord) -> dict[str, Any]:
    """Build a Feishu Interactive Card for a recommended MNC job."""
    region_label = REGION_LABELS.get(job.region, job.region.value)
    header_color = "green" if job.match_score >= 82 else ("blue" if job.region == Region.AU else "turquoise")

    meta_lines = [
        f"**公司**：{job.company} {'（外企）' if job.mnc else ''}",
        f"**地点**：{job.location or '未标注'}" + (f" | **模式**：{job.work_mode}" if job.work_mode else ""),
    ]
    if job.salary:
        meta_lines.append(f"**薪资**：{job.salary}")
    if job.region == Region.AU:
        meta_lines.append(f"**澳洲 482 签证评估**：{VISA_BADGES.get(job.visa_status, job.visa_status.value)}")
        if job.visa_notes:
            meta_lines.append(f"**签证备注**：{job.visa_notes}")
    meta_lines.append(f"**来源**：`{job.source}` | **岗位编号**：`#{job.id}`")

    highlights_md = (
        "\n".join(f"- {h}" for h in job.match_highlights)
        if job.match_highlights
        else "- 与你的 AI Agent / Python / Java 背景相契合"
    )
    gaps_md = (
        "\n".join(f"- {g}" for g in job.skill_gaps)
        if job.skill_gaps
        else "- 暂无明显硬性短板"
    )

    actions: list[dict[str, Any]] = []
    if job.url:
        actions.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🔗 官网投递"},
                "type": "primary",
                "url": job.url,
            }
        )
    actions.extend(
        [
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🔍 深度分析"},
                "type": "default",
                "value": {"action": "analyze_job", "job_id": str(job.id)},
            },
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "📝 定制简历/求职信"},
                "type": "default",
                "value": {"action": "tailor_resume", "job_id": str(job.id)},
            },
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "✅ 标记已投"},
                "type": "default",
                "value": {"action": "mark_applied", "job_id": str(job.id)},
            },
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "⏭️ 忽略"},
                "type": "danger",
                "value": {"action": "mark_ignored", "job_id": str(job.id)},
            },
        ]
    )

    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": header_color,
            "title": {
                "tag": "plain_text",
                "content": f"[{region_label}] {job.match_score}分 | {job.company} - {job.title}",
            },
        },
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(meta_lines)}},
            {"tag": "hr"},
            {
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": f"**🤖 AI 匹配点评**\n{job.match_summary or '综合匹配度较高'}\n\n**✨ 核心匹配点**\n{highlights_md}\n\n**⚠️ 潜在差距/关注点**\n{gaps_md}",
                },
            },
            {"tag": "action", "actions": actions},
            {
                "tag": "note",
                "elements": [
                    {
                        "tag": "plain_text",
                        "content": f"直接回复本群「分析 #{job.id}」「求职信 #{job.id}」或直接提问，Agent 会结合此岗位继续陪你聊。",
                    }
                ],
            },
        ],
    }


def build_email_card(email: EmailRecord, draft: EmailDraft | None) -> dict[str, Any]:
    """Build a Feishu Interactive Card for an incoming job email and optional reply approval."""
    cat_label, color = EMAIL_CATEGORY_META.get(email.category, ("📩 求职邮件", "blue"))
    elements: list[dict[str, Any]] = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": (
                    f"**监控邮箱**：`{email.account_address}`\n"
                    f"**发件人**：{email.sender}\n"
                    f"**主题**：{email.subject}\n"
                    f"**🤖 AI 摘要**：{email.ai_summary}"
                ),
            },
        }
    ]

    if draft is not None:
        elements.append({"tag": "hr"})
        elements.append(
            {
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": (
                        f"**✉️ 已为你起草回复草稿 `#{draft.id}`（尚未发送，等待你确认）**\n"
                        f"**收件人**：`{draft.to_addr}`\n"
                        f"**回复主题**：{draft.subject}\n\n"
                        f"```text\n{draft.body_text[:2000]}\n```"
                    ),
                },
            }
        )
        elements.append(
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": f"✉️ 确认发送 #{draft.id}"},
                        "type": "primary",
                        "value": {"action": "approve_draft", "draft_id": str(draft.id)},
                    },
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "🚫 暂不回复"},
                        "type": "danger",
                        "value": {"action": "cancel_draft", "draft_id": str(draft.id)},
                    },
                ],
            }
        )
        elements.append(
            {
                "tag": "note",
                "elements": [
                    {
                        "tag": "plain_text",
                        "content": f"想先微调文案？直接回复：修改草稿 #{draft.id} <你的修改意见>（例如补充方便面试的时间）。",
                    }
                ],
            }
        )
    else:
        elements.append(
            {
                "tag": "note",
                "elements": [
                    {"tag": "plain_text", "content": "此邮件判断无需自动起草回复；如需代写，可直接在群里告诉我。"}
                ],
            }
        )

    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": color,
            "title": {
                "tag": "plain_text",
                "content": f"{cat_label} | {email.subject[:60]}",
            },
        },
        "elements": elements,
    }


def build_text_card(title: str, markdown_body: str, color: str = "blue") -> dict[str, Any]:
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": color,
            "title": {"tag": "plain_text", "content": title[:80]},
        },
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": markdown_body[:3800]}},
        ],
    }
