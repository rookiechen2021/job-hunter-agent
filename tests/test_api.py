from __future__ import annotations

from fastapi.testclient import TestClient

from job_hunter.api.app import create_app
from job_hunter.config import Settings


def test_fastapi_endpoints_end_to_end(tmp_path):
    settings = Settings(
        database_path=str(tmp_path / "api_test.db"),
        candidate_profile_path="config/candidate_profile.yaml",
        companies_config_path="config/companies.yaml",
        llm_api_key="",
        feishu_enabled=False,
        enable_scheduler=False,
        email_send_dry_run=True,
        admin_api_key="secret-test-key",
    )
    app = create_app(settings, enable_background_tasks=False)
    headers = {"X-API-Key": "secret-test-key"}

    with TestClient(app) as client:
        # Health is public
        h = client.get("/health")
        assert h.status_code == 200
        assert h.json()["status"] == "ok"

        # Protected endpoint rejects missing API key
        assert client.get("/api/stats").status_code == 401

        # Stats works with key
        stats = client.get("/api/stats", headers=headers)
        assert stats.status_code == 200
        assert stats.json()["enabled_companies"] > 20

        # External ingest endpoint (e.g. Boss直聘/猎聘 local push)
        ingest_resp = client.post(
            "/api/jobs/ingest",
            headers=headers,
            json={
                "push_to_feishu": False,
                "jobs": [
                    {
                        "source": "boss_zhipin_local",
                        "company": "HSBC Technology China",
                        "title": "AI Agent Engineer (Python/LangGraph)",
                        "location": "Guangzhou, China",
                        "url": "https://example.com/hsbc-ai",
                        "description": "LangChain, LangGraph, MCP, RAG, Milvus, FastAPI, Banking FinTech.",
                        "mnc": True,
                    }
                ],
            },
        )
        assert ingest_resp.status_code == 200
        assert ingest_resp.json()["new_candidates"] == 1

        # Query jobs
        jobs = client.get("/api/jobs?region=CN", headers=headers).json()
        assert len(jobs) == 1
        job_id = jobs[0]["id"]
        assert jobs[0]["match_score"] >= 75

        # Simulate incoming recruiter email -> creates draft -> approve (dry-run)
        sim_resp = client.post(
            "/api/emails/simulate",
            headers=headers,
            json={
                "sender": "recruiter@canva.com",
                "subject": "Opportunity: AI Engineer at Canva Sydney",
                "body_text": "Hi Enming, reaching out about an AI Agent Engineer role in Sydney with visa sponsorship!",
            },
        )
        assert sim_resp.status_code == 200
        draft = sim_resp.json()["draft"]
        assert draft is not None
        draft_id = draft["id"]

        approve_resp = client.post(f"/api/drafts/{draft_id}/approve", headers=headers)
        assert approve_resp.status_code == 200
        assert approve_resp.json()["approved"] is True

        # Chat endpoint
        chat_resp = client.post(
            "/api/chat",
            headers=headers,
            json={"chat_id": "test_group", "message": f"分析 #{job_id}"},
        )
        assert chat_resp.status_code == 200
        assert "HSBC" in chat_resp.json()["reply"]
