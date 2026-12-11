import { saasError } from "../lib/local-saas";
import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { PauseCircle } from "lucide-react";
import { api, ApiError } from "../lib/api";
import { useTrial } from "../lib/trial";
import { useWorkspace } from "../lib/workspace";
import { Button, ErrorNotice } from "./ui";
import { useI18n } from "../lib/i18n";

export function AccessHold({
  runId,
  onResumed,
}: {
  runId: string;
  onResumed: () => void;
}) {
  const { t } = useI18n();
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
        <strong>{t("Paused for access or limits")}</strong>
        <p>
          {t(
            "The existing run, checkpoint and approvals are retained. The server checks its original access and permissions before resuming. Keep using the same run.",
          )}
        </p>
        <ErrorNotice message={error} />
        <Link to="/workspace">{t("Check access and limits")}</Link>
      </div>
      <Button
        variant="primary"
        disabled={
          busy || queued || !can("runs_resume") || workspace?.active === false
        }
        onClick={resume}
      >
        {t(
          queued
            ? "Resume queued"
            : busy
              ? "Sending…"
              : unknown
                ? "Retry the same request"
                : status?.can_execute
                  ? "Resume this run"
                  : "Retry access",
        )}
      </Button>
    </div>
  );
}
