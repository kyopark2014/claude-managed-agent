#!/usr/bin/env python3
"""Provision IAM + Claude Managed Agents resources and write application/config.json."""

from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import time
from datetime import datetime, timezone
from typing import Any

import boto3
from botocore.exceptions import ClientError

# Configuration
project_name = "claude-managed-agent"
region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-west-2"
DEFAULT_MODEL_ID = os.environ.get("CMA_MODEL_ID", "us.anthropic.claude-sonnet-5")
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
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
    logger.info("Wrote config: %s", CONFIG_PATH)


def role_name() -> str:
    """Stable project role. Prefer claude_managed_api_role_arn, else create project role.

    Do not reuse console sample roles (e.g. *-lc6xl) that only trust bedrock.amazonaws.com
    — local UI must sts:AssumeRole to sign Managed Agents API calls.
    """
    cfg = load_config()
    for key in ("claude_managed_api_role_arn", "claude_managed_role_arn"):
        existing = (cfg.get(key) or "").strip()
        name = existing.rsplit("/", 1)[-1] if existing else ""
        if name.startswith(ROLE_NAME_PREFIX) and name.endswith("-cmaui"):
            return name
    # IAM role name max 64 chars.
    return f"{ROLE_NAME_PREFIX}-cmaui"[:64]


def assume_role_policy() -> dict[str, Any]:
    """Bedrock service + local installer/runtime principals may assume this role.

    Claude Managed Agents Bedrock APIs require SigV4 with *role* credentials,
    so the deploying IAM user/role must be able to sts:AssumeRole.
    """
    caller_arn = sts_client.get_caller_identity()["Arn"]
    # Convert assumed-role session ARN to role ARN when needed.
    if ":assumed-role/" in caller_arn:
        parts = caller_arn.split("/")
        role_name = parts[1]
        caller_principal = f"arn:aws:iam::{account_id}:role/{role_name}"
    else:
        caller_principal = caller_arn

    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "BedrockManagedAgentsSessions",
                "Effect": "Allow",
                "Principal": {"Service": "bedrock.amazonaws.com"},
                "Action": "sts:AssumeRole",
                "Condition": {
                    "StringEquals": {"aws:SourceAccount": account_id},
                    "ArnLike": {
                        "aws:SourceArn": (
                            f"arn:aws:bedrock:{region}:{account_id}:"
                            "project/*/anthropic-session/*"
                        )
                    },
                },
            },
            {
                "Sid": "BedrockServiceBroad",
                "Effect": "Allow",
                "Principal": {"Service": "bedrock.amazonaws.com"},
                "Action": "sts:AssumeRole",
                "Condition": {
                    "StringEquals": {"aws:SourceAccount": account_id},
                },
            },
            {
                "Sid": "LocalDeveloperAssume",
                "Effect": "Allow",
                "Principal": {
                    "AWS": [
                        f"arn:aws:iam::{account_id}:root",
                        caller_principal,
                    ]
                },
                "Action": "sts:AssumeRole",
            },
        ],
    }


def inline_policy(role_arn: str) -> dict[str, Any]:
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "BedrockModelInvoke",
                "Effect": "Allow",
                "Action": [
                    "bedrock:*",
                    "bedrock-mantle:*",
                ],
                "Resource": "*",
            },
            {
                "Sid": "SelfAssume",
                "Effect": "Allow",
                "Action": ["sts:AssumeRole"],
                "Resource": role_arn,
            },
            {
                "Sid": "PassCMARoles",
                "Effect": "Allow",
                "Action": ["iam:PassRole"],
                "Resource": (
                    f"arn:aws:iam::{account_id}:role/service-role/"
                    "AmazonBedrockClaudeManagedAgentsServiceRole-*"
                ),
                "Condition": {
                    "StringEquals": {"iam:PassedToService": "bedrock.amazonaws.com"}
                },
            },
            {
                "Sid": "AgentCoreOptional",
                "Effect": "Allow",
                "Action": [
                    "bedrock-agentcore:InvokeAgentRuntime",
                    "bedrock-agentcore:StopRuntimeSession",
                ],
                "Resource": "*",
            },
            {
                "Sid": "AgentCoreGatewayInvoke",
                "Effect": "Allow",
                "Action": ["bedrock-agentcore:InvokeGateway"],
                "Resource": [
                    f"arn:aws:bedrock-agentcore:{region}:{account_id}:gateway/*"
                ],
            },
            {
                "Sid": "AgentCoreWebSearchTool",
                "Effect": "Allow",
                "Action": ["bedrock-agentcore:InvokeWebSearch"],
                "Resource": [
                    f"arn:aws:bedrock-agentcore:{region}:aws:tool/web-search.v1"
                ],
            },
            {
                "Sid": "Logs",
                "Effect": "Allow",
                "Action": [
                    "logs:CreateLogGroup",
                    "logs:CreateLogStream",
                    "logs:PutLogEvents",
                ],
                "Resource": f"arn:aws:logs:{region}:{account_id}:*",
            },
        ],
    }


def create_or_update_service_role() -> str:
    name = role_name()
    trust = assume_role_policy()
    logger.info("[1/3] Creating/updating IAM role: %s", name)

    try:
        response = iam_client.create_role(
            RoleName=name,
            AssumeRolePolicyDocument=json.dumps(trust),
            Description=f"Claude Managed Agents service role for {project_name}",
            Path="/service-role/",
            Tags=[
                {"Key": "Project", "Value": project_name},
                {"Key": "ManagedBy", "Value": "claude-managed-agent/installer.py"},
            ],
        )
        role_arn = response["Role"]["Arn"]
        logger.info("✓ Created role: %s", role_arn)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "EntityAlreadyExists":
            raise
        response = iam_client.get_role(RoleName=name)
        role_arn = response["Role"]["Arn"]
        iam_client.update_assume_role_policy(
            RoleName=name,
            PolicyDocument=json.dumps(trust),
        )
        logger.info("✓ Reused existing role: %s", role_arn)

    policy_name = f"{project_name}-cma-policy"
    iam_client.put_role_policy(
        RoleName=name,
        PolicyName=policy_name,
        PolicyDocument=json.dumps(inline_policy(role_arn)),
    )
    logger.info("✓ Attached inline policy: %s", policy_name)

    # Required by Claude Managed Agents session execution on Bedrock.
    try:
        iam_client.tag_role(
            RoleName=name,
            Tags=[{"Key": "ManagedAgentsExecutionRole", "Value": "enabled"}],
        )
        logger.info("✓ Tagged role ManagedAgentsExecutionRole=enabled")
    except ClientError as exc:
        logger.warning("Could not tag role: %s", exc)

    return role_arn


def sync_skills_from_agent_skills() -> None:
    """Copy skills packages + skills.list from sibling agent-skills project."""
    src_root = os.path.abspath(
        os.path.join(WORKING_DIR, "..", "agent-skills", "application")
    )
    src_skills = os.path.join(src_root, "skills")
    dst_skills = os.path.join(WORKING_DIR, "application", "skills")
    if not os.path.isdir(src_skills):
        logger.warning("agent-skills skills dir not found: %s", src_skills)
        return

    os.makedirs(dst_skills, exist_ok=True)
    copied = 0
    for name in sorted(os.listdir(src_skills)):
        src = os.path.join(src_skills, name)
        dst = os.path.join(dst_skills, name)
        if not os.path.isdir(src):
            # Loose helper modules (e.g. lib_*.py) — copy file as-is.
            if os.path.isfile(src):
                shutil.copy2(src, dst)
                copied += 1
            continue
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
        copied += 1

    src_list = os.path.join(src_root, "skills.list")
    dst_list = os.path.join(WORKING_DIR, "application", "skills.list")
    if os.path.isfile(src_list):
        shutil.copy2(src_list, dst_list)
        logger.info("✓ Synced skills.list from agent-skills")

    logger.info("✓ Synced %s skill package(s) from agent-skills", copied)


def import_capability_config() -> None:
    """Pull AgentCore gateway settings from sibling agent-skills config."""
    sys.path.insert(0, WORKING_DIR)
    from application.managed_capabilities import import_gateway_settings_from_agent_skills

    sync_skills_from_agent_skills()

    updates = import_gateway_settings_from_agent_skills()
    if not updates:
        logger.info("No agent-skills gateway settings found to import")
        return
    cfg = load_config()
    cfg.update(updates)
    save_config(cfg)
    logger.info(
        "Imported gateway settings: %s",
        ", ".join(sorted(updates.keys())),
    )


def create_managed_agent_resources(role_arn: str) -> tuple[str, str]:
    logger.info("[2/3] Resolving Claude Managed Agents agent + environment")
    try:
        from anthropic import AnthropicBedrock
    except ImportError as exc:
        raise SystemExit(
            "anthropic[bedrock] is required. Run: pip install 'anthropic[bedrock]'"
        ) from exc

    # Import after path setup so application package resolves.
    sys.path.insert(0, WORKING_DIR)
    from application.claude_agent import create_agent_and_environment, DEFAULT_SYSTEM

    import_capability_config()

    environment_id = (
        f"arn:aws:bedrock:{region}:{account_id}:project/default/anthropic-self-hosted"
    )
    cfg = load_config()
    preferred_id = (cfg.get("claude_managed_agent_id") or "").strip() or None
    if preferred_id:
        logger.info("config.json already has agent_id=%s — will reuse if still active", preferred_id)

    # IAM trust/tag propagation often needs a few seconds after role create/update.
    logger.info("Waiting for IAM role to become assumable…")
    time.sleep(8)
    try:
        agent_id, environment_id = create_agent_and_environment(
            region=region,
            role_arn=role_arn,
            name=project_name,
            model_id=DEFAULT_MODEL_ID,
            system=DEFAULT_SYSTEM,
            account_id=account_id,
            mcp_names=["websearch"],
            preferred_id=preferred_id,
        )
        logger.info("✓ Agent: %s", agent_id)
        logger.info("✓ Environment: %s", environment_id)
        return agent_id, environment_id
    except Exception as exc:
        logger.warning("SDK agent resolve/create failed (%s).", exc)
        agent_id = preferred_id or ""
        if not agent_id:
            logger.error(
                "Could not resolve/create agent automatically. "
                "Trust/assume-role may still be propagating — re-run installer, "
                "or create an agent in the Bedrock console and set "
                "claude_managed_agent_id in application/config.json."
            )
        logger.info("Using environment_id: %s", environment_id)
        return agent_id, environment_id


def write_application_config(role_arn: str, agent_id: str, environment_id: str) -> None:
    logger.info("[3/3] Writing application/config.json")
    cfg = load_config()
    # Keep a previously working agent_id if create failed this run.
    if not agent_id:
        agent_id = (cfg.get("claude_managed_agent_id") or "").strip()
    cfg.update(
        {
            "projectName": project_name,
            "accountId": account_id,
            "region": region,
            "local_auth_bypass": True,
            "default_model": "Claude 5.0 Sonnet",
            "claude_managed_agent_id": agent_id,
            "claude_managed_environment_id": environment_id,
            "claude_managed_role_arn": role_arn,
            "claude_managed_api_role_arn": role_arn,
            "installed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
    )
    save_config(cfg)


def main() -> None:
    logger.info("=== Claude Managed Agents installer ===")
    logger.info("Account=%s Region=%s Project=%s", account_id, region, project_name)

    role_arn = create_or_update_service_role()
    agent_id, environment_id = create_managed_agent_resources(role_arn)
    write_application_config(role_arn, agent_id, environment_id)

    logger.info("")
    logger.info("Install complete.")
    logger.info("  role_arn       = %s", role_arn)
    logger.info("  agent_id       = %s", agent_id or "(set manually)")
    logger.info("  environment_id = %s", environment_id)
    logger.info("")
    logger.info("Next:")
    logger.info("  pip install -r requirements.txt")
    logger.info("  ./run_local.sh")
    logger.info("  open http://localhost:8501")


if __name__ == "__main__":
    main()
