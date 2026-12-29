# Triage operator queue

English · [Русский](triage-operator-queue-ru.md)

`/console/triage/` shows a dedicated queue of runs awaiting decisions and a history of finished runs. Older pending tickets stay visible even after 50 other tickets finish. Existing workflows and frozen V1 contracts are preserved. V2 adds explicit decisions to confirm, hand off to a person, or reject.

## Acknowledged pilot handoffs

For [policy-bound commercial runs](commercial-pilot.md), the owner tracks outstanding transfers with `scope=outgoing`. The designated recipient uses `scope=handoffs` and `scope=accepted`. These views require current team access and the matching policy. The recipient sees the assigned ticket and decision, without general access to the workflow or model recommendation. An authorized operator can also route an eligible failed classification for manual handling.

The receiving user must be different from the sender. A CSRF-protected `POST /console/api/triage/runs/<run UUID>/accept-handoff/` acknowledges delivery once, even on a repeated click. It does not indicate resolution or create a classification receipt. Reconcile pending transfers before changing policy pins. Legacy dispositions remain local decisions.

## Pages and access

`GET /console/api/triage/runs/?scope=queue&limit=50` returns pending runs ordered by the time of their latest recorded transition to `waiting_human`, then by UUID. A legacy run without that event uses its immutable `created_at`. Lease updates leave the queue order intact. `scope=history` selects only `completed`, `failed`, and `cancelled` runs and sorts by creation time and UUID in descending order.

`next_cursor` is opaque. The server signs it, binds it to the current user and queue scope, and expires it after one day. Pass it unchanged as the `cursor` parameter. Page sizes range from 1 to 100. For a stable result set, the cursor neither skips nor repeats records. State changes can alter the queue between pages. Pagination does not provide a transactional snapshot. Access is checked again on every page.

Use `selected=<run UUID>` to keep a selected ticket's receipt visible after its run finishes and leaves the queue. This projection applies the same ownership and assignment checks. For another owner's run or a run with revoked access, `selected` is `null`.

By default, access is limited to the workflow owner, including when the user is staff. Delegation requires both active membership and an active assignment for the specific triage run. Team roles grant access only to the assigned review. They do not grant access to the workflow, agent settings, runtime, billing, or arbitrary tools.

## Grant access

Run `triage_access` on a trusted local administrative host with database access. The `--owner` parameter provides no remote authentication. The command has no public HTTP endpoint. Use existing active Django accounts.

Run this Bash example from the repository root:

```bash
set -euo pipefail
read -r -p 'Владелец workflow: ' TRIAGE_OWNER
read -r -p 'Существующий оператор: ' TRIAGE_REVIEWER
read -r -p 'UUID существующего triage-запуска: ' TRIAGE_ACCESS_RUN_ID

TRIAGE_TEAM_JSON="$(uv run --frozen python manage.py triage_access create-team \
  --owner "$TRIAGE_OWNER" --name 'Soporte' | tail -n 1)"
TRIAGE_TEAM_ID="$(printf '%s' "$TRIAGE_TEAM_JSON" | uv run --frozen python -c \
  'import json,sys; print(json.load(sys.stdin)["id"])')"

uv run --frozen python manage.py triage_access grant \
  --owner "$TRIAGE_OWNER" --team "$TRIAGE_TEAM_ID" --user "$TRIAGE_REVIEWER"
uv run --frozen python manage.py triage_access assign \
  --owner "$TRIAGE_OWNER" --team "$TRIAGE_TEAM_ID" \
  --run-id "$TRIAGE_ACCESS_RUN_ID" --user "$TRIAGE_REVIEWER"
```

Omit `--user` from `assign` to let any active member of the assigned team decide. A new assignment deactivates the previous one and preserves its actor and identity. The owner can still make a decision.

Revoke membership:

```bash
uv run --frozen python manage.py triage_access revoke \
  --owner "$TRIAGE_OWNER" --team "$TRIAGE_TEAM_ID" --user "$TRIAGE_REVIEWER"
```

## Decisions and revocation

The transaction that creates the resume command also stores a `TriageReviewDecision` with the user, owner, run ID, command ID, assignment ID, node, and input SHA-256. The audit record omits the ticket text and note. ORM services leave the decision history immutable.

Before `resume`, the worker rechecks user activity, current assignment, membership, ownership, and the input hash. If access is revoked before processing, the command ends without resuming the run. The run stays pending, and the `triage_review_revoked` event contains only internal identifiers. The owner can make a fresh decision. Legacy commands without the new audit ID are checked against the current owner and keep their original schema and input.

This check happens before the run resumes. Revoking access after execution begins cannot undo an external operation that has already been accepted. Individual tools also need resource and provider checks before use. This check provides no general exactly-once guarantee.

The public V1 form and the `ConfirmedCategoryV1` contract still require `approved=true`. For compatibility with frozen V1 graphs, an internal owner call can pass a separate, strictly typed negative decision with `approved=false`, a known category, and a bounded note. The decision is saved as a refusal and follows the original branch without writing. Only the owner can pass it. It does not count as confirmation and cannot satisfy the save tool contract. The string `"false"` and the number `0` are rejected. V2 allows `handoff` or `reject` only with `approved=false`, an empty category, and a nonempty reason. These decisions cannot authorize a write to the test helpdesk. A handoff records an outcome for manual handling. It does not deliver the ticket automatically to another operator.

## Regression coverage

`tests/integration/test_triage_console.py` covers an older waiting ticket after 50 completed tickets, identical timestamps across pages, cursor signature and scope, queries for two owners, explicit assignments, revocation before a decision and in the worker, conflicting decisions, immutable history, and the V1/V2 contracts. `frontend/src/pages/Triage.test.tsx` covers pagination and history, keeping the selected receipt visible, and V2 rejection without write authorization.
