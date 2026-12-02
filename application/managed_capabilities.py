"""Map agent-skills Skill/MCP selections onto Claude Managed Agents (Bedrock).

Bedrock CMA constraints:
- MCP: AgentCore Gateway only (`type: aws_agentcore_gateway` + gateway_arn)
- Skills: sandbox_path / s3_mount folders (not Claude API anthropic/custom skill_id)
- Built-in web_fetch / web_search tool configs are rejected on Bedrock

Until the session sandbox mounts skill files (S3 / AgentCore Runtime V2), selected
skills are injected into the user prompt from local `application/skills/*/SKILL.md`.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from application import utils

logger = logging.getLogger("managed_capabilities")

_APPLICATION_DIR = os.path.dirname(os.path.abspath(__file__))
SKILLS_DIR = os.path.join(_APPLICATION_DIR, "skills")

# UI MCP name → config.json keys that hold AgentCore Gateway ARN/URL
GATEWAY_MCP_MAP: dict[str, dict[str, str]] = {
    "websearch": {
        "arn_key": "agentcore_websearch_gateway_arn",
        "id_key": "agentcore_websearch_gateway_id",
        "url_key": "agentcore_websearch_gateway_url",
        "name_key": "agentcore_websearch_gateway_name",
        "default_name": "websearch",
    },
}


def list_local_skill_names() -> list[str]:
    if not os.path.isdir(SKILLS_DIR):
        return []
    names: list[str] = []
    for entry in sorted(os.listdir(SKILLS_DIR)):
        skill_md = os.path.join(SKILLS_DIR, entry, "SKILL.md")
        if os.path.isfile(skill_md):
            names.append(entry)
    return names


def read_skill_markdown(skill_name: str) -> str | None:
    path = os.path.join(SKILLS_DIR, skill_name, "SKILL.md")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError as exc:
        logger.warning("Failed to read skill %s: %s", skill_name, exc)
        return None


def build_skill_prompt_block(skill_names: list[str] | None) -> str:
    """Inject selected SKILL.md contents into the turn prompt."""
    names = [n.strip() for n in (skill_names or []) if n and str(n).strip()]
    if not names:
        return ""
    parts: list[str] = [
        "## Attached skills",
        "These are optional capabilities for this task. "
        "Do **not** summarize, list, or introduce them unless the user asks about "
        "skills or the request clearly needs one. "
        "For greetings or unrelated small talk, reply normally and ignore this block. "
        "Paths under `skills/<name>/` refer to the local skill package copied from "
        "agent-skills; prefer sandbox tools when available.",
    ]
    for name in names:
        body = read_skill_markdown(name)
        if not body:
            parts.append(f"\n### skill:{name}\n(skill file missing)\n")
            continue
        parts.append(f"\n### skill:{name}\n{body}\n")
    return "\n".join(parts)


def _gateway_arn_from_config(cfg: dict[str, Any], mapping: dict[str, str]) -> str | None:
    arn = (cfg.get(mapping["arn_key"]) or "").strip()
    if arn:
        return arn
    # Compose from id if present (agent-skills style).
    gateway_id = (cfg.get(mapping["id_key"]) or "").strip()
    region = cfg.get("region") or "us-west-2"
    account = str(cfg.get("accountId") or "").strip()
    if gateway_id and account:
        return (
            f"arn:aws:bedrock-agentcore:{region}:{account}:gateway/{gateway_id}"
        )
    return None


def resolve_gateway_mcp_servers(
    selected: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Build Bedrock CMA mcp_servers entries for selected AgentCore gateways."""
    cfg = utils.load_config()
    wanted = {
        n.strip()
        for n in (selected or list(GATEWAY_MCP_MAP.keys()))
        if n and str(n).strip()
    }
    servers: list[dict[str, Any]] = []
    for ui_name, mapping in GATEWAY_MCP_MAP.items():
        if ui_name not in wanted:
            continue
        arn = _gateway_arn_from_config(cfg, mapping)
        if not arn:
            logger.info("Skip MCP %s: gateway ARN not in config.json", ui_name)
            continue
        name = (cfg.get(mapping["name_key"]) or mapping["default_name"]).strip()
        # CMA name must be unique and match mcp_toolset.mcp_server_name
        server_name = name.replace("gateway-", "") or mapping["default_name"]
        servers.append(
            {
                "type": "aws_agentcore_gateway",
                "name": server_name,
                "gateway_arn": arn,
            }
        )
    return servers


def build_agent_tools(mcp_servers: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Default Bedrock-safe toolset (+ mcp_toolset per declared server)."""
    tools: list[dict[str, Any]] = [
        {
            "type": "agent_toolset_20260401",
            "default_config": {
                "enabled": True,
                "permission_policy": {"type": "auto"},
            },
            # Do NOT name web_fetch / web_search — Bedrock rejects them.
            "configs": [
                {"name": "bash", "enabled": True},
                {"name": "read", "enabled": True},
                {"name": "write", "enabled": True},
                {"name": "edit", "enabled": True},
                {"name": "glob", "enabled": True},
                {"name": "grep", "enabled": True},
            ],
        }
    ]
    for server in mcp_servers or []:
        tools.append(
            {
                "type": "mcp_toolset",
                "mcp_server_name": server["name"],
                "default_config": {
                    "enabled": True,
                    "permission_policy": {"type": "auto"},
                },
            }
        )
    return tools


def build_agent_skills_from_s3(
    *,
    bucket: str,
    prefix: str,
    region: str,
    mount_path: str = "/mnt/skills",
) -> list[dict[str, Any]]:
    """S3-mounted skills folder (requires AgentCore Runtime V2 + account feature)."""
    s3_uri = f"s3://{bucket}/{prefix.strip('/')}/"
    return [
        {
            "type": "s3_mount",
            "s3_uri": s3_uri,
            "region": region,
            "mount_path": mount_path,
        }
    ]


def compose_prompt_with_skills(prompt: str, skill_names: list[str] | None) -> str:
    block = build_skill_prompt_block(skill_names)
    if not block:
        return prompt
    return f"{prompt.rstrip()}\n\n---\n{block}"


def import_gateway_settings_from_agent_skills() -> dict[str, Any]:
    """Copy AgentCore gateway fields from sibling agent-skills config if present."""
    sibling = os.path.abspath(
        os.path.join(_APPLICATION_DIR, "..", "..", "agent-skills", "application", "config.json")
    )
    updates: dict[str, Any] = {}
    try:
        import json

        with open(sibling, encoding="utf-8") as f:
            src = json.load(f)
    except (OSError, json.JSONDecodeError):
        return updates

    keys = [
        "agentcore_websearch_gateway_name",
        "agentcore_websearch_gateway_region",
        "agentcore_websearch_gateway_id",
        "agentcore_websearch_gateway_url",
        "agentcore_websearch_gateway_role",
        "s3_bucket",
        "accountId",
        "region",
    ]
    for key in keys:
        if key in src and src[key]:
            updates[key] = src[key]

    gateway_id = (updates.get("agentcore_websearch_gateway_id") or "").strip()
    account = str(updates.get("accountId") or "").strip()
    region = updates.get("region") or "us-west-2"
    if gateway_id and account and "agentcore_websearch_gateway_arn" not in updates:
        updates["agentcore_websearch_gateway_arn"] = (
            f"arn:aws:bedrock-agentcore:{region}:{account}:gateway/{gateway_id}"
        )
    return updates
