import type { TrialStatus } from "./trial";
import { ApiError } from "./api";

const messages: Record<string, string> = {
  trial_not_started: "Start the trial after completing local verification.",
  trial_required: "Start the trial or restore funded access.",
  trial_expired: "The 14-day trial has ended. Saved runs are retained.",
  trial_run_limit: "The trial run limit has been reached.",
  trial_call_limit: "The model attempt limit has been reached.",
  trial_token_limit: "The trial token limit has been reached.",
  trial_platform_cost_limit: "The platform model budget has been reached.",
  trial_cost_limit: "The platform model budget has been reached.",
  trial_member_limit: "The trial member limit has been reached.",
  trial_workflow_limit: "The trial workflow definition limit has been reached.",
  workspace_inactive:
    "The workspace is closed or inactive. New actions are blocked.",
  workspace_execution_revoked:
    "Execution permissions changed. Check the team's access.",
  account_access_revoked: "The account's execution access was revoked.",
  managed_execution_disabled: "The server disabled new local-pilot runs.",
  managed_probe_requires_metering:
    "This check requires authorization with usage metering.",
  run_not_waiting_access:
    "The run is no longer waiting for access. Refresh its status.",
  local_identity_verification_required:
    "Complete local account verification before starting the trial.",
};
export function saasReason(code: string | null | undefined) {
  if (!code) return "";
  return (
    messages[code] ??
    "The server requires current access and available limits to continue."
  );
}
export function saasError(cause: unknown) {
  if (cause instanceof ApiError) {
    const data = cause.data;
    const code =
      data && typeof data === "object" && "code" in data
        ? String(data.code)
        : "";
    if (messages[code]) return messages[code];
    if (/token/i.test(cause.message))
      return "The token is invalid, expired or already used.";
    if (cause.status === 0)
      return "Could not reach the server. Check your connection and retry the same request.";
    if (cause.status === 403)
      return "You do not have permission for this action in the selected workspace.";
    if (cause.status === 429)
      return "Too many requests. Wait before trying again.";
    if (cause.status === 400)
      return "Check the details and password requirements, then try again.";
    if (cause.status === 409)
      return "The action is unavailable in the current state. Refresh access and limits.";
  }
  return "The request could not be completed. Refresh the page and try again.";
}

// The server keeps can_execute true for work already admitted at the run limit.
export function trialRunLimitReached(trial: TrialStatus | null) {
  return trial?.state === "active" && trial.usage.runs >= trial.limits.runs;
}
