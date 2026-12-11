# Commercial launch plan audit and local implementation

English · [Русский](local-commercial-plan-2026-12-10-ru.md)

This audit is dated December 10, 2026, and covers sections **1–5** of the supplied
commercial launch plan. The baseline is `main` at
[`511890a643cf1d3d9b59896f3a9421ceb923e21b`](https://github.com/Artem7898/ai-agents-platform/commit/511890a643cf1d3d9b59896f3a9421ceb923e21b),
including merged PR #21. The earlier SHA `ff181cf…` in the plan predates that
baseline. The audit assesses the code and local contracts. It did not include
a commercial deployment.

## Existing implementation

| Plan item | Baseline implementation | Decision |
| --- | --- | --- |
| Spanish-language ticket triage with human confirmation | Triage V1/V2, dedicated review grants, fixtures, checkpoints, and recovery | Preserve the working scenario and its independent checks |
| Accounting for retries, repairs, and unknown usage | Ledger of physical LLM attempts, owner quotas, reservations, and reconciliation | Add a separate trial association while keeping the existing ledger |
| Subscriptions and capped overages | PlanVersion, Subscription, BillingPeriod, Invoice, and manual PaymentReceipt | Preserve versioned plans, test/live separation, and historical records |
| Model connections and BYOK | 22 profiles, protected server-only keys, and masked metadata | Preserve the connections and add authorization for the selected workspace |
| Model catalog and account authorization | Model capability and price metadata, plus OpenRouter and Hugging Face PKCE flows | Reuse the implementation and leave real accounts disconnected |
| Fallback and endpoint policy | Exact allowlist, frozen targets, and live revocation | Preserve the current restrictions and per-attempt accounting |
| Local GGUF | Portable llama.cpp configuration with digest verification | Preserve the existing setup. It requires neither new GPU hardware nor a weights download for this work |
| Basic authentication | Django sessions, Token API, and login, logout, password change, and profile endpoints | Add local self-service on top of the existing contract |

## What the local implementation adds

| Missing item | Implementation | Limits |
| --- | --- | --- |
| Customer workspace | Workspace and Membership with owner, admin, operator, and billing roles and an immutable owner anchor | One workspace per owner. Existing foreign keys stay in their original tables |
| API tenant scope | Checks for `X-Workspace-ID`, resource ownership, and action authorization | `request.user` retains the actual actor. A customer admin gains no staff privileges |
| Worker tenant scope | Immutable SaasRunScope and SaasCommandAuthorization with live membership checks | Triage review still requires its own assignment |
| Compatibility with existing runs | Explicit GrandfatherRun entries during opt-in, without automatic owner backfill | A new managed run requires scope. Snapshots and financial history stay intact |
| Registration and local verification | Separate identity and a new user who stays inactive until token verification | The verification source is `local`. This does not verify ownership of a real mailbox |
| Password recovery | Expiring single-use tokens, password validators, and revocation of prior sessions and API tokens | SMTP and email delivery are outside the local flow |
| Invitations | An authorized member assigns the role. A matching verified account accepts | The invitation token grants no ability to sign in as another user |
| Account command protections | CSRF, strict bounded JSON, rate limits, and generic accepted responses | The local shared-cache contract leaves public sign-up protection to the deployment |
| Local messages | Encrypted outbox with separate Fernet keys and access through a trusted CLI command | No public inbox or tokens in API responses. Encrypted payloads are stored in the database |
| One-time trial | Separate TrialGrant for exactly 14×24 hours, with immutable UTC dates and policy version | A unique workspace or email address does not establish that a company is unique |
| Trial limits | Accepted runs, physical LLM attempts, tokens, members, workflows, concurrency, and platform cost | The default policy is for local verification. Commercial pricing is a separate decision |
| BYOK and the trial | Customer keys remain subject to the deadline and platform quotas | BYOK usage charged by the customer's provider is accounted for separately from platform cost |
| Unknown cost | Platform-funded cloud usage requires a known USD rate. Unknown usage keeps its reservation | Application reservations cannot guarantee an absolute cap on a third-party provider bill |
| Admission of tool-only workflows | Checks on creation, resume, claim, and immediately before the action | Trial admission still applies with `BILLING_ENABLED=false` |
| Access expiration | `waiting_access` and explicit resume of the same run | Checkpoints and operation keys are preserved, so recovery can continue the original run |
| Worker for external operations | Immutable link from intent to the originating command, plus actor and admission checks before a new send | Reconciliation of an already sent operation remains available after trial expiration |
| Late accounting | Settlement and reconciliation use the original TrialGrant | Past usage stays out of the next paid period |
| Workspace closure | The owner can close the workspace irreversibly without deleting the ledger, deduplication records, or history | Other copies of personal data are outside the scope of local closure |
| Managed export | Bounded metadata JSON with explicit scope and truncation | Full personal data export is pending |
| Customer experience | Local forms, workspace, role and trial screens, and a held-run state | The new Spanish screens cover only part of the existing console |

Technical guides are available in [English](../local-saas.md) and [Russian](../local-saas-ru.md).

## Open work

Built-in MFA and recovery codes, full Spanish localization, complete personal
data export, and preventing duplicate sign-ups by the same company are separate
tasks. The local email verification flow does not provide MFA. Use this mode
only in an isolated local environment until those tasks are complete. A public
SaaS deployment requires separate acceptance.

The PR did not cover real service accounts, payouts, charges, email delivery,
verification of a real mailbox, infrastructure, pilot companies, or legal
acceptance. The detailed external integration plan is in a separate file outside
this branch. Existing project adapters are preserved. New live integrations are
outside the scope of this work.

## Three weaknesses in the original plan

1. **A trial deadline does not cap costs.** Separate quotas and persistent holds
   cover unknown outcomes, retries, and BYOK. A monthly price needs measured
   costs to establish sustainable economics.
2. **A workspace name does not establish isolation.** Isolation requires checks
   at collection and object level, validation of related resources, the actual
   actor in the command journal, and revocation before worker dispatch.
   Reassigning historical owners would corrupt the record.
3. **Local success does not establish market readiness.** Mocks cannot measure
   the quality of real model weights. A local outbox does not confirm delivery,
   and a manually recorded test receipt does not establish that a charge was
   made. These outcomes have separate acceptance criteria.

## Verification

New tests cover workspace isolation, roles, access revocation, local tokens and
invitations, trial deadlines and quotas, PostgreSQL locks, and accounting against
the original grant. Regression testing includes existing recovery, triage,
provider, usage, billing, and browser scenarios. See the PR description and CI
for exact test results. Real delivery and payment require separate evidence.
