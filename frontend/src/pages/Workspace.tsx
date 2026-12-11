import { saasError } from "../lib/local-saas";
import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { Download, Plus, Users } from "lucide-react";
import { api } from "../lib/api";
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
  owner: "Propietario",
  admin: "Administrador",
  operator: "Operador",
  billing: "Facturación",
};
export default function WorkspacePage() {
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
        if (!controller.signal.aborted) setError(cause.message);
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
        "Si la invitación es válida, se preparó en el outbox local protegido. No se envió ningún correo.",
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
        title="Espacio de trabajo"
        description="Equipo, permisos y acceso de prueba del piloto local."
      />
      <ErrorNotice message={error} />
      {notice && (
        <p className="saas-success" role="status">
          {notice}
        </p>
      )}
      {!workspace ? (
        <Card className="saas-card">
          <h2>Activar un espacio de trabajo gestionado</h2>
          <p>
            La inscripción es voluntaria para las cuentas existentes. Los
            recursos y ejecuciones anteriores conservan sus propietarios e
            historial. Las nuevas ejecuciones estarán sujetas a los permisos y
            límites del espacio.
          </p>
          <form className="saas-form" onSubmit={create}>
            <Field label="Nombre del espacio">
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
              Entiendo que las nuevas ejecuciones necesitarán una prueba activa
              o acceso financiado.
            </label>
            <Button variant="primary" type="submit" disabled={!enroll || busy}>
              <Plus size={16} /> Crear espacio gestionado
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
                  {roles[workspace.role]} ·{" "}
                  {workspace.active ? "Abierto" : "Cerrado"}
                </p>
              </div>
              <Badge status={workspace.active ? "active" : "canceled"}>
                {workspace.active ? "Activo" : "Cerrado"}
              </Badge>
            </div>
            <p className="saas-scope-notice">
              El contexto seleccionado limita los recursos. Tu identidad y tus
              permisos se validan en el servidor; el rol de administrador del
              equipo no concede acceso de administrador de Django.
            </p>
            <p className="saas-local-notice">
              La clasificación de solicitudes sigue requiriendo una asignación
              explícita al operador. No se comparte el contenido de las claves
              API.
            </p>
            {workspace.role === "owner" && (
              <div className="saas-actions">
                <Button disabled={busy} onClick={exportMetadata}>
                  <Download size={16} /> Exportar metadatos
                </Button>
                {workspace.active && (
                  <Button
                    variant="danger"
                    onClick={() => setConfirmClose(true)}
                    disabled={busy}
                  >
                    Cerrar espacio
                  </Button>
                )}
              </div>
            )}
            {confirmClose && workspace.active && (
              <div className="saas-scope-notice">
                <p>
                  El cierre bloquea nuevas acciones gestionadas y conserva el
                  historial y las obligaciones existentes. No elimina los datos.
                </p>
                <div className="saas-actions">
                  <Button
                    onClick={() => setConfirmClose(false)}
                    disabled={busy}
                  >
                    Volver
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
                    Confirmar cierre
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
                    <Users size={19} /> Miembros del equipo
                  </h2>
                  <p>
                    El propietario es fijo. Revocar un miembro bloquea sus
                    nuevas acciones.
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
                      <small>{member.active ? "Activo" : "Revocado"}</small>
                    </div>
                    <select
                      aria-label={`Rol de ${member.username}`}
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
                          {label}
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
                          {member.active ? "Revocar" : "Reactivar"}
                        </Button>
                      )}
                  </div>
                ))
              )}
              <form className="saas-form" onSubmit={invite}>
                <h3>Preparar invitación local</h3>
                <Field label="Email del miembro">
                  <input
                    type="email"
                    required
                    maxLength={254}
                    value={email}
                    onChange={(event) => setEmail(event.target.value)}
                  />
                </Field>
                <Field label="Rol de la invitación">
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
                          {label}
                        </option>
                      ))}
                  </select>
                </Field>
                <Button type="submit" variant="primary" disabled={busy}>
                  {busy ? "Preparando…" : "Preparar invitación"}
                </Button>
                <p className="saas-local-notice">
                  El administrador recupera el token del outbox mediante la
                  herramienta local. Las notificaciones reales se conectarán más
                  adelante.
                </p>
              </form>
            </Card>
          )}
          <Card className="saas-card">
            <h2>Verificación local</h2>
            <p>
              Una cuenta nueva debe completar la verificación simulada antes de
              activar la prueba. Si necesitas un token, solicita al
              administrador que revise el outbox local protegido.
            </p>
            <div className="saas-actions">
              <Link to="/account/verification-request">
                Preparar verificación local
              </Link>
              <Link to="/account/verify">Introducir token de verificación</Link>
              <Link to="/account/invitation">Aceptar invitación</Link>
            </div>
          </Card>
        </>
      )}
    </div>
  );
}
