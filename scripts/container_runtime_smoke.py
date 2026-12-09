"""Smoke-test web and worker from one image against an explicitly isolated DB.

Linux Docker host networking is intentional: this runs in CI or a local Linux
acceptance environment. It is not the native Windows installation procedure.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

READINESS_PATH = "/ready/"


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


def docker(*args: str, timeout: int = 120) -> str:
    result = subprocess.run(
        ["docker", *args], check=False, capture_output=True, text=True, timeout=timeout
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
        return {"schema_version": 1, "image_id": image_id, "web_ready": True, "roles": roles}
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
