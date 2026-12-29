# Hosting the guest demo over HTTPS

English · [Русский](sandbox-hosting-ru.md)

**Launch the demo on GitHub Pages** · [English](https://artem7898.github.io/ai-agents-platform/#lang=en) · [Español](https://artem7898.github.io/ai-agents-platform/#lang=es) · [Русский](https://artem7898.github.io/ai-agents-platform/#lang=ru)

GitHub Pages serves static files from `gh-pages`. Visitors need no server setup. The Pages build embeds its source commit in the HTML. Earlier publications may lack this marker. Merging into `main` does not update the public page.

If you host your own demo, give visitors an address such as `https://demo.example.org/sandbox/platform/`. They need no account, download, API key, wallet or payment. The interactive page simulates tickets and notifications in the browser. It does not call a provider or run the database-backed exercises.

## Build and check GitHub Pages locally

After merging, choose a source commit **S** on `main` that is publicly accessible in this repository and has passed checks. If CI tested a temporary PR merge commit, rebuild from the final S. In a clean checkout of S containing the builder and marker, run these commands from the repository root.

```bash
set -euo pipefail
source_sha="$(git rev-parse --verify 'HEAD^{commit}')"
stage="$(mktemp -d)"
uv run --frozen --all-extras python scripts/build_guest_pages.py \
  --revision "$source_sha" --output "$stage/ai-agents-platform"
ls -A "$stage/ai-agents-platform"
grep -F "<meta name=\"agentops-source-sha\" content=\"$source_sha\">" "$stage/ai-agents-platform/index.html"
python3 -m http.server 8765 --bind 127.0.0.1 --directory "$stage"
```

The builder accepts `HEAD` or a full commit ID, reads the committed files and requires a new output directory. Check the printed SHA against S. Expect exactly six files — `index.html`, an empty `.nojekyll`, `walkthrough.mp4`, `walkthrough.en.vtt`, `walkthrough.es.vtt` and `walkthrough.ru.vtt`. Only the empty `agentops-source-sha` marker changes in the HTML. The video and captions must match the files in S byte for byte.

Open `http://127.0.0.1:8765/ai-agents-platform/#scenario=missing&lang=en` in a fresh browser profile. Check the marker in the loaded HTML, the build information and **Technical details** against the full S. Follow the [ES-001 and Lost response checks](guest-review.md), including reload and all six checklist items. Verify the same full S in the `Git SHA` line of the preview, pasted report and exported `build.git_sha`. Expect `build.source` to be `static_build`. Stop the local server with Ctrl+C.

## Publish and roll back GitHub Pages

1. In an isolated checkout of `gh-pages`, record the commit ID of the last working publication. Stage only the six built files above, including `.nojekyll`. Leave unrelated files alone. Never copy the source `platform.html` directly. Inspect the staged diff.
2. For a release, create a regular commit on `gh-pages` with a `Source: <full S>` line in the message and push without force. The publication commit has its own SHA. Keep S as the source revision in the artifact.
3. Once published, open [Lost response](https://artem7898.github.io/ai-agents-platform/#scenario=missing&lang=en) in a fresh browser context with caching disabled. Repeat the local checks, including ES-001, Lost response, the loaded marker, preview, clipboard and JSON. If the SHA is stale, inspect the published files and caches. Never substitute the current `main` revision in the client.
4. To roll back, restore the previous verified files in a new regular commit. Document any missing marker in that release. Repeat the same public checks against the restored files.

## How the browser identifies a build

The browser reads metadata when the page loads. A valid SHA has 40 or 64 lowercase hexadecimal characters.

| Visible `git_sha` in `Server-Timing` | HTML marker | `build.git_sha` | `build.source` |
| --- | --- | --- | --- |
| One valid value A | Any, even a different B | A | `server_timing` |
| Absent, even if other metrics exist | One valid B | B | `static_build` |
| Absent | Missing, empty, invalid or repeated | `null` | `unavailable` |
| Invalid or repeated | Any | `null` | `unavailable` |

The Django template keeps its marker empty. Without `APP_RELEASE_SHA`, the checkout SHA stays private and the report shows **Unavailable**. A link to the current commit requires `server_timing` and a matching `published_sha` declared by the operator. On Pages the SHA is plain text. It identifies the source code and cannot prove delivery. Application version (`version`) and deployment time (`deployed_at`) are optional server fields. Both remain unavailable in a static build. The browser timestamps the report when it generates the preview.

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
