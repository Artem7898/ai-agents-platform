import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowUpRight, Network, RefreshCw } from "lucide-react";
import { useI18n } from "../lib/i18n";
import { useWorkspace } from "../lib/workspace";
import { Button, Card, Spinner } from "./ui";
import {
  getProviderConnections,
  getProviderRegistry,
  providerErrorMessage,
  type ProviderConnection,
} from "../lib/providers";
import "../pages/connections.css";

export function ProviderConnectionsSummary() {
  const { t, locale } = useI18n();
  const { can } = useWorkspace();
  const allowed = can("connections_read");
  const [connections, setConnections] = useState<ProviderConnection[]>([]);
  const [count, setCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [enabled, setEnabled] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    setLoading(true);
    setError("");
    const load = async () => {
      try {
        const registry = await getProviderRegistry(controller.signal);
        if (controller.signal.aborted) return;
        setEnabled(registry.enabled && registry.secret_store_configured);
        if (!registry.enabled || !registry.secret_store_configured) return;
        const page = await getProviderConnections(controller.signal);
        if (controller.signal.aborted) return;
        setConnections(page.results);
        setCount(page.count);
      } catch (error) {
        if (!controller.signal.aborted) setError(providerErrorMessage(error));
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    };
    void load();
    return () => controller.abort();
  }, [revision, allowed]);
  const verified = connections.filter(
    (item) => item.enabled && item.status === "connected",
  ).length;
  const failed = connections.filter((item) => item.status === "error").length;
  if (!allowed) return null;
  return (
    <Card className="provider-summary-card">
      <div className="card-heading">
        <h2>{t("Model connections")}</h2>
        <div className="card-tools">
          <Button
            variant="ghost"
            aria-label={t("Refresh provider checks")}
            disabled={loading}
            onClick={() => setRevision((current) => current + 1)}
          >
            <RefreshCw size={15} />
          </Button>
          <Link className="subtle-link" to="/connections">
            {t("Manage")} <ArrowUpRight size={14} />
          </Link>
        </div>
      </div>
      {loading ? (
        <div className="provider-summary-state">
          <Spinner />
          {t("Loading provider checks…")}
        </div>
      ) : error ? (
        <div className="provider-summary-state">{t(error)}</div>
      ) : !enabled ? (
        <div className="provider-summary-state">
          <Network size={19} />
          {t("Provider connections need administrator setup.")}
        </div>
      ) : count === 0 ? (
        <div className="provider-summary-state">
          <Network size={19} />
          <span>
            {t("Connect a model provider or local service to get started.")}
          </span>
          <Link className="subtle-link" to="/connections">
            {t("Connect provider")} <ArrowUpRight size={14} />
          </Link>
        </div>
      ) : (
        <div className="provider-summary-body">
          <div>
            <strong>{count.toLocaleString(locale)}</strong>
            <span>{t("Connections")}</span>
          </div>
          <div>
            <strong>{verified.toLocaleString(locale)}</strong>
            <span>
              {t(
                count > connections.length
                  ? "Verified & enabled · loaded"
                  : "Verified & enabled",
              )}
            </span>
          </div>
          <div>
            <strong>{failed.toLocaleString(locale)}</strong>
            <span>
              {t(
                count > connections.length
                  ? "Failed last check · loaded"
                  : "Failed last check",
              )}
            </span>
          </div>
          <div>
            <strong>
              {connections
                .filter((item) => item.fallback_targets?.length)
                .length.toLocaleString(locale)}
            </strong>
            <span>
              {t(
                count > connections.length
                  ? "Fallback routes · loaded"
                  : "Fallback routes",
              )}
            </span>
          </div>
        </div>
      )}
      <p className="provider-summary-note">
        {t(
          "Provider status reflects the last verification, not continuous availability. Existing runtimes remain available in Settings.",
        )}
      </p>
    </Card>
  );
}
