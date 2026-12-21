#!/usr/bin/env python3
"""Delete IAM resources created by installer.py and clear Managed Agents IDs from config."""

from __future__ import annotations

import argparse
import json
import logging
import os
import time
from typing import Any

import boto3
from botocore.exceptions import ClientError

project_name = "claude-managed-agent"
region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-west-2"
ROLE_NAME_PREFIX = "AmazonBedrockClaudeManagedAgentsServiceRole"
TOOL_RUNNER_ROLE_NAME = "CmaSelfHostedToolRunnerRole-cmaui"
MANAGED_AGENT_GATEWAY_NAME = "managed-agent"
LEGACY_USE_VAULT_GATEWAY_NAME = "gateway-use-vault"
MANAGED_AGENT_GATEWAY_ROLE = f"role-agentcore-gateway-managed-agent-for-{project_name}"
LEGACY_USE_VAULT_GATEWAY_ROLE = f"role-agentcore-gateway-use-vault-for-{project_name}"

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


def confirm(prompt: str, *, default_no: bool = True) -> bool:
    """Ask y/N (default No) or Y/n. Empty input follows default_no."""
    suffix = " [y/N] " if default_no else " [Y/n] "
    answer = input(prompt + suffix).strip().lower()
    if not answer:
        return not default_no
    return answer in {"y", "yes"}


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
    logger.info("[1/3] Deleting IAM service role")
    name = role_name_from_arn(role_arn or "")
    if not name:
        logger.info("  No role ARN in config; skipping")
        return
    if not (
        name.startswith(ROLE_NAME_PREFIX) or name == TOOL_RUNNER_ROLE_NAME
    ):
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
        logger.info("[2/3] Skipping agent/environment archive (pass --archive to enable)")
        return

    agent_id = (cfg.get("claude_managed_agent_id") or "").strip()
    environment_id = (cfg.get("claude_managed_environment_id") or "").strip()
    if not agent_id and not environment_id:
        logger.info("[2/3] No agent/environment IDs to archive")
        return

    logger.info("[2/3] Archiving Claude Managed Agents resources")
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
    cfg["claude_managed_tool_runner_role_arn"] = ""
    cfg.pop("installed_at", None)
    save_config(cfg)
    logger.info("Cleared Managed Agents IDs from %s", CONFIG_PATH)


def _find_gateway_id(control, name: str) -> str | None:
    next_token = None
    while True:
        kwargs: dict[str, Any] = {}
        if next_token:
            kwargs["nextToken"] = next_token
        resp = control.list_gateways(**kwargs)
        for item in resp.get("items") or []:
            if item.get("name") == name:
                return item.get("gatewayId")
        next_token = resp.get("nextToken")
        if not next_token:
            return None


def _sibling_repos_referencing_gateway(gateway_id: str) -> list[str]:
    """Return sibling project paths that still point at this managed-agent Gateway."""
    if not gateway_id:
        return []
    siblings = [
        os.path.join(
            WORKING_DIR, "..", "managed-agents-for-openai", "application", "config.json"
        ),
        os.path.join(WORKING_DIR, "..", "agent-skills", "application", "config.json"),
    ]
    refs: list[str] = []
    for path in siblings:
        abs_path = os.path.abspath(path)
        try:
            with open(abs_path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        ids = {
            str(data.get(k) or "").strip()
            for k in (
                "agentcore_managed_agent_gateway_id",
                "agentcore_websearch_gateway_id",
                "agentcore_use_vault_gateway_id",
            )
        }
        names = {
            str(data.get(k) or "").strip()
            for k in (
                "agentcore_managed_agent_gateway_name",
                "agentcore_websearch_gateway_name",
                "agentcore_use_vault_gateway_name",
            )
        }
        if gateway_id in ids or MANAGED_AGENT_GATEWAY_NAME in names:
            refs.append(abs_path)
    return refs


def delete_managed_agent_gateway(*, force: bool = False) -> None:
    """Delete project Gateway ``managed-agent`` (+ legacy gateway-use-vault).

    Checks sibling repos (managed-agents-for-openai, agent-skills) that import
    this Gateway. Always prompts unless ``force`` (``--yes``). Default answer is No.
    """
    logger.info("[3/3] AgentCore Gateway (%s)", MANAGED_AGENT_GATEWAY_NAME)
    cfg = load_config()
    gateway_id = (
        (cfg.get("agentcore_managed_agent_gateway_id") or "").strip()
        or (cfg.get("agentcore_use_vault_gateway_id") or "").strip()
    )
    control = boto3.client("bedrock-agentcore-control", region_name=region)
    if not gateway_id:
        gateway_id = _find_gateway_id(control, MANAGED_AGENT_GATEWAY_NAME) or ""

    legacy_id = _find_gateway_id(control, LEGACY_USE_VAULT_GATEWAY_NAME) or ""
    if not gateway_id and not legacy_id:
        logger.info("  No managed-agent / legacy use-vault gateway found; skipping")
        return

    refs = _sibling_repos_referencing_gateway(gateway_id)
    if refs:
        logger.warning(
            "  Sibling repos still reference managed-agent Gateway %s:",
            gateway_id or MANAGED_AGENT_GATEWAY_NAME,
        )
        for path in refs:
            logger.warning("    - %s", path)

    label = MANAGED_AGENT_GATEWAY_NAME
    if gateway_id:
        label = f"{MANAGED_AGENT_GATEWAY_NAME} ({gateway_id})"
    if not force:
        prompt = f"Delete AgentCore Gateway {label} (use-vault + websearch targets)?"
        if refs:
            prompt = (
                f"Sibling repos still use this Gateway. "
                f"Delete AgentCore Gateway {label} anyway?"
            )
        if not confirm(prompt, default_no=True):
            logger.info("  Keeping AgentCore Gateway (default: No)")
            return

    for gid, gname in (
        (gateway_id, MANAGED_AGENT_GATEWAY_NAME),
        (legacy_id, LEGACY_USE_VAULT_GATEWAY_NAME),
    ):
        if not gid:
            continue
        try:
            for target in control.list_gateway_targets(gatewayIdentifier=gid).get(
                "items"
            ) or []:
                tid = target.get("targetId")
                if not tid:
                    continue
                try:
                    control.delete_gateway_target(
                        gatewayIdentifier=gid, targetId=tid
                    )
                    logger.info("  ✓ Deleted target %s on %s", tid, gname)
                except ClientError as exc:
                    logger.warning("  Could not delete target %s: %s", tid, exc)
            for _ in range(30):
                left = control.list_gateway_targets(gatewayIdentifier=gid).get("items") or []
                if not left:
                    break
                time.sleep(3)
            control.delete_gateway(gatewayIdentifier=gid)
            logger.info("  ✓ Deleted gateway %s (%s)", gname, gid)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                logger.info("  Gateway already gone: %s", gname)
            else:
                logger.error("  Failed to delete gateway %s: %s", gname, exc)

    for role_name in (MANAGED_AGENT_GATEWAY_ROLE, LEGACY_USE_VAULT_GATEWAY_ROLE):
        try:
            delete_inline_policies(role_name)
            detach_managed_policies(role_name)
            iam_client.delete_role(RoleName=role_name)
            logger.info("  ✓ Deleted gateway role: %s", role_name)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "NoSuchEntity":
                logger.warning("  Could not delete gateway role %s: %s", role_name, exc)

    cfg = load_config()
    for key in list(cfg):
        if key.startswith("agentcore_managed_agent_gateway_") or key.startswith(
            "agentcore_use_vault_gateway_"
        ):
            cfg.pop(key, None)
        if key.startswith("agentcore_websearch_gateway_") and (
            (cfg.get("agentcore_websearch_gateway_name") or "") == MANAGED_AGENT_GATEWAY_NAME
            or (cfg.get("agentcore_websearch_gateway_id") or "") == gateway_id
        ):
            cfg.pop(key, None)
    for key in (
        "agentcore_managed_agent_use_vault_target_id",
        "agentcore_managed_agent_websearch_target_id",
        "agentcore_managed_agent_search_note_target_id",
    ):
        cfg.pop(key, None)
    save_config(cfg)


DEDICATED_MCP_GATEWAYS = (
    # (ui_name, aws_gateway_name)
    ("korea_weather", "korea-weather"),
    ("hr_advisor", "hr-advisor"),
    ("last30days", "last30days"),
)


def delete_dedicated_runtime_mcp_gateways(*, force: bool = False) -> None:
    """Delete 1:1 Runtime MCP Gateways (korea_weather / hr_advisor / last30days)."""
    logger.info("[3b/3] Dedicated Runtime MCP Gateways")
    cfg = load_config()
    control = boto3.client("bedrock-agentcore-control", region_name=region)
    found: list[tuple[str, str, str]] = []
    for ui_name, aws_name in DEDICATED_MCP_GATEWAYS:
        slug = ui_name.replace("-", "_")
        gid = (cfg.get(f"agentcore_{slug}_gateway_id") or "").strip()
        if not gid:
            gid = _find_gateway_id(control, aws_name) or ""
        if gid:
            found.append((ui_name, aws_name, gid))
    if not found:
        logger.info("  No dedicated Runtime MCP Gateways found; skipping")
        return
    labels = ", ".join(f"{ui} ({gid})" for ui, _aws, gid in found)
    if not force:
        if not confirm(
            f"Delete dedicated MCP Gateways [{labels}]?",
            default_no=True,
        ):
            logger.info("  Keeping dedicated MCP Gateways (default: No)")
            return
    for ui_name, aws_name, gid in found:
        try:
            for target in control.list_gateway_targets(gatewayIdentifier=gid).get(
                "items"
            ) or []:
                tid = target.get("targetId")
                if not tid:
                    continue
                try:
                    control.delete_gateway_target(
                        gatewayIdentifier=gid, targetId=tid
                    )
                    logger.info("  ✓ Deleted target %s on %s", tid, ui_name)
                except ClientError as exc:
                    logger.warning("  Could not delete target %s: %s", tid, exc)
            for _ in range(30):
                left = control.list_gateway_targets(gatewayIdentifier=gid).get(
                    "items"
                ) or []
                if not left:
                    break
                time.sleep(3)
            control.delete_gateway(gatewayIdentifier=gid)
            logger.info("  ✓ Deleted gateway %s (%s)", ui_name, gid)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                logger.info("  Gateway already gone: %s", ui_name)
            else:
                logger.error("  Failed to delete gateway %s: %s", ui_name, exc)
        role_name = f"role-agentcore-gateway-{aws_name}-for-{project_name}"
        try:
            delete_inline_policies(role_name)
            detach_managed_policies(role_name)
            iam_client.delete_role(RoleName=role_name)
            logger.info("  ✓ Deleted gateway role: %s", role_name)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "NoSuchEntity":
                logger.warning(
                    "  Could not delete gateway role %s: %s", role_name, exc
                )
        slug = ui_name.replace("-", "_")
        cfg = load_config()
        for key in list(cfg):
            if key.startswith(f"agentcore_{slug}_gateway_") or key.startswith(
                f"{slug}_mcp_"
            ):
                cfg.pop(key, None)
        save_config(cfg)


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
        help="Skip confirmation prompts (IAM role and Gateway)",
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
    logger.info(
        "gateway=%s",
        cfg.get("agentcore_managed_agent_gateway_id")
        or cfg.get("agentcore_use_vault_gateway_id")
        or "(lookup by name)",
    )

    if not args.yes:
        if not confirm("Delete IAM role and clear config IDs?", default_no=True):
            logger.info("Aborted")
            return

    delete_service_role(role_arn)
    runner_role_arn = (cfg.get("claude_managed_tool_runner_role_arn") or "").strip()
    if runner_role_arn or args.yes or confirm(
        f"Delete tool runner role {TOOL_RUNNER_ROLE_NAME}?", default_no=True
    ):
        delete_service_role(
            runner_role_arn
            or f"arn:aws:iam::{account_id}:role/{TOOL_RUNNER_ROLE_NAME}"
        )
    archive_managed_resources(cfg, archive=args.archive)
    delete_managed_agent_gateway(force=args.yes)
    delete_dedicated_runtime_mcp_gateways(force=args.yes)
    clear_config_ids()
    logger.info("Uninstall complete.")


if __name__ == "__main__":
    main()
