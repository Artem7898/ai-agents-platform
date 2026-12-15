"""Install the wheel and locked runtime dependencies outside the checkout."""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> None:
    project = Path(__file__).resolve().parents[1]
    wheels = sorted((project / "dist").glob("*.whl"), key=lambda path: path.stat().st_mtime)
    if not wheels:
        raise SystemExit("Build a wheel first: uv build --wheel")
    wheel = wheels[-1]
    with tempfile.TemporaryDirectory(prefix="agents-wheel-") as directory:
        root = Path(directory)
        requirements = subprocess.check_output(
            [
                "uv",
                "export",
                "--frozen",
                "--no-dev",
                "--no-emit-project",
                "--format",
                "requirements-txt",
            ],
            cwd=project,
        )
        locked = root / "requirements.txt"
        locked.write_bytes(requirements)
        environment = root / "venv"
        subprocess.run(["uv", "venv", str(environment), "--python", sys.executable], check=True)
        python = environment / "bin" / "python"
        subprocess.run(["uv", "pip", "sync", "--python", str(python), str(locked)], check=True)
        subprocess.run(
            ["uv", "pip", "install", "--python", str(python), "--no-deps", str(wheel)],
            check=True,
        )
        # The base wheel must import without optional cloud SDKs. Then verify
        # its published extras independently in the same isolated directory.
        subprocess.run(
            [
                str(python),
                "-I",
                "-c",
                "import os; os.environ.setdefault('DJANGO_SETTINGS_MODULE', "
                "'config.settings.test'); import django; django.setup(); "
                "import config.asgi; import src.runs.executor; "
                "import src.gguf.artifacts; import src.gguf.pilot; "
                "import src.billing.services; import src.billing.api; "
                "import src.side_effects.services; import src.side_effects.worker; "
                "import src.side_effects.evidence; import src.side_effects.monitoring; "
                "from src.side_effects.models import OperationTransition; "
                "from django.core.management import get_commands; "
                "assert {'prove_effects_recovery', 'verify_effects_evidence', 'monitor_effects'} "
                "<= set(get_commands()), 'Recovery verification commands missing'; "
                "from django.template.loader import get_template; "
                "get_template('side_effects/review.html'); "
                "get_template('sandbox/index.html'); "
                "from src.agents.tool_registry import ToolRegistry; "
                "assert not any(s.name == 'record_demo_email_intent' "
                "for s in ToolRegistry.get_specs()), 'Opt-in tool enabled by default'; "
                "import src.console.ui; from pathlib import Path; "
                "ui_root = Path(src.console.ui.__file__).parent / 'static' / 'console'; "
                "assert (ui_root / 'index.html').is_file(), 'Build the console before packaging'; "
                "assert list((ui_root / 'assets').glob('*.js')), 'Console scripts missing'; "
                "assert list((ui_root / 'assets').glob('*.css')), 'Console styles missing'; "
                "assert list((ui_root / 'assets').glob('*.woff2')), 'Console fonts missing'; "
                "assert (ui_root / 'licenses' / 'Inter-OFL.txt').is_file(), 'Font license missing'; "
                "print('wheel console assets smoke passed'); "
                "print('wheel base import smoke passed')",
            ],
            cwd=root,
            check=True,
        )
        subprocess.run(
            [
                str(python),
                "-I",
                "-c",
                "import os; os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings.test'; "
                "os.environ['SIDE_EFFECTS_ENABLED'] = 'true'; "
                "import django; django.setup(); "
                "from src.agents.tool_registry import ToolRegistry; "
                "tool = next(s for s in ToolRegistry.get_specs() "
                "if s.name == 'record_demo_email_intent'); "
                "assert 'context' not in tool.parameters_schema['properties']; "
                "import src.side_effects.tools; "
                "print('wheel opt-in external operation tool smoke passed')",
            ],
            cwd=root,
            check=True,
        )
        cloud_requirements = subprocess.check_output(
            [
                "uv",
                "export",
                "--frozen",
                "--no-dev",
                "--no-emit-project",
                "--extra",
                "aws",
                "--extra",
                "gcp",
                "--format",
                "requirements-txt",
            ],
            cwd=project,
        )
        locked.write_bytes(cloud_requirements)
        subprocess.run(["uv", "pip", "sync", "--python", str(python), str(locked)], check=True)
        subprocess.run(
            ["uv", "pip", "install", "--python", str(python), "--no-deps", str(wheel)],
            check=True,
        )
        subprocess.run(
            [
                str(python),
                "-I",
                "-c",
                "import boto3; import google.cloud.secretmanager; import google_crc32c; "
                "import src.runtimes.aws_secrets; import src.runtimes.gcp_secrets; "
                "import src.runtimes.vault; print('wheel secret extras smoke passed')",
            ],
            cwd=root,
            check=True,
        )
        # -I prevents PYTHONPATH or the checkout's cwd from hiding a broken wheel.
        subprocess.run(
            [
                str(python),
                "-I",
                "-c",
                "import os; os.environ.setdefault('DJANGO_SETTINGS_MODULE', "
                "'config.settings.test'); import django; django.setup(); "
                "import config.asgi; import src.runs.executor; "
                "print('wheel import smoke passed')",
            ],
            cwd=root,
            check=True,
        )


if __name__ == "__main__":
    main()
