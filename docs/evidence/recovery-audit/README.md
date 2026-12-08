# Recovery Safety, Independent Evidence and Human-Centered UX

Verified application revision: [`cc7365da400732ba22be6998a9b14d29f9b03567`](https://github.com/Artem7898/ai-agents-platform/commit/cc7365da400732ba22be6998a9b14d29f9b03567). The proof was collected from that clean commit, with matching before/after source fingerprints.

[Verification summary](verification.json) · [Full pytest results](pytest-results.xml) · [Offline verification](offline-verification.json) · [Reviewed checksums](checksums.json)

- 218 baseline checks passed against the merged PR #17 implementation. Two additional regression cases reproduced the late-evidence retry and exhausted-queue starvation gaps before their fixes.
- All **1426 PostgreSQL tests passed**, including actual Chromium checks, with zero failures or skips. This adds 135 Python cases to the previous 1291-test baseline.
- All **40 frontend tests passed**, along with build/typecheck, formatting, Ruff, Pyright, migration consistency and isolated wheel checks.
- A fresh collector ran all five independent-provider failure scenarios; the standalone verifier then checked the resulting bundle from outside the checkout using its pinned manifest digest.

## Verify the fresh bundle

From this repository checkout containing the published bundle:

```sh
python -I scripts/verify_effects_evidence.py docs/evidence/recovery-audit/bundle \
  --expected-manifest-sha256 8d2331a30c26f2099e121eb4c8421c09046529650d65b2401f0bdcd7c72248e2
```

This command uses Python's standard library and does not need Django configuration, PostgreSQL, provider keys or a running application. The [bundle manifest](bundle/manifest.json) covers source provenance, JUnit, five scenario records and the killed worker's log. The verifier checks counts against actual request/receipt lists, cross-identities, the complete state chain, acceptance/crash/lease/replacement chronology and content hashes.

| Scenario | Send requests | Lookups | Simulated deliveries |
| --- | ---: | ---: | ---: |
| Accepted → worker SIGKILL → recovery | 1 | 1 | 1 |
| Empty delayed lookup → reviewed retry → late acceptance | 1 | 3 | 1 |
| Unknown lookup → reviewed reconciliation → late acceptance | 1 | 3 | 1 |
| Authoritative rejection → reviewed retry | 2 | 1 | 1 |
| Negative control without provider deduplication | 2 | 0 | 2 |

The receiver uses SQLite outside the application PostgreSQL database. These are actual local HTTP requests and simulated acceptance/delivery records. They do not certify real email delivery or a production provider's guarantees. Unsigned hashes establish integrity and consistency; even a pinned digest is not external attestation.

To produce your own fresh bundle, follow the [English reproduction guide](../../recovery-evidence-demo.md). IDs, times and hashes of a new run will differ. To see implemented versus deferred audit items, use the [audit matrix](../../audits/recovery-evidence-ux.md).

The real provider pilot remains deferred by the user's choice. No external notifications were sent and no independent engineer review is claimed. The KumoMTA result is a [pinned source review](../../research/kumomta-evidence-completeness.md), not an SMTP runtime test.
