# Guest demo and evidence

English · [Русский](guest-review-ru.md)

**Launch the demo on GitHub Pages** · [English](https://artem7898.github.io/ai-agents-platform/#lang=en) · [Español](https://artem7898.github.io/ai-agents-platform/#lang=es) · [Русский](https://artem7898.github.io/ai-agents-platform/#lang=ru)

Each link selects the interface language and keeps your current session. For a fresh queue, open the [demo](console.md#interactive-platform-demo) in a browser profile that has no saved demo data. You can check everything below on the page without downloading logs. Use fictional details only. An exercise on this page cannot deliver a message, charge a customer or move funds.

## What to check

| Step | Expected result |
| --- | --- |
| 1. Run **ES-001** | The simulated agent suggests **Access** for a duplicate charge. There is no receipt before review. |
| 2. Correct and confirm | Choose **Billing**. The summary keeps the original suggestion and shows your decision and one receipt ID. |
| 3. Repeat confirmation | The ID stays the same. The receipt count does not increase. |
| 4. Simulate a lost notification response | The page explains what happened, the risk of a duplicate and the next safe action. Check the provider’s history before considering a retry. |
| 5. Check retry safety and reload | With browser storage enabled, the history still shows one dispatch, `outcome_unknown` and `retry_denied`. No second attempt is offered. |
| 6. Open **Evidence report** | Compare the expected and actual results. Check the source, event time, report time and available build information. |

The ticket receipt in step 2 records your local review decision. It does not confirm delivery of the separate notification in step 4.

## Reading the recovery examples

In **Recovery**, select an example before starting an exercise. Selecting a scenario alone leaves the dispatch count at zero. Press Tab to focus **Technical details**, then Enter or Space to expand or collapse the panel. It shows only predefined metadata. The page collects no provider headers or payloads. These examples make no provider HTTP requests. Any numeric status describes a predefined response in the example.

| Scenario fragment | What the example tells you |
| --- | --- |
| `#scenario=missing` | The response is missing. Both status and body are unavailable. The provider could have accepted the operation. |
| `#scenario=interrupted` | The request stopped before dispatch. This example has evidence of `request_failed`. |
| `#scenario=rejected` | The example pairs a sample 422 response with an explicit rejection. The status code alone would be insufficient. |
| `#scenario=empty` | The example includes a response with status 204 and an empty body. |
| `#scenario=nonempty` | A sample 200 response contains a body. Its presence alone does not prove delivery. |
| `#scenario=web3` | A missing acknowledgement leaves the transfer outcome unknown. The browser uses no wallet or blockchain. |

**Optional JSON.** After step 5, select **Export JSON** in **Recovery** or **Runs & traces**. Expect `recovery.dispatch_attempts` to be `1`, `recovery.retry_blocked` to be `true` and exactly one `dispatching` event. The `results` array can be empty if you skipped the ticket steps. Repeated exports leave the exercise unchanged. **Start a new exercise** clears the recovery history and keeps the ticket results.

In the JSON, `recovery.http_status` stays `null` because no real provider was contacted. When a scenario includes a sample response, its status appears separately in `recovery.sample_response.http_status`. The `recovery.timeline` entries use `observed_at` for event time and `git_sha` for the revision available at the time of each event.

## Evidence and limits

| Source | What it supports |
| --- | --- |
| Simulated | The current browser session shows the behavior of a predefined scenario. Browser timestamps come from the visitor’s clock. |
| Locally tested | A [published recovery test](https://github.com/Artem7898/ai-agents-platform/blob/43c97c597570b17207f019717c791dddec3b1b31/docs/evidence/recovery-audit/README.md) covers five cases at application revision `cc7365da400732ba22be6998a9b14d29f9b03567`. The tests used PostgreSQL, a separate synthetic HTTP receiver and a worker process. These historical results apply to that revision. |
| Independently reviewed, limited scope | [BeyondGlobal / 0XCON’s OPEN PROOF review](https://github.com/Kushmanmb/0xcon-public-evidence/tree/91d6a6c22d69c0a82e5f275266bfd5bc85c28e13c23faa3e912fa247b9dd80e7/ai-agents-platform) examined the published hashes, provenance references and a digest-only negative control. The reviewers did not reproduce the worker crash or run the semantic verifier. |
| Unknown or unverified | Actual provider delivery, exactly-once guarantees and production security remain unverified by the demo and the limited review. |

The deployment SHA identifies the hosted build when the host supplies it. A browser session may include older events. A missing SHA or time should remain unavailable. The report generation time records when the report was assembled.

## Sharing an observation

Copy the report template and include the step, expected behavior, actual behavior, date and build SHA when available. A scenario link selects an example in a fresh browser and includes no ticket notes or receipts. An exercise already in progress takes precedence. Use the build SHA to identify the exact revision you saw. Check the text and any optional screenshot before sharing. Remove credentials, personal details and private URLs. The demo masks common sensitive patterns, but free text can still identify people.

Feedback is optional. Submit a reviewed report through [GitHub Issues](https://github.com/Artem7898/ai-agents-platform/issues/new) if you wish. GitHub may require sign-in. Report security concerns privately using the [security policy](https://github.com/Artem7898/ai-agents-platform/blob/main/SECURITY.md#reporting-a-vulnerability).

## Other platform capabilities

- The [guest ticket examples](console.md#interactive-platform-demo) also cover handoff and rejection without receipts, model settings, token limits and usage counters.
- The separate [browser sandbox](console.md#browser-sandbox) records transitions in PostgreSQL. The [Solana exercise](console.md#solana-recovery) reconciles four synthetic transfers against stored receipts. Both require their own host access.
- The [supervised pilot](commercial-pilot.md) has model qualification and operator access rules. The [worker crash experiment](recovery-evidence-demo.md) uses a separate process. Neither runs as part of a guest visit.
