import { saasError, saasReason, trialRunLimitReached } from "../lib/local-saas";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Clock3, RefreshCw } from "lucide-react";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useTrial } from "../lib/trial";
import { useWorkspace } from "../lib/workspace";
import { Badge, Button, Card, ErrorNotice, Spinner } from "./ui";
import "../pages/saas.css";

const trialStateLabels = {
  not_started: "Trial not started",
  active: "Trial active",
  expired: "Trial expired",
  exhausted: "Trial limit reached",
  paid: "Paid access",
  legacy: "Legacy access",
};

export function TrialPanel() {
  const { t, locale } = useI18n();
  const { enabled, workspace } = useWorkspace();
  const { status, loading, error, refresh } = useTrial();
  const [now, setNow] = useState(Date.now());
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");
  useEffect(() => {
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(timer);
  }, [status?.ends_at]);
  if (!enabled || !workspace || workspace.enrollment_mode !== "managed")
    return null;
  const numbers = new Intl.NumberFormat(locale);
  const currency = new Intl.NumberFormat(locale, {
    style: "currency",
    currency: "USD",
  });
  const formatDuration = (value: number, unit: "day" | "hour" | "minute") =>
    new Intl.NumberFormat(locale, {
      style: "unit",
      unit,
      unitDisplay: "narrow",
    }).format(value);
  function remaining(endsAt: string | null) {
    if (!endsAt) return t("14 days from activation");
    const minutes = Math.max(
      0,
      Math.min(14 * 24 * 60, Math.ceil((Date.parse(endsAt) - now) / 60_000)),
    );
    return minutes
      ? t("{days} {hours} {minutes} remaining", {
          days: formatDuration(Math.floor(minutes / 1440), "day"),
          hours: formatDuration(Math.floor((minutes % 1440) / 60), "hour"),
          minutes: formatDuration(minutes % 60, "minute"),
        })
      : t("Trial expired");
  }
  const start = async () => {
    setBusy(true);
    setActionError("");
    try {
      await api("trial/start/", { method: "POST", body: {} });
      await refresh();
    } catch (cause) {
      setActionError(saasError(cause));
    } finally {
      setBusy(false);
    }
  };
  const quotas: {
    label: string;
    used: number;
    reserved: number;
    limit: number;
    money?: boolean;
  }[] = status
    ? [
        {
          label: "Accepted runs",
          used: status.usage.runs,
          reserved: 0,
          limit: status.limits.runs,
        },
        {
          label: "Model request attempts",
          used: status.usage.calls,
          reserved: status.usage.reserved_calls,
          limit: status.limits.calls,
        },
        {
          label: "Reported tokens",
          used: status.usage.tokens,
          reserved: status.usage.reserved_tokens,
          limit: status.limits.tokens,
        },
      ]
    : [];
  if (
    status?.limits.platform_cost_minor !== undefined &&
    status.usage.platform_cost_minor !== undefined &&
    status.usage.reserved_platform_cost_minor !== undefined
  )
    quotas.push({
      label: "Platform model budget",
      used: status.usage.platform_cost_minor,
      reserved: status.usage.reserved_platform_cost_minor,
      limit: status.limits.platform_cost_minor,
      money: true,
    });
  return (
    <Card className="saas-card">
      <div className="saas-card-header">
        <div>
          <h2>{t("Trial and execution access")}</h2>
          <p>
            <Clock3 size={15} />{" "}
            {status?.state === "paid"
              ? t("Paid access is active")
              : remaining(status?.ends_at ?? null)}
          </p>
        </div>
        <div className="saas-actions">
          {status && (
            <Badge status={workspace.active ? status.state : "canceled"}>
              {t(
                workspace.active
                  ? trialStateLabels[status.state]
                  : "Workspace closed",
              )}
            </Badge>
          )}
          <Button
            aria-label={t("Refresh trial access")}
            disabled={loading || busy}
            onClick={() => refresh()}
          >
            <RefreshCw size={16} />
          </Button>
        </div>
      </div>
      <ErrorNotice message={actionError || error} />
      {loading && !status ? (
        <Spinner />
      ) : status ? (
        <>
          {status.ends_at && (
            <p className="muted">
              {t("Ends {date} · the server enforces the UTC deadline", {
                date: new Date(status.ends_at).toLocaleString(locale),
              })}
            </p>
          )}
          {status.reason && <p role="status">{t(saasReason(status.reason))}</p>}
          {trialRunLimitReached(status) && (
            <p role="status">{t(saasReason("trial_run_limit"))}</p>
          )}
          <dl className="saas-quota-grid">
            {quotas.map((quota) => {
              const format = (value: number) =>
                quota.money
                  ? currency.format(value / 100)
                  : numbers.format(value);
              return (
                <div className="saas-quota" key={quota.label}>
                  <dt>{t(quota.label)}</dt>
                  <dd>
                    {format(quota.used)} / {format(quota.limit)}
                  </dd>
                  {quota.reserved > 0 && (
                    <small>
                      {t("Reserved, including unresolved usage: {amount}", {
                        amount: format(quota.reserved),
                      })}
                    </small>
                  )}
                </div>
              );
            })}
          </dl>
          <p className="muted">
            {t("Members allowed: {count}", {
              count: numbers.format(status.limits.members),
            })}
            {status.limits.workflows
              ? ` · ${t("Workflow definitions: {count}", { count: numbers.format(status.limits.workflows) })}`
              : ""}
            {" · "}
            {t(
              "Concurrent commands: {count}. Waiting for human input does not occupy an execution slot.",
              {
                count: numbers.format(status.limits.concurrent_commands),
              },
            )}
          </p>
          <p className="saas-local-notice">
            {t(
              "The key owner pays BYOK provider charges separately. Platform request and token limits still apply. This local pilot does not charge cards or send email.",
            )}
          </p>
          {status.can_start && workspace.role === "owner" && (
            <Button variant="primary" onClick={start} disabled={busy}>
              {busy ? <Spinner /> : t("Start the 14-day trial")}
            </Button>
          )}
          {(!workspace.active || !status.can_execute) && !status.can_start && (
            <p className="saas-scope-notice">
              {t(
                "Execution is paused. Runs and approvals are preserved. Restore access to resume the same run.",
              )}
            </p>
          )}
          <div className="saas-actions">
            <Link to="/workspace">{t("Workspace and members")}</Link>
            <small className="muted">
              {t("Policy {version} · local verification", {
                version: status.policy_version,
              })}
            </small>
          </div>
        </>
      ) : null}
    </Card>
  );
}
