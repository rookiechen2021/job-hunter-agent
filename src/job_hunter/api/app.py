from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from job_hunter.config import Settings
from job_hunter.runtime import AgentRuntime
from job_hunter.storage.models import CompanyTarget, JobStatus, RawJob


class IngestJobsRequest(BaseModel):
    jobs: list[RawJob]
    push_to_feishu: bool = True


class JobStatusUpdateRequest(BaseModel):
    status: JobStatus


class ChatRequest(BaseModel):
    chat_id: str = "api_default"
    message: str
    job_id: int | None = None
    draft_id: int | None = None


class SimulateEmailRequest(BaseModel):
    account_name: str = "163_primary"
    account_address: str = "15011618015@163.com"
    sender: str
    subject: str
    body_text: str
    imap_uid: str = Field(default="")
    notify_feishu: bool = False


class DraftRevisionRequest(BaseModel):
    subject: str | None = None
    body_text: str | None = None


def create_app(
    settings: Settings | None = None,
    *,
    enable_background_tasks: bool = True,
) -> FastAPI:
    cfg = settings or Settings()
    if not enable_background_tasks:
        cfg = cfg.model_copy(update={"enable_scheduler": False, "feishu_enabled": False})

    runtime = AgentRuntime(cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await runtime.start()
        try:
            yield
        finally:
            await runtime.stop()

    app = FastAPI(
        title="Job Hunter Agent API",
        description=(
            "Lightweight cloud-ready Feishu Job Hunter Agent for China & Australia MNC roles. "
            "Includes external job ingestion API (for Boss直聘/猎聘 local scripts), company watchlist management, "
            "and human-in-the-loop email draft approvals."
        ),
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.runtime = runtime

    def verify_api_key(x_api_key: str | None = Header(default=None)) -> None:
        expected = runtime.settings.admin_api_key.strip()
        if expected and x_api_key != expected:
            raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key header")

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "feishu_enabled": runtime.feishu.is_configured,
            "llm_enabled": runtime.llm.enabled,
            "llm_model": runtime.settings.llm_model if runtime.llm.enabled else "rule_fallback",
            "scheduler_running": bool(runtime.scheduler and runtime.scheduler.running),
        }

    @app.get("/api/stats", dependencies=[Depends(verify_api_key)])
    async def get_stats() -> dict[str, Any]:
        return runtime.db.get_stats()

    # ------------------------------------------------------------------
    # Jobs & External Ingestion Plugin API
    # ------------------------------------------------------------------
    @app.get("/api/jobs", dependencies=[Depends(verify_api_key)])
    async def list_jobs(
        region: str | None = Query(default=None, description="CN | AU | REMOTE"),
        status: str | None = Query(default=None),
        min_score: int = Query(default=0, ge=0, le=100),
        company: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> list[dict[str, Any]]:
        jobs = runtime.db.list_jobs(
            region=region, status=status, min_score=min_score, company=company, limit=limit
        )
        return [j.model_dump() for j in jobs]

    @app.get("/api/jobs/{job_id}", dependencies=[Depends(verify_api_key)])
    async def get_job(job_id: int) -> dict[str, Any]:
        job = runtime.db.get_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail=f"Job #{job_id} not found")
        return job.model_dump()

    @app.patch("/api/jobs/{job_id}", dependencies=[Depends(verify_api_key)])
    async def update_job(job_id: int, req: JobStatusUpdateRequest) -> dict[str, Any]:
        updated = runtime.db.update_job_status(job_id, req.status)
        if not updated:
            raise HTTPException(status_code=404, detail=f"Job #{job_id} not found")
        return updated.model_dump()

    @app.post("/api/jobs/ingest", dependencies=[Depends(verify_api_key)])
    async def ingest_external_jobs(req: IngestJobsRequest) -> dict[str, Any]:
        """
        Extensible ingestion endpoint for external/local scrapers (e.g. Boss直聘, 猎聘, custom RSS).
        Runs full dedup, AU visa & rule filtering, LLM scoring, and optional Feishu card push.
        """
        push_cb = (
            runtime.feishu.push_job
            if (req.push_to_feishu and runtime.feishu.is_configured)
            else None
        )
        return await runtime.pipeline.ingest_raw_jobs(req.jobs, push_callback=push_cb)

    @app.post("/api/jobs/crawl", dependencies=[Depends(verify_api_key)])
    async def trigger_crawl(include_public_boards: bool = Query(default=True)) -> dict[str, Any]:
        return await runtime.run_crawl_and_push(include_public_boards=include_public_boards)

    # ------------------------------------------------------------------
    # Companies Watchlist
    # ------------------------------------------------------------------
    @app.get("/api/companies", dependencies=[Depends(verify_api_key)])
    async def list_companies(enabled_only: bool = Query(default=False)) -> list[dict[str, Any]]:
        return [c.model_dump() for c in runtime.db.list_companies(enabled_only=enabled_only)]

    @app.post("/api/companies", dependencies=[Depends(verify_api_key)])
    async def add_company(company: CompanyTarget) -> dict[str, Any]:
        saved = runtime.db.add_company(company)
        return saved.model_dump()

    @app.delete("/api/companies/{company_id}", dependencies=[Depends(verify_api_key)])
    async def delete_company(company_id: int) -> dict[str, Any]:
        ok = runtime.db.delete_company(company_id=company_id)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Company #{company_id} not found")
        return {"deleted": True, "id": company_id}

    # ------------------------------------------------------------------
    # Emails & Human-in-the-Loop Drafts
    # ------------------------------------------------------------------
    @app.get("/api/emails", dependencies=[Depends(verify_api_key)])
    async def list_emails(
        job_only: bool = Query(default=True),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> list[dict[str, Any]]:
        return [e.model_dump() for e in runtime.db.list_emails(job_only=job_only, limit=limit)]

    @app.post("/api/emails/poll", dependencies=[Depends(verify_api_key)])
    async def trigger_email_poll() -> dict[str, Any]:
        return await runtime.run_email_poll_and_notify()

    @app.post("/api/emails/simulate", dependencies=[Depends(verify_api_key)])
    async def simulate_incoming_email(req: SimulateEmailRequest) -> dict[str, Any]:
        """Inject a sample incoming email to verify classification, reply drafting, and approval flow."""
        import time

        uid = req.imap_uid or f"sim-{int(time.time() * 1000)}"
        notify_cb = (
            runtime.feishu.push_email_alert
            if (req.notify_feishu and runtime.feishu.is_configured)
            else None
        )
        saved_email, draft = await runtime.email_monitor.process_incoming_email(
            account_name=req.account_name,
            account_address=req.account_address,
            imap_uid=uid,
            sender=req.sender,
            subject=req.subject,
            body_text=req.body_text,
            notify_callback=notify_cb,
        )
        return {
            "email": saved_email.model_dump() if saved_email else None,
            "draft": draft.model_dump() if draft else None,
        }

    @app.get("/api/drafts", dependencies=[Depends(verify_api_key)])
    async def list_drafts(
        status: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> list[dict[str, Any]]:
        return [d.model_dump() for d in runtime.db.list_drafts(status=status, limit=limit)]

    @app.patch("/api/drafts/{draft_id}", dependencies=[Depends(verify_api_key)])
    async def edit_draft(draft_id: int, req: DraftRevisionRequest) -> dict[str, Any]:
        try:
            updated = runtime.db.update_draft_body(draft_id, subject=req.subject, body_text=req.body_text)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not updated:
            raise HTTPException(status_code=404, detail=f"Draft #{draft_id} not found")
        return updated.model_dump()

    @app.post("/api/drafts/{draft_id}/approve", dependencies=[Depends(verify_api_key)])
    async def approve_draft(draft_id: int) -> dict[str, Any]:
        ok, message = await runtime.email_monitor.approve_and_send_draft(draft_id)
        if not ok:
            raise HTTPException(status_code=400, detail=message)
        return {"approved": True, "message": message}

    @app.post("/api/drafts/{draft_id}/cancel", dependencies=[Depends(verify_api_key)])
    async def cancel_draft(draft_id: int) -> dict[str, Any]:
        ok, message = await runtime.email_monitor.cancel_draft(draft_id)
        if not ok:
            raise HTTPException(status_code=400, detail=message)
        return {"cancelled": True, "message": message}

    # ------------------------------------------------------------------
    # Agent Chat Endpoint (REST Mirror of Feishu Coach)
    # ------------------------------------------------------------------
    @app.post("/api/chat", dependencies=[Depends(verify_api_key)])
    async def chat_with_agent(req: ChatRequest) -> dict[str, Any]:
        reply = await runtime.coach.handle_message(
            req.chat_id,
            req.message,
            forced_job_id=req.job_id,
            forced_draft_id=req.draft_id,
        )
        return {"chat_id": req.chat_id, "reply": reply}

    return app


app = create_app()
