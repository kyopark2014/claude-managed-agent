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


# Maintained in this repo for CMA (use-vault MCP guidance + default actor).
# Do not overwrite from agent-skills on installer sync.
SKILL_SYNC_SKIP = frozenset({"my-vaults"})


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
        if name in SKILL_SYNC_SKIP:
            logger.info("Skip skill sync (CMA-maintained): %s", name)
            continue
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


MANAGED_AGENT_GATEWAY_NAME = "managed-agent"
LEGACY_USE_VAULT_GATEWAY_NAME = "gateway-use-vault"
USE_VAULT_TARGET_NAME = "use-vault"
WEBSEARCH_TARGET_NAME = "websearch"
USE_VAULT_DEFAULT_ACTOR = "kyopark2014@gmail.com"
MANAGED_AGENT_GATEWAY_ROLE = f"role-agentcore-gateway-managed-agent-for-{project_name}"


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
        try:
            with open(path, encoding="utf-8") as f:
                src = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(src, dict):
            continue
        arn = arn or (src.get("use_vault_mcp_runtime_arn") or src.get("agent_runtime_arn") or "")
        url = url or (src.get("use_vault_mcp_url") or src.get("mcp_url") or "")
        arn, url = str(arn).strip(), str(url).strip()
        if arn and url:
            return arn, url
    return arn, url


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
) -> str:
    target = next(
        (t for t in _list_gateway_targets(control, gateway_id) if t.get("name") == target_name),
        None,
    )
    target_configuration = {"mcp": {"mcpServer": {"endpoint": mcp_url}}}
    credential_provider_configurations = [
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
            credentialProviderConfigurations=credential_provider_configurations,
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
            credentialProviderConfigurations=credential_provider_configurations,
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
    """Remove renamed gateway-use-vault after managed-agent is ready."""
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


def ensure_managed_agent_gateway() -> dict[str, str]:
    """Create/reuse IAM Gateway ``managed-agent`` with use-vault + websearch targets.

    Bedrock CMA only attaches ``aws_agentcore_gateway`` MCP servers. This project
    Gateway fronts the use-vault Runtime and the managed web-search connector.
    """
    runtime_arn, mcp_url = _load_use_vault_runtime()
    if not runtime_arn or not mcp_url:
        logger.warning(
            "use-vault runtime ARN/URL missing — skip managed-agent gateway "
            "(deploy ob-note/MCP/use-vault first)"
        )
        return {}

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

    iam_client.put_role_policy(
        RoleName=role_name,
        PolicyName=f"gateway-managed-agent-policy-for-{project_name}",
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
                        "Sid": "InvokeUseVaultRuntime",
                        "Effect": "Allow",
                        "Action": [
                            "bedrock-agentcore:InvokeAgentRuntime",
                            "bedrock-agentcore:InvokeAgentRuntimeForUser",
                        ],
                        "Resource": [runtime_arn, f"{runtime_arn}/*"],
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

    try:
        control.put_resource_policy(
            resourceArn=runtime_arn,
            policy=json.dumps(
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
            ),
        )
        logger.info("✓ Resource policy on use-vault runtime allows gateway role")
    except ClientError as exc:
        logger.warning("Could not put use-vault runtime resource policy: %s", exc)
        time.sleep(8)
        try:
            control.put_resource_policy(
                resourceArn=runtime_arn,
                policy=json.dumps(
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
                ),
            )
            logger.info("✓ Resource policy retry succeeded")
        except ClientError as exc2:
            logger.warning("Resource policy retry failed: %s", exc2)

    gateway_id = _find_gateway_by_name(control, MANAGED_AGENT_GATEWAY_NAME)
    if gateway_id:
        logger.info(
            "✓ Reusing gateway %s (%s)", MANAGED_AGENT_GATEWAY_NAME, gateway_id
        )
    else:
        created = control.create_gateway(
            name=MANAGED_AGENT_GATEWAY_NAME,
            description=(
                f"CMA MCP gateway for {project_name} (use-vault + websearch)"
            ),
            roleArn=role_arn,
            protocolType="MCP",
            authorizerType="AWS_IAM",
            tags={"project": project_name},
        )
        gateway_id = created["gatewayId"]
        logger.info("✓ Created gateway: %s", gateway_id)

    gateway = _wait_status(
        lambda: control.get_gateway(gatewayIdentifier=gateway_id),
        label=f"gateway {gateway_id}",
    )

    vault_target_id = _ensure_mcp_runtime_target(
        control,
        gateway_id=gateway_id,
        target_name=USE_VAULT_TARGET_NAME,
        description="ob-note use-vault AgentCore Runtime MCP",
        mcp_url=mcp_url,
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
    cfg = load_config()
    cfg.update(shared)
    save_config(cfg)
    logger.info(
        "✓ managed-agent Gateway READY (use-vault + websearch): %s",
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


def import_capability_config() -> None:
    """Pull AgentCore settings from sibling projects, then ensure managed-agent Gateway."""
    sys.path.insert(0, WORKING_DIR)
    from application.managed_capabilities import import_gateway_settings_from_agent_skills

    sync_skills_from_agent_skills()

    updates = import_gateway_settings_from_agent_skills()
    if updates:
        # Do not let sibling websearch gateway overwrite our project Gateway.
        for key in list(updates):
            if key.startswith("agentcore_websearch_gateway_"):
                updates.pop(key, None)
        cfg = load_config()
        cfg.update(updates)
        save_config(cfg)
        logger.info(
            "Imported gateway settings: %s",
            ", ".join(sorted(updates.keys())),
        )
    else:
        logger.info("No agent-skills gateway settings found to import")

    logger.info("Ensuring managed-agent AgentCore Gateway (use-vault + websearch)…")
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
            mcp_names=["websearch", "use-vault"],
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
