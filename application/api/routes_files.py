"""Chat file upload, load, and view for the self-hosted tool runner."""

from __future__ import annotations

import logging
import mimetypes
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse

from application import workspace
from application.api.routes_auth import require_user_id

logger = logging.getLogger("routes_files")
router = APIRouter(prefix="/api/files", tags=["files"])

IMAGE_ALLOWED_EXTENSIONS = workspace.IMAGE_EXTENSIONS
TEXT_VIEWER_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".csv",
    ".json",
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".yml",
    ".yaml",
    ".xml",
    ".rst",
    ".html",
    ".htm",
}
INLINE_BINARY_EXTENSIONS = {".pdf", *IMAGE_ALLOWED_EXTENSIONS}
TEXT_VIEWER_MAX_BYTES = 2 * 1024 * 1024


async def _read_upload(file: UploadFile) -> tuple[str, bytes]:
    name = workspace.safe_filename(file.filename or "upload.bin")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty file")
    if len(data) > workspace.MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="File is too large")
    return name, data


@router.post("/upload")
async def upload_file(request: Request, file: UploadFile = File(...)):
    """Save a chat image under the user's workspace and return a view URL."""
    user_id = require_user_id(request)
    name, data = await _read_upload(file)
    ext = Path(name).suffix.lower()
    if ext not in IMAGE_ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported image type: {ext or '(none)'}",
        )
    try:
        saved = workspace.save_user_upload(user_id, name, data, unique=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    logger.info("Image upload user=%s file=%s", user_id, saved["file_name"])
    return {
        "ok": True,
        "file_name": saved["file_name"],
        "s3_key": f"uploads/{saved['file_name']}",
        "url": saved["url"],
        "content_type": saved["content_type"],
        "workspace_path": saved["workspace_path"],
    }


@router.post("/load")
async def load_file(request: Request, file: UploadFile = File(...)):
    """Save a Load-files attachment and return the tool-runner workspace path."""
    user_id = require_user_id(request)
    name, data = await _read_upload(file)
    try:
        saved = workspace.save_user_upload(user_id, name, data, unique=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    logger.info("File load user=%s file=%s", user_id, saved["file_name"])
    return {
        "ok": True,
        "file_name": saved["file_name"],
        "workspace_path": saved["workspace_path"],
        "content_type": saved["content_type"],
        "bytes": saved["bytes"],
    }


@router.get("/view/{filename:path}")
async def view_loaded_file(request: Request, filename: str):
    """Open a previously uploaded attachment."""
    user_id = require_user_id(request)
    path = workspace.resolve_user_upload(user_id, filename)
    if path is None:
        raise HTTPException(status_code=404, detail="File not found")

    safe_name = path.name
    ext = path.suffix.lower()
    content_type = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"

    if ext in TEXT_VIEWER_EXTENSIONS and path.stat().st_size <= TEXT_VIEWER_MAX_BYTES:
        text = path.read_text(encoding="utf-8", errors="replace")
        escaped = (
            text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        html = (
            "<!DOCTYPE html><html lang='ko'><head><meta charset='utf-8' />"
            f"<title>{safe_name}</title></head><body>"
            f"<pre>{escaped}</pre></body></html>"
        )
        return HTMLResponse(content=html)

    disposition = (
        "inline" if ext in INLINE_BINARY_EXTENSIONS | TEXT_VIEWER_EXTENSIONS else "attachment"
    )
    headers = {
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(safe_name)}"
    }
    return FileResponse(path, media_type=content_type, headers=headers)
