#!/usr/bin/env python3
"""Prepare and run an isolated local ticket-triage meeting."""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import subprocess
import time
import uuid
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

TRIAGE = Path(__file__).resolve().parent
ROOT = TRIAGE.parent.parent
STATE = TRIAGE / "meetings"
CHECKOUT = hashlib.sha256(os.fsencode(ROOT)).hexdigest()[:12]
IMAGE = f"ai-agents-platform-triage-meeting:{CHECKOUT}"
POSTGRES_IMAGE = "postgres:16-bookworm"
OLLAMA_IMAGE = "ollama/ollama:0.6.5"
MODEL_VOLUME = "agents-triage-meeting-models"
MODEL = "qwen2.5:3b"
BASE_URL = "http://ollama.meeting.internal:11434/v1"
OPERATOR = "demo-operator"
SCENARIO = "/meeting/reports/scenario.json"
LOCAL_HTTP = build_opener(ProxyHandler({}))

CREATE_OPERATOR = """
import sys
import django
django.setup()
from django.contrib.auth import get_user_model
from django.db import transaction

username, password = sys.argv[1], sys.stdin.read().strip()
with transaction.atomic():
    user, created = get_user_model().objects.get_or_create(username=username)
    if created:
        user.set_password(password)
        user.save(update_fields=["password"])
    elif not user.is_active or not user.check_password(password):
        raise SystemExit("The existing operator does not match this meeting. No password was changed.")
"""

CHECK_SCENARIO = """
import sys
import django
django.setup()
from src.triage.management.commands.triage_demo import ollama_identity
from src.triage.scenario import load_demo_scenario
from django.contrib.auth import get_user_model

path, operator = sys.argv[1:]
user = get_user_model().objects.get(username=operator, is_active=True)
scenario, _ = load_demo_scenario(path, user)
if scenario.get("mocked") or scenario.get("schema_version") != 2:
    raise SystemExit("Expected a real Ollama V2 meeting scenario.")
probe = scenario["probe"]
identity = ollama_identity(scenario["base_url"], scenario["model"], timeout=5)
if (
    identity["model_metadata"]["digest"] != probe["model_metadata"]["digest"]
    or identity["ollama_version"] != probe["ollama_version"]
):
    raise SystemExit("Ollama version or model digest has changed. Start a new meeting.")
"""


class MeetingError(RuntimeError):
    pass


def docker(*args, timeout=90, capture=False, check=True, stdin=None, env=None):
    return subprocess.run(
        ["docker", *args],
        cwd=ROOT,
        timeout=timeout,
        check=check,
        text=True,
        input=stdin,
        capture_output=capture,
        env=env,
    )


@contextlib.contextmanager
def lock(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / ".lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise MeetingError("Another command is already working in this directory.") from exc
        yield


def write_private(path, text):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        output.write(text)


def require_local_images():
    if docker(
        "image", "inspect", IMAGE, POSTGRES_IMAGE, OLLAMA_IMAGE, capture=True, check=False
    ).returncode:
        raise MeetingError("Local images are missing. Run the prepare command while online.")
    if docker("volume", "inspect", MODEL_VOLUME, capture=True, check=False).returncode:
        raise MeetingError("The local model volume is missing. Run prepare while online.")


def warm_model():
    # Only this explicit preparation command can allow registry access. The
    # meeting service mounts the installed models read-only on its own network.
    docker("volume", "create", MODEL_VOLUME, capture=True)
    name = f"agents-triage-model-prep-{uuid.uuid4().hex[:12]}"
    options = [
        "--mount",
        f"type=volume,source={MODEL_VOLUME},target=/root/.ollama/models",
    ]
    for name_in_env in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
    ):
        if name_in_env in os.environ:
            options.extend(["-e", name_in_env])
    ca_bundle = os.environ.get("SSL_CERT_FILE") or os.environ.get("CODEX_PROXY_CERT")
    if ca_bundle and Path(ca_bundle).is_file():
        options.extend(
            [
                "--mount",
                f"type=bind,source={ca_bundle},target=/tmp/triage-ca.pem,readonly",
                "-e",
                "SSL_CERT_FILE=/tmp/triage-ca.pem",
            ]
        )
    try:
        docker("run", "-d", "--pull", "never", "--name", name, *options, OLLAMA_IMAGE, capture=True)
        deadline = time.monotonic() + 60
        while docker(
            "exec", name, "ollama", "list", capture=True, check=False, timeout=5
        ).returncode:
            if time.monotonic() >= deadline:
                raise MeetingError("Ollama did not become ready during preparation.")
            time.sleep(1)
        shown = docker("exec", name, "ollama", "show", MODEL, capture=True, check=False)
        if shown.returncode:
            try:
                docker("exec", name, "ollama", "pull", MODEL, timeout=1800)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                raise MeetingError(f"Could not preload {MODEL} from the Ollama registry.") from exc
        docker("exec", name, "ollama", "show", MODEL, capture=True)
    finally:
        docker("rm", "--force", name, capture=True, check=False)


def prepare():
    with lock(STATE):
        print("Preparing PostgreSQL and Ollama images", flush=True)
        docker("pull", POSTGRES_IMAGE, timeout=900)
        docker("pull", OLLAMA_IMAGE, timeout=900)
        print("Building the application and browser console", flush=True)
        options = []
        ca_bundle = os.environ.get("SSL_CERT_FILE") or os.environ.get("CODEX_PROXY_CERT")
        if ca_bundle and Path(ca_bundle).is_file():
            options = ["--secret", f"id=proxy_ca,src={ca_bundle}"]
        docker("build", *options, "--tag", IMAGE, ".", timeout=1800)
        print(f"Preloading {MODEL}", flush=True)
        warm_model()
    print("Local images and model ready for offline start.")


class Meeting:
    def __init__(self, name):
        self.directory = STATE / name
        self.env_file = self.directory / "meeting.env"
        self.password_file = self.directory / "operator-password"
        self.project = f"agents-triage-{CHECKOUT}-{name}"
        self.id = str(uuid.uuid5(uuid.NAMESPACE_URL, self.project))

    def compose(self, *args, **kwargs):
        # Explicit file and project prevent a shell's Compose project selection
        # or exported interpolation variables from redirecting meeting commands.
        env = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith(("COMPOSE_", "TRIAGE_"))
        }
        return docker(
            "compose",
            "--env-file",
            str(self.env_file),
            "-p",
            self.project,
            "-f",
            str(TRIAGE / "meeting.compose.yaml"),
            *args,
            env=env,
            **kwargs,
        )

    def credentials(self):
        if self.env_file.exists() or self.password_file.exists():
            if not self.env_file.is_file() or not self.password_file.is_file():
                raise MeetingError(
                    "Meeting credentials are incomplete. Restore the original files."
                )
            return
        write_private(self.password_file, secrets.token_urlsafe(24) + "\n")
        write_private(
            self.env_file,
            f"TRIAGE_MEETING_IMAGE={IMAGE}\n"
            f"TRIAGE_DB_PASSWORD={secrets.token_urlsafe(32)}\n"
            f"TRIAGE_SECRET_KEY={secrets.token_urlsafe(48)}\n"
            f"TRIAGE_SINK_TOKEN={secrets.token_urlsafe(32)}\n",
        )

    def up(self, *services):
        self.compose(
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            "90",
            "--no-build",
            "--pull",
            "never",
            *services,
            timeout=120,
        )

    def model_ready(self):
        return (
            self.compose(
                "exec",
                "-T",
                "ollama",
                "ollama",
                "show",
                MODEL,
                capture=True,
                check=False,
                timeout=10,
            ).returncode
            == 0
        )

    def require_started(self):
        if not self.env_file.is_file():
            raise MeetingError("Unknown meeting. Start it before using this command.")

    def start(self):
        require_local_images()
        self.credentials()
        print("Starting isolated PostgreSQL and Ollama", flush=True)
        self.up("postgres", "ollama")
        print("PostgreSQL ready", flush=True)
        if not self.model_ready():
            raise MeetingError(
                f"Ollama is running but {MODEL} is missing. Run prepare while online."
            )
        print(f"Ollama ready: {MODEL} is preloaded", flush=True)
        runner = ("run", "--rm", "--no-deps", "--pull", "never", "-T")
        self.compose(
            *runner,
            "--user",
            "0",
            "web",
            "install",
            "-d",
            "-m",
            "0700",
            "-o",
            "app",
            "-g",
            "app",
            "/meeting/reports",
        )
        self.compose(*runner, "web", "python", "manage.py", "migrate", "--noinput", timeout=180)
        self.up("web")
        web = ("exec", "-T", "web")
        self.compose(
            *web,
            "python",
            "-c",
            CREATE_OPERATOR,
            OPERATOR,
            stdin=self.password_file.read_text(encoding="utf-8"),
        )
        if self.compose(*web, "test", "-r", SCENARIO, capture=True, check=False).returncode:
            output = f"/meeting/reports/seed-{uuid.uuid4().hex}"
            print("Checking structured output with the real local model", flush=True)
            self.compose(
                *web,
                "python",
                "manage.py",
                "triage_demo",
                "seed",
                "--operator",
                OPERATOR,
                "--base-url",
                BASE_URL,
                "--model",
                MODEL,
                "--schema-version",
                "2",
                "--timeout",
                "300",
                "--output",
                output,
                timeout=650,
            )
            self.compose(*web, "ln", f"{output}/scenario.json", SCENARIO)
        self.compose(*web, "python", "-c", CHECK_SCENARIO, SCENARIO, OPERATOR)
        self.compose(
            *web,
            "python",
            "manage.py",
            "load_triage_demo",
            "--operator",
            OPERATOR,
            "--scenario",
            SCENARIO,
            "--meeting-id",
            self.id,
        )
        self.up("worker")
        self.status()
        print(f"Operator: {OPERATOR}")
        print(f"Read the local password from {self.password_file}")
        print(f"Meeting UUID: {self.id}")

    def readiness_url(self):
        port = self.compose("port", "web", "8000", capture=True, check=False).stdout.strip()
        if re.fullmatch(r"127\.0\.0\.1:[0-9]+", port):
            return f"http://{port}"
        return None

    def status(self):
        self.require_started()
        result = self.compose("ps", "--all", "--format", "json", capture=True)
        output = result.stdout.strip()
        containers = (
            json.loads(output)
            if output.startswith("[")
            else [json.loads(line) for line in output.splitlines()]
        )
        healthy = {
            row["Service"]
            for row in containers
            if row["State"] == "running" and row["Health"] == "healthy"
        }
        database = "postgres" in healthy
        ollama = "ollama" in healthy and self.model_ready()
        worker = "worker" in healthy
        web_url = self.readiness_url()
        web = False
        if "web" in healthy and web_url:
            try:
                with LOCAL_HTTP.open(web_url + "/ready/", timeout=5) as response:
                    readiness = json.loads(response.read(4096))
                web = readiness == {"status": "ready", "database": True}
            except (OSError, ValueError):
                pass
        scenario = (
            web
            and ollama
            and self.compose(
                "exec",
                "-T",
                "web",
                "python",
                "-c",
                CHECK_SCENARIO,
                SCENARIO,
                OPERATOR,
                capture=True,
                check=False,
                timeout=25,
            ).returncode
            == 0
        )
        checks = {
            "PostgreSQL": database,
            f"Ollama ({MODEL})": ollama,
            "Web (loopback HTTP)": web,
            "Worker (process and database)": worker,
            "Probed V2 scenario": scenario,
        }
        for component, ready in checks.items():
            print(f"{component}: {'ready' if ready else 'unavailable'}")
        if web:
            print(f"Triage console: {web_url}/console/triage/")
        if not all(checks.values()):
            raise MeetingError("The isolated meeting is not fully ready.")

    def results(self, output_format):
        self.require_started()
        self.compose(
            "exec",
            "-T",
            "web",
            "python",
            "manage.py",
            "triage_demo_results",
            self.id,
            "--format",
            output_format,
        )

    def stop(self):
        self.require_started()
        self.compose("stop")
        print("Meeting stopped. Database, credentials and model files retained.")


def meeting_name(value):
    if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", value) is None:
        raise argparse.ArgumentTypeError("Use 1–32 lowercase letters, digits and hyphens.")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="action", required=True)
    subcommands.add_parser("prepare", help="Build images and preload the model online once.")
    for action in ("start", "status", "results", "stop"):
        command = subcommands.add_parser(action)
        command.add_argument("meeting", type=meeting_name)
        if action == "results":
            command.add_argument("--format", choices=("table", "json"), default="table")
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            prepare()
        else:
            meeting = Meeting(args.meeting)
            if args.action != "start":
                meeting.require_started()
            with lock(meeting.directory):
                if args.action == "start":
                    meeting.start()
                elif args.action == "status":
                    meeting.status()
                elif args.action == "results":
                    meeting.results(args.format)
                else:
                    meeting.stop()
    except MeetingError as error:
        parser.exit(1, f"{error}\n")
    except subprocess.CalledProcessError:
        parser.exit(1, "Docker or a meeting command failed. See the preceding diagnostic.\n")
    except subprocess.TimeoutExpired:
        parser.exit(1, "A meeting command exceeded its time limit.\n")
    except FileNotFoundError:
        parser.exit(1, "A required executable or meeting file could not be found.\n")


if __name__ == "__main__":
    main()
