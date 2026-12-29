# AgentOps browser console

English · [Русский](console-ru.md)

The console at `/console/` provides a browser interface for the existing workflow platform. Its light dashboard, purple navigation and card layout follow the supplied AgentOps reference. The cards use workspace data: the application does not populate production counters with the screenshot's example values.

## Interactive platform demo

**Launch the demo on GitHub Pages** · [English](https://artem7898.github.io/ai-agents-platform/#lang=en) · [Español](https://artem7898.github.io/ai-agents-platform/#lang=es) · [Русский](https://artem7898.github.io/ai-agents-platform/#lang=ru)

Visitors need only a browser with JavaScript enabled. There is no setup, sign-in, download, API key, wallet or payment. The guest demo runs on synthetic data. It creates no platform account, calls no model and writes no platform records.

1. Start on the dashboard. Choose **English** (default), **Español** or **Русский**. Select **Run ES-001** to review the duplicate charge from the [original video](agentops-video-guide.md). Change **Access** to **Billing** and approve the decision. Repeat the confirmation and check that the receipt ID stays the same.
2. In **Recovery**, select **Lost response**, run the synthetic notification workflow, simulate a lost response and check retry safety. Reload the page after the retry is blocked. Check that the history still shows one dispatch attempt and the outcome remains unknown.
3. Open **Evidence report**. Compare the expected and observed results and read the scope of each source. See [recovery scenarios and evidence](guest-review.md). On the hosted dashboard, **Watch · 2 min** plays the walkthrough with English, Spanish and Russian captions.
4. Try the remaining tickets. Confirm **Billing** for **ES-B02**, change **ES-B08** to technical support, hand off **ES-B19** for clarification and reject **ES-B11** as unsolicited advertising. Handoff and rejection create no receipts.
5. Explore the simulated provider, adjust the agent’s token limit for future runs, inspect the workflow and review usage. Reset the demo for a new session.

Progress persists in `localStorage` when available. Otherwise it lasts until you reload or close the page. For offline use, save `src/console/templates/sandbox/platform.html` with **Download raw file** on GitHub and open it in a browser. The single file works without the hosted video or server metadata.

Organizers can [deploy the guest page over HTTPS](sandbox-hosting.md) or [start the local sandbox](#hosting-the-exercise) and open [the local preview](http://127.0.0.1:18086/sandbox/platform/). The original [browser sandbox](#browser-sandbox) remains available separately at `/sandbox/`.

## Interface language

Choose **English**, **Español** or **Русский** in the header, including on the sign-in screen. The console keeps the current page and open forms when you change language. The browser remembers the preference for later visits on the same site. English is the default. The selected language applies to interface text and to displayed dates and quantities. Names, prompts, notes and other authored content appear as entered.

## Browser sandbox

A host can offer an isolated exercise at `/sandbox/` on a separate origin. Ask the host for its URL. Testers need only a browser with cookies enabled. The page works without JavaScript, an email address, a password or an API key. Choose English, Spanish or Russian in the header.

1. **Create test account** signs you in as a new synthetic tester. The server assigns one fixed notification workflow.
2. **Run synthetic workflow** executes the real workflow engine and its outbox for this run. The workflow completes when the intent is recorded. No delivery has been confirmed.
3. **Simulate lost response** starts one dispatch attempt and lets its three-second lease expire. Reload the page to inspect the same operation ID and the `outcome_unknown` entry.
4. **Check retry safety** requests a conditional retry. A simulated observation leaves the outcome unknown. The strict policy records `retry_denied`, the current state becomes `review_required`, and the attempt count stays at one. The earlier `retry_authorized` entry records the request for review. It grants no permission to send without evidence.
5. **Reset session** signs you out. A new registration starts a fresh exercise. Sessions last up to an hour or until the web process restarts.

The lab uses a real PostgreSQL journal. It simulates a missing response by withholding acknowledgement. It makes no provider request, kills no worker and sends no email or payment. For a separate process-crash experiment, use the [recovery guide](recovery-evidence-demo.md).

### Solana recovery

The same sandbox offers a second exercise at `/sandbox/solana/`. After [starting the sandbox](#hosting-the-exercise) locally, open [the Solana demo](http://127.0.0.1:18086/sandbox/solana/). The original notification exercise remains at [the original address](http://127.0.0.1:18086/sandbox/).

1. Choose **Review four transfers** and check the recipients and amounts. The four proposed LiteSVM transfers total 10,000,000 test lamports. No wallet or real funds are involved.
2. Choose **Approve transfers and simulate interruption**. PostgreSQL records all four debits, but the worker records only three acknowledgements. The fourth transfer shows **Outcome unknown**.
3. Select **Recover stored receipt**. Check that the signature stays the same and all four transfers now show as accepted.
4. Select **Replay same request**. Expect four debits, 20,000 lamports in fees and a final balance of 989,980,000 lamports. Reset to start a new exercise.

The browser simulates the interruption without stopping a process. To terminate a dedicated worker and inspect its history from a new process, use the [Solana CLI exercise](side-effects.md#solana-worker-recovery). The sandbox stores history in its temporary PostgreSQL database. Stopping the database container discards that history.

### Hosting the exercise

From the repository root on a host with Git, Docker Compose v2, OpenSSL, curl and a POSIX shell, run

```sh
sh deploy/sandbox/start.sh
```

The launcher builds the committed Git revision, generates a temporary database password, starts a dedicated PostgreSQL instance, applies migrations and checks the sandbox pages at `http://127.0.0.1:18086`. Build and image downloads require network access. To run alongside an existing sandbox, choose a separate project and port with `SANDBOX_PROJECT=agentops-solana SANDBOX_PORT=18087 sh deploy/sandbox/start.sh`. Use that project name with `-p` when stopping it. If your build proxy uses a private CA, set `SANDBOX_BUILD_CA` to its trusted certificate bundle.

Only the gateway publishes a loopback port. The application and database use internal networks. The sandbox uses a separate settings module and URL configuration. It exposes no admin panel, arbitrary execution API or infrastructure controls. Keep the standard application and worker on their own database.

To invite testers, use a separate HTTPS hostname behind a trusted reverse proxy. Set `SANDBOX_HTTPS=1` and, for example, `SANDBOX_ALLOWED_HOSTS='["127.0.0.1","lab.example.org"]'` before starting. Preserve the Host header, terminate TLS at the proxy, restrict access to invited testers and limit requests there. The application sees a shared gateway address. Keep the single web process and avoid connecting other workers. The launcher does not publish a public site.

Stop the lab and discard its in-memory database, including all synthetic users and history, with

```sh
docker compose --env-file /dev/null -p agentops-browser-sandbox -f deploy/sandbox/compose.yaml down
```

## Build information

In the regular console, open **Settings → Profile → Build information**. The sandbox shows the same details below the journal. Version comes from the installed package. Set `APP_RELEASE_SHA` to the full revision and `APP_DEPLOYED_AT` to the actual rollout time with a UTC offset. A source checkout can also supply its Git HEAD. Missing values display as unavailable. The sandbox launcher supplies both fields automatically.

## Interface preview

[![AgentOps video guide with English and Russian subtitles](presentations/agentops-guide-en-ru/preview.jpg)](agentops-video-guide.md)

[EN/RU guide and chapters (9:34)](agentops-video-guide.md) · [Download MP4](https://github.com/Artem7898/ai-agents-platform/releases/download/demo-en-ru-2026-12-10/agentops-demo-en-ru.mp4) · [Download player ZIP](https://github.com/Artem7898/ai-agents-platform/releases/download/demo-en-ru-2026-12-10/ai-agents-platform-demo-en-ru-2026-12-10.zip)

To watch, download and extract the player ZIP, then follow its included README. The silent recording defaults to English subtitles; select Russian in the player. The walkthrough first uses a customer account with a local managed connection, then switches to a separate legacy administrator account. The UI, PostgreSQL, worker and save after human review are real; LLM and provider replies are synthetic. The recording makes no cloud calls, sends no real email or payments and does not demonstrate a worker crash.

## Build and start

Use the normal Python/PostgreSQL setup from the [README](https://github.com/Artem7898/ai-agents-platform/blob/main/README.md). Install Node.js 24 and the locked frontend dependencies, then build the browser assets from the repository root:

```sh
npm --prefix frontend ci
npm --prefix frontend run build
uv run --frozen python manage.py migrate --noinput
uv run --frozen python manage.py collectstatic --noinput
```

The build writes generated assets under `src/console/static/console/`. Keep the source and `frontend/package-lock.json` in Git; generated assets and browser-test output are ignored. The application Docker build performs the frontend build before packaging the web release. A wheel built outside Docker must also be preceded by the frontend build if that wheel is intended to serve the console.

Inter is self-hosted with the console; browsers do not need a third-party font CDN. Its SIL Open Font License is distributed at `/static/console/licenses/Inter-OFL.txt` and retained in `frontend/public/licenses/Inter-OFL.txt`.

Start the web process and worker as usual, then open `http://127.0.0.1:8000/console/`. The worker remains a separate process: a successfully queued run is not evidence that a worker is consuming commands.

For frontend development, run the Django/ASGI web process on `127.0.0.1:8000`, then:

```sh
npm --prefix frontend run dev
```

Open the development server's `/console/` URL. Vite forwards `/console/api/` to the local backend; browser requests remain on the development server's origin. Keep the proxy local and use a trusted HTTPS reverse proxy for a deployed environment.

## Sign-in and permissions

Sign in with an existing active Django username and password. Users are provisioned through the existing administrator controls; this release does not add public registration or password-reset email delivery. A user can change their password in Settings. Creating a local administrator continues to use `python manage.py createsuperuser`.

The console uses a server-side Django session with an HttpOnly cookie. Its dedicated `/console/api/` routes enforce CSRF on writes. The bootstrap session response provides a masked CSRF value held in browser memory; API tokens, provider credentials and passwords are not stored in localStorage or sessionStorage. Signing out invalidates the browser session.

The existing `/api/v1/` and `/api/v2/` interfaces continue to require their Token authentication. Signing into the browser console does not grant session access to those token endpoints.

A successful password change in Settings revokes the account's API token and signs out its other browser sessions. The session that changed the password stays signed in. If an API client still needs access, provision a fresh token with `python manage.py drf_create_token USERNAME` and update the client securely.

Ordinary users see their own resources. Existing staff privileges apply to administrative resource views and operational statistics. Dashboard usage and run summaries remain personal to the authenticated owner, including for staff. Historical invocation accounting follows its frozen billing owner rather than the current owner of an edited workflow.

Configure a shared cache such as Redis for login rate limiting across multiple web processes. The local-memory development cache only limits attempts within each process. Cookie security and trusted reverse-proxy settings still follow the [production deployment guide](https://github.com/Artem7898/ai-agents-platform/blob/main/README.md#production).

## Screens and data boundaries

- **Dashboard:** active runs, queued work, reported usage, run activity, token attribution, recent runs, an actual workflow preview and derived alerts. API/database readiness is labeled as readiness, not an invented uptime or availability percentage.
- **Agents:** create, edit, filter and delete owned agents; select an allowed runtime, exact model and explicit tool allowlist.
- **Workflow Builder:** inspect and edit actual definitions, nodes and edges, save validated graphs and queue a run. Unsaved drafts require confirmation before navigating away. Graph positions are a browser layout; they do not add unsupported fields to the persisted workflow contract.
- **Runs / Traces:** inspect persisted status, inputs, outputs, events and invocation accounting. Cancellation and human-input resume use the existing queued-command rules. Displaying a timeline does not provide arbitrary event replay or rollback of external effects.
- **Knowledge & Memory:** show the current knowledge-search integration boundary. An unconfigured search adapter is shown as unconnected. The console does not invent an indexed-document count, memory service or MCP connection.
- **Observability:** personal operational signals and, for staff, the existing protected aggregate operation data. Worker monitoring, alert delivery and infrastructure metrics still require deployment configuration.
- **Billing:** inspect plans, subscription periods, capped overage invoices and payment records; use supported subscription and staff attestation actions. Billing remains disabled by default. There is no payment-provider checkout or automatic charge until a provider is selected and integrated.
- **Settings:** profile and password controls, with runtime administration available under the existing staff permissions. Runtime secrets remain server-side; a credential alias is not a request to paste an API key into the browser.

Unknown token usage and costs remain unknown. Mixed currencies are not added into one invented amount. Request counts refer to dispatched transport attempts, including retries and repairs; they are not a count of successful workflows. Chart timestamps and period boundaries follow the labels shown in the interface.

## Workflow values and durations

In Workflow Builder, **Max parallel nodes** defaults to 1. Choose 2–8 for independent calls. If you edited advanced JSON, apply it first. Add edges for every result used by another branch. Save and start a new run to use the updated limit. [Parallel workflow examples and recovery](parallel-workflows.md)

Workflow names and condition paths use Unicode code points for the 256-character limit. A path can contain combining marks. The editor blocks saving a JSON integer outside the safe JavaScript range (±9,007,199,254,740,991), including when editing a loaded definition. Use a quoted string for an identifier if its schema allows strings. For an exact numeric value, use a client with integer precision and the workflow API. Changing the type can change a comparison.

The console rounds duration once before splitting it into units. For example, 119.8 seconds displays as two minutes, and 3,599.9 seconds as one hour. The stored duration stays unchanged.

## Checks

Run the frontend type check, unit tests and production build:

```sh
npm --prefix frontend run typecheck
npm --prefix frontend run format:check
npm --prefix frontend test
npm --prefix frontend run build
```

The optional browser integration test uses an isolated Django test database, real session authentication and real CRUD/queue endpoints. It creates synthetic local users and workflow records; it does not call a real LLM or payment processor. Build the assets and install the Playwright Chromium browser before enabling it:

```sh
npm --prefix frontend exec -- playwright install chromium
CONSOLE_BROWSER_TESTS=1 DJANGO_SETTINGS_MODULE=config.settings.test \
  uv run --frozen --all-extras pytest tests/integration/test_console_browser.py
```

The database role must be allowed to create the test database. A local system Chromium can be selected with `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium`. Browser screenshots and failure details are written to the ignored `frontend/test-results/` directory. Test credentials are generated for the isolated fixture and supplied only to the browser-test subprocess.

The suite checks sign-in, cookie/CSRF boundaries, durable agent and workflow changes, cycle validation, unsaved-draft navigation, harmless run queue/cancellation, human-input queueing, empty/error recovery and mobile layout. The outage case deliberately injects an HTTP failure and then retries against the real backend; positive authentication and CRUD cases use the real endpoints. Automated tests and screenshots do not establish real-provider model quality, production infrastructure health or payment collection.
