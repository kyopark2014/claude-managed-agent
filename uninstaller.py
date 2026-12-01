#!/usr/bin/env python3
"""Delete IAM resources created by installer.py and clear Managed Agents IDs from config."""

from __future__ import annotations

import argparse
import json
import logging
import os
from typing import Any

import boto3
from botocore.exceptions import ClientError

project_name = "claude-managed-agent"
region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-west-2"
ROLE_NAME_PREFIX = "AmazonBedrockClaudeManagedAgentsServiceRole"

WORKING_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(WORKING_DIR, "application", "config.json")

sts_client = boto3.client("sts", region_name=region)
account_id = str(sts_client.get_caller_identity()["Account"])
iam_client = boto3.client("iam", region_name=region)


def setup_logging() -> logging.Logger:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    return logging.getLogger(__name__)


logger = setup_logging()


def load_config() -> dict[str, Any]:
    if not os.path.isfile(CONFIG_PATH):
        return {}
    with open(CONFIG_PATH, encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def save_config(config: dict[str, Any]) -> None:
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)


def role_name_from_arn(role_arn: str) -> str | None:
    if not role_arn:
        return None
    return role_arn.rsplit("/", 1)[-1]


def delete_inline_policies(role_name: str) -> None:
    try:
        paginator = iam_client.get_paginator("list_role_policies")
        for page in paginator.paginate(RoleName=role_name):
            for policy_name in page.get("PolicyNames", []):
                iam_client.delete_role_policy(RoleName=role_name, PolicyName=policy_name)
                logger.info("  ✓ Deleted inline policy: %s", policy_name)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "NoSuchEntity":
            logger.warning("Could not list/delete inline policies: %s", exc)


def detach_managed_policies(role_name: str) -> None:
    try:
        paginator = iam_client.get_paginator("list_attached_role_policies")
        for page in paginator.paginate(RoleName=role_name):
            for policy in page.get("AttachedPolicies", []):
                arn = policy["PolicyArn"]
                iam_client.detach_role_policy(RoleName=role_name, PolicyArn=arn)
                logger.info("  ✓ Detached managed policy: %s", arn)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "NoSuchEntity":
            logger.warning("Could not detach managed policies: %s", exc)


def delete_service_role(role_arn: str | None) -> None:
    logger.info("[1/2] Deleting IAM service role")
    name = role_name_from_arn(role_arn or "")
    if not name:
        logger.info("  No role ARN in config; skipping")
        return
    if not name.startswith(ROLE_NAME_PREFIX):
        logger.warning("  Role %s does not match expected prefix; skipping for safety", name)
        return

    try:
        delete_inline_policies(name)
        detach_managed_policies(name)
        iam_client.delete_role(RoleName=name)
        logger.info("  ✓ Deleted role: %s", name)
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code == "NoSuchEntity":
            logger.info("  Role already gone: %s", name)
        else:
            logger.error("  Failed to delete role %s: %s", name, exc)


def archive_managed_resources(cfg: dict[str, Any], *, archive: bool) -> None:
    if not archive:
        logger.info("[2/2] Skipping agent/environment archive (pass --archive to enable)")
        return

    agent_id = (cfg.get("claude_managed_agent_id") or "").strip()
    environment_id = (cfg.get("claude_managed_environment_id") or "").strip()
    if not agent_id and not environment_id:
        logger.info("[2/2] No agent/environment IDs to archive")
        return

    logger.info("[2/2] Archiving Claude Managed Agents resources")
    try:
        from anthropic import AnthropicBedrock
    except ImportError:
        logger.warning("  anthropic SDK not installed; clear IDs from config only")
        return

    client = AnthropicBedrock(aws_region=region, max_retries=0)
    if agent_id and not agent_id.startswith("arn:"):
        try:
            client.beta.agents.archive(agent_id)
            logger.info("  ✓ Archived agent: %s", agent_id)
        except Exception as exc:
            logger.warning("  Could not archive agent %s: %s", agent_id, exc)

    if environment_id and not environment_id.startswith("arn:"):
        try:
            if hasattr(client.beta.environments, "archive"):
                client.beta.environments.archive(environment_id)
                logger.info("  ✓ Archived environment: %s", environment_id)
            elif hasattr(client.beta.environments, "delete"):
                client.beta.environments.delete(environment_id)
                logger.info("  ✓ Deleted environment: %s", environment_id)
        except Exception as exc:
            logger.warning("  Could not remove environment %s: %s", environment_id, exc)


def clear_config_ids() -> None:
    cfg = load_config()
    cfg["claude_managed_agent_id"] = ""
    cfg["claude_managed_environment_id"] = ""
    cfg["claude_managed_role_arn"] = ""
    cfg.pop("installed_at", None)
    save_config(cfg)
    logger.info("Cleared Managed Agents IDs from %s", CONFIG_PATH)


def main() -> None:
    parser = argparse.ArgumentParser(description="Uninstall Claude Managed Agents resources")
    parser.add_argument(
        "--archive",
        action="store_true",
        help="Also archive/delete agent and environment via Anthropic SDK",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip confirmation prompt",
    )
    args = parser.parse_args()

    cfg = load_config()
    role_arn = (cfg.get("claude_managed_role_arn") or "").strip()

    logger.info("=== Claude Managed Agents uninstaller ===")
    logger.info("Account=%s Region=%s", account_id, region)
    logger.info("role_arn=%s", role_arn or "(none)")
    logger.info("agent_id=%s", cfg.get("claude_managed_agent_id") or "(none)")
    logger.info(
        "environment_id=%s", cfg.get("claude_managed_environment_id") or "(none)"
    )

    if not args.yes:
        answer = input("Delete IAM role and clear config IDs? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            logger.info("Aborted")
            return

    delete_service_role(role_arn)
    archive_managed_resources(cfg, archive=args.archive)
    clear_config_ids()
    logger.info("Uninstall complete.")


if __name__ == "__main__":
    main()
