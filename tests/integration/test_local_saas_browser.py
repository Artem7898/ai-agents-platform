"""Real Chromium onboarding against Django; local outbox is read by trusted Python.

All identities are fictional. No mail service, checkout, inference endpoint or
worker is contacted. Screenshots contain empty token/password fields only.
"""

import json
import os
import secrets
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("CONSOLE_BROWSER_TESTS") != "1",
    reason="Set CONSOLE_BROWSER_TESTS=1 after building assets and installing Chromium",
)
PROJECT = Path(__file__).resolve().parents[2]

_BROWSER_COMMON = r"""
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { chromium, expect } from '@playwright/test';

const base = process.env.LOCAL_SAAS_BROWSER_BASE;
assert.ok(['127.0.0.1', 'localhost', '[::1]'].includes(new URL(base).hostname));
const url = (path) => `${base}${path}`;
const browser = await chromium.launch({
  ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH
    ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH } : {}),
  args: ['--no-sandbox', '--disable-dev-shm-usage'],
});
const context = await browser.newContext({
  viewport: { width: 1440, height: 1050 },
  acceptDownloads: true,
});
const unexpectedDestinations = [];
await context.route('**/*', async (route) => {
  if (new URL(route.request().url()).origin === new URL(base).origin) {
    await route.continue();
  } else {
    unexpectedDestinations.push(new URL(route.request().url()).origin);
    await route.abort();
  }
});
const page = await context.newPage();
const pageErrors = [];
page.on('pageerror', (error) => pageErrors.push(error.name));
const capture = (filename) => page.screenshot({
  path: join(process.env.LOCAL_SAAS_BROWSER_ARTIFACTS, filename),
  fullPage: true,
  animations: 'disabled',
});
async function openInSpanish(path) {
  await page.goto(url(path));
  await page.getByRole('combobox', { name: 'Language', exact: true }).selectOption('es');
  await expect(page.locator('html')).toHaveAttribute('lang', 'es');
  await expect(page.getByRole('combobox', { name: 'Idioma', exact: true })).toHaveValue('es');
}
async function noHorizontalOverflow() {
  assert.equal(await page.evaluate(() =>
    document.documentElement.scrollWidth <= window.innerWidth + 1), true);
}
async function finish() {
  assert.deepEqual(pageErrors, []);
  assert.deepEqual(unexpectedDestinations, []);
  await browser.close();
}
"""

_REGISTER = r"""
await openInSpanish('/console/');
await page.getByRole('link', { name: 'Crear cuenta local', exact: true }).click();
await expect(page.getByRole('heading', {
  name: 'Crear una cuenta de prueba local', exact: true,
})).toBeVisible();
await capture('local-signup-desktop.png');
await page.setViewportSize({ width: 390, height: 844 });
await noHorizontalOverflow();
await capture('local-signup-mobile.png');
await page.setViewportSize({ width: 1440, height: 1050 });
await page.getByLabel('Usuario', { exact: true }).fill(process.env.LOCAL_SAAS_BROWSER_USERNAME);
await page.getByLabel('Email', { exact: true }).fill(process.env.LOCAL_SAAS_BROWSER_EMAIL);
await page.getByLabel('Nombre del espacio', { exact: true }).fill('Equipo ficticio de prueba');
await page.getByLabel(/^Contraseña nueva/).fill(process.env.LOCAL_SAAS_BROWSER_PASSWORD);
const accepted = page.waitForResponse((response) =>
  response.url() === url('/console/api/accounts/register/') && response.request().method() === 'POST');
await page.getByRole('button', { name: 'Crear cuenta', exact: true }).click();
const response = await accepted;
assert.equal(response.status(), 202);
assert.deepEqual(await response.json(), {
  accepted: true, delivery: 'local_outbox', verification_source: 'local',
});
await expect(page.getByRole('status')).toContainText('No se envió ningún correo');
await expect(page.getByLabel(/^Contraseña nueva/)).toHaveValue('');
console.log(JSON.stringify({ stage: 'registered', delivery: 'local_outbox' }));
await finish();
"""

_VERIFY_AND_TRIAL = r"""
await openInSpanish('/console/account/verify');
await expect(page.getByRole('heading', { name: 'Verificar una cuenta local', exact: true })).toBeVisible();
await page.getByLabel(/^Token de un solo uso/).fill(process.env.LOCAL_SAAS_BROWSER_TOKEN);
const verified = page.waitForResponse((response) =>
  response.url() === url('/console/api/accounts/verify/') && response.request().method() === 'POST');
await page.getByRole('button', { name: 'Verificar cuenta', exact: true }).click();
assert.equal((await verified).status(), 200);
await expect(page.getByRole('status')).toContainText('Verificación local completada');
await expect(page.getByLabel(/^Token de un solo uso/)).toHaveValue('');
await page.goto(url('/console/'));
await expect(page.locator('html')).toHaveAttribute('lang', 'es');
await page.getByLabel('Usuario', { exact: true }).fill(process.env.LOCAL_SAAS_BROWSER_USERNAME);
await page.getByLabel('Contraseña', { exact: true }).fill(process.env.LOCAL_SAAS_BROWSER_PASSWORD);
await page.getByRole('button', { name: 'Iniciar sesión', exact: true }).click();
await expect(page.getByRole('button', { name: 'Nueva ejecución', exact: true })).toBeDisabled();
await page.goto(url('/console/workspace'));
await expect(page.getByRole('heading', { name: 'Equipo ficticio de prueba', exact: true })).toBeVisible();
await expect(page.getByRole('button', { name: 'Activar prueba de 14 días', exact: true })).toBeVisible();
const startResponse = page.waitForResponse((response) =>
  response.url() === url('/console/api/trial/start/') && response.request().method() === 'POST');
await page.getByRole('button', { name: 'Activar prueba de 14 días', exact: true }).click();
const started = await startResponse;
assert.equal(started.status(), 200);
assert.equal(started.request().headers()['x-workspace-id'], process.env.LOCAL_SAAS_BROWSER_WORKSPACE);
const status = await started.json();
assert.equal(status.state, 'active');
assert.equal(status.can_execute, true);
assert.equal(Date.parse(status.ends_at) - Date.parse(status.starts_at), 14 * 24 * 60 * 60 * 1000);
await expect(page.getByRole('button', { name: 'Activar prueba de 14 días', exact: true })).toHaveCount(0);
await expect(page.getByRole('button', { name: 'Nueva ejecución', exact: true })).toBeEnabled();
await expect(page.getByText('Ejecuciones aceptadas', { exact: true })).toBeVisible();
await capture('local-workspace-trial-desktop.png');
await page.setViewportSize({ width: 390, height: 844 });
await noHorizontalOverflow();
await capture('local-workspace-trial-mobile.png');
await page.setViewportSize({ width: 1440, height: 1050 });
const downloadPromise = page.waitForEvent('download');
await page.getByRole('button', { name: 'Exportar metadatos', exact: true }).click();
const download = await downloadPromise;
const metadata = JSON.parse(await readFile(await download.path(), 'utf8'));
assert.equal(metadata.format, 'workspace_metadata.v1');
assert.equal(metadata.scope, 'bounded metadata only');
assert.equal(metadata.workspace.id, process.env.LOCAL_SAAS_BROWSER_WORKSPACE);
assert.deepEqual(metadata.collections.runs, []);
assert.equal(metadata.collections.memberships.length, 1);
assert.equal(JSON.stringify(metadata).includes(process.env.LOCAL_SAAS_BROWSER_TOKEN), false);
const storedSecrets = await page.evaluate(() => [localStorage, sessionStorage].flatMap((storage) =>
  Object.keys(storage).filter((key) => /(token|password|credential)/i.test(key))));
assert.deepEqual(storedSecrets, []);
const sessionResponse = await context.request.get(url('/console/api/session/'));
const session = await sessionResponse.json();
assert.equal(session.user.username, process.env.LOCAL_SAAS_BROWSER_USERNAME);
assert.equal(session.user.is_staff, false);
assert.equal(session.local_saas.verification_source, 'local');
await page.getByRole('button', { name: 'Cerrar espacio', exact: true }).click();
const closeResponse = page.waitForResponse((response) =>
  response.url().endsWith('/close/') && response.request().method() === 'POST');
await page.getByRole('button', { name: 'Confirmar cierre', exact: true }).click();
assert.equal((await closeResponse).status(), 200);
await expect(page.getByRole('button', { name: 'Cerrar espacio', exact: true })).toHaveCount(0);
await expect(page.getByRole('button', { name: 'Nueva ejecución', exact: true })).toBeDisabled();
await expect(page.getByRole('button', { name: 'Exportar metadatos', exact: true })).toBeVisible();
console.log(JSON.stringify({ stage: 'trial-and-closure-verified', real_services_called: false }));
await finish();
"""


@pytest.fixture
def local_saas_browser_environment(transactional_db, settings):
    from cryptography.fernet import Fernet

    settings.DEBUG = True
    settings.LOCAL_SAAS_ENABLED = True
    settings.LOCAL_ACCOUNT_OUTBOX_KEYS = [Fernet.generate_key().decode()]
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False
    settings.SECURE_SSL_REDIRECT = False
    settings.BILLING_ENABLED = False
    settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "local-saas-browser-cache",
        }
    }
    assert (PROJECT / "src/console/static/console/index.html").is_file(), (
        "Build the frontend before enabling browser tests"
    )
    artifact_directory = PROJECT / "frontend/test-results/local-saas"
    artifact_directory.mkdir(parents=True, exist_ok=True)
    return {
        "LOCAL_SAAS_BROWSER_USERNAME": "local-browser-" + secrets.token_hex(5),
        "LOCAL_SAAS_BROWSER_EMAIL": "browser-" + secrets.token_hex(5) + "@example.test",
        "LOCAL_SAAS_BROWSER_PASSWORD": "Fictional-local-browser-" + secrets.token_urlsafe(18),
        "LOCAL_SAAS_BROWSER_ARTIFACTS": str(artifact_directory),
    }


@pytest.fixture
def local_saas_browser_server(local_saas_browser_environment, live_server):
    return live_server, local_saas_browser_environment


def _run_browser(script, environment, *, logfile):
    runtime = os.environ.copy()
    runtime.update(environment)
    if not runtime.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
        chromium = shutil.which("chromium") or shutil.which("chromium-browser")
        if chromium:
            runtime["PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"] = chromium
    try:
        result = subprocess.run(
            ["node", "--input-type=module", "-e", _BROWSER_COMMON + script],
            cwd=PROJECT / "frontend",
            env=runtime,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("The local Chromium flow exceeded its deadline", pytrace=False)
    output = result.stdout + result.stderr
    for key in ("LOCAL_SAAS_BROWSER_PASSWORD", "LOCAL_SAAS_BROWSER_TOKEN"):
        value = environment.get(key)
        if value:
            output = output.replace(value, "[REDACTED]")
    Path(environment["LOCAL_SAAS_BROWSER_ARTIFACTS"], logfile).write_text(output)
    if result.returncode != 0:
        # Hide fixture argument reprs, which contain ephemeral test credentials.
        pytest.fail("Local Chromium verification failed:\n" + output[-12000:], pytrace=False)


def test_local_registration_verification_trial_export_and_closure_in_chromium(
    local_saas_browser_server,
):
    from django.contrib.auth import get_user_model

    from src.accounts.models import AccountToken, Identity, LocalNotification
    from src.accounts.outbox import inspect_notification
    from src.billing.models import BillingPeriod, Invoice, PaymentReceipt
    from src.saas.models import Workspace
    from src.trials.models import TrialGrant

    server, environment = local_saas_browser_server
    environment = dict(environment, LOCAL_SAAS_BROWSER_BASE=str(server))
    _run_browser(_REGISTER, environment, logfile="registration.log")
    user = get_user_model().objects.get(username=environment["LOCAL_SAAS_BROWSER_USERNAME"])
    assert not user.is_active
    assert not user.is_staff and not user.is_superuser
    workspace = Workspace.objects.get(owner=user)
    assert workspace.enrollment_mode == "managed"
    assert not TrialGrant.objects.filter(workspace=workspace).exists()
    identity = Identity.objects.get(user=user)
    assert identity.verified_at is None
    token = AccountToken.objects.get(identity=identity, purpose="verify")
    notification = LocalNotification.objects.get(token=token)
    # This trusted test process models the operator's CLI outbox inspection.
    # The browser never receives a public inbox or a token in a signup response.
    raw_token = inspect_notification(notification)["token"]
    assert raw_token not in notification.encrypted_payload
    environment.update(
        LOCAL_SAAS_BROWSER_TOKEN=raw_token,
        LOCAL_SAAS_BROWSER_WORKSPACE=str(workspace.pk),
    )
    _run_browser(_VERIFY_AND_TRIAL, environment, logfile="trial-and-closure.log")
    user.refresh_from_db()
    identity.refresh_from_db()
    token.refresh_from_db()
    workspace.refresh_from_db()
    assert user.is_active and not user.is_staff and not user.is_superuser
    assert identity.verified_at is not None and identity.verification_source == "local"
    assert token.consumed_at is not None
    trial = TrialGrant.objects.get(workspace=workspace)
    assert trial.ends_at - trial.starts_at == timedelta(days=14)
    assert TrialGrant.objects.filter(workspace=workspace).count() == 1
    assert not workspace.active and workspace.closed_at is not None
    assert not BillingPeriod.objects.exists()
    assert not Invoice.objects.exists()
    assert not PaymentReceipt.objects.exists()
    # Leave a metadata-only result alongside screenshots, with no credentials.
    Path(environment["LOCAL_SAAS_BROWSER_ARTIFACTS"], "verification.json").write_text(
        json.dumps(
            {
                "scenario": "local_signup_verify_trial_export_close",
                "browser": "Chromium",
                "verification_source": "local",
                "real_services_called": False,
                "trial_duration_seconds": 14 * 24 * 60 * 60,
                "trial_count": 1,
            },
            indent=2,
        )
    )
