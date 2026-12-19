# Hosting the guest demo over HTTPS

English · [Русский](sandbox-hosting-ru.md)

**Launch the demo on GitHub Pages** · [English](https://artem7898.github.io/ai-agents-platform/#lang=en) · [Español](https://artem7898.github.io/ai-agents-platform/#lang=es) · [Русский](https://artem7898.github.io/ai-agents-platform/#lang=ru)

GitHub Pages serves static files from the `gh-pages` branch. Visitors can use this version without setting up a server. Server build metadata and deployment time are unavailable on the static page.

If you host your own demo, give visitors an address such as `https://demo.example.org/sandbox/platform/`. They need no account, download, API key, wallet or payment. The interactive page simulates tickets and notifications in the browser. It does not call a provider or run the database-backed exercises.

## Operator setup

Use a dedicated hostname with DNS pointing to your host. The example below uses the reserved domain `demo.example.org`. Replace it before running the commands. A Caddy 2 service on the same host needs access to ports 80 and 443 and persistent certificate storage. The [sandbox launcher requirements](console.md#hosting-the-exercise) also apply. Only the operator needs those tools.

Run from the repository root on the chosen committed revision.

```sh
export SANDBOX_PUBLIC_HOST=demo.example.org
export SANDBOX_ALLOWED_HOSTS="[\"127.0.0.1\",\"${SANDBOX_PUBLIC_HOST}\"]"
export SANDBOX_HTTPS=1
export SANDBOX_PUBLIC_REVISION=0
export SANDBOX_PORT=18086
sh deploy/sandbox/start.sh
caddy validate --config deploy/sandbox/Caddyfile.https --adapter caddyfile
caddy run --config deploy/sandbox/Caddyfile.https --adapter caddyfile
```

By default, the page displays the full deployment SHA as text. A local commit or private fork may have no public URL. Before **each** rollout, run `git rev-parse HEAD` and confirm in a signed-out browser that `https://github.com/Artem7898/ai-agents-platform/commit/<FULL_SHA>` opens the exact revision. Only then may you set `SANDBOX_PUBLIC_REVISION=1` before starting the sandbox to enable the revision link. The flag records the operator’s declaration. The service never contacts GitHub to check availability. Leave the flag at `0` if unsure.

The last command runs a dedicated edge proxy in the foreground. For a managed Caddy service, load the same configuration and environment through the service manager. Keep the sandbox gateway bound to loopback. The edge accepts only GET and HEAD on the demo page, MP4 and three WebVTT files. It strips query strings, cookies and authorization and denies the other sandbox routes. The host still runs the isolated lab with a temporary database. Do not expose that database or reuse the production origin. Apply your normal request limits at the network edge and avoid logging query strings or request headers.

## Check before sharing

In a separate shell, set the same hostname and check the deployed revision, byte serving and route isolation.

```sh
export SANDBOX_PUBLIC_HOST=demo.example.org
guest="https://${SANDBOX_PUBLIC_HOST}/sandbox/platform/"
git rev-parse HEAD
curl -fsSI "$guest"
curl -fsS -D - -o /dev/null -H 'Range: bytes=0-1' "${guest}walkthrough.mp4"
curl -sS -o /dev/null -w '%{http_code}\n' "https://${SANDBOX_PUBLIC_HOST}/sandbox/"
```

Expect 200 for the page, 206 with two bytes for the clip and 404 for the private lab. Open the guest URL in a clean browser and test the [ticket and recovery flow](console.md#interactive-platform-demo). Confirm that playback, seeking and language selection work.

The launcher builds a Git archive and supplies the release SHA and deployment time. The installed package supplies the version. Keep the `Server-Timing` response header intact so the page can display this information without a second request. Compare the full `git_sha` with the deployed revision. Missing metadata should remain unavailable. A build identifier does not establish an independent review or prove delivery.

To withdraw access, stop the dedicated edge proxy or remove its host entry, then [stop the sandbox](console.md#hosting-the-exercise). Browser storage persists until the visitor resets the demo or clears site data.
