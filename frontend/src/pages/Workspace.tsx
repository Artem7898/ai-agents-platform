import { saasError } from "../lib/local-saas";
import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { Download, Plus, Users } from "lucide-react";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useWorkspace } from "../lib/workspace";
import { TrialPanel } from "../components/TrialPanel";
import {
  Badge,
  Button,
  Card,
  ErrorNotice,
  Field,
  PageHeader,
  Spinner,
} from "../components/ui";
import "./saas.css";

interface Member {
  id: number;
  user_id: number;
  username: string;
  role: "owner" | "admin" | "operator" | "billing";
  active: boolean;
}
const roles = {
  owner: "Owner",
  admin: "Administrator",
  operator: "Operator",
  billing: "Billing",
};
export default function WorkspacePage() {
  const { t } = useI18n();
  const { enabled, workspace, refresh, can } = useWorkspace();
  const canManageBillingRole = workspace?.role === "owner";
  const [name, setName] = useState("");
  const [enroll, setEnroll] = useState(false);
  const [members, setMembers] = useState<Member[]>([]);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("operator");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);
  const [confirmClose, setConfirmClose] = useState(false);
  useEffect(() => {
    if (!workspace || !can("members_manage")) return;
    const controller = new AbortController();
    setLoading(true);
    api<{ results: Member[] }>(`workspaces/${workspace.id}/members/`, {
      signal: controller.signal,
    })
      .then((result) => setMembers(result.results))
      .catch((cause) => {
        if (!controller.signal.aborted) setError(saasError(cause));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [workspace?.id, revision]);
  if (!enabled) return null;
  async function action(operation: () => Promise<void>) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await operation();
    } catch (cause) {
      setError(saasError(cause));
    } finally {
      setBusy(false);
    }
  }
  const create = (event: FormEvent) => {
    event.preventDefault();
    if (!enroll) return;
    action(async () => {
      const result = await api<{ workspace: { id: string } }>("workspaces/", {
        method: "POST",
        body: { name, enrollment_mode: "managed" },
      });
      await refresh(result.workspace.id);
    });
  };
  const invite = (event: FormEvent) => {
    event.preventDefault();
    action(async () => {
      await api("accounts/invitations/", {
        method: "POST",
        body: { email, role },
      });
      setEmail("");
      setNotice(
        "If the invitation is valid, it was prepared in the protected local outbox. No email was sent.",
      );
    });
  };
  const update = (member: Member, changes: Partial<Member>) =>
    action(async () => {
      await api(`workspaces/${workspace!.id}/members/${member.id}/`, {
        method: "PATCH",
        body: changes,
      });
      setRevision((value) => value + 1);
      await refresh(workspace!.id);
    });
  const exportMetadata = () =>
    action(async () => {
      const data = await api(`workspaces/${workspace!.id}/export/`);
      const objectUrl = URL.createObjectURL(
        new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }),
      );
      const link = document.createElement("a");
      link.href = objectUrl;
      link.download = `workspace-${workspace!.id}-metadata.json`;
      link.click();
      URL.revokeObjectURL(objectUrl);
    });
  return (
    <div className="saas-stack">
      <PageHeader
        title={t("Workspace")}
        description={t(
          "Team, permissions and trial access for the local pilot.",
        )}
      />
      <ErrorNotice message={t(error)} />
      {notice && (
        <p className="saas-success" role="status">
          {t(notice)}
        </p>
      )}
      {!workspace ? (
        <Card className="saas-card">
          <h2>{t("Activate a managed workspace")}</h2>
          <p>
            {t(
              "Enrollment is optional for existing accounts. Previous resources and runs retain their owners and history. New runs follow the workspace’s permissions and limits.",
            )}
          </p>
          <form className="saas-form" onSubmit={create}>
            <Field label={t("Workspace name")}>
              <input
                value={name}
                onChange={(event) => setName(event.target.value)}
                required
                maxLength={120}
              />
            </Field>
            <label>
              <input
                type="checkbox"
                checked={enroll}
                onChange={(event) => setEnroll(event.target.checked)}
              />{" "}
              {t(
                "I understand that new runs need an active trial or funded access.",
              )}
            </label>
            <Button variant="primary" type="submit" disabled={!enroll || busy}>
              <Plus size={16} /> {t("Create managed workspace")}
            </Button>
          </form>
        </Card>
      ) : (
        <>
          <Card className="saas-card">
            <div className="saas-card-header">
              <div>
                <h2>{workspace.name}</h2>
                <p>
                  {t(roles[workspace.role])} ·{" "}
                  {workspace.active ? t("Open") : t("Closed")}
                </p>
              </div>
              <Badge status={workspace.active ? "active" : "canceled"}>
                {workspace.active ? t("Active") : t("Closed")}
              </Badge>
            </div>
            <p className="saas-scope-notice">
              {t(
                "The selected workspace scopes resources. The server checks your identity and permissions. A workspace administrator role confers no Django admin access.",
              )}
            </p>
            <p className="saas-local-notice">
              {t(
                "Ticket triage needs an explicit operator assignment. API key values are kept private.",
              )}
            </p>
            {workspace.role === "owner" && (
              <div className="saas-actions">
                <Button disabled={busy} onClick={exportMetadata}>
                  <Download size={16} /> {t("Export metadata")}
                </Button>
                {workspace.active && (
                  <Button
                    variant="danger"
                    onClick={() => setConfirmClose(true)}
                    disabled={busy}
                  >
                    {t("Close workspace")}
                  </Button>
                )}
              </div>
            )}
            {confirmClose && workspace.active && (
              <div className="saas-scope-notice">
                <p>
                  {t(
                    "Closing the workspace blocks new managed actions and preserves data, history and existing obligations.",
                  )}
                </p>
                <div className="saas-actions">
                  <Button
                    onClick={() => setConfirmClose(false)}
                    disabled={busy}
                  >
                    {t("Back")}
                  </Button>
                  <Button
                    variant="danger"
                    disabled={busy}
                    onClick={() =>
                      action(async () => {
                        await api(`workspaces/${workspace.id}/close/`, {
                          method: "POST",
                          body: {},
                        });
                        await refresh(workspace.id);
                        setConfirmClose(false);
                      })
                    }
                  >
                    {t("Confirm closure")}
                  </Button>
                </div>
              </div>
            )}
          </Card>
          <TrialPanel />
          {can("members_manage") && (
            <Card className="saas-card">
              <div className="saas-card-header">
                <div>
                  <h2>
                    <Users size={19} /> {t("Team members")}
                  </h2>
                  <p>
                    {t(
                      "The owner is fixed. Revoking a member blocks their new actions.",
                    )}
                  </p>
                </div>
              </div>
              {loading ? (
                <Spinner />
              ) : (
                members.map((member) => (
                  <div className="saas-member" key={member.id}>
                    <div>
                      <strong>{member.username}</strong>
                      <small>
                        {member.active ? t("Active") : t("Revoked")}
                      </small>
                    </div>
                    <select
                      aria-label={t("Role for {name}", {
                        name: member.username,
                      })}
                      value={member.role}
                      disabled={
                        busy ||
                        member.role === "owner" ||
                        (member.role === "billing" && !canManageBillingRole)
                      }
                      onChange={(event) =>
                        update(member, {
                          role: event.target.value as Member["role"],
                        })
                      }
                    >
                      {Object.entries(roles).map(([value, label]) => (
                        <option
                          value={value}
                          key={value}
                          disabled={
                            value === "owner" ||
                            (value === "billing" && !canManageBillingRole)
                          }
                        >
                          {t(label)}
                        </option>
                      ))}
                    </select>
                    {member.role !== "owner" &&
                      (member.role !== "billing" || canManageBillingRole) && (
                        <Button
                          variant={member.active ? "danger" : "secondary"}
                          disabled={busy}
                          onClick={() =>
                            update(member, { active: !member.active })
                          }
                        >
                          {member.active ? t("Revoke") : t("Reactivate")}
                        </Button>
                      )}
                  </div>
                ))
              )}
              <form className="saas-form" onSubmit={invite}>
                <h3>{t("Prepare local invitation")}</h3>
                <Field label={t("Member email")}>
                  <input
                    type="email"
                    required
                    maxLength={254}
                    value={email}
                    onChange={(event) => setEmail(event.target.value)}
                  />
                </Field>
                <Field label={t("Invitation role")}>
                  <select
                    value={role}
                    onChange={(event) => setRole(event.target.value)}
                  >
                    {Object.entries(roles)
                      .filter(
                        ([value]) =>
                          value !== "owner" &&
                          (value !== "billing" || canManageBillingRole),
                      )
                      .map(([value, label]) => (
                        <option value={value} key={value}>
                          {t(label)}
                        </option>
                      ))}
                  </select>
                </Field>
                <Button type="submit" variant="primary" disabled={busy}>
                  {busy ? t("Preparing…") : t("Prepare invitation")}
                </Button>
                <p className="saas-local-notice">
                  {t(
                    "The administrator retrieves the token from the outbox using the local tool. Live notifications will be connected later.",
                  )}
                </p>
              </form>
            </Card>
          )}
          <Card className="saas-card">
            <h2>{t("Local verification")}</h2>
            <p>
              {t(
                "A new account must complete simulated verification before starting a trial. Ask the administrator to check the protected local outbox for a token.",
              )}
            </p>
            <div className="saas-actions">
              <Link to="/account/verification-request">
                {t("Prepare local verification")}
              </Link>
              <Link to="/account/verify">{t("Enter verification token")}</Link>
              <Link to="/account/invitation">{t("Accept invitation")}</Link>
            </div>
          </Card>
        </>
      )}
    </div>
  );
}
