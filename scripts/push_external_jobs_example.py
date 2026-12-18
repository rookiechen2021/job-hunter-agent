"""
Example script showing how a local scraper (e.g. Boss直聘 / 猎聘 / Maimai)
can push external jobs into the cloud Job Hunter Agent via POST /api/jobs/ingest.

Usage:
    python scripts/push_external_jobs_example.py --url http://localhost:8000
"""
from __future__ import annotations

import argparse
import httpx


SAMPLE_EXTERNAL_JOBS = [
    {
        "source": "boss_zhipin_local",
        "external_id": "boss-demo-001",
        "company": "HSBC Technology China (汇丰科技)",
        "title": "AI Agent Engineer (Python / LangGraph / RAG)",
        "location": "Guangzhou, China",
        "url": "https://www.zhipin.com/job_detail/example-001.html",
        "description": (
            "Responsible for designing multi-agent LLM applications using Python, FastAPI, LangChain/LangGraph, "
            "MCP tools, and enterprise RAG pipelines for global banking workflows. 2-5 years experience, English working environment."
        ),
        "salary": "30-45K·14薪",
        "work_mode": "hybrid",
        "mnc": True,
    },
    {
        "source": "liepin_local",
        "external_id": "liepin-demo-002",
        "company": "Airwallex 空中云汇",
        "title": "Senior Backend / AI Platform Engineer (Java + Python)",
        "location": "Shanghai, China",
        "url": "https://www.liepin.com/job/example-002.shtml",
        "description": (
            "Build cross-border FinTech microservices with Java Spring Cloud and integrate LLM Agent workflows "
            "for compliance & risk automation. 3+ years experience."
        ),
        "salary": "35-55K",
        "work_mode": "hybrid",
        "mnc": True,
    },
]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--api-key", default="")
    parser.add_argument("--no-push", action="store_true")
    args = parser.parse_args()

    headers = {}
    if args.api_key:
        headers["X-API-Key"] = args.api_key

    resp = httpx.post(
        f"{args.url.rstrip('/')}/api/jobs/ingest",
        json={"jobs": SAMPLE_EXTERNAL_JOBS, "push_to_feishu": not args.no_push},
        headers=headers,
        timeout=30.0,
    )
    resp.raise_for_status()
    print("Ingest result:", resp.json())


if __name__ == "__main__":
    main()
