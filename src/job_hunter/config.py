from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class MailboxConfig(BaseModel):
    name: str
    provider: str = "custom"
    address: str
    password: str = ""
    imap_host: str
    imap_port: int = 993
    smtp_host: str
    smtp_port: int = 465
    use_ssl: bool = True
    send_imap_id: bool = False
    enabled: bool = True


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Runtime & server
    app_env: str = "production"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    tz: str = "Asia/Shanghai"
    database_path: str = "data/job_hunter.db"
    candidate_profile_path: str = "config/candidate_profile.yaml"
    companies_config_path: str = "config/companies.yaml"
    mailboxes_config_path: str = "config/mailboxes.yaml"
    admin_api_key: str = ""

    # Scheduler
    job_crawl_times: str = "08:30,18:30"
    email_poll_interval_minutes: int = 15
    min_push_score: int = 65
    max_push_per_batch: int = 12
    company_cooldown_days: int = 30
    enable_scheduler: bool = True

    # Unified OpenAI-compatible LLM
    llm_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    llm_model: str = "gemini-2.5-flash"
    llm_api_key: str = ""
    llm_temperature: float = 0.2
    llm_timeout_seconds: int = 45
    max_llm_score_per_run: int = 40

    # Feishu bot (WebSocket long-connection mode)
    feishu_enabled: bool = False
    feishu_app_id: str = ""
    feishu_app_secret: str = ""
    feishu_target_chat_id: str = ""

    # Quick mailbox env vars
    mail_163_enabled: bool = False
    mail_163_address: str = ""
    mail_163_password: str = ""

    mail_gmail_enabled: bool = False
    mail_gmail_address: str = ""
    mail_gmail_password: str = ""

    mail_outlook_enabled: bool = False
    mail_outlook_address: str = ""
    mail_outlook_password: str = ""

    # Email safety gates
    email_require_human_approval: bool = True
    email_send_dry_run: bool = False

    # Optional third-party & public collectors
    adzuna_app_id: str = ""
    adzuna_app_key: str = ""
    enable_linkedin_public: bool = True
    enable_seek_public: bool = True
    enable_remote_boards: bool = True
    enable_cn_domestic_boards: bool = True
    cn_target_cities: str = "广州,深圳"

    def resolved_path(self, raw_path: str) -> Path:
        p = Path(raw_path)
        if p.is_absolute():
            return p
        return Path.cwd() / p

    def load_candidate_profile(self) -> dict[str, Any]:
        path = self.resolved_path(self.candidate_profile_path)
        if not path.exists():
            return {}
        with path.open("r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}

    def load_companies_yaml(self) -> list[dict[str, Any]]:
        path = self.resolved_path(self.companies_config_path)
        if not path.exists():
            return []
        with path.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return data.get("companies", []) or []

    def load_mailboxes(self) -> list[MailboxConfig]:
        mailboxes: list[MailboxConfig] = []
        seen_addresses: set[str] = set()

        # 1. Load from mailboxes.yaml
        yaml_path = self.resolved_path(self.mailboxes_config_path)
        if yaml_path.exists():
            with yaml_path.open("r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            for item in data.get("mailboxes", []) or []:
                password = item.get("password", "")
                if not password and item.get("password_env"):
                    password = os.getenv(item["password_env"], "")
                mb = MailboxConfig(
                    name=item["name"],
                    provider=item.get("provider", "custom"),
                    address=item["address"],
                    password=password,
                    imap_host=item["imap_host"],
                    imap_port=int(item.get("imap_port", 993)),
                    smtp_host=item["smtp_host"],
                    smtp_port=int(item.get("smtp_port", 465)),
                    use_ssl=bool(item.get("use_ssl", True)),
                    send_imap_id=bool(item.get("send_imap_id", item.get("provider") == "163")),
                    enabled=bool(item.get("enabled", True)),
                )
                if mb.enabled and mb.address:
                    mailboxes.append(mb)
                    seen_addresses.add(mb.address.lower())

        # 2. Quick env-var presets
        quick_presets = [
            (
                self.mail_163_enabled,
                MailboxConfig(
                    name="163_primary",
                    provider="163",
                    address=self.mail_163_address,
                    password=self.mail_163_password,
                    imap_host="imap.163.com",
                    imap_port=993,
                    smtp_host="smtp.163.com",
                    smtp_port=465,
                    use_ssl=True,
                    send_imap_id=True,
                    enabled=True,
                ),
            ),
            (
                self.mail_gmail_enabled,
                MailboxConfig(
                    name="gmail_global",
                    provider="gmail",
                    address=self.mail_gmail_address,
                    password=self.mail_gmail_password,
                    imap_host="imap.gmail.com",
                    imap_port=993,
                    smtp_host="smtp.gmail.com",
                    smtp_port=465,
                    use_ssl=True,
                    send_imap_id=False,
                    enabled=True,
                ),
            ),
            (
                self.mail_outlook_enabled,
                MailboxConfig(
                    name="outlook_global",
                    provider="outlook",
                    address=self.mail_outlook_address,
                    password=self.mail_outlook_password,
                    imap_host="outlook.office365.com",
                    imap_port=993,
                    smtp_host="smtp.office365.com",
                    smtp_port=587,
                    use_ssl=False,
                    send_imap_id=False,
                    enabled=True,
                ),
            ),
        ]
        for enabled, mb in quick_presets:
            if enabled and mb.address and mb.address.lower() not in seen_addresses:
                mailboxes.append(mb)
                seen_addresses.add(mb.address.lower())

        return mailboxes

    def parse_crawl_times(self) -> list[tuple[int, int]]:
        result: list[tuple[int, int]] = []
        for token in self.job_crawl_times.split(","):
            token = token.strip()
            if not token or ":" not in token:
                continue
            hour_s, min_s = token.split(":", 1)
            result.append((int(hour_s), int(min_s)))
        return result or [(8, 30), (18, 30)]
