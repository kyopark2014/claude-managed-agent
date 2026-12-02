"""Config API for the agent-skills UI shell."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from pydantic import BaseModel

from application import utils
from application.api.routes_auth import get_optional_user_id, local_auth_bypass_enabled
from application.claude_agent import MODEL_MAP, DEFAULT_MODEL_NAME

logger = logging.getLogger("routes_config")
router = APIRouter(prefix="/api/config", tags=["config"])

MODELS = list(MODEL_MAP.keys())
DEFAULT_MODEL = DEFAULT_MODEL_NAME


class DefaultsPatch(BaseModel):
    default_skills: list[str] | None = None
    default_mcp_servers: list[str] | None = None
    default_guardrail_enabled: bool | None = None
    default_memory_enabled: bool | None = None
    default_llm_gateway_enabled: bool | None = None
    default_model: str | None = None


@router.get("")
def get_config(request: Request):
    cfg = utils.load_config()
    user_id = get_optional_user_id(request)
    skills = utils.load_capability_list("skills.list")
    mcp_servers = utils.load_capability_list("mcp.list")
    default_skills, default_mcp = utils.get_user_tool_defaults(user_id)
    flags = utils.get_user_task_feature_flags(user_id)
    preferred = utils.get_user_preferred_model(user_id) or cfg.get(
        "default_model", DEFAULT_MODEL
    )
    return {
        "projectName": cfg.get("projectName", "claude-managed-agent"),
        "google_client_id": cfg.get("google_client_id", ""),
        "local_auth_bypass": local_auth_bypass_enabled(request),
        "is_admin": True,
        "skills": skills,
        "mcp_servers": mcp_servers,
        "models": MODELS,
        "gateway_models": [],
        "default_model": preferred if preferred in MODELS else DEFAULT_MODEL,
        "default_gateway_model": DEFAULT_MODEL,
        "default_skills": default_skills,
        "default_mcp_servers": default_mcp,
        "default_guardrail_enabled": flags["guardrail_enabled"],
        "default_memory_enabled": flags["memory_enabled"],
        "default_llm_gateway_enabled": False,
        "llm_gateway_configured": False,
        "notion_connected": False,
        "notion_fresh": False,
        "claude_managed_agent_id": cfg.get("claude_managed_agent_id", ""),
        "claude_managed_environment_id": cfg.get("claude_managed_environment_id", ""),
        "region": cfg.get("region", "us-west-2"),
    }


@router.patch("")
def patch_config(body: DefaultsPatch, request: Request):
    user_id = get_optional_user_id(request)
    if body.default_skills is not None or body.default_mcp_servers is not None:
        skills = (
            utils.filter_to_available(
                body.default_skills, utils.load_capability_list("skills.list")
            )
            if body.default_skills is not None
            else None
        )
        mcp_servers = (
            utils.normalize_gateway_selection(
                body.default_mcp_servers, utils.load_capability_list("mcp.list")
            )
            if body.default_mcp_servers is not None
            else None
        )
        utils.save_user_tool_defaults(
            user_id,
            skills=skills,
            mcp_servers=mcp_servers,
        )
    utils.save_user_task_feature_flags(
        user_id,
        guardrail_enabled=body.default_guardrail_enabled,
        memory_enabled=body.default_memory_enabled,
        llm_gateway_enabled=body.default_llm_gateway_enabled,
        model_name=body.default_model,
    )
    return get_config(request)
