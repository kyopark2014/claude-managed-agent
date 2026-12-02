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

# Settings «Gateway» list (mcp.list) — selectable AgentCore Gateways only.
# Tool MCPs live as targets under ``managed-agent``, not as separate UI entries.
GATEWAY_UI_NAMES = frozenset({"managed-agent"})

_MANAGED_AGENT_GATEWAY_KEYS = {
    "arn_key": "agentcore_managed_agent_gateway_arn",
    "id_key": "agentcore_managed_agent_gateway_id",
    "url_key": "agentcore_managed_agent_gateway_url",
    "name_key": "agentcore_managed_agent_gateway_name",
    "default_name": "managed-agent",
}

GATEWAY_MCP_MAP: dict[str, dict[str, str]] = {
    "managed-agent": {**_MANAGED_AGENT_GATEWAY_KEYS},
    # Legacy aliases still resolve to the same Gateway if an old task selects them.
    "use-vault": {**_MANAGED_AGENT_GATEWAY_KEYS},
    "websearch": {**_MANAGED_AGENT_GATEWAY_KEYS},
}

# Local skill that needs vault scripts — on CMA prefer the Gateway instead.
SKILL_TO_GATEWAY_MCP: dict[str, str] = {
    "my-vaults": "managed-agent",
}

DEFAULT_VAULT_ACTOR_ID = "kyopark2014@gmail.com"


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
    """Resolve Gateway ARN for one MCP mapping (mapping keys first)."""
    for key in (mapping["arn_key"],):
        arn = (cfg.get(key) or "").strip()
        if arn:
            return arn
    # Legacy aliases only when this mapping is the shared managed-agent Gateway.
    if mapping.get("default_name") == "managed-agent":
        for key in (
            "agentcore_use_vault_gateway_arn",
            "agentcore_websearch_gateway_arn",
        ):
            arn = (cfg.get(key) or "").strip()
            if arn:
                return arn
    id_keys = [mapping["id_key"]]
    if mapping.get("default_name") == "managed-agent":
        id_keys.extend(
            ["agentcore_use_vault_gateway_id", "agentcore_websearch_gateway_id"]
        )
    for id_key in id_keys:
        gateway_id = (cfg.get(id_key) or "").strip()
        if not gateway_id:
            continue
        gw_region = (
            cfg.get(mapping.get("arn_key", "").replace("_arn", "_region"))
            or cfg.get("agentcore_managed_agent_gateway_region")
            or cfg.get("region")
            or "us-west-2"
        )
        account = str(cfg.get("accountId") or "").strip()
        if gateway_id and account:
            return (
                f"arn:aws:bedrock-agentcore:{gw_region}:{account}:gateway/{gateway_id}"
            )
    return None


def resolve_gateway_mcp_servers(
    selected: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Build Bedrock CMA mcp_servers entries for selected AgentCore gateways.

    Each UI MCP maps to its own Gateway ARN; shared aliases (use-vault/websearch)
    dedupe onto managed-agent.
    """
    cfg = utils.load_config()
    wanted = {
        n.strip()
        for n in (selected or ["managed-agent"])
        if n and str(n).strip()
    }
    servers: list[dict[str, Any]] = []
    seen_arns: set[str] = set()
    for ui_name, mapping in GATEWAY_MCP_MAP.items():
        if ui_name not in wanted:
            continue
        arn = _gateway_arn_from_config(cfg, mapping)
        if not arn:
            logger.info("Skip MCP %s: gateway ARN not in config.json", ui_name)
            continue
        if arn in seen_arns:
            continue
        seen_arns.add(arn)
        name = cfg.get(mapping["name_key"]) or mapping["default_name"]
        server_name = str(name).strip().replace("gateway-", "") or mapping["default_name"]
        # Prefer the UI selection name for dedicated 1:1 Runtime MCP Gateways.
        if mapping["default_name"] != "managed-agent":
            server_name = mapping["default_name"]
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


def augment_mcp_for_skills(
    mcp_servers: list[str] | None,
    skill_names: list[str] | None,
) -> list[str]:
    """Ensure Gateway MCPs required by selected skills are also selected.

    Example: selecting ``my-vaults`` auto-attaches ``managed-agent`` so vault work
    does not rely on sandbox scripts that CMA has not mounted.
    """
    out: list[str] = []
    seen: set[str] = set()
    for name in mcp_servers or []:
        value = (name or "").strip()
        if value and value not in seen:
            out.append(value)
            seen.add(value)
    for skill in skill_names or []:
        mapped = SKILL_TO_GATEWAY_MCP.get((skill or "").strip())
        if mapped and mapped not in seen:
            out.append(mapped)
            seen.add(mapped)
            logger.info("Auto-attaching MCP %s for skill %s", mapped, skill)
    return out


def build_use_vault_prompt_hint(mcp_servers: list[str] | None) -> str:
    """Short runtime hint so the model passes actor_id on vault MCP tools."""
    names = {(n or "").strip() for n in (mcp_servers or [])}
    # managed-agent Gateway includes the use-vault target; legacy alias still works.
    if not (names & {"managed-agent", "use-vault"}):
        return ""
    actor = DEFAULT_VAULT_ACTOR_ID
    cfg_actor = ""
    try:
        from application import utils

        cfg_actor = str(utils.load_config().get("use_vault_actor_id") or "").strip()
    except Exception:
        cfg_actor = ""
    if cfg_actor:
        actor = cfg_actor
    return (
        "## managed-agent Gateway (use-vault + search-note targets)\n"
        "Vault notes live in ob-note.\n"
        "- CRUD / full-text: MCP tools `vault_search`, `vault_read`, `vault_list`, "
        "`vault_write`, …\n"
        "- Notes knowledge graph: MCP tool `search_note` (BFS/DFS + excerpt).\n"
        "Do **not** run `read_vault.py` / `write_vault.py` via bash (those scripts "
        "are not mounted in the default CMA sandbox).\n"
        f"Pass `actor_id=\"{actor}\"` on every vault/search_note tool call unless "
        "the user explicitly names another Google email.\n"
    )


def compose_turn_prompt(
    prompt: str,
    *,
    skill_names: list[str] | None = None,
    mcp_servers: list[str] | None = None,
) -> str:
    """User prompt + skill bodies + vault MCP hint."""
    text = compose_prompt_with_skills(prompt, skill_names)
    hint = build_use_vault_prompt_hint(mcp_servers)
    if not hint:
        return text
    return f"{text.rstrip()}\n\n---\n{hint}"


def import_gateway_settings_from_agent_skills() -> dict[str, Any]:
    """Copy AgentCore managed-agent gateway / use-vault fields from sibling repos.

    Preference order: managed-agents-for-openai → agent-skills → ob-note.
    Sibling ``agentcore_websearch_*`` entries that name ``managed-agent`` are
    promoted into ``agentcore_managed_agent_gateway_*``.
    """
    import json

    updates: dict[str, Any] = {}
    candidates = [
        os.path.abspath(
            os.path.join(
                _APPLICATION_DIR,
                "..",
                "..",
                "managed-agents-for-openai",
                "application",
                "config.json",
            )
        ),
        os.path.abspath(
            os.path.join(
                _APPLICATION_DIR, "..", "..", "agent-skills", "application", "config.json"
            )
        ),
        os.path.abspath(
            os.path.join(
                _APPLICATION_DIR, "..", "..", "agentic-work", "application", "config.json"
            )
        ),
        os.path.abspath(
            os.path.join(_APPLICATION_DIR, "..", "..", "ob-note", "config.json")
        ),
        os.path.abspath(
            os.path.join(
                _APPLICATION_DIR, "..", "..", "ob-note", "MCP", "use-vault", "config.json"
            )
        ),
        os.path.abspath(
            os.path.join(
                _APPLICATION_DIR,
                "..",
                "..",
                "ob-note",
                "MCP",
                "search-note",
                "config.json",
            )
        ),
    ]
    keys = [
        "agentcore_managed_agent_gateway_name",
        "agentcore_managed_agent_gateway_region",
        "agentcore_managed_agent_gateway_id",
        "agentcore_managed_agent_gateway_url",
        "agentcore_managed_agent_gateway_arn",
        "agentcore_managed_agent_gateway_role",
        "agentcore_websearch_gateway_name",
        "agentcore_websearch_gateway_region",
        "agentcore_websearch_gateway_id",
        "agentcore_websearch_gateway_url",
        "agentcore_websearch_gateway_arn",
        "agentcore_websearch_gateway_role",
        "agentcore_use_vault_gateway_name",
        "agentcore_use_vault_gateway_region",
        "agentcore_use_vault_gateway_id",
        "agentcore_use_vault_gateway_url",
        "agentcore_use_vault_gateway_arn",
        "agentcore_use_vault_gateway_role",
        "use_vault_mcp_runtime_arn",
        "use_vault_mcp_url",
        "use_vault_mcp_region",
        "use_vault_actor_id",
        "search_note_mcp_runtime_arn",
        "search_note_mcp_url",
        "search_note_mcp_region",
        "agentcore_managed_agent_search_note_target_id",
        "s3_bucket",
        "accountId",
    ]
    for path in candidates:
        try:
            with open(path, encoding="utf-8") as f:
                src = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(src, dict):
            continue
        for key in keys:
            if key in updates and updates[key]:
                continue
            # ob-note use-vault package uses agent_runtime_arn / mcp_url aliases.
            if key == "use_vault_mcp_runtime_arn":
                # Only accept agent_runtime_arn from use-vault package paths.
                value = src.get(key)
                if not value and "use-vault" in path:
                    value = src.get("agent_runtime_arn")
            elif key == "use_vault_mcp_url":
                value = src.get(key)
                if not value and "use-vault" in path:
                    value = src.get("mcp_url")
            elif key == "search_note_mcp_runtime_arn":
                value = src.get(key)
                if not value and "search-note" in path:
                    value = src.get("agent_runtime_arn")
            elif key == "search_note_mcp_url":
                value = src.get(key)
                if not value and "search-note" in path:
                    value = src.get("mcp_url")
            elif key == "use_vault_actor_id":
                value = src.get(key) or DEFAULT_VAULT_ACTOR_ID
            else:
                value = src.get(key)
            if value:
                updates[key] = value

    # Promote legacy websearch keys when they already point at managed-agent.
    ws_name = (updates.get("agentcore_websearch_gateway_name") or "").strip()
    if ws_name == "managed-agent" or (
        updates.get("agentcore_websearch_gateway_id")
        and not updates.get("agentcore_managed_agent_gateway_id")
    ):
        for suffix in ("name", "region", "id", "url", "arn", "role"):
            src_key = f"agentcore_websearch_gateway_{suffix}"
            dst_key = f"agentcore_managed_agent_gateway_{suffix}"
            if updates.get(src_key) and not updates.get(dst_key):
                updates[dst_key] = updates[src_key]
        updates.setdefault("agentcore_managed_agent_gateway_name", "managed-agent")

    gateway_id = (
        updates.get("agentcore_managed_agent_gateway_id")
        or updates.get("agentcore_websearch_gateway_id")
        or updates.get("agentcore_use_vault_gateway_id")
        or ""
    ).strip()
    account = str(updates.get("accountId") or "").strip()
    gw_region = (
        updates.get("agentcore_managed_agent_gateway_region")
        or updates.get("agentcore_websearch_gateway_region")
        or updates.get("agentcore_use_vault_gateway_region")
        or "us-west-2"
    )
    if gateway_id and account:
        arn = f"arn:aws:bedrock-agentcore:{gw_region}:{account}:gateway/{gateway_id}"
        updates.setdefault("agentcore_managed_agent_gateway_arn", arn)
        updates.setdefault("agentcore_websearch_gateway_arn", arn)
        updates.setdefault("agentcore_use_vault_gateway_arn", arn)
        updates.setdefault("agentcore_managed_agent_gateway_name", "managed-agent")
        updates.setdefault("agentcore_managed_agent_gateway_id", gateway_id)
        updates.setdefault("agentcore_managed_agent_gateway_region", gw_region)
        for alias in ("websearch", "use_vault"):
            updates.setdefault(f"agentcore_{alias}_gateway_name", "managed-agent")
            updates.setdefault(f"agentcore_{alias}_gateway_id", gateway_id)
            updates.setdefault(f"agentcore_{alias}_gateway_region", gw_region)
            updates.setdefault(
                f"agentcore_{alias}_gateway_url",
                updates.get("agentcore_managed_agent_gateway_url")
                or updates.get("agentcore_websearch_gateway_url")
                or "",
            )
            role = (
                updates.get("agentcore_managed_agent_gateway_role")
                or updates.get("agentcore_websearch_gateway_role")
                or ""
            )
            if role:
                updates.setdefault(f"agentcore_{alias}_gateway_role", role)
    if "use_vault_actor_id" not in updates:
        updates["use_vault_actor_id"] = DEFAULT_VAULT_ACTOR_ID
    return updates
