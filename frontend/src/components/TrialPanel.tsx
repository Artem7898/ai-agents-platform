import { saasError, saasReason } from "../lib/local-saas";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Clock3, RefreshCw } from "lucide-react";
import { api } from "../lib/api";
import { useTrial } from "../lib/trial";
import { useWorkspace } from "../lib/workspace";
import { Badge, Button, Card, ErrorNotice, Spinner } from "./ui";
import "../pages/saas.css";

function remaining(endsAt: string | null, now: number) {
  if (!endsAt) return "14 días desde la activación";
  const minutes = Math.max(
    0,
    Math.min(14 * 24 * 60, Math.ceil((Date.parse(endsAt) - now) / 60_000)),
  );
  return minutes
    ? `${Math.floor(minutes / 1440)}d ${Math.floor((minutes % 1440) / 60)}h ${minutes % 60}m restantes`
    : "Prueba finalizada";
}
export function TrialPanel() {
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
          label: "Ejecuciones aceptadas",
          used: status.usage.runs,
          reserved: 0,
          limit: status.limits.runs,
        },
        {
          label: "Intentos físicos del modelo",
          used: status.usage.calls,
          reserved: status.usage.reserved_calls,
          limit: status.limits.calls,
        },
        {
          label: "Tokens declarados",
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
      label: "Presupuesto de modelos de la plataforma",
      used: status.usage.platform_cost_minor,
      reserved: status.usage.reserved_platform_cost_minor,
      limit: status.limits.platform_cost_minor,
      money: true,
    });
  return (
    <Card className="saas-card">
      <div className="saas-card-header">
        <div>
          <h2>Prueba y acceso de ejecución</h2>
          <p>
            <Clock3 size={15} />{" "}
            {status?.state === "paid"
              ? "Acceso financiado vigente"
              : remaining(status?.ends_at ?? null, now)}
          </p>
        </div>
        <div className="saas-actions">
          {status && (
            <Badge status={workspace.active ? status.state : "canceled"}>
              {workspace.active
                ? {
                    not_started: "Sin activar",
                    active: "Activa",
                    expired: "Finalizada",
                    exhausted: "Límite agotado",
                    paid: "Acceso financiado",
                    legacy: "Anterior",
                  }[status.state]
                : "Espacio cerrado"}
            </Badge>
          )}
          <Button
            aria-label="Actualizar acceso de prueba"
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
              Finaliza {new Date(status.ends_at).toLocaleString()} · el servidor
              aplica el plazo UTC
            </p>
          )}
          {status.reason && <p role="status">{saasReason(status.reason)}</p>}
          <dl className="saas-quota-grid">
            {quotas.map((quota) => {
              const format = (value: number) =>
                quota.money
                  ? new Intl.NumberFormat(undefined, {
                      style: "currency",
                      currency: "USD",
                    }).format(value / 100)
                  : new Intl.NumberFormat().format(value);
              return (
                <div className="saas-quota" key={quota.label}>
                  <dt>{quota.label}</dt>
                  <dd>
                    {format(quota.used)} / {format(quota.limit)}
                  </dd>
                  {quota.reserved > 0 && (
                    <small>
                      {format(quota.reserved)} reservados, incluido el uso sin
                      resolver
                    </small>
                  )}
                </div>
              );
            })}
          </dl>
          <p className="muted">
            Hasta {status.limits.members} miembros
            {status.limits.workflows
              ? ` · ${status.limits.workflows} definición de workflow`
              : ""}{" "}
            · {status.limits.concurrent_commands} comando en ejecución a la vez.
            Esperar a una persona no ocupa un turno de ejecución.
          </p>
          <p className="saas-local-notice">
            El propietario de la clave paga los cargos del proveedor BYOK por
            separado. Se mantienen los límites de peticiones y tokens de la
            plataforma. Este piloto local no cobra tarjetas ni envía correo.
          </p>
          {status.can_start && workspace.role === "owner" && (
            <Button variant="primary" onClick={start} disabled={busy}>
              {busy ? <Spinner /> : "Activar prueba de 14 días"}
            </Button>
          )}
          {(!workspace.active || !status.can_execute) && !status.can_start && (
            <p className="saas-scope-notice">
              La ejecución está en pausa. Se conservan los procesos y las
              aprobaciones. Restaura el acceso antes de reanudar la misma
              ejecución.
            </p>
          )}
          <div className="saas-actions">
            <Link to="/workspace">Espacio y miembros</Link>
            <small className="muted">
              Política {status.policy_version} · verificación local
            </small>
          </div>
        </>
      ) : null}
    </Card>
  );
}
