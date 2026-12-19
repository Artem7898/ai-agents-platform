# syntax=docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
FROM node:24-bookworm-slim@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8 AS console
WORKDIR /console
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm \
    --mount=type=secret,id=proxy_ca \
    if [ -f /run/secrets/proxy_ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/proxy_ca; fi; \
    npm ci
COPY frontend/ ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.12.23@sha256:61d393e44e249f2e4b526b6c7ddcecce245946826e608e11c93ad4f5bba55b21 AS uv
# Only three C++/GCC library files and their exact APK records are copied.
# Neither Node nor its npm packages enter the runtime image.
FROM node:24-alpine3.25@sha256:c20202e30389495313c0525dea9595a486ff2b09dda6bdf40bf95706e2498a54 AS native-libraries
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS python-build
COPY --from=uv /uv /usr/local/bin/uv
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"
ARG TARGETARCH
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=proxy_ca \
    if [ -f /run/secrets/proxy_ca ]; then \
      export SSL_CERT_FILE=/run/secrets/proxy_ca GIT_SSL_CAINFO=/run/secrets/proxy_ca; \
    fi; \
    case "$TARGETARCH" in amd64) UV_TARGET_PLATFORM=x86_64-unknown-linux-musl ;; arm64) UV_TARGET_PLATFORM=aarch64-unknown-linux-musl ;; *) exit 1 ;; esac; \
    uv sync --frozen --no-dev --no-install-project --extra aws --extra gcp --python-platform "$UV_TARGET_PLATFORM"
COPY . .
COPY --from=console /src/console/static/console /app/src/console/static/console
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=proxy_ca \
    if [ -f /run/secrets/proxy_ca ]; then \
      export SSL_CERT_FILE=/run/secrets/proxy_ca GIT_SSL_CAINFO=/run/secrets/proxy_ca; \
    fi; \
    case "$TARGETARCH" in amd64) UV_TARGET_PLATFORM=x86_64-unknown-linux-musl ;; arm64) UV_TARGET_PLATFORM=aarch64-unknown-linux-musl ;; *) exit 1 ;; esac; \
    uv sync --frozen --no-dev --extra aws --extra gcp --python-platform "$UV_TARGET_PLATFORM"

FROM python:3.12-alpine3.25@sha256:cacea6413405af7efdaae645a67f890109dc8a3b5f138162491a2e56e87306a8
# The pinned base predates the SQLite and BusyBox security backports.
# Keep all three installed BusyBox subpackages on a patched release.
RUN apk add --no-cache \
    'busybox>=1.38.0-r13' \
    'busybox-binsh>=1.38.0-r13' \
    'ssl_client>=1.38.0-r13' \
    'sqlite-libs>=3.54.1-r1'
COPY --from=native-libraries /usr/lib/libgcc_s.so.1 /usr/lib/libgcc_s.so.1
COPY --from=native-libraries /usr/lib/libstdc++.so.6 /usr/lib/libstdc++.so.6
COPY --from=native-libraries /usr/lib/libstdc++.so.6.0.34 /usr/lib/libstdc++.so.6.0.34
COPY --from=native-libraries /lib/apk/db/installed /tmp/native-provider-installed
# Retain the exact upstream package inventory, so the final image scanner sees
# copied libraries. This does not download/repackage unsigned APKs or hide them.
RUN python - <<'PY'
import hashlib,json
from pathlib import Path
source=Path('/tmp/native-provider-installed')
records=source.read_text().strip().split('\n\n')
selected={}
for record in records:
    fields=dict(line.split(':',1) for line in record.splitlines() if ':' in line and line[0] in 'PV')
    if fields.get('P') in {'libgcc','libstdc++'}:
        selected[fields['P']]=(record,fields['V'])
assert set(selected)=={'libgcc','libstdc++'}
target=Path('/lib/apk/db/installed')
existing=target.read_text()
for name in selected:
    assert '\nP:'+name+'\n' not in '\n'+existing
files=['/usr/lib/libgcc_s.so.1','/usr/lib/libstdc++.so.6','/usr/lib/libstdc++.so.6.0.34']
assert all(Path(name).is_file() for name in files)
# Docker COPY follows source symlinks. Restore the upstream package's link type.
link=Path('/usr/lib/libstdc++.so.6')
if not link.is_symlink():
    assert link.read_bytes()==Path('/usr/lib/libstdc++.so.6.0.34').read_bytes()
    link.unlink()
    link.symlink_to('libstdc++.so.6.0.34')
assert str(link.readlink())=='libstdc++.so.6.0.34'
package_files=set()
for record,_ in selected.values():
    folder=''
    for line in record.splitlines():
        if line.startswith('F:'): folder=line[2:]
        elif line.startswith('R:'): package_files.add('/'+folder+'/'+line[2:])
assert package_files==set(files)
target.write_text(existing.rstrip()+'\n\n'+'\n\n'.join(selected[name][0] for name in sorted(selected))+'\n\n')
report={'source_image':'node:24-alpine3.25@sha256:c20202e30389495313c0525dea9595a486ff2b09dda6bdf40bf95706e2498a54','packages':{name:selected[name][1] for name in sorted(selected)},'files':{name:hashlib.sha256(Path(name).read_bytes()).hexdigest() for name in files},'apk_inventory_preserved':True,'symlinks':{'/usr/lib/libstdc++.so.6':str(link.readlink())}}
output=Path('/usr/local/share/ai-agents-platform/native-runtime-provenance.json')
output.parent.mkdir(parents=True,exist_ok=True)
output.write_text(json.dumps(report,indent=2)+'\n')
source.unlink()
PY
# The pinned Python base includes pip and a bundled copy usable through ensurepip.
RUN python -m pip uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.12/ensurepip \
    && addgroup -g 10001 app \
    && adduser -D -u 10001 -G app app
WORKDIR /app
ENV DJANGO_SETTINGS_MODULE=config.settings.prod \
    FORWARDED_ALLOW_IPS="" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"
COPY --from=python-build --chown=10001:10001 /app /app
RUN DJANGO_SETTINGS_MODULE=config.settings.dev .venv/bin/python manage.py collectstatic --noinput \
    && chown -R app:app /app/staticfiles
USER app
EXPOSE 8000
CMD ["uvicorn", "config.asgi:application", "--host", "0.0.0.0", "--port", "8000"]
