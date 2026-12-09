# Security roadmap acceptance evidence

The implementation was tested from clean commit `acf434ecfcc8a1184b951d585ee0b0c59918bb6d`. The uploaded roadmap
and base commit are identified in [verification.json](verification.json).

- **1747 Python tests passed**, including PostgreSQL integration, all
  enabled Chromium checks, frozen V1 rejection and actual SIGKILL recovery;
  **zero failures, errors or skips**. [JUnit](pytest-results.xml).
- **44 frontend tests passed**; production build/typecheck/format, Ruff, Pyright,
  SQL audit, migration consistency and isolated wheel smoke passed.
- Python registry audit: 101 pins, zero advisories. npm and source secret scans:
  zero findings. Git/local source coverage gaps are explicit.
- The actual final runtime image has **zero HIGH/CRITICAL findings**, including
  unfixed advisories, in the recorded Trivy database. Build/donor images are not
  described as clean. See [image validation](image-validation.json).
- Actual web and worker PID 1 use Django 5.2.20, DRF 3.18.2 and Python 3.12.16
  from one image. A synthetic workflow completed through HTTP → outbox → worker;
  replay returned the same run with one completed command. No LLM/email/helpdesk
  delivery was performed by this image smoke.
- Production `check --deploy` on isolated configuration returned only
  `security.W021` (domain-specific HSTS preload). It does not test actual TLS,
  Redis connectivity, MFA, encryption or backup restoration.

The raw scanner reports contain the inventory and bounded results, not app
credentials or ticket text. Test output streams are omitted from JUnit. All data
is synthetic. Linux amd64 was exercised; native Windows CI is reported separately
on the PR. Manual Windows 11/Docker Desktop and customer pilot acceptance remain
required. CRC32C is a tested Python fallback; no performance claim is made.

Verify the artifact bytes from this directory:

```sh
python - <<'PY'
import hashlib,json
from pathlib import Path
for name,expected in json.loads(Path('checksums.json').read_text()).items():
    assert hashlib.sha256(Path(name).read_bytes()).hexdigest()==expected,name
print('Artifact hashes match')
PY
```

Hashes establish integrity relative to this manifest, not an external attestation.
The final documentation/evidence commit does not modify the tested application
code. Reproduce the functional and scanner checks using the
[roadmap audit](../../audits/security-roadmap-2026-12-09.md) and
[dependency guide](../../security-dependency-checks.md).
