from __future__ import annotations

import hashlib
import re
from typing import Any

from job_hunter.storage.models import JobRecord, JobStatus, RawJob, Region, VisaStatus

CHINA_LOCATION_PATTERNS = [
    r"\bchina\b",
    r"\bshanghai\b",
    r"\bshenzhen\b",
    r"\bguangzhou\b",
    r"\bbeijing\b",
    r"\bhangzhou\b",
    r"\bsuzhou\b",
    r"\bchengdu\b",
    r"\bhong\s*kong\b",
    r"\bzhuhai\b",
    r"\bnanjing\b",
    r"\bwuhan\b",
    r"\bxiamen\b",
    r"\bxi'?an\b",
    r"\bdalian\b",
    r"\bgreater china\b",
    r"中国|上海|深圳|广州|北京|杭州|苏州|成都|香港|珠海|南京|武汉|厦门",
]

AUSTRALIA_LOCATION_PATTERNS = [
    r"\baustralia\b",
    r"\bsydney\b",
    r"\bmelbourne\b",
    r"\bbrisbane\b",
    r"\bperth\b",
    r"\badelaide\b",
    r"\bcanberra\b",
    r"\bnsw\b",
    r"\bnew south wales\b",
    r"\bvictoria\b",
    r"\bqueensland\b",
    r"\bqld\b",
    r"\banz\b",
    r"澳洲|澳大利亚|悉尼|墨尔本|布里斯班|珀斯",
]

APAC_REMOTE_PATTERNS = [
    r"\bremote\b.*\b(apac|asia[\s-]*pacific|worldwide|global|anywhere)\b",
    r"\b(apac|asia[\s-]*pacific|worldwide|global|anywhere)\b.*\bremote\b",
    r"\bremote\s*-\s*(global|worldwide|apac)\b",
    r"^worldwide(\s+remote)?$",
    r"^anywhere$",
]

NON_TARGET_REMOTE_EXCLUSIONS = [
    r"\bus\s+only\b",
    r"\bunited states\s+only\b",
    r"\busa\s+only\b",
    r"\bremote\s*\(?\s*(us|usa|united states|uk|europe|emea|canada|latam|north america)\s*\)?$",
    r"\bamericas\s+only\b",
    r"\beurope\s+only\b",
    r"\buk\s+only\b",
]

AU_VISA_REJECT_PATTERNS = [
    r"australian\s+citizen(ship)?(\s+only|\s+is\s+required|\s+required)?",
    r"must\s+be\s+an?\s+australian\s+citizen",
    r"citizenship\s+is\s+(a\s+)?requirement",
    r"\b(nv1|nv2|pv|baseline)\s*(security\s*)?clearance\b",
    r"\bagsva\b",
    r"\bsecurity\s+clearance\s+(is\s+)?required\b",
    r"must\s+hold\s+(australian\s+)?(citizenship|permanent\s+residen)",
    r"permanent\s+residen(t|cy)\s+(or\s+citizen(ship)?)?\s+(only|is\s+required|required)",
    r"australian\s+pr\s+or\s+citizen",
    r"(no|not|unable\s+to|cannot|do\s+not|won't|will\s+not)\s+(offer|provide|support)?\s*(visa\s+)?sponsorship",
    r"sponsorship\s+(is\s+)?not\s+(available|offered|provided)",
    r"without\s+(the\s+need\s+for\s+)?(visa\s+)?sponsorship",
    r"full\s+(unrestricted\s+)?working\s+rights\s+in\s+australia",
    r"unrestricted\s+australian\s+work(ing)?\s+rights",
    r"already\s+have\s+(full\s+)?(work|working)\s+rights\s+in\s+australia",
]

AU_VISA_POSITIVE_PATTERNS = [
    r"visa\s+sponsorship\s+(available|provided|offered|supported|considered)?",
    r"sponsor(ing|ship)?\s+(a\s+)?(482|tss|work\s+visa|skilled\s+visa)",
    r"\bsubclass\s*482\b",
    r"\b482\s+visa\b",
    r"relocation\s+(support|assistance|package|provided)",
    r"open\s+to\s+international\s+candidates",
    r"global\s+mobility",
]

KNOWN_MNC_NAMES = {
    "hsbc", "standard chartered", "morgan stanley", "goldman sachs", "jpmorgan", "citibank", "citi",
    "ubs", "macquarie", "anz", "commbank", "commonwealth bank", "nab", "westpac", "airwallex",
    "stripe", "wise", "paypal", "visa", "mastercard", "block", "afterpay", "xero", "plaid",
    "atlassian", "canva", "wisetech", "rea group", "safetyculture", "culture amp", "rokt",
    "microsoft", "amazon", "aws", "google", "meta", "apple", "nvidia", "sap", "ibm", "oracle",
    "salesforce", "servicenow", "autodesk", "adobe", "ebay", "thoughtworks", "red hat", "redhat",
    "databricks", "snowflake", "cloudflare", "gitlab", "elastic", "mongodb", "twilio", "okta",
    "anthropic", "openai", "cohere", "langchain", "vercel", "notion", "linear", "elevenlabs",
    "bosch", "siemens", "tesla", "intel", "amd", "qualcomm", "cisco", "vmware", "broadcom",
    "optiver", "imc", "citadel", "jane street", "two sigma", "dovetail", "harrison.ai",
    "employment hero", "linktree", "immutable", "octopus deploy", "intercom", "airtable",
    "pinterest", "booking", "agoda", "grab", "shopee", "rakuten", "accenture", "deloitte", "pwc",
}


def _normalize_text(text: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", text.lower()).strip()


def make_dedup_key(company: str, title: str, region: Region) -> str:
    norm = f"{_normalize_text(company)}|{_normalize_text(title)}|{region.value}"
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()


def classify_region(location: str, description: str = "") -> Region:
    loc_lower = (location or "").lower().strip()
    if any(re.search(p, loc_lower) for p in CHINA_LOCATION_PATTERNS):
        return Region.CN
    if any(re.search(p, loc_lower) for p in AUSTRALIA_LOCATION_PATTERNS):
        return Region.AU
    if loc_lower and any(re.search(p, loc_lower) for p in NON_TARGET_REMOTE_EXCLUSIONS):
        return Region.OTHER
    if any(re.search(p, loc_lower) for p in APAC_REMOTE_PATTERNS):
        return Region.REMOTE
    # Fallback: check description header if location is blank or generic "Remote"
    if not loc_lower or loc_lower == "remote":
        head = (description or "")[:800].lower()
        if any(re.search(p, head) for p in CHINA_LOCATION_PATTERNS):
            return Region.CN
        if any(re.search(p, head) for p in AUSTRALIA_LOCATION_PATTERNS):
            return Region.AU
        if loc_lower == "remote" and not any(re.search(p, head) for p in NON_TARGET_REMOTE_EXCLUSIONS):
            return Region.REMOTE
    return Region.OTHER


def evaluate_au_visa(
    title: str,
    description: str,
    company_visa_friendly: bool = False,
) -> tuple[VisaStatus, str]:
    text = f"{title}\n{description}".lower()
    for pattern in AU_VISA_REJECT_PATTERNS:
        m = re.search(pattern, text)
        if m:
            return VisaStatus.REJECTED_PR_CITIZEN, f"命中澳洲身份/清查硬限制: '{m.group(0)}'"

    for pattern in AU_VISA_POSITIVE_PATTERNS:
        m = re.search(pattern, text)
        if m:
            return VisaStatus.SPONSORSHIP_MENTIONED, f"JD提及签证担保/搬迁支持: '{m.group(0)}'"

    if company_visa_friendly:
        return VisaStatus.OPEN, "未见PR/Citizen限制，且该外企历史对482雇主担保较友好"

    return VisaStatus.UNKNOWN, "JD未明确写明签证限制或担保政策，建议投递前/沟通中确认482担保"


def _extract_min_years_required(description: str) -> int | None:
    text = (description or "").lower()
    matches = re.findall(
        r"(\d{1,2})\s*\+?\s*(?:years?|yrs?)\s+(?:of\s+)?(?:[a-z0-9/&-]+\s+){0,3}experience",
        text,
    )
    zh_matches = re.findall(r"(\d{1,2})\s*年以?上.*?(?:工作|开发|研发|相关)经验", text)
    nums = [int(n) for n in (matches + zh_matches) if 0 < int(n) <= 20]
    if not nums:
        return None
    return min(nums)


def is_likely_mnc(company: str, marked_mnc: bool) -> bool:
    if marked_mnc:
        return True
    comp_lower = company.lower().strip()
    return any(known in comp_lower for known in KNOWN_MNC_NAMES)


def pre_filter_and_score(
    raw: RawJob,
    profile: dict[str, Any],
) -> tuple[bool, str, JobRecord]:
    """
    Stage-1 zero-LLM-cost deterministic filter and rule scorer.
    Returns (passed, reason, JobRecord).
    """
    prefs = profile.get("job_preferences") or {}
    region = classify_region(raw.location, raw.description)
    dedup_key = make_dedup_key(raw.company, raw.title, region)
    mnc_flag = is_likely_mnc(raw.company, raw.mnc)

    base_record = JobRecord(
        dedup_key=dedup_key,
        source=raw.source,
        external_id=raw.external_id,
        company=raw.company,
        title=raw.title,
        location=raw.location,
        region=region,
        url=raw.url,
        description=raw.description,
        department=raw.department,
        salary=raw.salary,
        work_mode=raw.work_mode,
        posted_at=raw.posted_at,
        mnc=mnc_flag,
    )

    # 1. Region check
    if region == Region.OTHER:
        base_record.status = JobStatus.FILTERED_OUT
        return False, f"非中国/澳洲/APAC远程地区: {raw.location}", base_record

    # 2. Excluded title keywords
    title_lower = raw.title.lower()
    exclude_titles = prefs.get("exclude_title_keywords") or []
    for kw in exclude_titles:
        if kw.lower() in title_lower:
            base_record.status = JobStatus.FILTERED_OUT
            return False, f"职位标题命中排除词: {kw}", base_record

    # 3. Australia visa hard filter
    if region == Region.AU:
        visa_status, visa_notes = evaluate_au_visa(
            raw.title, raw.description, raw.company_visa_friendly
        )
        base_record.visa_status = visa_status
        base_record.visa_notes = visa_notes
        au_prefs = (prefs.get("target_regions") or {}).get("australia") or {}
        if au_prefs.get("strict_reject_citizen_or_pr_only", True) and visa_status == VisaStatus.REJECTED_PR_CITIZEN:
            base_record.status = JobStatus.FILTERED_OUT
            return False, visa_notes, base_record
    else:
        base_record.visa_status = VisaStatus.NOT_APPLICABLE
        base_record.visa_notes = "中国/远程岗位不涉及澳洲工签"

    # 4. Years of experience hard reject
    hard_reject_yrs = int((prefs.get("preferred_experience_years") or {}).get("hard_reject_min_years", 8))
    min_yrs = _extract_min_years_required(raw.description)
    if min_yrs is not None and min_yrs >= hard_reject_yrs:
        base_record.status = JobStatus.FILTERED_OUT
        return False, f"要求最低 {min_yrs} 年经验，超出目标年限阈值({hard_reject_yrs}年)", base_record

    # 5. Role relevance & skill scoring
    full_text = f"{raw.title}\n{raw.department}\n{raw.description}".lower()
    primary_kws = prefs.get("primary_role_keywords") or [
        "ai agent", "agentic", "llm", "generative ai", "genai", "ai engineer", "rag", "nlp", "大模型", "智能体"
    ]
    secondary_kws = prefs.get("secondary_role_keywords") or [
        "python", "java", "backend", "software engineer", "full stack", "fintech", "后端"
    ]

    title_primary_hits = [kw for kw in primary_kws if kw.lower() in title_lower]
    title_secondary_hits = [kw for kw in secondary_kws if kw.lower() in title_lower]
    desc_primary_hits = [kw for kw in primary_kws if kw.lower() in full_text]

    # Must match at least some engineering/AI relevance in title or strong AI keywords in JD
    eng_title_tokens = ("engineer", "developer", "scientist", "architect", "ai", "llm", "ml", "python", "java", "研发", "开发", "算法", "工程")
    if not any(tok in title_lower for tok in eng_title_tokens):
        base_record.status = JobStatus.FILTERED_OUT
        return False, f"非工程/研发类岗位: {raw.title}", base_record

    if not title_primary_hits and not title_secondary_hits and not desc_primary_hits:
        base_record.status = JobStatus.FILTERED_OUT
        return False, "未命中AI/Python/Java/后端目标方向关键词", base_record

    # Compute deterministic rule score (0 - 100)
    score = 35
    highlights: list[str] = []
    gaps: list[str] = []

    if title_primary_hits:
        score += 25
        highlights.append(f"职位直击主方向({', '.join(title_primary_hits[:3])})")
    elif desc_primary_hits:
        score += 15
        highlights.append(f"JD包含核心AI关键词({', '.join(desc_primary_hits[:3])})")
    elif title_secondary_hits:
        score += 10
        highlights.append(f"命中外企工程/后端方向({', '.join(title_secondary_hits[:2])})")

    # Resume-specific tech stack boosts
    ai_stack_hits = [
        kw for kw in ("langchain", "langgraph", "mcp", "rag", "milvus", "vector", "agent", "prompt", "pytorch", "bert", "fastapi", "python", "redis")
        if kw in full_text
    ]
    java_stack_hits = [
        kw for kw in ("java", "spring boot", "spring cloud", "microservice", "kafka", "postgresql", "mysql", "docker", "kubernetes", "k8s")
        if kw in full_text
    ]
    fintech_hits = [
        kw for kw in ("bank", "fintech", "trading", "financial", "payment", "compliance", "risk", "wealth", "capital markets", "金融", "券商", "银行")
        if kw in full_text
    ]

    if ai_stack_hits:
        score += min(20, len(ai_stack_hits) * 4)
        highlights.append(f"高度契合AI/Python技术栈: {', '.join(ai_stack_hits[:5])}")
    if java_stack_hits:
        score += min(10, len(java_stack_hits) * 2)
        highlights.append(f"契合Java/微服务/云原生经验: {', '.join(java_stack_hits[:4])}")
    if fintech_hits:
        score += 8
        highlights.append("金融科技/银行领域契合你的汇丰业务线经历")
    if mnc_flag:
        score += 6
        highlights.append("知名外企/跨国团队")
    if region == Region.AU and base_record.visa_status == VisaStatus.SPONSORSHIP_MENTIONED:
        score += 8
        highlights.append("明确提及澳洲签证担保/搬迁支持")
    elif region == Region.AU and base_record.visa_status == VisaStatus.UNKNOWN:
        gaps.append("需确认是否提供澳洲 482 雇主担保")

    # Detect potential skill gaps
    for gap_kw, label in (
        ("rust", "提及 Rust"),
        ("c++", "提及 C++"),
        ("go ", "提及 Golang"),
        ("golang", "提及 Golang"),
        ("phd", "偏好/提及 PhD"),
        ("staff ", "偏 Staff 资深级别"),
    ):
        if gap_kw in full_text:
            gaps.append(label)

    # Penalize pure frontend or mobile roles that slipped through "software engineer"
    if any(kw in title_lower for kw in ("ios", "android", "frontend", "front-end", "react native", "flutter", "qa ", "test engineer", "devops", "sre")) and not title_primary_hits:
        score -= 22
        gaps.append("偏前端/移动端/运维方向，与主攻 AI+后端契合度一般")

    # Mild penalty if minimum required years is 5-7 (stretch for 3 YoE)
    if min_yrs is not None and 5 <= min_yrs < hard_reject_yrs:
        score -= 8
        gaps.append(f"JD标明 {min_yrs}+ 年经验，需用项目深度弥补年限")

    final_rule_score = max(0, min(100, score))
    base_record.rule_score = final_rule_score
    base_record.match_score = final_rule_score
    base_record.match_highlights = highlights[:5]
    base_record.skill_gaps = gaps[:4]
    base_record.match_summary = (
        f"[{region.value}] {raw.company} - {raw.title}（规则预估 {final_rule_score} 分）。"
        + ("；".join(highlights[:2]) if highlights else "")
    )
    base_record.recommended_action = (
        "强烈建议优先投递" if final_rule_score >= 78 else ("值得投递并针对性微调简历" if final_rule_score >= 65 else "可作为备选")
    )
    base_record.status = JobStatus.NEW
    return True, "ok", base_record
