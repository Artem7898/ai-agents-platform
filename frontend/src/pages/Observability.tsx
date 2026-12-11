import { useEffect, useState } from "react";
import {
  Activity,
  ArrowUpRight,
  CheckCircle2,
  Clock3,
  Database,
  RefreshCw,
  Server,
  ShieldCheck,
  TriangleAlert,
  Users,
} from "lucide-react";
import { Link } from "react-router-dom";
import { useAlertCopy } from "../lib/alert-copy";
import { api } from "../lib/api";
import { duration } from "../lib/format";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { DashboardData } from "../lib/types";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorNotice,
  PageHeader,
  Spinner,
} from "../components/ui";
import "./runs-observability.css";

interface Operations {
  collected_at: string;
  run_counts: Record<string, number>;
  command_counts: Record<string, number>;
  oldest_pending_age_seconds: number;
  expired_processing_count: number;
  total_tokens: number;
}
function errorText(error: unknown) {
  return error instanceof Error
    ? error.message
    : "Monitoring data could not be loaded.";
}
function StatusList({ values }: { values: Record<string, number> }) {
  const { locale } = useI18n();
  const numbers = new Intl.NumberFormat(locale);
  return (
    <dl className="obs-status-list">
      {Object.entries(values).map(([key, value]) => (
        <div key={key}>
          <dt>
            <Badge status={key} />
          </dt>
          <dd>{numbers.format(value)}</dd>
        </div>
      ))}
    </dl>
  );
}

export default function Observability() {
  const { t, locale } = useI18n();
  const alertCopy = useAlertCopy();
  const { session } = useSession();
  const staff = Boolean(session.user?.is_staff);
  const [dashboard, setDashboard] = useState<DashboardData | null>(null);
  const [operations, setOperations] = useState<Operations | null>(null);
  const [error, setError] = useState("");
  const [operationsError, setOperationsError] = useState("");
  const [loading, setLoading] = useState(true);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      const results = await Promise.allSettled([
        api<DashboardData>("dashboard/", { signal: controller.signal }),
        staff
          ? api<Operations>("operations/", { signal: controller.signal })
          : Promise.resolve(null),
      ]);
      if (!active) return;
      if (results[0].status === "fulfilled") {
        setDashboard(results[0].value);
        setError("");
      } else if (!(
        results[0].reason instanceof Error &&
        results[0].reason.name === "AbortError"
      ))
        setError(errorText(results[0].reason));
      if (results[1].status === "fulfilled") {
        setOperations(results[1].value);
        setOperationsError("");
      } else if (!(
        results[1].reason instanceof Error &&
        results[1].reason.name === "AbortError"
      ))
        setOperationsError(errorText(results[1].reason));
      setLoading(false);
      timer = setTimeout(() => void load(), 15000);
    };
    void load();
    return () => {
      active = false;
      controller.abort();
      clearTimeout(timer);
    };
  }, [staff, revision]);
  const numbers = new Intl.NumberFormat(locale);
  const chartTime = new Intl.DateTimeFormat(locale, {
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
    timeZone: "UTC",
  });
  const activity =
    dashboard?.activity.map((point) => {
      const hour = new Date(point.hour);
      return {
        ...point,
        label: Number.isNaN(hour.getTime())
          ? point.label
          : chartTime.format(hour),
      };
    }) ?? [];
  const ready = dashboard?.metrics.system_health.status === "ready";
  const peak = Math.max(
    1,
    ...activity.map((point) => Math.max(point.completed, point.failed)),
  );
  return (
    <div className="obs-page">
      <PageHeader
        title={t("Observability")}
        description={t(
          "Measured activity, queue signals and operational visibility.",
        )}
        actions={
          <Button
            variant="secondary"
            onClick={() => setRevision((value) => value + 1)}
            disabled={loading}
          >
            <RefreshCw size={16} />
            {t("Refresh")}
          </Button>
        }
      />
      {error && <ErrorNotice message={error} />}
      {loading && !dashboard ? (
        <div className="runs-loading">
          <Spinner />
          <span>{t("Loading monitoring data…")}</span>
        </div>
      ) : dashboard ? (
        <>
          <div className="obs-metrics">
            <Card>
              <span className="obs-metric-icon">
                <Database size={20} />
              </span>
              <div>
                <strong>{t(ready ? "Ready" : "Unavailable")}</strong>
                <span>{t("API / database readiness")}</span>
              </div>
              <span className={`obs-readiness ${ready ? "is-ready" : ""}`} />
            </Card>
            <Card>
              <span className="obs-metric-icon">
                <Activity size={20} />
              </span>
              <div>
                <strong>{numbers.format(dashboard.metrics.active_runs)}</strong>
                <span>{t("Your active runs")}</span>
              </div>
            </Card>
            <Card>
              <span className="obs-metric-icon">
                <Clock3 size={20} />
              </span>
              <div>
                <strong>
                  {numbers.format(dashboard.metrics.queued_tasks)}
                </strong>
                <span>{t("Your queued tasks")}</span>
              </div>
            </Card>
            <Card>
              <span className="obs-metric-icon obs-metric-warning">
                <TriangleAlert size={20} />
              </span>
              <div>
                <strong>{numbers.format(dashboard.metrics.errors_24h)}</strong>
                <span>{t("Your failed runs · 24h")}</span>
              </div>
            </Card>
          </div>
          <div className="obs-main-grid">
            <Card className="obs-activity">
              <div className="runs-section-heading">
                <div>
                  <h2>{t("Your run activity")}</h2>
                  <p>
                    {t("Completions and failures in the last 24 hours · UTC.")}
                  </p>
                </div>
                <div className="obs-chart-key">
                  <span>
                    <i />
                    {t("Completed")}
                  </span>
                  <span>
                    <i />
                    {t("Failed")}
                  </span>
                </div>
              </div>
              {activity.some((point) => point.completed || point.failed) ? (
                <>
                  <div
                    className="obs-bar-chart"
                    role="img"
                    aria-label={t(
                      "Hourly completed and failed runs in the last 24 hours",
                    )}
                  >
                    {activity.map((point) => (
                      <div
                        className="obs-bar-group"
                        key={point.hour}
                        title={t(
                          "{time} UTC: {completed} completed, {failed} failed",
                          {
                            time: point.label,
                            completed: numbers.format(point.completed),
                            failed: numbers.format(point.failed),
                          },
                        )}
                      >
                        <span
                          style={{
                            height: `${(point.completed / peak) * 100}%`,
                          }}
                        />
                        <span
                          style={{ height: `${(point.failed / peak) * 100}%` }}
                        />
                      </div>
                    ))}
                  </div>
                  <div className="obs-chart-labels">
                    <span>{activity[0]?.label}</span>
                    <span>
                      {activity[Math.floor(activity.length / 2)]?.label}
                    </span>
                    <span>{activity.at(-1)?.label}</span>
                  </div>
                  <details className="obs-chart-data">
                    <summary>{t("View hourly values")}</summary>
                    <div className="runs-table-scroll">
                      <table className="runs-table">
                        <thead>
                          <tr>
                            <th scope="col">{t("Hour UTC")}</th>
                            <th scope="col">{t("Completed")}</th>
                            <th scope="col">{t("Failed")}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {activity.map((point) => (
                            <tr key={point.hour}>
                              <td>{point.label}</td>
                              <td>{numbers.format(point.completed)}</td>
                              <td>{numbers.format(point.failed)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </details>
                </>
              ) : (
                <EmptyState
                  icon={Activity}
                  title={t("No completed activity yet")}
                  description={t(
                    "This chart fills as your workflows complete or fail.",
                  )}
                />
              )}
            </Card>
            <Card>
              <div className="runs-section-heading">
                <h2>
                  <ShieldCheck size={18} />
                  {t("Signals & attention")}
                </h2>
              </div>
              {dashboard.alerts.length ? (
                <ul className="obs-alerts">
                  {dashboard.alerts.map((alert) => {
                    const { title, description } = alertCopy(alert);
                    return (
                      <li key={alert.id}>
                        <span
                          className={`obs-alert-icon obs-alert-${alert.kind}`}
                        >
                          {alert.kind === "error" ||
                          alert.kind === "warning" ? (
                            <TriangleAlert size={17} />
                          ) : (
                            <Activity size={17} />
                          )}
                        </span>
                        <div>
                          <strong>{title}</strong>
                          <p>{description}</p>
                          {alert.href.startsWith("/") &&
                            !alert.href.startsWith("//") && (
                              <Link to={alert.href}>
                                {t("Review")} <ArrowUpRight size={13} />
                              </Link>
                            )}
                        </div>
                      </li>
                    );
                  })}
                </ul>
              ) : (
                <div className="obs-no-alerts">
                  <CheckCircle2 size={29} />
                  <strong>{t("No attention signals")}</strong>
                  <p>
                    {t("No alerts are currently derived from your saved runs.")}
                  </p>
                </div>
              )}
            </Card>
          </div>
          <div className="obs-context-grid">
            <Card>
              <h2 className="runs-small-heading">{t("Usage visibility")}</h2>
              <div className="obs-usage-value">
                {dashboard.metrics.tokens_today === null
                  ? t("Awaiting usage")
                  : numbers.format(dashboard.metrics.tokens_today)}
                <span>{t("tokens today · UTC")}</span>
              </div>
              <p className="runs-secondary">
                {dashboard.metrics.unknown_usage_calls_today
                  ? t(
                      "{count} call(s) have unknown usage. Their reservations remain held.",
                      {
                        count: numbers.format(
                          dashboard.metrics.unknown_usage_calls_today,
                        ),
                      },
                    )
                  : t(
                      "Reported totals only. Estimates are not substituted for missing usage.",
                    )}
              </p>
              <Link className="obs-text-link" to="/runs">
                {t("Inspect run ledgers")} <ArrowUpRight size={14} />
              </Link>
            </Card>
            <Card>
              <h2 className="runs-small-heading">
                {t("Knowledge integration")}
              </h2>
              <div className="obs-integration-status">
                <Database size={23} />
                <div>
                  <strong>
                    {t(
                      dashboard.knowledge.configured
                        ? "Search endpoint configured"
                        : "No search endpoint configured",
                    )}
                  </strong>
                  <span>
                    {t("Index health and document counts are not reported.")}
                  </span>
                </div>
              </div>
              <Link className="obs-text-link" to="/knowledge">
                {t("Knowledge & memory")} <ArrowUpRight size={14} />
              </Link>
            </Card>
            <Card>
              <h2 className="runs-small-heading">
                {t("Infrastructure telemetry")}
              </h2>
              <p className="obs-unreported">{t("Not connected")}</p>
              <p className="runs-secondary">
                {t(
                  "Host CPU, GPU, memory, worker heartbeat and uptime are not measured by this view. Readiness confirms API/database access only.",
                )}
              </p>
            </Card>
          </div>
        </>
      ) : (
        !loading && (
          <Card>
            <EmptyState
              icon={TriangleAlert}
              title={t("Monitoring unavailable")}
              description={t(
                "Refresh to try loading your operational summary again.",
              )}
            />
          </Card>
        )
      )}
      {staff ? (
        <Card className="obs-platform">
          <div className="runs-section-heading">
            <div>
              <h2>
                <Server size={18} />
                {t("Platform operations")}
              </h2>
              <p>
                {t(
                  "Administrator view · all owners. These totals have a different scope from your charts above.",
                )}
              </p>
            </div>
            <span className="obs-admin-label">{t("Staff only")}</span>
          </div>
          {operationsError && <ErrorNotice message={operationsError} />}
          {operations ? (
            <>
              <div className="obs-platform-summary">
                <div>
                  <span>{t("Oldest pending command")}</span>
                  <strong>
                    {duration(
                      Number.isFinite(operations.oldest_pending_age_seconds)
                        ? operations.oldest_pending_age_seconds
                        : null,
                      locale,
                    )}
                  </strong>
                </div>
                <div>
                  <span>{t("Expired processing leases")}</span>
                  <strong
                    className={
                      operations.expired_processing_count
                        ? "obs-value-warning"
                        : ""
                    }
                  >
                    {numbers.format(operations.expired_processing_count)}
                  </strong>
                </div>
                <div>
                  <span>{t("Persisted token totals")}</span>
                  <strong>{numbers.format(operations.total_tokens)}</strong>
                </div>
              </div>
              <div className="obs-status-grid">
                <section>
                  <h3>{t("Workflow runs")}</h3>
                  <StatusList values={operations.run_counts} />
                </section>
                <section>
                  <h3>{t("Queue commands")}</h3>
                  <StatusList values={operations.command_counts} />
                </section>
              </div>
              <p className="runs-footnote">
                {t(
                  "Collected {time}. Queue leases do not establish an idle worker’s health.",
                  {
                    time: new Date(operations.collected_at).toLocaleString(
                      locale,
                    ),
                  },
                )}
              </p>
            </>
          ) : (
            !operationsError && (
              <div className="runs-loading">
                <Spinner />
                <span>{t("Loading platform operations…")}</span>
              </div>
            )
          )}
        </Card>
      ) : (
        <div className="obs-access-note">
          <Users size={17} />
          <p>
            {t(
              "Platform-wide queue statistics are available to workspace administrators. Your personal runs and usage are shown above.",
            )}
          </p>
        </div>
      )}
      {dashboard && (
        <p className="runs-footnote">
          <RefreshCw size={12} />{" "}
          {t("Updates every 15 seconds · last summary {time}", {
            time: new Date(dashboard.generated_at).toLocaleTimeString(locale),
          })}
        </p>
      )}
    </div>
  );
}
