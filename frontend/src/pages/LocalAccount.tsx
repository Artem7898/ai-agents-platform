import { saasError } from "../lib/local-saas";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useLocation } from "react-router-dom";
import { ShieldCheck } from "lucide-react";
import { Button, Card, ErrorNotice, Field, Spinner } from "../components/ui";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import { useWorkspace } from "../lib/workspace";
import "./saas.css";

type Mode =
  | "register"
  | "verify"
  | "reset"
  | "reset-confirm"
  | "invitation"
  | "verification-request";
const copy: Record<Mode, { title: string; action: string }> = {
  "verification-request": {
    title: "Prepare local verification",
    action: "Prepare a local token",
  },
  register: {
    title: "Create a local test account",
    action: "Create account",
  },
  verify: { title: "Verify a local account", action: "Verify account" },
  reset: {
    title: "Request a password reset",
    action: "Request reset",
  },
  "reset-confirm": {
    title: "Choose a new password",
    action: "Change password",
  },
  invitation: {
    title: "Accept a workspace invitation",
    action: "Accept invitation",
  },
};
export default function LocalAccount({ mode }: { mode: Mode }) {
  const { t } = useI18n();
  const { session, refresh } = useSession();
  const { refresh: refreshWorkspaces } = useWorkspace();
  const location = useLocation();
  // A fragment stays out of server access logs and is never written to browser storage.
  const [token, setToken] = useState(
    () => new URLSearchParams(location.hash.slice(1)).get("token") ?? "",
  );
  useEffect(() => {
    if (location.hash)
      window.history.replaceState(
        null,
        "",
        `${window.location.pathname}${window.location.search}`,
      );
  }, [location.hash]);
  const [username, setUsername] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [workspaceName, setWorkspaceName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const { title, action } = copy[mode];
  if (!session.local_saas?.enabled) return null;
  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const endpoint =
        mode === "verification-request"
          ? "verification/request/"
          : mode === "register"
            ? "register/"
            : mode === "verify"
              ? "verify/"
              : mode === "reset"
                ? "reset/request/"
                : mode === "reset-confirm"
                  ? "reset/confirm/"
                  : "invitations/accept/";
      const body =
        mode === "register"
          ? { username, email, password, workspace_name: workspaceName }
          : ["reset", "verification-request"].includes(mode)
            ? { email }
            : mode === "reset-confirm"
              ? { token, password }
              : { token };
      const result = await api<{ workspace_id?: string }>(
        `accounts/${endpoint}`,
        { method: "POST", body },
      );
      setPassword("");
      setToken("");
      if (location.hash)
        window.history.replaceState(
          null,
          "",
          `${window.location.pathname}${window.location.search}`,
        );
      if (
        mode === "register" ||
        mode === "reset" ||
        mode === "verification-request"
      ) {
        setMessage(
          "If the request is valid, a message will appear in the protected local outbox. Ask the local administrator for the one-time token. No email was sent.",
        );
      } else if (mode === "invitation") {
        await refreshWorkspaces(result.workspace_id);
        setMessage(
          "Invitation accepted. Choose the workspace in the workspace selector.",
        );
      } else if (mode === "verify") {
        await refresh();
        setMessage(
          "Local verification is complete. You can sign in and start the trial. This step does not verify ownership of a real mailbox.",
        );
      } else {
        setMessage("Password updated. Sign in with your new password.");
      }
    } catch (cause) {
      setPassword("");
      setError(saasError(cause));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="saas-account-page">
      <Card className="saas-account-card">
        <span className="eyebrow">{t("LOCAL SAAS PILOT")}</span>
        <h1>{t(title)}</h1>
        <p className="saas-local-notice">
          <ShieldCheck size={18} />{" "}
          {t(
            "Local outbox only. Verification simulates the account flow. Mailbox ownership and email delivery are outside this flow.",
          )}
        </p>
        {mode === "invitation" && !session.authenticated ? (
          <p>
            {t("Sign in with the account that received this invitation.")}{" "}
            <Link to="/">{t("Sign in")}</Link>
          </p>
        ) : (
          <form className="saas-form" onSubmit={submit}>
            <ErrorNotice message={t(error)} />
            {message && (
              <p className="saas-success" role="status">
                {t(message)}
              </p>
            )}
            {mode === "register" && (
              <Field label={t("Username")}>
                <input
                  autoComplete="username"
                  value={username}
                  onChange={(event) => setUsername(event.target.value)}
                  required
                  maxLength={150}
                />
              </Field>
            )}
            {(mode === "register" ||
              mode === "reset" ||
              mode === "verification-request") && (
              <Field label={t("Email")}>
                <input
                  type="email"
                  autoComplete="email"
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                  required
                  maxLength={254}
                />
              </Field>
            )}
            {mode === "register" && (
              <Field label={t("Workspace name")}>
                <input
                  value={workspaceName}
                  onChange={(event) => setWorkspaceName(event.target.value)}
                  required
                  maxLength={120}
                />
              </Field>
            )}
            {["verify", "reset-confirm", "invitation"].includes(mode) && (
              <Field
                label={t("One-time token")}
                hint={t(
                  "Get this token from your administrator’s protected local outbox.",
                )}
              >
                <input
                  autoComplete="off"
                  spellCheck={false}
                  value={token}
                  onChange={(event) => setToken(event.target.value)}
                  required
                  maxLength={512}
                />
              </Field>
            )}
            {(mode === "register" || mode === "reset-confirm") && (
              <Field
                label={t("New password")}
                hint={t("Use a unique password of at least 12 characters.")}
              >
                <input
                  type="password"
                  autoComplete="new-password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  required
                  minLength={12}
                  maxLength={1024}
                />
              </Field>
            )}
            <Button variant="primary" type="submit" disabled={busy}>
              {busy ? <Spinner /> : t(action)}
            </Button>
          </form>
        )}
        <nav
          className="saas-account-links"
          aria-label={t("Local account actions")}
        >
          <Link to="/">
            {session.authenticated ? t("Back to dashboard") : t("Sign in")}
          </Link>
          {mode !== "verify" && (
            <Link to="/account/verify">{t("Verify account")}</Link>
          )}
          {mode === "reset" && (
            <Link to="/account/reset-confirm">
              {t("I already have a reset token")}
            </Link>
          )}
        </nav>
      </Card>
    </div>
  );
}
