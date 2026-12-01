#!/usr/bin/env python3
"""Minimal CLI demo for Claude Managed Agents on Amazon Bedrock.

Prefer the Web UI (`./run_local.sh`) for day-to-day use. This script is a
standalone smoke test that reads IDs from application/config.json.
"""

from __future__ import annotations

import json
import os
import sys

from anthropic import AnthropicBedrock

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(ROOT, "application", "config.json")


def main() -> None:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        cfg = json.load(f)

    region = cfg.get("region") or "us-west-2"
    agent_id = (cfg.get("claude_managed_agent_id") or "").strip()
    environment_id = (cfg.get("claude_managed_environment_id") or "").strip()
    role_arn = (cfg.get("claude_managed_role_arn") or "").strip()

    if not agent_id or not environment_id:
        print(
            "Missing claude_managed_agent_id / claude_managed_environment_id.\n"
            "Run: python installer.py",
            file=sys.stderr,
        )
        sys.exit(1)

    prompt = " ".join(sys.argv[1:]).strip() or "Hello, how can you help me?"
    client = AnthropicBedrock(aws_region=region, max_retries=0)

    create_kwargs = {
        "agent": agent_id,
        "environment_id": environment_id,
    }
    if role_arn:
        create_kwargs["role_arn"] = role_arn

    session = client.beta.sessions.create(**create_kwargs)
    print(f"session={session.id}", file=sys.stderr)

    with client.beta.sessions.events.stream(session.id) as stream:
        client.beta.sessions.events.send(
            session.id,
            events=[
                {
                    "type": "user.message",
                    "content": [{"type": "text", "text": prompt}],
                }
            ],
        )
        for event in stream:
            if event.type == "agent.message":
                for block in event.content:
                    if block.type == "text":
                        print(block.text, end="", flush=True)
            elif event.type == "session.error":
                print(f"\nError: {event.error.message}", file=sys.stderr)
            elif event.type in ("session.status_idle", "session.status_terminated"):
                break
    print()


if __name__ == "__main__":
    main()
