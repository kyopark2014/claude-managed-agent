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
from urllib.parse import quote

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


TOOL_RUNNER_ROLE_NAME = "CmaSelfHostedToolRunnerRole-cmaui"


def ensure_self_hosted_tool_runner_role() -> str:
    """Connection-only role for the self-hosted tool runner."""
    role_arn = f"arn:aws:iam::{account_id}:role/{TOOL_RUNNER_ROLE_NAME}"
    trust = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"AWS": f"arn:aws:iam::{account_id}:root"},
                "Action": "sts:AssumeRole",
            }
        ],
    }
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": "bedrock:CreateAnthropicSessionConnection",
                "Resource": (
                    f"arn:aws:bedrock:{region}:{account_id}:"
                    "project/*/anthropic-session/*"
                ),
            }
        ],
    }
    logger.info("Ensuring self-hosted tool runner role: %s", TOOL_RUNNER_ROLE_NAME)
    try:
        iam_client.create_role(
            RoleName=TOOL_RUNNER_ROLE_NAME,
            AssumeRolePolicyDocument=json.dumps(trust),
            Description="Self-hosted Claude Managed Agents tool runner connection role",
        )
        logger.info("✓ Created tool runner role: %s", role_arn)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "EntityAlreadyExists":
            raise
        iam_client.update_assume_role_policy(
            RoleName=TOOL_RUNNER_ROLE_NAME,
            PolicyDocument=json.dumps(trust),
        )
        role_arn = iam_client.get_role(RoleName=TOOL_RUNNER_ROLE_NAME)["Role"]["Arn"]
        logger.info("✓ Reused tool runner role: %s", role_arn)

    iam_client.put_role_policy(
        RoleName=TOOL_RUNNER_ROLE_NAME,
        PolicyName="cma-self-hosted-connect",
        PolicyDocument=json.dumps(policy),
    )
    logger.info("✓ Attached tool runner connection policy")
    return role_arn


# CMA-local skills that must not be overwritten by agent-skills sync.
SKILL_SYNC_SKIP = frozenset()


def _skill_has_local_scripts(skill_dir: str) -> bool:
    """Default CMA anthropic-self-hosted only injects SKILL.md — skip script packages."""
    if os.path.isdir(os.path.join(skill_dir, "scripts")):
        return True
    for entry in os.listdir(skill_dir):
        path = os.path.join(skill_dir, entry)
        if entry.endswith(".py") and os.path.isfile(path):
            return True
        if not os.path.isdir(path) or entry in {
            ".git",
            "__pycache__",
            "references",
            "assets",
            "templates",
        }:
            continue
        for _root, _dirs, files in os.walk(path):
            if any(f.endswith(".py") or f.endswith(".sh") for f in files):
                return True
            break
    return False


def sync_skills_from_agent_skills() -> None:
    """Copy knowledge-only skills from agent-skills (no local scripts/CLI).

    Script skills need S3/Runtime mount (README) and are not synced into the
    default CMA layout.
    """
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
    skipped = 0
    kept: list[str] = []
    for name in sorted(os.listdir(src_skills)):
        if name in SKILL_SYNC_SKIP:
            logger.info("Skip skill sync (CMA-maintained): %s", name)
            continue
        src = os.path.join(src_skills, name)
        dst = os.path.join(dst_skills, name)
        if not os.path.isdir(src):
            # Do not sync orphan helpers for deleted drawing/script skills.
            continue
        if not os.path.isfile(os.path.join(src, "SKILL.md")):
            continue
        if _skill_has_local_scripts(src):
            skipped += 1
            if os.path.isdir(dst) and name not in SKILL_SYNC_SKIP:
                shutil.rmtree(dst)
            continue
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
        kept.append(name)
        copied += 1

    for name in sorted(SKILL_SYNC_SKIP):
        skill_md = os.path.join(dst_skills, name, "SKILL.md")
        if os.path.isfile(skill_md) and name not in kept:
            kept.append(name)
    kept = sorted(set(kept))
    dst_list = os.path.join(WORKING_DIR, "application", "skills.list")
    with open(dst_list, "w", encoding="utf-8") as f:
        f.write("\n".join(kept) + ("\n" if kept else ""))
    logger.info(
        "✓ Synced %s knowledge-only skill(s) from agent-skills "
        "(skipped %s script skills)",
        copied,
        skipped,
    )


MANAGED_AGENT_GATEWAY_NAME = "agent-gateway"
# Keep handshake versions so older MCP clients still connect. 2026-07-28 is
# required for the SDK auto-mode `server/discover` probe (otherwise HTTP 400).
MCP_SUPPORTED_VERSIONS = (
    "2025-03-26",
    "2025-06-18",
    "2025-11-25",
    "2026-07-28",
)
LEGACY_USE_VAULT_GATEWAY_NAME = "gateway-use-vault"
USE_VAULT_TARGET_NAME = "use-vault"
SEARCH_NOTE_TARGET_NAME = "search-note"
WEBSEARCH_TARGET_NAME = "websearch"
AWS_DOCUMENT_TARGET_NAME = "aws-document"
AWS_DOCUMENT_TARGET_DESCRIPTION = "search AWS Document"
AWS_DOCUMENT_MCP_URL = "https://knowledge-mcp.global.api.aws"  # public, no auth
USE_VAULT_DEFAULT_ACTOR = "kyopark2014@gmail.com"
MANAGED_AGENT_GATEWAY_ROLE = f"role-agentcore-agent-gateway-for-{project_name}"

# Dedicated 1:1 MCP Gateways — one selectable mcp.list entry each.
# AgentCore Gateway ``name`` allows only [0-9a-zA-Z]- — use gateway_name with hyphens.
# kind: runtime (MCP Server target) | websearch (managed connector target)
DEDICATED_RUNTIME_MCPS: tuple[dict[str, Any], ...] = (
    {
        "name": "use-vault",
        "gateway_name": "use-vault",
        "target_name": "use-vault",
        "kind": "runtime",
        "description": "ob-note use-vault AgentCore Runtime MCP",
        "arn_keys": ("use_vault_mcp_runtime_arn", "agent_runtime_arn"),
        "url_keys": ("use_vault_mcp_url", "mcp_url"),
        "candidates": (
            os.path.join(
                WORKING_DIR, "..", "ob-note", "MCP", "use-vault", "config.json"
            ),
            os.path.join(WORKING_DIR, "..", "ob-note", "config.json"),
            os.path.join(WORKING_DIR, "..", "agent-skills", "application", "config.json"),
        ),
    },
    {
        "name": "search-note",
        "gateway_name": "search-note",
        "target_name": "search-note",
        "kind": "runtime",
        "description": "ob-note search-note AgentCore Runtime MCP",
        "arn_keys": ("search_note_mcp_runtime_arn", "agent_runtime_arn"),
        "url_keys": ("search_note_mcp_url", "mcp_url"),
        "candidates": (
            os.path.join(
                WORKING_DIR, "..", "ob-note", "MCP", "search-note", "config.json"
            ),
            os.path.join(WORKING_DIR, "..", "ob-note", "config.json"),
            os.path.join(WORKING_DIR, "..", "agentic-work", "application", "config.json"),
        ),
    },
    {
        "name": "websearch",
        "gateway_name": "websearch",
        "target_name": "websearch",
        "kind": "websearch",
        "description": "AgentCore managed web-search connector MCP",
        "arn_keys": (),
        "url_keys": (),
        "candidates": (),
    },
    {
        "name": "korea_weather",
        "gateway_name": "korea-weather",
        "target_name": "korea-weather",
        "kind": "runtime",
        "description": "agent-runtime korea_weather AgentCore Runtime MCP",
        "arn_keys": ("korea_weather_mcp_runtime_arn", "agent_runtime_arn"),
        "url_keys": ("korea_weather_mcp_url", "mcp_url"),
        "candidates": (
            os.path.join(
                WORKING_DIR,
                "..",
                "agent-runtime",
                "runtime_mcp",
                "iam_auth",
                "korea-weather",
                "config.json",
            ),
            os.path.join(WORKING_DIR, "..", "agent-runtime", "config.json"),
        ),
    },
    {
        "name": "hr_advisor",
        "gateway_name": "hr-advisor",
        "target_name": "hr-advisor",
        "description": "ai-portal hr_advisor AgentCore Runtime MCP",
        "kind": "runtime",
        "arn_keys": ("hr_advisor_mcp_runtime_arn", "agent_runtime_arn"),
        "url_keys": ("hr_advisor_mcp_url", "mcp_url"),
        "candidates": (
            os.path.join(
                WORKING_DIR, "..", "ai-portal", "runtime", "hr-advisor", "config.json"
            ),
            os.path.join(WORKING_DIR, "..", "ai-portal", "application", "config.json"),
        ),
    },
    {
        "name": "last30days",
        "gateway_name": "last30days",
        "target_name": "last30days",
        "kind": "runtime",
        "description": "agent-runtime last30days AgentCore Runtime MCP",
        "arn_keys": ("last30days_mcp_runtime_arn", "agent_runtime_arn"),
        "url_keys": ("last30days_mcp_url", "mcp_url"),
        "candidates": (
            os.path.join(
                WORKING_DIR,
                "..",
                "agent-runtime",
                "runtime_mcp",
                "iam_auth",
                "last30days",
                "config.json",
            ),
            os.path.join(WORKING_DIR, "..", "agent-runtime", "config.json"),
        ),
    },
)


def _mcp_url_from_runtime_arn(runtime_arn: str) -> str:
    return (
        f"https://bedrock-agentcore.{region}.amazonaws.com/runtimes/"
        f"{quote(runtime_arn, safe='')}/invocations?qualifier=DEFAULT"
    )


def _load_dedicated_runtime(spec: dict[str, Any]) -> tuple[str, str]:
    """Return (runtime_arn, mcp_url) for a dedicated Runtime MCP Gateway."""
    cfg = load_config()
    name = spec["name"]
    arn = (cfg.get(f"{name}_mcp_runtime_arn") or "").strip()
    url = (cfg.get(f"{name}_mcp_url") or "").strip()
    if arn and url:
        return arn, url
    if arn and not url:
        return arn, _mcp_url_from_runtime_arn(arn)

    for path in spec["candidates"]:
        path = os.path.abspath(path)
        if not os.path.isfile(path):
            continue
        src = _load_json_dict(path)
        if not src:
            continue
        for key in spec["arn_keys"]:
            # Avoid picking unrelated agent_runtime_arn from parent configs.
            if key == "agent_runtime_arn" and f"/{name.replace('_', '-')}/" not in path.replace(
                "\\", "/"
            ) and f"/{name}/" not in path.replace("\\", "/"):
                # korea-weather path uses hyphen; last30days / hr-advisor packages too.
                pkg = name.replace("_", "-")
                if f"/{pkg}/" not in path.replace("\\", "/"):
                    continue
            value = str(src.get(key) or "").strip()
            if value:
                arn = arn or value
                break
        for key in spec["url_keys"]:
            if key == "mcp_url" and f"/{name.replace('_', '-')}/" not in path.replace(
                "\\", "/"
            ):
                pkg = name.replace("_", "-")
                if f"/{pkg}/" not in path.replace("\\", "/") and f"/{name}/" not in path.replace(
                    "\\", "/"
                ):
                    continue
            value = str(src.get(key) or "").strip()
            if value:
                url = url or value
                break
        if arn:
            return arn, url or _mcp_url_from_runtime_arn(arn)
    return arn, url


def ensure_dedicated_runtime_mcp_gateways() -> dict[str, str]:
    """Create/reuse one AgentCore Gateway per Runtime MCP (UI MCP entry).

    Bedrock CMA cannot attach Runtime MCP URLs directly — each UI MCP is a
    dedicated Gateway whose sole target is that Runtime.
    """
    control = boto3.client("bedrock-agentcore-control", region_name=region)
    updates: dict[str, str] = {}

    for spec in DEDICATED_RUNTIME_MCPS:
        name = spec["name"]  # UI / mcp.list name
        gateway_name = spec["gateway_name"]  # AgentCore Gateway name ([A-Za-z0-9]-)
        runtime_arn, mcp_url = _load_dedicated_runtime(spec)
        if not runtime_arn or not mcp_url:
            logger.warning(
                "Skip dedicated MCP Gateway %s: runtime ARN/URL missing", name
            )
            continue

        role_name = f"role-agentcore-gateway-{gateway_name}-for-{project_name}"
        assume_role_policy = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "GatewayAssumeRolePolicy",
                    "Effect": "Allow",
                    "Principal": {"Service": "bedrock-agentcore.amazonaws.com"},
                    "Action": "sts:AssumeRole",
                    "Condition": {
                        "StringEquals": {"aws:SourceAccount": account_id},
                        "ArnLike": {
                            "aws:SourceArn": (
                                f"arn:aws:bedrock-agentcore:{region}:{account_id}:"
                                f"gateway/{gateway_name}-*"
                            )
                        },
                    },
                }
            ],
        }
        try:
            role_arn = iam_client.create_role(
                RoleName=role_name,
                AssumeRolePolicyDocument=json.dumps(assume_role_policy),
                Description=f"AgentCore Gateway role for MCP {name} ({project_name})",
            )["Role"]["Arn"]
            logger.info("✓ Created gateway role for %s: %s", name, role_arn)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "EntityAlreadyExists":
                raise
            role_arn = iam_client.get_role(RoleName=role_name)["Role"]["Arn"]
            iam_client.update_assume_role_policy(
                RoleName=role_name,
                PolicyDocument=json.dumps(assume_role_policy),
            )
            logger.info("✓ Reused gateway role for %s: %s", name, role_arn)

        iam_client.put_role_policy(
            RoleName=role_name,
            PolicyName=f"gateway-{gateway_name}-policy-for-{project_name}",
            PolicyDocument=json.dumps(
                {
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Sid": "InvokeGateway",
                            "Effect": "Allow",
                            "Action": ["bedrock-agentcore:InvokeGateway"],
                            "Resource": [
                                f"arn:aws:bedrock-agentcore:{region}:{account_id}:gateway/*"
                            ],
                        },
                        {
                            "Sid": "InvokeRuntime",
                            "Effect": "Allow",
                            "Action": [
                                "bedrock-agentcore:InvokeAgentRuntime",
                                "bedrock-agentcore:InvokeAgentRuntimeForUser",
                            ],
                            "Resource": [runtime_arn, f"{runtime_arn}/*"],
                        },
                    ],
                }
            ),
        )
        _put_runtime_resource_policy(
            control, runtime_arn=runtime_arn, role_arn=role_arn, label=name
        )

        gateway_id = _find_gateway_by_name(control, gateway_name)
        if gateway_id:
            logger.info("✓ Reusing MCP Gateway %s (%s)", gateway_name, gateway_id)
        else:
            created = control.create_gateway(
                name=gateway_name,
                description=spec["description"],
                roleArn=role_arn,
                protocolType="MCP",
                authorizerType="AWS_IAM",
                tags={"project": project_name, "mcp": name},
            )
            gateway_id = created["gatewayId"]
            logger.info("✓ Created MCP Gateway %s: %s", gateway_name, gateway_id)

        gateway = _wait_status(
            lambda gid=gateway_id: control.get_gateway(gatewayIdentifier=gid),
            label=f"gateway {gateway_name}",
        )
        target_id = _ensure_mcp_runtime_target(
            control,
            gateway_id=gateway_id,
            target_name=spec["target_name"],
            description=spec["description"],
            mcp_url=mcp_url,
        )
        gateway_arn = gateway.get("gatewayArn") or (
            f"arn:aws:bedrock-agentcore:{region}:{account_id}:gateway/{gateway_id}"
        )
        gateway_url = (gateway.get("gatewayUrl") or "").rstrip("/")
        slug = name.replace("-", "_")
        updates.update(
            {
                f"agentcore_{slug}_gateway_name": name,
                f"agentcore_{slug}_gateway_id": gateway_id,
                f"agentcore_{slug}_gateway_arn": gateway_arn,
                f"agentcore_{slug}_gateway_url": gateway_url,
                f"agentcore_{slug}_gateway_region": region,
                f"agentcore_{slug}_gateway_role": role_arn,
                f"agentcore_{slug}_gateway_target_id": target_id,
                f"{slug}_mcp_runtime_arn": runtime_arn,
                f"{slug}_mcp_url": mcp_url,
                f"{slug}_mcp_region": region,
            }
        )
        logger.info("✓ MCP %s READY: %s", name, gateway_url or gateway_arn)

    if updates:
        cfg = load_config()
        cfg.update(updates)
        save_config(cfg)
    return updates


def _load_json_dict(path: str) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _load_use_vault_runtime() -> tuple[str, str]:
    """Return (runtime_arn, mcp_url) from config / sibling ob-note packages."""
    cfg = load_config()
    arn = (cfg.get("use_vault_mcp_runtime_arn") or "").strip()
    url = (cfg.get("use_vault_mcp_url") or "").strip()
    if arn and url:
        return arn, url

    candidates = [
        os.path.join(WORKING_DIR, "..", "ob-note", "MCP", "use-vault", "config.json"),
        os.path.join(WORKING_DIR, "..", "ob-note", "config.json"),
        os.path.join(WORKING_DIR, "..", "agent-skills", "application", "config.json"),
    ]
    for path in candidates:
        path = os.path.abspath(path)
        if not os.path.isfile(path):
            continue
        src = _load_json_dict(path)
        if not src:
            continue
        arn = arn or (src.get("use_vault_mcp_runtime_arn") or src.get("agent_runtime_arn") or "")
        url = url or (src.get("use_vault_mcp_url") or src.get("mcp_url") or "")
        arn, url = str(arn).strip(), str(url).strip()
        if arn and url:
            return arn, url
    return arn, url


def _load_search_note_runtime() -> tuple[str, str]:
    """Return (runtime_arn, mcp_url) for ob-note search-note AgentCore Runtime."""
    cfg = load_config()
    arn = (cfg.get("search_note_mcp_runtime_arn") or "").strip()
    url = (cfg.get("search_note_mcp_url") or "").strip()
    if arn and url:
        return arn, url

    candidates = [
        os.path.join(WORKING_DIR, "..", "ob-note", "MCP", "search-note", "config.json"),
        os.path.join(WORKING_DIR, "..", "ob-note", "config.json"),
        os.path.join(WORKING_DIR, "..", "agentic-work", "application", "config.json"),
        os.path.join(WORKING_DIR, "..", "agent-skills", "application", "config.json"),
    ]
    for path in candidates:
        path = os.path.abspath(path)
        if not os.path.isfile(path):
            continue
        src = _load_json_dict(path)
        if not src:
            continue
        # search-note package uses agent_runtime_arn / mcp_url; do not pick use-vault ARN.
        if path.endswith(os.path.join("search-note", "config.json")):
            arn = arn or str(src.get("agent_runtime_arn") or "").strip()
            url = url or str(
                src.get("search_note_mcp_url") or src.get("mcp_url") or ""
            ).strip()
        else:
            arn = arn or str(src.get("search_note_mcp_runtime_arn") or "").strip()
            url = url or str(src.get("search_note_mcp_url") or "").strip()
        if arn and url:
            return arn, url
    return arn, url


def _put_runtime_resource_policy(
    control, *, runtime_arn: str, role_arn: str, label: str
) -> None:
    policy = json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "AllowInvokeFromManagedAgentGateway",
                    "Effect": "Allow",
                    "Principal": {"AWS": role_arn},
                    "Action": [
                        "bedrock-agentcore:InvokeAgentRuntime",
                        "bedrock-agentcore:InvokeAgentRuntimeForUser",
                    ],
                    "Resource": runtime_arn,
                }
            ],
        }
    )
    try:
        control.put_resource_policy(resourceArn=runtime_arn, policy=policy)
        logger.info("✓ Resource policy on %s runtime allows gateway role", label)
    except ClientError as exc:
        logger.warning("Could not put %s runtime resource policy: %s", label, exc)
        time.sleep(8)
        try:
            control.put_resource_policy(resourceArn=runtime_arn, policy=policy)
            logger.info("✓ Resource policy retry succeeded (%s)", label)
        except ClientError as exc2:
            logger.warning("Resource policy retry failed (%s): %s", label, exc2)


def _wait_status(get_fn, *, label: str, timeout: int = 600) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        cur = get_fn()
        status = cur.get("status") or ""
        if status == "READY":
            return cur
        if status.endswith("FAILED") or status.endswith("UNSUCCESSFUL"):
            raise RuntimeError(f"{label} terminal status={status}: {cur}")
        logger.info("  Waiting for %s: %s", label, status)
        time.sleep(8)
    raise TimeoutError(f"Timed out waiting for {label}")


def _mcp_protocol_configuration() -> dict[str, Any]:
    return {"mcp": {"supportedVersions": list(MCP_SUPPORTED_VERSIONS)}}


def _gateway_supported_versions(gateway: dict[str, Any]) -> list[str]:
    mcp = ((gateway.get("protocolConfiguration") or {}).get("mcp") or {})
    versions = mcp.get("supportedVersions") or []
    return [str(v) for v in versions]


def _ensure_gateway_mcp_versions(control, gateway_id: str) -> dict[str, Any]:
    """Advertise current MCP versions on an existing Gateway.

    UpdateGateway replaces the whole configuration, so required fields and any
    optional fields already present are sent back with supportedVersions.
    """
    gateway = control.get_gateway(gatewayIdentifier=gateway_id)
    current = _gateway_supported_versions(gateway)
    wanted = list(MCP_SUPPORTED_VERSIONS)
    if set(current) == set(wanted):
        logger.info(
            "✓ Gateway %s MCP versions already %s", gateway_id, ", ".join(wanted)
        )
        return gateway

    kwargs: dict[str, Any] = {
        "gatewayIdentifier": gateway_id,
        "name": gateway["name"],
        "roleArn": gateway["roleArn"],
        "protocolType": gateway.get("protocolType") or "MCP",
        "protocolConfiguration": _mcp_protocol_configuration(),
        "authorizerType": gateway["authorizerType"],
    }
    if gateway.get("description"):
        kwargs["description"] = gateway["description"]
    for key in (
        "authorizerConfiguration",
        "kmsKeyArn",
        "interceptorConfigurations",
        "customTransformConfiguration",
        "policyEngineConfiguration",
        "exceptionLevel",
        "wafConfiguration",
        "domainOverride",
    ):
        if gateway.get(key) is not None:
            kwargs[key] = gateway[key]

    logger.info(
        "Updating gateway %s MCP versions: %s → %s",
        gateway_id,
        current or ["(default 2025-03-26)"],
        wanted,
    )
    control.update_gateway(**kwargs)
    updated = _wait_status(
        lambda: control.get_gateway(gatewayIdentifier=gateway_id),
        label=f"gateway {gateway_id} protocol versions",
    )
    logger.info(
        "✓ Gateway %s MCP versions: %s",
        gateway_id,
        ", ".join(_gateway_supported_versions(updated) or wanted),
    )
    return updated


def _find_gateway_by_name(control, name: str) -> str | None:
    next_token = None
    while True:
        kwargs: dict[str, Any] = {}
        if next_token:
            kwargs["nextToken"] = next_token
        resp = control.list_gateways(**kwargs)
        for item in resp.get("items") or []:
            if item.get("name") == name:
                return item["gatewayId"]
        next_token = resp.get("nextToken")
        if not next_token:
            return None


def _list_gateway_targets(control, gateway_id: str) -> list[dict[str, Any]]:
    return list(
        control.list_gateway_targets(gatewayIdentifier=gateway_id).get("items") or []
    )


def _delete_gateway_target_wait(control, gateway_id: str, target_id: str) -> None:
    try:
        control.delete_gateway_target(gatewayIdentifier=gateway_id, targetId=target_id)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceNotFoundException":
            return
        raise
    for _ in range(40):
        try:
            control.get_gateway_target(gatewayIdentifier=gateway_id, targetId=target_id)
            time.sleep(5)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                return
            raise


def _ensure_mcp_runtime_target(
    control,
    *,
    gateway_id: str,
    target_name: str,
    description: str,
    mcp_url: str,
    no_auth: bool = False,
) -> str:
    target = next(
        (t for t in _list_gateway_targets(control, gateway_id) if t.get("name") == target_name),
        None,
    )
    target_configuration = {"mcp": {"mcpServer": {"endpoint": mcp_url}}}
    credential_kwargs: dict[str, Any] = {}
    if not no_auth:
        credential_kwargs["credentialProviderConfigurations"] = [
            {
                "credentialProviderType": "GATEWAY_IAM_ROLE",
                "credentialProvider": {
                    "iamCredentialProvider": {
                        "service": "bedrock-agentcore",
                        "region": region,
                    }
                },
            }
        ]
    if target and target.get("status") == "FAILED":
        _delete_gateway_target_wait(control, gateway_id, target["targetId"])
        target = None

    if not target:
        created = control.create_gateway_target(
            gatewayIdentifier=gateway_id,
            name=target_name,
            description=description,
            targetConfiguration=target_configuration,
            **credential_kwargs,
        )
        target_id = created["targetId"]
        logger.info("✓ Created gateway target %s: %s → %s", target_name, target_id, mcp_url)
    else:
        target_id = target["targetId"]
        control.update_gateway_target(
            gatewayIdentifier=gateway_id,
            targetId=target_id,
            name=target_name,
            description=description,
            targetConfiguration=target_configuration,
            **credential_kwargs,
        )
        logger.info("✓ Updated gateway target %s: %s", target_name, target_id)

    _wait_status(
        lambda: control.get_gateway_target(
            gatewayIdentifier=gateway_id, targetId=target_id
        ),
        label=f"gateway target {target_name}",
    )
    try:
        control.synchronize_gateway_targets(
            gatewayIdentifier=gateway_id, targetIdList=[target_id]
        )
        _wait_status(
            lambda: control.get_gateway_target(
                gatewayIdentifier=gateway_id, targetId=target_id
            ),
            label=f"gateway target sync {target_name}",
        )
    except ClientError as exc:
        logger.warning("synchronize_gateway_targets(%s): %s", target_name, exc)
    return target_id


def _ensure_websearch_target(control, gateway_id: str) -> str:
    target = next(
        (
            t
            for t in _list_gateway_targets(control, gateway_id)
            if t.get("name") == WEBSEARCH_TARGET_NAME
        ),
        None,
    )
    if target and target.get("status") != "FAILED":
        logger.info("✓ Reusing websearch target: %s", target["targetId"])
        return target["targetId"]
    if target and target.get("status") == "FAILED":
        _delete_gateway_target_wait(control, gateway_id, target["targetId"])

    created = control.create_gateway_target(
        gatewayIdentifier=gateway_id,
        name=WEBSEARCH_TARGET_NAME,
        description=f"Managed Web Search connector for {project_name}",
        targetConfiguration={
            "mcp": {
                "connector": {
                    "source": {"connectorId": "web-search"},
                    "configurations": [
                        {"name": "WebSearch", "parameterValues": {}}
                    ],
                }
            }
        },
        credentialProviderConfigurations=[
            {"credentialProviderType": "GATEWAY_IAM_ROLE"}
        ],
    )
    target_id = created["targetId"]
    logger.info("✓ Created websearch target: %s", target_id)
    # CONNECTOR targets are not supported by synchronize_gateway_targets.
    _wait_status(
        lambda: control.get_gateway_target(
            gatewayIdentifier=gateway_id, targetId=target_id
        ),
        label=f"gateway target {WEBSEARCH_TARGET_NAME}",
    )
    return target_id


def _delete_legacy_use_vault_gateway(control) -> None:
    """Remove renamed gateway-use-vault after agent-gateway is ready."""
    legacy_id = _find_gateway_by_name(control, LEGACY_USE_VAULT_GATEWAY_NAME)
    if not legacy_id:
        return
    logger.info(
        "Removing legacy gateway %s (%s)…", LEGACY_USE_VAULT_GATEWAY_NAME, legacy_id
    )
    for target in _list_gateway_targets(control, legacy_id):
        tid = target.get("targetId")
        if tid:
            _delete_gateway_target_wait(control, legacy_id, tid)
    try:
        control.delete_gateway(gatewayIdentifier=legacy_id)
        logger.info("✓ Deleted legacy gateway %s", LEGACY_USE_VAULT_GATEWAY_NAME)
    except ClientError as exc:
        logger.warning("Could not delete legacy gateway: %s", exc)


def _extra_managed_agent_runtimes() -> list[tuple[str, str, str]]:
    """Return [(target_name, runtime_arn, mcp_url)] for optional agent-gateway targets."""
    out: list[tuple[str, str, str]] = []
    for spec in DEDICATED_RUNTIME_MCPS:
        if spec.get("kind") != "runtime":
            continue
        if spec["name"] in {"use-vault", "search-note"}:
            continue  # loaded separately below
        arn, url = _load_dedicated_runtime(spec)
        if arn and url:
            out.append((spec["target_name"], arn, url))
        else:
            logger.warning(
                "agent-gateway will omit target %s (runtime ARN/URL missing)",
                spec["name"],
            )
    return out


def ensure_managed_agent_gateway() -> dict[str, str]:
    """Create/reuse IAM Gateway ``agent-gateway`` with Runtime + websearch targets.

    Settings exposes this single Gateway; tool MCPs are targets under it
    (use-vault, search-note, websearch, korea_weather, hr_advisor, last30days).
    """
    runtime_arn, mcp_url = _load_use_vault_runtime()
    search_arn, search_url = _load_search_note_runtime()
    extra_runtimes = _extra_managed_agent_runtimes()
    if not runtime_arn or not mcp_url:
        logger.warning(
            "use-vault runtime ARN/URL missing — skip agent-gateway gateway "
            "(deploy ob-note/MCP/use-vault first)"
        )
        return {}
    if not search_arn or not search_url:
        logger.warning(
            "search-note runtime ARN/URL missing — Gateway will omit search-note "
            "target (deploy ob-note/MCP/search-note first)"
        )

    control = boto3.client("bedrock-agentcore-control", region_name=region)
    role_name = MANAGED_AGENT_GATEWAY_ROLE
    assume_role_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "GatewayAssumeRolePolicy",
                "Effect": "Allow",
                "Principal": {"Service": "bedrock-agentcore.amazonaws.com"},
                "Action": "sts:AssumeRole",
                "Condition": {
                    "StringEquals": {"aws:SourceAccount": account_id},
                    "ArnLike": {
                        "aws:SourceArn": (
                            f"arn:aws:bedrock-agentcore:{region}:{account_id}:"
                            f"gateway/{MANAGED_AGENT_GATEWAY_NAME}-*"
                        )
                    },
                },
            }
        ],
    }
    try:
        role_arn = iam_client.create_role(
            RoleName=role_name,
            AssumeRolePolicyDocument=json.dumps(assume_role_policy),
            Description=f"AgentCore Gateway role for {MANAGED_AGENT_GATEWAY_NAME} ({project_name})",
        )["Role"]["Arn"]
        logger.info("✓ Created gateway role: %s", role_arn)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "EntityAlreadyExists":
            raise
        role_arn = iam_client.get_role(RoleName=role_name)["Role"]["Arn"]
        iam_client.update_assume_role_policy(
            RoleName=role_name,
            PolicyDocument=json.dumps(assume_role_policy),
        )
        logger.info("✓ Reused gateway role: %s", role_arn)

    runtime_resources = [runtime_arn, f"{runtime_arn}/*"]
    if search_arn:
        runtime_resources.extend([search_arn, f"{search_arn}/*"])
    for _tname, earn, _eurl in extra_runtimes:
        runtime_resources.extend([earn, f"{earn}/*"])

    iam_client.put_role_policy(
        RoleName=role_name,
        PolicyName=f"agent-gateway-policy-for-{project_name}",
        PolicyDocument=json.dumps(
            {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Sid": "InvokeGateway",
                        "Effect": "Allow",
                        "Action": ["bedrock-agentcore:InvokeGateway"],
                        "Resource": [
                            f"arn:aws:bedrock-agentcore:{region}:{account_id}:gateway/*"
                        ],
                    },
                    {
                        "Sid": "InvokeObNoteRuntimes",
                        "Effect": "Allow",
                        "Action": [
                            "bedrock-agentcore:InvokeAgentRuntime",
                            "bedrock-agentcore:InvokeAgentRuntimeForUser",
                        ],
                        "Resource": runtime_resources,
                    },
                    {
                        "Sid": "InvokeWebSearchTool",
                        "Effect": "Allow",
                        "Action": ["bedrock-agentcore:InvokeWebSearch"],
                        "Resource": [
                            f"arn:aws:bedrock-agentcore:{region}:aws:tool/web-search.v1"
                        ],
                    },
                ],
            }
        ),
    )

    _put_runtime_resource_policy(
        control, runtime_arn=runtime_arn, role_arn=role_arn, label="use-vault"
    )
    if search_arn:
        _put_runtime_resource_policy(
            control, runtime_arn=search_arn, role_arn=role_arn, label="search-note"
        )
    for tname, earn, _eurl in extra_runtimes:
        _put_runtime_resource_policy(
            control, runtime_arn=earn, role_arn=role_arn, label=tname
        )

    gateway_id = _find_gateway_by_name(control, MANAGED_AGENT_GATEWAY_NAME)
    if gateway_id:
        logger.info(
            "✓ Reusing gateway %s (%s)", MANAGED_AGENT_GATEWAY_NAME, gateway_id
        )
    else:
        created = control.create_gateway(
            name=MANAGED_AGENT_GATEWAY_NAME,
            description=(
                f"CMA Gateway for {project_name} "
                "(use-vault, search-note, websearch, korea_weather, …)"
            ),
            roleArn=role_arn,
            protocolType="MCP",
            protocolConfiguration=_mcp_protocol_configuration(),
            authorizerType="AWS_IAM",
            tags={"project": project_name},
        )
        gateway_id = created["gatewayId"]
        logger.info("✓ Created gateway: %s", gateway_id)

    gateway = _wait_status(
        lambda: control.get_gateway(gatewayIdentifier=gateway_id),
        label=f"gateway {gateway_id}",
    )
    gateway = _ensure_gateway_mcp_versions(control, gateway_id)

    vault_target_id = _ensure_mcp_runtime_target(
        control,
        gateway_id=gateway_id,
        target_name=USE_VAULT_TARGET_NAME,
        description="ob-note use-vault AgentCore Runtime MCP",
        mcp_url=mcp_url,
    )
    search_target_id = ""
    if search_arn and search_url:
        search_target_id = _ensure_mcp_runtime_target(
            control,
            gateway_id=gateway_id,
            target_name=SEARCH_NOTE_TARGET_NAME,
            description="ob-note search-note AgentCore Runtime MCP (Notes graph)",
            mcp_url=search_url,
        )
    extra_target_ids: dict[str, str] = {}
    for tname, _earn, eurl in extra_runtimes:
        extra_target_ids[tname] = _ensure_mcp_runtime_target(
            control,
            gateway_id=gateway_id,
            target_name=tname,
            description=f"AgentCore Runtime MCP target {tname}",
            mcp_url=eurl,
        )
    aws_document_target_id = _ensure_mcp_runtime_target(
        control,
        gateway_id=gateway_id,
        target_name=AWS_DOCUMENT_TARGET_NAME,
        description=AWS_DOCUMENT_TARGET_DESCRIPTION,
        mcp_url=AWS_DOCUMENT_MCP_URL,
        no_auth=True,
    )
    websearch_target_id = _ensure_websearch_target(control, gateway_id)

    gateway_arn = gateway.get("gatewayArn") or (
        f"arn:aws:bedrock-agentcore:{region}:{account_id}:gateway/{gateway_id}"
    )
    gateway_url = (gateway.get("gatewayUrl") or "").rstrip("/")
    shared = {
        "agentcore_managed_agent_gateway_name": MANAGED_AGENT_GATEWAY_NAME,
        "agentcore_managed_agent_gateway_id": gateway_id,
        "agentcore_managed_agent_gateway_arn": gateway_arn,
        "agentcore_managed_agent_gateway_url": gateway_url,
        "agentcore_managed_agent_gateway_region": region,
        "agentcore_managed_agent_gateway_role": role_arn,
        "agentcore_managed_agent_use_vault_target_id": vault_target_id,
        "agentcore_managed_agent_websearch_target_id": websearch_target_id,
        "agentcore_managed_agent_aws_document_target_id": aws_document_target_id,
        # Legacy aliases so older docs/code keep working.
        "agentcore_use_vault_gateway_name": MANAGED_AGENT_GATEWAY_NAME,
        "agentcore_use_vault_gateway_id": gateway_id,
        "agentcore_use_vault_gateway_arn": gateway_arn,
        "agentcore_use_vault_gateway_url": gateway_url,
        "agentcore_use_vault_gateway_region": region,
        "agentcore_use_vault_gateway_role": role_arn,
        "agentcore_use_vault_gateway_target_id": vault_target_id,
        "agentcore_websearch_gateway_name": MANAGED_AGENT_GATEWAY_NAME,
        "agentcore_websearch_gateway_id": gateway_id,
        "agentcore_websearch_gateway_arn": gateway_arn,
        "agentcore_websearch_gateway_url": gateway_url,
        "agentcore_websearch_gateway_region": region,
        "agentcore_websearch_gateway_role": role_arn,
        "use_vault_mcp_runtime_arn": runtime_arn,
        "use_vault_mcp_url": mcp_url,
        "use_vault_mcp_region": region,
        "use_vault_actor_id": USE_VAULT_DEFAULT_ACTOR,
    }
    if search_arn and search_url:
        shared.update(
            {
                "agentcore_managed_agent_search_note_target_id": search_target_id,
                "search_note_mcp_runtime_arn": search_arn,
                "search_note_mcp_url": search_url,
                "search_note_mcp_region": region,
            }
        )
    for tname, earn, eurl in extra_runtimes:
        slug = tname.replace("-", "_")
        shared[f"{slug}_mcp_runtime_arn"] = earn
        shared[f"{slug}_mcp_url"] = eurl
        shared[f"{slug}_mcp_region"] = region
        shared[f"agentcore_managed_agent_{slug}_target_id"] = extra_target_ids[tname]
    cfg = load_config()
    cfg.update(shared)
    save_config(cfg)
    target_names = ["use-vault"]
    if search_target_id:
        target_names.append("search-note")
    target_names.extend(extra_target_ids)
    target_names.append(AWS_DOCUMENT_TARGET_NAME)
    target_names.append("websearch")
    logger.info(
        "✓ agent-gateway Gateway READY (%s): %s",
        " + ".join(target_names),
        gateway_url or gateway_arn,
    )

    _delete_legacy_use_vault_gateway(control)
    # Drop obsolete IAM role from the previous gateway-use-vault name if unused.
    legacy_role = f"role-agentcore-gateway-use-vault-for-{project_name}"
    if legacy_role != role_name:
        try:
            for pname in iam_client.list_role_policies(RoleName=legacy_role).get(
                "PolicyNames", []
            ):
                iam_client.delete_role_policy(RoleName=legacy_role, PolicyName=pname)
            iam_client.delete_role(RoleName=legacy_role)
            logger.info("✓ Deleted legacy gateway role: %s", legacy_role)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "NoSuchEntity":
                logger.warning("Could not delete legacy gateway role: %s", exc)

    return shared


# Back-compat alias
ensure_use_vault_gateway = ensure_managed_agent_gateway


def ensure_managed_agent_mcp_list_and_favorites() -> None:
    """Keep Settings Gateway list to ``agent-gateway`` only (targets live under it)."""
    required = ("agent-gateway",)
    mcp_path = os.path.join(WORKING_DIR, "application", "mcp.list")
    header = [
        "# Settings «Gateway» — selectable AgentCore Gateways only",
        "# agent-gateway targets: use-vault, search-note, websearch,",
        "#   korea_weather, hr_advisor, last30days",
    ]
    existing_comments: list[str] = []
    existing_active: list[str] = []
    if os.path.isfile(mcp_path):
        with open(mcp_path, encoding="utf-8") as f:
            for line in f:
                raw = line.rstrip("\n")
                stripped = raw.strip()
                if not stripped:
                    continue
                if stripped.startswith("#"):
                    existing_comments.append(raw)
                else:
                    existing_active.append(stripped)
    active: list[str] = []
    for name in required:
        if name not in active:
            active.append(name)
    for name in existing_active:
        if name not in active:
            active.append(name)
    comments = existing_comments or header
    with open(mcp_path, "w", encoding="utf-8") as f:
        f.write("\n".join([*comments, *active]) + "\n")
    logger.info("✓ Ensured agent-gateway in application/mcp.list")

    fav_path = os.path.join(WORKING_DIR, "application", "favorite_tools.json")
    fav: dict[str, Any] = {"MCP": [], "SKILL": []}
    if os.path.isfile(fav_path):
        try:
            with open(fav_path, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                fav = loaded
        except (OSError, json.JSONDecodeError):
            pass
    mcp = [n for n in (fav.get("MCP") or []) if isinstance(n, str) and n.strip()]
    for name in required:
        if name not in mcp:
            mcp.append(name)
    ordered = [n for n in required if n in mcp or n in required]
    rest = [n for n in mcp if n not in required]
    fav["MCP"] = list(dict.fromkeys([*ordered, *rest]))
    if not isinstance(fav.get("SKILL"), list):
        fav["SKILL"] = []
    # Drop removed skills (e.g. former my-vaults) from favorites.
    fav["SKILL"] = [
        n
        for n in fav.get("SKILL") or []
        if isinstance(n, str)
        and os.path.isfile(
            os.path.join(WORKING_DIR, "application", "skills", n, "SKILL.md")
        )
    ]
    with open(fav_path, "w", encoding="utf-8") as f:
        json.dump(fav, f, ensure_ascii=False, indent=2)
        f.write("\n")
    logger.info("✓ Ensured MCP favorites: %s", ", ".join(required))


def import_capability_config() -> None:
    """Pull agent-gateway Gateway settings from sibling repos, then ensure Gateways."""
    sys.path.insert(0, WORKING_DIR)
    from application.managed_capabilities import import_gateway_settings_from_agent_skills

    sync_skills_from_agent_skills()
    ensure_managed_agent_mcp_list_and_favorites()

    updates = import_gateway_settings_from_agent_skills()
    if updates:
        cfg = load_config()
        # Sibling may already own agent-gateway — prefer imported IDs, then ensure.
        cfg.update(updates)
        save_config(cfg)
        arn = (
            updates.get("agentcore_managed_agent_gateway_arn")
            or updates.get("agentcore_websearch_gateway_arn")
            or ""
        )
        logger.info(
            "Imported agent-gateway / vault settings from sibling repos (arn=%s)",
            arn or "(none)",
        )
    else:
        logger.info("No sibling agent-gateway gateway settings found to import")

    logger.info(
        "Ensuring agent-gateway Gateway "
        "(use-vault / search-note / websearch / korea_weather / hr_advisor / last30days)…"
    )
    ensure_managed_agent_gateway()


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
            mcp_names=["agent-gateway"],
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


def write_application_config(
    role_arn: str,
    agent_id: str,
    environment_id: str,
    tool_runner_role_arn: str = "",
) -> None:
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
            "claude_managed_tool_runner_role_arn": tool_runner_role_arn
            or (cfg.get("claude_managed_tool_runner_role_arn") or ""),
            "installed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
    )
    save_config(cfg)


def main() -> None:
    logger.info("=== Claude Managed Agents installer ===")
    logger.info("Account=%s Region=%s Project=%s", account_id, region, project_name)

    role_arn = create_or_update_service_role()
    tool_runner_role_arn = ensure_self_hosted_tool_runner_role()
    agent_id, environment_id = create_managed_agent_resources(role_arn)
    write_application_config(
        role_arn, agent_id, environment_id, tool_runner_role_arn
    )

    logger.info("")
    logger.info("Install complete.")
    logger.info("  role_arn       = %s", role_arn)
    logger.info("  tool_runner    = %s", tool_runner_role_arn)
    logger.info("  agent_id       = %s", agent_id or "(set manually)")
    logger.info("  environment_id = %s", environment_id)
    logger.info("")
    logger.info("Next:")
    logger.info("  pip install -r requirements.txt")
    logger.info("  ./run_local.sh")
    logger.info("  open http://localhost:8501")


if __name__ == "__main__":
    main()
