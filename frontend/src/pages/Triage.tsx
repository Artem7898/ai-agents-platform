import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  ArrowRight,
  Check,
  CheckCheck,
  ClipboardCheck,
  FileText,
  Info,
  Pencil,
  RefreshCw,
  Sparkles,
} from "lucide-react";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorNotice,
  Field,
  PageHeader,
  Spinner,
} from "../components/ui";
import { api, ApiError } from "../lib/api";
import { useI18n } from "../lib/i18n";
import "./triage.css";

export type TriageCategory =
  "Facturación" | "Acceso" | "Soporte técnico" | "Otros";

type TriageScope = "queue" | "manual" | "history";

export interface TriageRun {
  id: string;
  status: string;
  schema_version?: number;
  waiting_since?: string | null;
  ticket_id: string;
  text: string;
  classification: {
    category: TriageCategory | null;
    reason: string;
    outcome?: "classify" | "handoff" | "reject";
  } | null;
  classification_failure?: "invalid_structured_output";
  manual_review?: { action: "handoff"; submitted_at: string } | null;
  confirmation: {
    approved: boolean;
    category: TriageCategory | null;
    note: string;
    action?: "confirm" | "handoff" | "reject";
  } | null;
  review_actor?: {
    id: string;
    username: string;
    submitted_at: string;
    decision_id?: string;
    revoked?: boolean;
  } | null;
  waiting_for_approval: boolean;
  created_at: string;
  updated_at: string;
  receipt: Record<string, unknown> | null;
}

export interface TriageRunsResponse {
  enabled: boolean;
  categories: TriageCategory[];
  results: TriageRun[];
  scope?: TriageScope;
  next_cursor?: string | null;
  selected?: TriageRun | null;
}

interface DecisionDraft {
  action: "confirm" | "handoff" | "reject";
  correcting: boolean;
  category: TriageCategory;
  note: string;
  error: string;
  submitted: boolean;
}

const POLL_DELAY_MS = 3000;
const MAX_POLLS = 40;
const terminalStatuses = new Set([
  "succeeded",
  "completed",
  "failed",
  "cancelled",
  "canceled",
  "expired",
]);
const statusLabels: Record<string, string> = {
  pending: "Queued",
  created: "Created",
  queued: "Queued",
  running: "In progress",
  waiting: "Awaiting review",
  waiting_for_approval: "Awaiting review",
  waiting_approval: "Awaiting review",
  waiting_human: "Under human review",
  paused: "Paused",
  succeeded: "Completed",
  completed: "Completed",
  failed: "Failed",
  cancelled: "Cancelled",
  canceled: "Cancelled",
  expired: "Expired",
};
const categoryLabels: Record<TriageCategory, string> = {
  Facturación: "Billing and payments",
  Acceso: "Access",
  "Soporte técnico": "Technical support",
  Otros: "Other",
};

function statusLabel(run: TriageRun) {
  if (run.classification_failure)
    return run.manual_review
      ? "Sent for manual review"
      : "Manual review required";
  if (run.waiting_for_approval) return "Awaiting review";
  return statusLabels[run.status] ?? run.status;
}

function requestError(error: unknown, saving: boolean) {
  if (error instanceof ApiError) {
    if (error.status === 0)
      return "Could not connect to the server. Check your connection and try again.";
    if (error.status === 401 || error.status === 403)
      return "Your session or permissions do not allow this action. Sign in again if needed.";
    if (error.status === 409)
      return "The ticket changed or a decision was already submitted. Refresh to check its status.";
  }
  return saving
    ? "The decision could not be saved. Your changes are still available. Try again."
    : "Could not refresh the tickets. Try again.";
}

const receiptLabels: Record<string, string> = {
  id: "Receipt ID",
  receipt_id: "Receipt ID",
  idempotency_key: "Save key",
  payload_hash: "Decision fingerprint",
  ticket_id: "Ticket",
  run_id: "Run ID",
  category: "Final category",
  final_category: "Final category",
  note: "Operator note",
  operator_note: "Operator note",
  approved: "Confirmed",
  saved_at: "Saved at",
  created_at: "Created at",
  saved: "Saved",
};

function receiptValue(
  key: string,
  value: unknown,
  { locale, t }: ReturnType<typeof useI18n>,
): string {
  if (value === null || value === undefined || value === "") return "—";
  if (value === true) return t("Yes");
  if (value === false) return t("No");
  if (typeof value === "string") {
    if (
      (key === "category" || key === "final_category") &&
      Object.hasOwn(categoryLabels, value)
    )
      return t(categoryLabels[value as TriageCategory]);
    if (key === "saved_at" || key === "created_at") {
      const date = new Date(value);
      if (Number.isFinite(date.getTime())) return date.toLocaleString(locale);
    }
  }
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

export default function Triage() {
  const i18n = useI18n();
  const { locale, t } = i18n;
  const [data, setData] = useState<TriageRunsResponse | null>(null);
  const [selectedId, setSelectedId] = useState("");
  const selectedRef = useRef("");
  selectedRef.current = selectedId;
  const [scope, setScope] = useState<TriageScope>("queue");
  const [cursor, setCursor] = useState<string | null>(null);
  const [previousCursors, setPreviousCursors] = useState<(string | null)[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [refreshCycle, setRefreshCycle] = useState(0);
  const [pollStopped, setPollStopped] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, DecisionDraft>>({});
  const [busyRuns, setBusyRuns] = useState<Set<string>>(new Set());
  const pending = useRef(new Map<string, AbortController>());
  const requestKeys = useRef(
    new Map<string, { payload: string; key: string }>(),
  );
  const acknowledged = useRef(new Set<string>());
  const mounted = useRef(true);
  const correctionSelect = useRef<HTMLSelectElement>(null);

  useEffect(() => {
    mounted.current = true;
    const requests = pending.current;
    return () => {
      mounted.current = false;
      requests.forEach((controller) => controller.abort());
      requests.clear();
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    let polls = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    setPollStopped(false);

    const load = async () => {
      if (!active) return;
      setRefreshing(true);
      let keepPolling = true;
      try {
        const query = new URLSearchParams({ scope });
        if (cursor) query.set("cursor", cursor);
        if (selectedRef.current) query.set("selected", selectedRef.current);
        const response = await api<TriageRunsResponse>(
          `triage/runs/?${query}`,
          {
            signal: controller.signal,
          },
        );
        if (!active) return;
        setData(response);
        for (const run of [
          ...response.results,
          ...(response.selected ? [response.selected] : []),
        ]) {
          if (run.review_actor?.revoked && acknowledged.current.has(run.id)) {
            acknowledged.current.delete(run.id);
            requestKeys.current.delete(run.id);
            setDrafts((current) => ({
              ...current,
              [run.id]: {
                ...current[run.id],
                submitted: false,
                error:
                  "The previous authorization was revoked. Check the status and submit a new decision.",
              },
            }));
          }
        }
        setSelectedId((current) =>
          response.results.some((run) => run.id === current) ||
          response.selected?.id === current
            ? current
            : (response.results[0]?.id ?? ""),
        );
        setLoadError("");
        keepPolling =
          response.enabled &&
          [
            ...response.results,
            ...(response.selected ? [response.selected] : []),
          ].some((run) => !run.receipt && !terminalStatuses.has(run.status));
      } catch (error) {
        if (!active || controller.signal.aborted) return;
        setLoadError(requestError(error, false));
      } finally {
        if (active) {
          setLoading(false);
          setRefreshing(false);
          polls += 1;
          if (keepPolling && polls < MAX_POLLS)
            timer = setTimeout(load, POLL_DELAY_MS);
          else if (keepPolling) setPollStopped(true);
        }
      }
    };
    void load();
    return () => {
      active = false;
      controller.abort();
      clearTimeout(timer);
    };
  }, [refreshCycle, scope, cursor]);

  const selected =
    data?.results.find((run) => run.id === selectedId) ??
    (data?.selected?.id === selectedId ? data.selected : undefined);
  const draft = selected
    ? (drafts[selected.id] ?? {
        action:
          selected.classification?.outcome === "handoff" ||
          selected.classification?.outcome === "reject"
            ? selected.classification.outcome
            : "confirm",
        correcting: !selected.classification?.category,
        category: selected.classification?.category ?? "Otros",
        note: "",
        error: "",
        submitted: false,
      })
    : null;
  const correcting = draft?.correcting ?? false;

  useEffect(() => {
    if (correcting) correctionSelect.current?.focus();
  }, [correcting, selectedId]);

  const updateDraft = (change: Partial<DecisionDraft>) => {
    if (!selected || !draft) return;
    setDrafts((current) => ({
      ...current,
      [selected.id]: { ...draft, ...change },
    }));
  };

  const selectScope = (next: TriageScope) => {
    if (next === scope && !cursor) return;
    setScope(next);
    setCursor(null);
    setPreviousCursors([]);
    setSelectedId("");
  };

  const submitDecision = async (event?: FormEvent<HTMLFormElement>) => {
    event?.preventDefault();
    if (
      !selected ||
      !draft ||
      !data?.enabled ||
      !selected.waiting_for_approval ||
      !selected.classification ||
      selected.confirmation ||
      draft.submitted ||
      pending.current.has(selected.id)
    )
      return;
    const category = draft.correcting
      ? draft.category
      : selected.classification.category;
    const action = selected.schema_version === 2 ? draft.action : "confirm";
    if (
      action === "confirm" &&
      (!category || !data.categories.includes(category))
    ) {
      updateDraft({ error: "Choose a valid category." });
      return;
    }
    if (action !== "confirm" && !draft.note.trim()) {
      updateDraft({
        error: "Explain why you are handing off or rejecting this ticket.",
      });
      return;
    }
    const body = {
      ...(selected.schema_version === 2 ? { action } : {}),
      approved: action === "confirm",
      category: action === "confirm" ? category : null,
      note: draft.correcting || action !== "confirm" ? draft.note.trim() : "",
    };
    await saveDecision("confirm", body);
  };

  const saveDecision = async (
    endpoint: "confirm" | "manual-review",
    body: Record<string, unknown>,
  ) => {
    if (
      !selected ||
      !draft ||
      !data?.enabled ||
      draft.submitted ||
      pending.current.has(selected.id)
    )
      return;
    const id = selected.id;
    const payload = `${endpoint}:${JSON.stringify(body)}`;
    let request = requestKeys.current.get(id);
    if (!request || request.payload !== payload) {
      request = { payload, key: crypto.randomUUID() };
      requestKeys.current.set(id, request);
    }
    const controller = new AbortController();
    pending.current.set(id, controller);
    setBusyRuns((current) => new Set(current).add(id));
    setDrafts((current) => ({ ...current, [id]: { ...draft, error: "" } }));
    try {
      await api<{ run_id: string; status: string }>(
        `triage/runs/${encodeURIComponent(id)}/${endpoint}/`,
        {
          method: "POST",
          body,
          headers: { "Idempotency-Key": request.key },
          signal: controller.signal,
        },
      );
      if (!mounted.current || controller.signal.aborted) return;
      if (endpoint === "confirm") acknowledged.current.add(id);
      setDrafts((current) => ({
        ...current,
        [id]: { ...current[id], submitted: true, error: "" },
      }));
      setRefreshCycle((current) => current + 1);
    } catch (error) {
      if (!mounted.current || controller.signal.aborted) return;
      setDrafts((current) => ({
        ...current,
        [id]: { ...current[id], error: requestError(error, true) },
      }));
    } finally {
      pending.current.delete(id);
      if (mounted.current)
        setBusyRuns((current) => {
          const next = new Set(current);
          next.delete(id);
          return next;
        });
    }
  };

  const busy = selected ? busyRuns.has(selected.id) : false;
  const canReview = Boolean(
    selected?.waiting_for_approval &&
    selected.classification &&
    !selected.confirmation &&
    !selected.receipt &&
    !draft?.submitted,
  );

  return (
    <div className="triage-page">
      <PageHeader
        title={t("Review tickets")}
        description={t(
          "Confirm or correct the proposed category. Send tickets with failed classifications for manual review.",
        )}
        actions={
          <Button
            onClick={() => setRefreshCycle((current) => current + 1)}
            disabled={refreshing}
            aria-label={t("Refresh tickets")}
          >
            <RefreshCw size={16} aria-hidden="true" />
            {t("Refresh")}
          </Button>
        }
      />
      {data?.enabled && (
        <div className="triage-view-controls" aria-label={t("Ticket views")}>
          <Button
            aria-pressed={scope === "queue"}
            onClick={() => selectScope("queue")}
          >
            {t("Pending review")}
          </Button>
          <Button
            aria-pressed={scope === "manual"}
            onClick={() => selectScope("manual")}
          >
            {t("Manual review")}
          </Button>
          <Button
            aria-pressed={scope === "history"}
            onClick={() => selectScope("history")}
          >
            {t("History")}
          </Button>
          <Button
            disabled={refreshing || previousCursors.length === 0}
            onClick={() => {
              setCursor(previousCursors.at(-1) ?? null);
              setPreviousCursors((current) => current.slice(0, -1));
              setSelectedId("");
            }}
          >
            {t("Previous page")}
          </Button>
          <Button
            disabled={refreshing || !data.next_cursor}
            onClick={() => {
              setPreviousCursors((current) => [...current, cursor]);
              setCursor(data.next_cursor ?? null);
              setSelectedId("");
            }}
          >
            {t("Next page")}
          </Button>
        </div>
      )}
      <ErrorNotice message={t(loadError)} />
      {loading ? (
        <Card className="triage-loading">
          <Spinner />
          <span>{t("Loading tickets…")}</span>
        </Card>
      ) : data && !data.enabled ? (
        <Card>
          <EmptyState
            icon={Info}
            title={t("Ticket review is disabled")}
            description={t(
              "An administrator must enable ticket review before tickets and decisions can appear here.",
            )}
          />
        </Card>
      ) : data && data.results.length === 0 && !selected ? (
        <Card>
          <EmptyState
            icon={ClipboardCheck}
            title={
              scope === "history"
                ? t("No finished runs")
                : scope === "manual"
                  ? t("No tickets awaiting manual review")
                  : t("No tickets to review")
            }
            description={
              scope === "history"
                ? t("Completed, failed and cancelled runs appear here.")
                : scope === "manual"
                  ? t(
                      "Tickets appear here after automatic classification retries are exhausted.",
                    )
                  : t(
                      "Runs awaiting your decision appear here. Refresh the list after the model proposes a result.",
                    )
            }
          />
        </Card>
      ) : selected && draft ? (
        <>
          <div className="triage-demo-note">
            <Info size={18} aria-hidden="true" />
            <p>
              <strong>{t("Human review required.")}</strong>{" "}
              {t(
                "The model proposes a category. You decide which category is saved.",
              )}
            </p>
          </div>
          <div className="triage-layout">
            <Card className="triage-inbox">
              <div className="triage-section-heading">
                <h3>{t("Tickets")}</h3>
                <span>{data!.results.length.toLocaleString(locale)}</span>
              </div>
              <p className="triage-inbox-description">
                {scope === "queue"
                  ? t(
                      "Tickets awaiting review, oldest first. Finished runs are in History.",
                    )
                  : scope === "manual"
                    ? t(
                        "Tickets with failed classification, oldest failure first.",
                      )
                    : t("Finished runs that have left the review queue.")}
              </p>
              <ul
                className="triage-run-list"
                aria-label={t("Available tickets")}
              >
                {data!.results.map((run) => (
                  <li key={run.id}>
                    <button
                      className={`triage-run ${selectedId === run.id ? "is-selected" : ""}`}
                      onClick={() => setSelectedId(run.id)}
                      aria-pressed={selectedId === run.id}
                    >
                      <span className="triage-run-top">
                        <strong>
                          {run.ticket_id || t("Ticket without a reference")}
                        </strong>
                        {run.receipt ? (
                          <CheckCheck
                            size={17}
                            aria-label={t("Has a saved receipt")}
                          />
                        ) : (
                          <ArrowRight size={16} aria-hidden="true" />
                        )}
                      </span>
                      <span className="triage-run-preview">{run.text}</span>
                      <span className="triage-run-bottom">
                        <span>{t(statusLabel(run))}</span>
                        {run.classification?.category && (
                          <span>
                            {t(categoryLabels[run.classification.category])}
                          </span>
                        )}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            </Card>
            <div className="triage-detail">
              <Card className="triage-request-card">
                <div className="triage-detail-heading">
                  <div>
                    <span className="triage-eyebrow">{t("Ticket input")}</span>
                    <h3>
                      {selected.ticket_id || t("Ticket without a reference")}
                    </h3>
                  </div>
                  <Badge status={selected.status}>
                    {t(statusLabel(selected))}
                  </Badge>
                </div>
                <p className="triage-request-text">{selected.text}</p>
                <dl className="triage-run-metadata">
                  <div>
                    <dt>{t("Run ID")}</dt>
                    <dd>
                      <code>{selected.id}</code>
                    </dd>
                  </div>
                  <div>
                    <dt>{t("Status")}</dt>
                    <dd>
                      {t(statusLabels[selected.status] ?? selected.status)}
                    </dd>
                  </div>
                </dl>
              </Card>
              <Card className="triage-recommendation-card">
                <div className="triage-icon-heading">
                  <span className="triage-step-icon">
                    <Sparkles size={20} aria-hidden="true" />
                  </span>
                  <div>
                    <span className="triage-eyebrow">
                      {t("Model proposal")}
                    </span>
                    <h3>{t("Recommendation")}</h3>
                  </div>
                </div>
                {selected.classification ? (
                  <>
                    <span className="triage-category">
                      {selected.classification.category
                        ? t(categoryLabels[selected.classification.category])
                        : selected.classification.outcome === "reject"
                          ? t("Proposed action: reject")
                          : t("Proposed action: human review")}
                    </span>
                    <p className="triage-reason">
                      {selected.classification.reason}
                    </p>
                  </>
                ) : selected.classification_failure ? (
                  <p className="triage-copy">
                    {t(
                      "The model did not return a valid classification after automatic retries.",
                    )}
                  </p>
                ) : (
                  <p className="triage-copy">
                    {terminalStatuses.has(selected.status)
                      ? t("The run ended without a classification.")
                      : t(
                          "The classification is not available yet. Status updates automatically.",
                        )}
                  </p>
                )}
              </Card>
              <Card className="triage-decision-card">
                <div className="triage-icon-heading">
                  <span className="triage-step-icon triage-human-icon">
                    <ClipboardCheck size={20} aria-hidden="true" />
                  </span>
                  <div>
                    <span className="triage-eyebrow">{t("Human review")}</span>
                    <h3>{t("Your decision")}</h3>
                  </div>
                </div>
                {selected.review_actor?.revoked && (
                  <p className="triage-copy" role="alert">
                    {t(
                      "The previous authorization was revoked. A new decision is required.",
                    )}
                  </p>
                )}
                {selected.classification_failure ? (
                  <div className="triage-decision-form">
                    {selected.manual_review ? (
                      <p role="status" className="triage-copy">
                        {t("Manual review handoff recorded.")}
                      </p>
                    ) : (
                      <>
                        <p className="triage-copy">
                          {t(
                            "Read the ticket and record the handoff for manual review.",
                          )}
                        </p>
                        <ErrorNotice message={t(draft.error)} />
                        <Button
                          onClick={() => void saveDecision("manual-review", {})}
                          disabled={busy || draft.submitted}
                        >
                          {t("Send for manual review")}
                        </Button>
                      </>
                    )}
                  </div>
                ) : canReview ? (
                  <form
                    className="triage-decision-form"
                    onSubmit={submitDecision}
                  >
                    <ErrorNotice message={t(draft.error)} />
                    {selected.schema_version === 2 && (
                      <Field label={t("Operator action")}>
                        <select
                          value={draft.action}
                          onChange={(event) =>
                            updateDraft({
                              action: event.target
                                .value as DecisionDraft["action"],
                              error: "",
                            })
                          }
                          disabled={busy}
                        >
                          <option value="confirm">
                            {t("Confirm category")}
                          </option>
                          <option value="handoff">
                            {t("Hand off to a human")}
                          </option>
                          <option value="reject">
                            {t("Reject without saving")}
                          </option>
                        </select>
                      </Field>
                    )}
                    {selected.schema_version === 2 &&
                    draft.action !== "confirm" ? (
                      <>
                        <Field
                          label={t("Decision reason")}
                          hint={t(
                            "Required. This action does not write to the destination.",
                          )}
                        >
                          <textarea
                            value={draft.note}
                            onChange={(event) =>
                              updateDraft({ note: event.target.value })
                            }
                            disabled={busy}
                            maxLength={1000}
                            required
                            rows={3}
                          />
                        </Field>
                        <Button type="submit" variant="primary" disabled={busy}>
                          {busy
                            ? t("Submitting…")
                            : draft.action === "handoff"
                              ? t("Hand off to a human")
                              : t("Reject without saving")}
                        </Button>
                      </>
                    ) : draft.correcting ? (
                      <>
                        <Field label={t("Final category")}>
                          <select
                            ref={correctionSelect}
                            value={draft.category}
                            onChange={(event) =>
                              updateDraft({
                                category: event.target.value as TriageCategory,
                              })
                            }
                            disabled={busy}
                            required
                          >
                            {data!.categories.map((category) => (
                              <option key={category} value={category}>
                                {t(categoryLabels[category])}
                              </option>
                            ))}
                          </select>
                        </Field>
                        <Field
                          label={t("Correction reason")}
                          hint={t(
                            "Optional. This note will be sent with your decision.",
                          )}
                        >
                          <textarea
                            value={draft.note}
                            onChange={(event) =>
                              updateDraft({ note: event.target.value })
                            }
                            disabled={busy}
                            maxLength={1000}
                            rows={3}
                          />
                        </Field>
                        <div className="triage-actions">
                          <Button
                            type="submit"
                            variant="primary"
                            disabled={busy}
                          >
                            {busy ? (
                              <Spinner />
                            ) : (
                              <Check size={17} aria-hidden="true" />
                            )}
                            {busy ? t("Submitting…") : t("Save correction")}
                          </Button>
                          <Button
                            onClick={() =>
                              updateDraft({ correcting: false, error: "" })
                            }
                            disabled={busy}
                          >
                            {t("Cancel")}
                          </Button>
                        </div>
                      </>
                    ) : (
                      <>
                        <p className="triage-copy">
                          {t("Is the proposed category correct?")}
                        </p>
                        <div className="triage-actions">
                          <Button
                            type="submit"
                            variant="primary"
                            disabled={busy}
                          >
                            {busy ? (
                              <Spinner />
                            ) : (
                              <Check size={17} aria-hidden="true" />
                            )}
                            {busy ? t("Submitting…") : t("Confirm")}
                          </Button>
                          <Button
                            onClick={() =>
                              updateDraft({ correcting: true, error: "" })
                            }
                            disabled={busy}
                          >
                            <Pencil size={16} aria-hidden="true" />
                            {t("Correct category")}
                          </Button>
                        </div>
                      </>
                    )}
                  </form>
                ) : selected.confirmation || draft.submitted ? (
                  <div className="triage-submitted" role="status">
                    <Check size={19} aria-hidden="true" />
                    <div>
                      <strong>
                        {selected.receipt
                          ? t("Decision recorded")
                          : t("Decision received")}
                      </strong>
                      <p>
                        {selected.confirmation?.approved === false
                          ? t(
                              "The ticket was handed off or rejected without writing to an external system.",
                            )
                          : selected.receipt
                            ? t("The saved receipt is available below.")
                            : t("Waiting for the server to save the receipt.")}
                      </p>
                      {selected.confirmation?.category && (
                        <p>
                          {t("Final category: {category}", {
                            category: t(
                              categoryLabels[selected.confirmation.category],
                            ),
                          })}
                        </p>
                      )}
                      {selected.confirmation?.note && (
                        <p>
                          {t("Note: {note}", {
                            note: selected.confirmation.note,
                          })}
                        </p>
                      )}
                      {selected.review_actor && (
                        <p>
                          {t("Last decision submitted by: {name}", {
                            name: selected.review_actor.username,
                          })}
                        </p>
                      )}
                    </div>
                  </div>
                ) : (
                  <p className="triage-copy">
                    {terminalStatuses.has(selected.status)
                      ? t("This run is not awaiting review.")
                      : t(
                          "Review will be available after the model classifies the ticket.",
                        )}
                  </p>
                )}
              </Card>
              <Card className="triage-receipt-card">
                <div className="triage-icon-heading">
                  <span
                    className={`triage-step-icon ${selected.receipt ? "triage-saved-icon" : "triage-empty-icon"}`}
                  >
                    <FileText size={20} aria-hidden="true" />
                  </span>
                  <div>
                    <span className="triage-eyebrow">{t("Stored result")}</span>
                    <h3>
                      {selected.receipt
                        ? t("Receipt saved")
                        : selected.classification_failure ||
                            selected.confirmation?.approved === false
                          ? t("No external write")
                          : t("Receipt pending")}
                    </h3>
                  </div>
                </div>
                {selected.receipt ? (
                  <dl className="triage-receipt">
                    {Object.entries(selected.receipt).map(([key, value]) => (
                      <div key={key}>
                        <dt>
                          {receiptLabels[key]
                            ? t(receiptLabels[key])
                            : key.replaceAll("_", " ")}
                        </dt>
                        <dd>{receiptValue(key, value, i18n)}</dd>
                      </div>
                    ))}
                  </dl>
                ) : (
                  <p className="triage-copy">
                    {selected.classification_failure
                      ? t(
                          "Manual handoff is recorded without creating a receipt.",
                        )
                      : selected.confirmation?.approved === false
                        ? t(
                            "This decision does not authorize saving to the destination.",
                          )
                        : t(
                            "The receipt appears when the server completes and saves the decision.",
                          )}
                  </p>
                )}
              </Card>
            </div>
          </div>
          {pollStopped && (
            <p className="triage-poll-note" role="status">
              {t(
                "Automatic refresh paused. Select Refresh to check the latest status.",
              )}
            </p>
          )}
        </>
      ) : null}
    </div>
  );
}
