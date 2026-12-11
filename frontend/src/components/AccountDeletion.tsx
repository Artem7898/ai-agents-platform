import { useState, type FormEvent } from "react";
import { Trash2 } from "lucide-react";
import { api, ApiError, setWorkspaceId } from "../lib/api";
import { Button, Card, ErrorNotice, Field, Modal } from "./ui";

export function AccountDeletion() {
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [requestId, setRequestId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  function close() {
    if (busy) return;
    setPassword("");
    setError("");
    setOpen(false);
    if (requestId) {
      setRequestId("");
      setWorkspaceId("");
      window.dispatchEvent(new Event("console:session-expired"));
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await api<{ request_id: string }>(
        "accounts/deletion-request/",
        {
          method: "POST",
          body: { confirm: true, password },
        },
      );
      setRequestId(result.request_id);
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 429) {
        setError("Too many attempts. Try again later.");
      } else {
        setError(
          "The request could not be confirmed. Check your password and session.",
        );
      }
    } finally {
      setPassword("");
      setBusy(false);
    }
  }

  return (
    <Card>
      <div className="as-card-title">
        <Trash2 size={20} />
        <h2>Account deletion</h2>
      </div>
      <p className="as-copy">
        Request deletion of your account and eligible data. Submitting the
        request removes your access immediately. An authorized operator
        processes the deletion and any records that need to be retained.
      </p>
      <Button variant="danger" onClick={() => setOpen(true)}>
        Request account deletion
      </Button>
      {open && (
        <Modal
          title={requestId ? "Deletion requested" : "Confirm account deletion"}
          onClose={close}
        >
          {requestId ? (
            <div className="as-form">
              <p role="status">
                Save this request ID to follow up with your administrator.
              </p>
              <code>{requestId}</code>
              <div className="as-modal-actions">
                <Button autoFocus onClick={close}>
                  Done
                </Button>
              </div>
            </div>
          ) : (
            <form className="as-form" onSubmit={submit}>
              <ErrorNotice message={error} />
              <Field label="Current password">
                <input
                  className="as-input"
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  maxLength={1024}
                  disabled={busy}
                  required
                />
              </Field>
              <div className="as-modal-actions">
                <Button disabled={busy} onClick={close}>
                  Cancel
                </Button>
                <Button
                  type="submit"
                  variant="danger"
                  disabled={busy || !password}
                >
                  {busy ? "Submitting…" : "Confirm deletion request"}
                </Button>
              </div>
            </form>
          )}
        </Modal>
      )}
    </Card>
  );
}
