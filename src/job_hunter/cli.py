from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

import uvicorn

from job_hunter.config import Settings
from job_hunter.runtime import AgentRuntime


def _setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


async def _cmd_crawl(ats_only: bool) -> None:
    settings = Settings()
    runtime = AgentRuntime(settings)
    try:
        res = await runtime.run_crawl_and_push(include_public_boards=not ats_only)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    finally:
        await runtime.stop()


async def _cmd_poll_mail() -> None:
    settings = Settings()
    runtime = AgentRuntime(settings)
    try:
        res = await runtime.run_email_poll_and_notify()
        print(json.dumps(res, ensure_ascii=False, indent=2))
    finally:
        await runtime.stop()


async def _cmd_chat() -> None:
    settings = Settings()
    runtime = AgentRuntime(settings)
    print("🤖 Job Hunter Agent 本地飞书模拟器已启动（输入 `帮助` 查看指令，输入 `exit` 退出）")
    try:
        while True:
            try:
                user_text = input("\n你 > ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not user_text:
                continue
            if user_text.lower() in ("exit", "quit", "q"):
                break
            reply = await runtime.coach.handle_message("cli_local_chat", user_text)
            print(f"\nAgent >\n{reply}")
    finally:
        await runtime.stop()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="job-hunter", description="Job Hunter Agent CLI")
    parser.add_argument("--log-level", default="INFO")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("serve", help="Start FastAPI server, APScheduler, and Feishu WebSocket bot")

    crawl_p = sub.add_parser("crawl", help="Run a one-shot job crawl & scoring pipeline")
    crawl_p.add_argument("--ats-only", action="store_true", help="Only run direct company ATS collectors")

    sub.add_parser("poll-mail", help="Run a one-shot mailbox poll & reply drafting pass")
    sub.add_parser("chat", help="Launch interactive terminal simulator for the Feishu Coach Agent")

    args = parser.parse_args(argv)
    _setup_logging(args.log_level)

    if args.command == "serve":
        settings = Settings()
        uvicorn.run(
            "job_hunter.api.app:app",
            host=settings.app_host,
            port=settings.app_port,
            log_level=args.log_level.lower(),
        )
    elif args.command == "crawl":
        asyncio.run(_cmd_crawl(ats_only=args.ats_only))
    elif args.command == "poll-mail":
        asyncio.run(_cmd_poll_mail())
    elif args.command == "chat":
        asyncio.run(_cmd_chat())
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
