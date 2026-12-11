# Install on Windows 11

English · [Русский](windows-11-ru.md)

This setup runs the Python web and worker processes **natively on Windows**. PostgreSQL, Redis and Ollama run in Linux containers in Docker Desktop with WSL2. Use it for local development and demonstrations with fictional data. A public server requires separate operational configuration.

The repository includes PowerShell scripts, a pinned `uv.lock`, runtime consistency checks and a dedicated Windows CI job. The machine owner still needs to verify a complete manual installation on the intended Windows 11 PC. A Linux run and a Windows runner cannot verify that the PC has Docker Desktop, virtualization, enough memory or a working GPU driver.

## Prerequisites

1. Install Windows 11 updates and enable hardware virtualization. Install Docker Desktop with the WSL2 backend and Linux containers, then start it.
2. Install Git for Windows, PowerShell 7, Node.js 24 LTS with npm, and uv. If you use winget, the commands below install applications from its configured sources. Review the proposed publishers and licenses before accepting.

   ```powershell
   winget install --exact --id Git.Git
   winget install --exact --id Microsoft.PowerShell
   winget install --exact --id OpenJS.NodeJS.LTS
   winget install --exact --id astral-sh.uv
   winget install --exact --id Docker.DockerDesktop
   ```

3. Open a **new** PowerShell 7 terminal after installation. Run `git --version`, `uv --version`, `node --version`, `npm --version`, `docker version` and `docker compose version`. The setup requires Node 24 and Compose v2 with support for `up --wait`. If winget offers a different Node LTS release, install Node 24 from the official distribution.
4. Allocate enough RAM to Docker. The `qwen2.5:7b` model might exceed the available memory. Start with `qwen2.5:3b` and run the actual structured-output probe. Downloaded weights alone cannot establish that inference works.

## Set up and start the services

```powershell
git clone https://github.com/Artem7898/ai-agents-platform.git
Set-Location ai-agents-platform
# Use this command for the reviewed local script. The override applies to this process.
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows\Setup.ps1
.\.venv\Scripts\python.exe manage.py createsuperuser
```

Setup creates `.env` with unique local passwords and restricts the file's ACL to the current user. It preserves an existing `.env`. If the file belongs to another installation, verify its database address first. The script stops at the first error, keeps volumes, leaves other containers running and preserves dependency versions in the lockfile. It installs Python 3.12 and the `dev` dependencies, builds the frontend, starts the infrastructure and runs the usual migrations and `collectstatic`. For an external database, use `-SkipInfrastructure` with an already configured `.env`. Use `-SkipFrontend` only when the frontend bundle has already been built for this revision.

In the first terminal, start the web process.

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows\Start.ps1 -Service Web
```

In a second terminal, start the worker from **the same directory and revision** with the same environment variables.

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows\Start.ps1 -Service Worker
```

Open <http://127.0.0.1:8010/console/>. After preparing the demo scenario, use <http://127.0.0.1:8010/console/triage/> as the triage operator. Ollama's `/v1` is an API endpoint. Opening it in a browser can return 404 when the platform is working normally.

Before startup, each process prints its commit SHA, source and lockfile hashes, actual Python and Django versions, and process type. The script compares these values with `deploy/windows/reports/runtime-manifest.json`, which Setup creates. After changing the revision, code, frontend bundle, dependencies or interpreter, stop **both** processes and run Setup again. This check covers a single local checkout. Leave its files alone during a recovery check. System environment variables take precedence over `.env`, so use the same overrides in both processes.

Evidence files and evaluator fixtures use LF line endings under `.gitattributes`. This preserves their exact hashes when `core.autocrlf=true`. Leave these line endings intact. Windows CI verifies their hashes and runs the evaluator.

## Model and demo

```powershell
docker compose --env-file .env -f deploy/windows/compose.yaml exec -T ollama ollama pull qwen2.5:3b
```

For fictional tickets, set `DEMO_TRIAGE_ENABLED=true` in the local `.env` and restart web and worker. Follow the [step-by-step triage scenario](triage-demo.md) with `http://127.0.0.1:11436/v1`, the `qwen2.5:3b` model and the actual username of the operator you created. PowerShell uses assignments such as `$env:DEMO_TRIAGE_ENABLED = 'true'` for environment variables and a backtick for line continuation. The Bash commands `export`, `timeout`, `kill -9` and `.venv/bin/python` are for the Linux shell. To run the POSIX SIGKILL recovery proof, follow the original instructions in Linux or WSL2. The Linux crash harness requires its own run even if the Windows process was stopped with `Stop-Process`.

The published service ports are available only from this computer. PostgreSQL uses `55434`, Redis uses `56380`, Ollama uses `11436` and the web process defaults to `8010`. Check whether the web port is already in use.

```powershell
Get-NetTCPConnection -LocalPort 8010 -ErrorAction SilentlyContinue
# Choose a free port if needed and keep the address at 127.0.0.1.
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows\Start.ps1 -Service Web -Port 8011
```

Leave unfamiliar processes running when choosing a port. To stop web or worker, press Ctrl+C in its terminal. To stop only the infrastructure for this installation, run the command below.

```powershell
docker compose --env-file .env -f deploy/windows/compose.yaml stop
```

`down -v` removes the database and model weights. Setup does not run that command. Use separate production settings and credentials. See the [database role guide](https://github.com/Artem7898/ai-agents-platform/blob/main/deploy/postgres/README.md) and [operational checks](security-operations.md) for least-privilege database access and deployment acceptance.
