import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowUpRight, Network, RefreshCw } from "lucide-react";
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
        <h2>Model connections</h2>
        <div className="card-tools">
          <Button
            variant="ghost"
            aria-label="Refresh provider checks"
            disabled={loading}
            onClick={() => setRevision((current) => current + 1)}
          >
            <RefreshCw size={15} />
          </Button>
          <Link className="subtle-link" to="/connections">
            Manage <ArrowUpRight size={14} />
          </Link>
        </div>
      </div>
      {loading ? (
        <div className="provider-summary-state">
          <Spinner />
          Loading provider checks…
        </div>
      ) : error ? (
        <div className="provider-summary-state">{error}</div>
      ) : !enabled ? (
        <div className="provider-summary-state">
          <Network size={19} />
          Provider connections need administrator setup.
        </div>
      ) : count === 0 ? (
        <div className="provider-summary-state">
          <Network size={19} />
          <span>Connect a model provider or local service to get started.</span>
          <Link className="subtle-link" to="/connections">
            Connect provider <ArrowUpRight size={14} />
          </Link>
        </div>
      ) : (
        <div className="provider-summary-body">
          <div>
            <strong>{count}</strong>
            <span>Connections</span>
          </div>
          <div>
            <strong>{verified}</strong>
            <span>
              Verified & enabled{count > connections.length ? " · loaded" : ""}
            </span>
          </div>
          <div>
            <strong>{failed}</strong>
            <span>
              Failed last check{count > connections.length ? " · loaded" : ""}
            </span>
          </div>
          <div>
            <strong>
              {
                connections.filter((item) => item.fallback_targets?.length)
                  .length
              }
            </strong>
            <span>
              Fallback routes{count > connections.length ? " · loaded" : ""}
            </span>
          </div>
        </div>
      )}
      <p className="provider-summary-note">
        Provider status reflects the last verification, not continuous
        availability. Existing runtimes remain available in Settings.
      </p>
    </Card>
  );
}
