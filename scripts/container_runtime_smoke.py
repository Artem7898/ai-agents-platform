"""Smoke-test web and worker from one image against an explicitly isolated DB.

Linux Docker host networking is intentional: this runs in CI or a local Linux
acceptance environment. It is not the native Windows installation procedure.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

READINESS_PATH = "/ready/"


def native_import_report(image: str) -> dict:
    program = (
        "import json,grpc,boto3,google_crc32c,psycopg;"
        "from google.cloud import secretmanager;"
        "from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter;"
        "checksum=google_crc32c.Checksum();checksum.update(b'123456789');"
        "assert checksum.hexdigest()==b'e3069283';"
        "print(json.dumps({'grpc':grpc.__version__,'psycopg':psycopg.__version__,"
        "'psycopg_implementation':psycopg.pq.__impl__,"
        "'crc32c_implementation':google_crc32c.implementation,"
        "'gcp_secret_manager_import':True,'aws_sdk_import':True,'otlp_grpc_import':True}))"
    )
    return json.loads(docker("run", "--rm", image, "python", "-c", program))


def image_security_report(image: str) -> dict:
    name = f"agents-security-unconfigured-{uuid.uuid4().hex[:12]}"
    try:
        unconfigured = subprocess.run(
            ["docker", "run", "--rm", "--name", name, "--network", "none", image],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
    finally:
        subprocess.run(["docker", "rm", "--force", name], capture_output=True, timeout=30)
    if (
        unconfigured.returncode != 1
        or "Production requires a random SECRET_KEY" not in unconfigured.stderr
    ):
        raise RuntimeError("Unconfigured image did not fail closed with production settings")

    # The container imports the app under production settings with synthetic
    # configuration and no network. The separate workflow smoke uses PostgreSQL.
    environment = {
        **os.environ,
        "SECRET_KEY": secrets.token_urlsafe(48),
        "DATABASE_URL": "postgresql://agents@db.invalid/agents",
        "ALLOWED_HOSTS": '["agents.example.test"]',
    }
    program = (
        "import importlib.util,shutil;"
        "assert all(shutil.which(name) is None for name in ('uv','uvx','pip','pip3','pip3.12'));"
        "assert importlib.util.find_spec('pip') is None;"
        "assert importlib.util.find_spec('ensurepip') is None;"
        "import config.asgi;from django.conf import settings;"
        "assert settings.SETTINGS_MODULE=='config.settings.prod' and not settings.DEBUG;"
        "assert settings.SESSION_COOKIE_SECURE and settings.CSRF_COOKIE_SECURE;"
        "assert settings.SECURE_SSL_REDIRECT and settings.SECURE_PROXY_SSL_HEADER is None;"
        "from uvicorn.config import Config;"
        "assert Config('config.asgi:application').forwarded_allow_ips == ''"
    )
    docker(
        "run",
        "--rm",
        "--network",
        "none",
        "-e",
        "SECRET_KEY",
        "-e",
        "DATABASE_URL",
        "-e",
        "ALLOWED_HOSTS",
        image,
        "python",
        "-c",
        program,
        env=environment,
    )
    return {
        "unconfigured_startup_rejected": True,
        "production_settings_validated": True,
        "runtime_installers_absent": True,
    }


def request_json(port: int, path: str, *, token: str, data=None, key: str | None = None):
    headers = {"Authorization": "Token " + token}
    if key is not None:
        headers["Idempotency-Key"] = key
    body = json.dumps(data).encode() if data is not None else None
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = response.read(65537)
            if len(payload) > 65536:
                raise RuntimeError("Image smoke API response exceeded its bound")
            return response.status, json.loads(payload)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"Image workflow API returned status {error.code}") from None


def workflow_report(web_container: str, port: int) -> dict:
    # Credentials are generated only in the isolated smoke DB and retained in
    # memory. Never include this command's stdout in a log or published report.
    seed_program = (
        "import django;django.setup();"
        "import json,uuid;from django.contrib.auth import get_user_model;"
        "from rest_framework.authtoken.models import Token;"
        "from src.workflows.models import Workflow;"
        "user=get_user_model().objects.create_user(username='image-smoke-'+uuid.uuid4().hex);"
        "workflow=Workflow.objects.create(owner=user,name='Image condition smoke',version=1,"
        "nodes=[{'id':'check','kind':'condition','config':{'condition':"
        "{'path':'input.confirmed','op':'eq','value':True}}}],edges=[],output_node_id='check');"
        "token=Token.objects.create(user=user);"
        "print(json.dumps({'workflow_id':str(workflow.pk),'token':token.key}))"
    )
    seed_output = docker("exec", web_container, "python", "-c", seed_program)
    seed = json.loads(seed_output.splitlines()[-1])
    payload = {"workflow_id": seed["workflow_id"], "input_data": {"confirmed": True}}
    key = "image-smoke-" + uuid.uuid4().hex
    status, accepted = request_json(
        port, "/api/v2/runs/execute", token=seed["token"], data=payload, key=key
    )
    if status != 202:
        raise RuntimeError("Image API did not accept the condition workflow")
    _, replay = request_json(
        port, "/api/v2/runs/execute", token=seed["token"], data=payload, key=key
    )
    if replay["run_id"] != accepted["run_id"]:
        raise RuntimeError("Image API idempotency replay created a different run")
    run_id = str(uuid.UUID(accepted["run_id"]))
    deadline = time.monotonic() + 30
    while True:
        _, detail = request_json(port, f"/api/v2/runs/{run_id}", token=seed["token"])
        if detail["status"] == "completed":
            break
        if detail["status"] in {"failed", "cancelled", "waiting_human"}:
            raise RuntimeError("Image condition workflow did not complete successfully")
        if time.monotonic() >= deadline:
            raise RuntimeError("Image worker did not finish the queued condition workflow")
        time.sleep(0.25)
    if detail["output_data"] != {"result": True}:
        raise RuntimeError("Image workflow condition result is incorrect")
    _, events = request_json(port, f"/api/v2/runs/{run_id}/events", token=seed["token"])
    event_types = [event["type"] for event in events["events"]]
    if not {"node_enter", "node_exit", "status_changed"}.issubset(event_types):
        raise RuntimeError("Image workflow has incomplete lifecycle events")
    proof_program = (
        "import django;django.setup();import json;"
        "from src.runs.models import WorkflowRun,OutboxMessage;"
        f"run=WorkflowRun.objects.get(pk={run_id!r});"
        "print(json.dumps({'run_count':WorkflowRun.objects.filter(workflow=run.workflow).count(),"
        "'command_count':OutboxMessage.objects.filter(payload__run_id=str(run.pk)).count(),"
        "'completed_commands':OutboxMessage.objects.filter(payload__run_id=str(run.pk),status='completed').count()}))"
    )
    # Completion is checkpointed before the outbox acknowledgement, so allow
    # the actual worker to finish that final transaction before counting.
    while True:
        proof_output = docker("exec", web_container, "python", "-c", proof_program)
        proof = json.loads(proof_output.splitlines()[-1])
        if proof == {"run_count": 1, "command_count": 1, "completed_commands": 1}:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("Image workflow did not retain exactly one completed outbox command")
        time.sleep(0.25)
    return {
        "run_id": run_id,
        "status": "completed",
        "condition_result": True,
        "idempotent_api_replay": True,
        "event_types": event_types,
        **proof,
        "llm_or_external_delivery": False,
    }


def validate_database_url(value: str) -> None:
    parts = urllib.parse.urlsplit(value)
    database = urllib.parse.unquote(parts.path.lstrip("/"))
    if (
        parts.scheme not in {"postgres", "postgresql"}
        or parts.hostname not in {"localhost", "127.0.0.1", "::1"}
        or not database.startswith(("image_smoke", "audit_", "security_", "test_"))
    ):
        raise ValueError(
            "Use a loopback PostgreSQL URL naming an isolated smoke/audit/test database"
        )


def docker(*args: str, timeout: int = 120, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        ["docker", *args], check=False, capture_output=True, text=True, timeout=timeout, env=env
    )
    if result.returncode:
        # Docker/application diagnostics can contain credentials; do not publish them in CI artifacts.
        raise RuntimeError(f"Docker command failed with status {result.returncode}")
    return result.stdout.strip()


def runtime_program(role: str, port: int) -> str:
    argv = (
        ["uvicorn", "config.asgi:application", "--host", "127.0.0.1", "--port", str(port)]
        if role == "web"
        else ["manage.py", "runworker", "--poll-interval", "0.1"]
    )
    start = (
        "runpy.run_module('uvicorn',run_name='__main__')"
        if role == "web"
        else "runpy.run_path('manage.py',run_name='__main__')"
    )
    return (
        "import django,rest_framework,json,os,platform,runpy,sys;"
        "assert django.VERSION[:2]==(5,2) and django.VERSION[2]>=20;"
        "assert tuple(map(int,rest_framework.VERSION.split('.')))>=(3,18,2);"
        f"data={{'role':{role!r},'pid':os.getpid(),'django':django.get_version(),"
        "'djangorestframework':rest_framework.VERSION,'python':platform.python_version()};"
        "open('/tmp/runtime-version.json','w').write(json.dumps(data));"
        f"sys.argv={argv!r};{start}"
    )


def smoke(image: str, port: int) -> dict:
    validate_database_url(os.environ.get("DATABASE_URL", ""))
    if os.environ.get("DJANGO_SETTINGS_MODULE") != "config.settings.dev_postgres":
        raise ValueError("This isolated smoke test requires config.settings.dev_postgres")
    with socket.socket() as listener_probe:
        listener_probe.bind(("127.0.0.1", port))
    image_id = docker("image", "inspect", image, "--format", "{{.Id}}")
    image_security = image_security_report(image)
    native_imports = native_import_report(image)
    env_args = ["-e", "DATABASE_URL", "-e", "DJANGO_SETTINGS_MODULE"]
    docker(
        "run",
        "--rm",
        "--network",
        "host",
        *env_args,
        image,
        "python",
        "manage.py",
        "migrate",
        "--noinput",
    )
    containers: dict[str, str] = {}
    try:
        for role in ("web", "worker"):
            name = f"agents-security-{role}-{uuid.uuid4().hex[:12]}"
            # Save the name before creation so cleanup also covers a partial start.
            containers[role] = name
            docker(
                "run",
                "--detach",
                "--name",
                name,
                "--network",
                "host",
                *env_args,
                image,
                "python",
                "-c",
                runtime_program(role, port),
            )
        deadline = time.monotonic() + 45
        while True:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}{READINESS_PATH}", timeout=2
                ) as response:
                    payload = response.read(4097)
                    if (
                        response.status == 200
                        and len(payload) <= 4096
                        and json.loads(payload) == {"status": "ready", "database": True}
                    ):
                        break
            except (OSError, urllib.error.URLError, ValueError):
                pass
            if time.monotonic() >= deadline:
                raise RuntimeError("Image web process did not become ready")
            time.sleep(0.25)
        while "outbox_worker_started" not in docker("logs", containers["worker"]):
            if time.monotonic() >= deadline:
                raise RuntimeError("Image worker process did not start")
            time.sleep(0.25)
        workflow = workflow_report(containers["web"], port)
        roles = []
        for role, container in containers.items():
            actual_image = docker("inspect", container, "--format", "{{.Image}}")
            running = docker("inspect", container, "--format", "{{.State.Running}}")
            if actual_image != image_id or running != "true":
                raise RuntimeError("Web/worker must remain running from the same immutable image")
            versions = json.loads(docker("exec", container, "cat", "/tmp/runtime-version.json"))
            if versions["pid"] != 1 or versions["role"] != role:
                raise RuntimeError(
                    "Version report must be produced by the actual application process"
                )
            roles.append({**versions, "image_id": actual_image})
        return {
            "schema_version": 1,
            "image_id": image_id,
            "web_ready": True,
            "roles": roles,
            "native_imports": native_imports,
            "image_security": image_security,
            "workflow": workflow,
        }
    finally:
        for container in containers.values():
            subprocess.run(["docker", "rm", "--force", container], capture_output=True, timeout=30)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--port", type=int, default=18090)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("port must be between 1024 and 65535")
    report = smoke(args.image, args.port)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
