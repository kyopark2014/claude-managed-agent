"""Self-hosted Claude Managed Agents tool runner lifecycle."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import shutil
import stat
import subprocess
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials
from botocore.exceptions import ClientError

from application import utils
from application import workspace

logger = logging.getLogger("tool_runner")

BUNDLE_URL = (
    "https://docs.aws.amazon.com/bedrock/latest/userguide/samples/"
    "claude-managed-agents-tool-runner.zip"
)
BUNDLE_DIR = Path(
    os.environ.get("CMA_TOOL_RUNNER_BUNDLE")
    or os.path.join(utils.workingDir, "tool-runner")
)
DOCKER_IMAGE = os.environ.get("CMA_TOOL_RUNNER_IMAGE", "cma-tool-runner-local")
RUNNER_ROLE_NAME = "CmaSelfHostedToolRunnerRole-cmaui"
CONNECT_WAIT_SECONDS = 8


class ToolRunnerError(RuntimeError):
    """Raised when the self-hosted tool runner cannot be prepared or started."""


def is_self_hosted_environment(environment_id: str | None) -> bool:
    return bool(environment_id) and str(environment_id).rstrip("/").endswith(
        "/anthropic-self-hosted"
    )


def _config() -> dict[str, Any]:
    return utils.load_config()


def _region() -> str:
    return (_config().get("region") or os.environ.get("AWS_REGION") or "us-west-2").strip()


def _account_id() -> str:
    cfg = _config()
    account = str(cfg.get("accountId") or "").strip()
    if account:
        return account
    return str(boto3.client("sts", region_name=_region()).get_caller_identity()["Account"])


def docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        subprocess.run(
            ["docker", "info"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def planned_mode() -> str:
    forced = (os.environ.get("CMA_TOOL_RUNNER_MODE") or "auto").strip().lower()
    if forced in {"docker", "host"}:
        return forced
    return "docker" if docker_available() else "host"


def runner_paths(*, host_workspace: Path) -> dict[str, str]:
    mode = planned_mode()
    if mode == "docker":
        return {
            "mode": mode,
            "working_directory": workspace.RUNNER_WORKSPACE,
            "uploads": workspace.RUNNER_UPLOADS,
            "host_workspace": str(host_workspace),
        }
    uploads = host_workspace / "uploads"
    return {
        "mode": mode,
        "working_directory": str(host_workspace),
        "uploads": str(uploads),
        "host_workspace": str(host_workspace),
    }


def _bundle_bin(name: str) -> Path:
    return BUNDLE_DIR / "bin" / name


def ensure_bundle() -> Path:
    marker = BUNDLE_DIR / "bin" / "BUILD-INFO"
    macos = _bundle_bin("cma-tool-runner-macos")
    linux_arm = _bundle_bin("cma-tool-runner-linux-arm64")
    if marker.is_file() and (macos.is_file() or linux_arm.is_file()):
        return BUNDLE_DIR

    logger.info("Downloading tool runner bundle from %s", BUNDLE_URL)
    BUNDLE_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = BUNDLE_DIR.parent / "claude-managed-agents-tool-runner.zip"
    try:
        with urlopen(BUNDLE_URL, timeout=120) as response:
            zip_path.write_bytes(response.read())
    except (HTTPError, URLError, TimeoutError) as exc:
        raise ToolRunnerError(f"Failed to download tool runner bundle: {exc}") from exc

    extract_root = BUNDLE_DIR.parent / ".tool-runner-extract"
    if extract_root.exists():
        shutil.rmtree(extract_root)
    extract_root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(extract_root)

    source = extract_root
    nested = extract_root / "tool-runner"
    if nested.is_dir():
        source = nested
    elif not (extract_root / "bin").is_dir():
        children = [p for p in extract_root.iterdir() if p.is_dir()]
        if len(children) == 1 and (children[0] / "bin").is_dir():
            source = children[0]

    if BUNDLE_DIR.exists():
        shutil.rmtree(BUNDLE_DIR)
    shutil.move(str(source), str(BUNDLE_DIR))
    shutil.rmtree(extract_root, ignore_errors=True)
    zip_path.unlink(missing_ok=True)

    for binary in (BUNDLE_DIR / "bin").glob("cma-tool-runner-*"):
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    _verify_macos_binary()
    return BUNDLE_DIR


def _verify_macos_binary() -> None:
    binary = _bundle_bin("cma-tool-runner-macos")
    info = BUNDLE_DIR / "bin" / "BUILD-INFO"
    if not binary.is_file() or not info.is_file():
        return
    expected = ""
    for line in info.read_text(encoding="utf-8", errors="replace").splitlines():
        if "cma-tool-runner-macos" in line:
            parts = line.split()
            for part in parts:
                if len(part) == 64 and all(c in "0123456789abcdef" for c in part.lower()):
                    expected = part.lower()
                    break
    if not expected:
        return
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    if digest != expected:
        raise ToolRunnerError("cma-tool-runner-macos checksum does not match BUILD-INFO")
    if platform.system() == "Darwin":
        subprocess.run(
            ["xattr", "-d", "com.apple.quarantine", str(binary)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def _docker_platform() -> str:
    machine = platform.machine().lower()
    if machine in {"arm64", "aarch64"}:
        return "linux/arm64"
    return "linux/amd64"


def _linux_binary_name() -> str:
    return (
        "cma-tool-runner-linux-arm64"
        if _docker_platform() == "linux/arm64"
        else "cma-tool-runner-linux-x86_64"
    )


def ensure_docker_image() -> str:
    ensure_bundle()
    inspect = subprocess.run(
        ["docker", "image", "inspect", DOCKER_IMAGE],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if inspect.returncode == 0:
        return DOCKER_IMAGE

    build_dir = BUNDLE_DIR.parent / ".tool-runner-build"
    if build_dir.exists():
        shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True, exist_ok=True)

    dockerfile_src = BUNDLE_DIR / "image" / "Dockerfile"
    if not dockerfile_src.is_file():
        raise ToolRunnerError(f"Tool runner Dockerfile missing: {dockerfile_src}")
    dockerfile_text = dockerfile_src.read_text(encoding="utf-8")
    if _docker_platform() == "linux/amd64":
        dockerfile_text = dockerfile_text.replace(
            "--platform=linux/arm64", "--platform=linux/amd64"
        )
    (build_dir / "Dockerfile").write_text(dockerfile_text, encoding="utf-8")

    for name in ("LICENSE", "NOTICE", "THIRD-PARTY-NOTICES"):
        src = BUNDLE_DIR / name
        if src.is_file():
            shutil.copy2(src, build_dir / name)

    binary = _bundle_bin(_linux_binary_name())
    if not binary.is_file():
        raise ToolRunnerError(f"Tool runner binary missing: {binary}")
    dest_bin = build_dir / "cma-tool-runner"
    shutil.copy2(binary, dest_bin)
    dest_bin.chmod(0o755)
    (build_dir / "workspace").mkdir(exist_ok=True)

    logger.info("Building tool runner image %s (%s)", DOCKER_IMAGE, _docker_platform())
    subprocess.run(
        [
            "docker",
            "build",
            "--pull",
            "--platform",
            _docker_platform(),
            "-t",
            DOCKER_IMAGE,
            str(build_dir),
        ],
        check=True,
    )
    return DOCKER_IMAGE


def host_binary() -> Path:
    ensure_bundle()
    system = platform.system()
    machine = platform.machine().lower()
    if system == "Darwin":
        path = _bundle_bin("cma-tool-runner-macos")
    elif machine in {"arm64", "aarch64"}:
        path = _bundle_bin("cma-tool-runner-linux-arm64")
    else:
        path = _bundle_bin("cma-tool-runner-linux-x86_64")
    if not path.is_file():
        raise ToolRunnerError(f"Tool runner binary missing: {path}")
    return path


def ensure_connection_role() -> str:
    cfg = _config()
    existing = (cfg.get("claude_managed_tool_runner_role_arn") or "").strip()
    if existing:
        return existing

    region = _region()
    account = _account_id()
    iam = boto3.client("iam", region_name=region)
    role_arn = f"arn:aws:iam::{account}:role/{RUNNER_ROLE_NAME}"
    trust = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"AWS": f"arn:aws:iam::{account}:root"},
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
                    f"arn:aws:bedrock:{region}:{account}:project/*/anthropic-session/*"
                ),
            }
        ],
    }
    try:
        iam.get_role(RoleName=RUNNER_ROLE_NAME)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "NoSuchEntity":
            raise ToolRunnerError(f"Cannot read tool runner role: {exc}") from exc
        try:
            created = iam.create_role(
                RoleName=RUNNER_ROLE_NAME,
                AssumeRolePolicyDocument=json.dumps(trust),
                Description="Self-hosted Claude Managed Agents tool runner connection role",
            )
            role_arn = created["Role"]["Arn"]
        except ClientError as create_exc:
            raise ToolRunnerError(
                "Cannot create the self-hosted tool runner role. "
                "Re-run python installer.py with IAM permissions."
            ) from create_exc

    iam.put_role_policy(
        RoleName=RUNNER_ROLE_NAME,
        PolicyName="cma-self-hosted-connect",
        PolicyDocument=json.dumps(policy),
    )
    cfg["claude_managed_tool_runner_role_arn"] = role_arn
    utils.save_config(cfg)
    return role_arn


def assume_connection_credentials(role_arn: str, region: str) -> dict[str, str]:
    sts = boto3.client("sts", region_name=region)
    last_error: Exception | None = None
    for attempt in range(6):
        try:
            out = sts.assume_role(
                RoleArn=role_arn,
                RoleSessionName="cma-tool-runner",
                DurationSeconds=3600,
            )
            creds = out["Credentials"]
            return {
                "AWS_ACCESS_KEY_ID": creds["AccessKeyId"],
                "AWS_SECRET_ACCESS_KEY": creds["SecretAccessKey"],
                "AWS_SESSION_TOKEN": creds["SessionToken"],
                "AWS_REGION": region,
                "AWS_DEFAULT_REGION": region,
            }
        except ClientError as exc:
            last_error = exc
            time.sleep(2 + attempt)
    raise ToolRunnerError(f"Cannot assume tool runner role {role_arn}: {last_error}")


def create_session_attachment(
    *,
    session_id: str,
    region: str,
    api_role_arn: str,
    workspace_directory: str,
) -> dict[str, Any]:
    from application.claude_agent import assume_role_credentials

    assumed = assume_role_credentials(api_role_arn, region)
    credentials = Credentials(
        assumed["aws_access_key"],
        assumed["aws_secret_key"],
        assumed["aws_session_token"],
    )
    url = (
        f"https://bedrock.{region}.amazonaws.com/anthropic/v1/"
        f"sessions/{session_id}/bedrock/attachment"
    )
    body = json.dumps({"workspace_directory": workspace_directory})
    headers = {
        "Content-Type": "application/json",
        "anthropic-version": "2023-06-01",
        "anthropic-beta": "managed-agents-2026-04-01",
    }
    request = AWSRequest(method="POST", url=url, data=body, headers=headers)
    SigV4Auth(credentials, "bedrock", region).add_auth(request)
    prepared = request.prepare()
    http_request = Request(
        prepared.url,
        data=body.encode("utf-8"),
        headers=dict(prepared.headers),
        method="POST",
    )
    try:
        with urlopen(http_request, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise ToolRunnerError(
            f"Session attachment failed ({exc.code}): {detail}"
        ) from exc
    except URLError as exc:
        raise ToolRunnerError(f"Session attachment failed: {exc}") from exc

    if not payload.get("attachment_token"):
        raise ToolRunnerError("Session attachment response has no attachment_token")
    return payload


class RunningToolRunner:
    def __init__(self, *, process: subprocess.Popen[bytes], mode: str, name: str):
        self.process = process
        self.mode = mode
        self.name = name

    def stop(self) -> None:
        if self.mode == "docker":
            subprocess.run(
                ["docker", "rm", "-f", self.name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.process.kill()


def start_tool_runner(
    *,
    activation: dict[str, Any],
    host_workspace: Path,
    connection_env: dict[str, str],
    log_path: Path,
) -> RunningToolRunner:
    host_workspace.mkdir(parents=True, exist_ok=True)
    (host_workspace / "uploads").mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(log_path, "ab")
    activation_bytes = json.dumps(activation).encode("utf-8")
    mode = planned_mode()
    env = os.environ.copy()
    # The runner should sign with the connection role only.
    for key in list(env):
        if key.startswith("AWS_"):
            env.pop(key, None)
    env.update(connection_env)

    if mode == "docker":
        if not docker_available():
            raise ToolRunnerError("Docker is required for CMA_TOOL_RUNNER_MODE=docker")
        ensure_docker_image()
        name = f"cma-runner-{activation.get('session_id', 'session')}"[:60]
        subprocess.run(
            ["docker", "rm", "-f", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        command = [
            "docker",
            "run",
            "-i",
            "--rm",
            "--name",
            name,
            "-v",
            f"{host_workspace}:/mnt/workspace",
            "-e",
            "AWS_ACCESS_KEY_ID",
            "-e",
            "AWS_SECRET_ACCESS_KEY",
            "-e",
            "AWS_SESSION_TOKEN",
            "-e",
            "AWS_REGION",
            "-e",
            "AWS_DEFAULT_REGION",
            "--entrypoint",
            "/opt/cma/bin/cma-tool-runner",
            DOCKER_IMAGE,
            "self-hosted",
        ]
    else:
        logger.warning(
            "Starting the tool runner on the host. Model commands can read files "
            "available to this user. Prefer Docker when it is available."
        )
        name = "host-tool-runner"
        command = [str(host_binary()), "self-hosted"]

    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        env=env,
    )
    assert process.stdin is not None
    process.stdin.write(activation_bytes)
    process.stdin.close()

    deadline = time.time() + CONNECT_WAIT_SECONDS
    while time.time() < deadline:
        if process.poll() is not None:
            log_file.close()
            tail = ""
            try:
                tail = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
            except OSError:
                pass
            raise ToolRunnerError(
                "Tool runner exited before the session started. "
                f"Log: {log_path}\n{tail}"
            )
        time.sleep(0.4)

    logger.info("Tool runner started mode=%s name=%s log=%s", mode, name, log_path)
    return RunningToolRunner(process=process, mode=mode, name=name)


def prepare_for_session() -> dict[str, str]:
    """Ensure bundle, image/binary, and connection role exist."""
    mode = planned_mode()
    ensure_bundle()
    if mode == "docker":
        ensure_docker_image()
    else:
        host_binary()
    role_arn = ensure_connection_role()
    return {"mode": mode, "role_arn": role_arn}
