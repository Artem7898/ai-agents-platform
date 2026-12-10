import { saasError } from "../lib/local-saas";
import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { PauseCircle } from "lucide-react";
import { api, ApiError } from "../lib/api";
import { useTrial } from "../lib/trial";
import { useWorkspace } from "../lib/workspace";
import { Button, ErrorNotice } from "./ui";

export function AccessHold({
  runId,
  onResumed,
}: {
  runId: string;
  onResumed: () => void;
}) {
  const { workspace, can } = useWorkspace();
  const { status, refresh } = useTrial();
  const [busy, setBusy] = useState(false);
  const [queued, setQueued] = useState(false);
  const [unknown, setUnknown] = useState(false);
  const [error, setError] = useState("");
  const key = useRef("");
  const resume = async () => {
    setBusy(true);
    setError("");
    key.current ||= crypto.randomUUID();
    try {
      await api(`trial/runs/${runId}/resume/`, {
        method: "POST",
        body: {},
        headers: { "Idempotency-Key": key.current },
      });
      setQueued(true);
      setUnknown(false);
      await refresh();
      onResumed();
    } catch (cause) {
      setError(saasError(cause));
      const uncertain =
        cause instanceof ApiError &&
        (cause.status === 0 || cause.status >= 500);
      setUnknown(uncertain);
      if (!uncertain) key.current = "";
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="runs-approval-callout">
      <PauseCircle size={23} />
      <div>
        <strong>En pausa por acceso o límites</strong>
        <p>
          Se conserva la misma ejecución, su checkpoint y las aprobaciones. El
          servidor comprobará el acceso de este proceso y sus permisos
          originales; no crees otra ejecución.
        </p>
        <ErrorNotice message={error} />
        <Link to="/workspace">Consultar acceso y límites</Link>
      </div>
      <Button
        variant="primary"
        disabled={
          busy || queued || !can("runs_resume") || workspace?.active === false
        }
        onClick={resume}
      >
        {queued
          ? "Reanudación en cola"
          : busy
            ? "Enviando…"
            : unknown
              ? "Reintentar la misma petición"
              : status?.can_execute
                ? "Reanudar esta ejecución"
                : "Reintentar acceso"}
      </Button>
    </div>
  );
}
