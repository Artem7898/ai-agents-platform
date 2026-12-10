import { saasError } from "../lib/local-saas";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useLocation } from "react-router-dom";
import { ShieldCheck } from "lucide-react";
import { Button, Card, ErrorNotice, Field, Spinner } from "../components/ui";
import { api } from "../lib/api";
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
    title: "Preparar verificación local",
    action: "Preparar token local",
  },
  register: {
    title: "Crear una cuenta de prueba local",
    action: "Crear cuenta",
  },
  verify: { title: "Verificar una cuenta local", action: "Verificar cuenta" },
  reset: {
    title: "Solicitar cambio de contraseña",
    action: "Solicitar cambio",
  },
  "reset-confirm": {
    title: "Elegir una contraseña nueva",
    action: "Cambiar contraseña",
  },
  invitation: { title: "Aceptar una invitación", action: "Aceptar invitación" },
};
export default function LocalAccount({ mode }: { mode: Mode }) {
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
          "Si la solicitud es válida, habrá un mensaje en el outbox local protegido. Pide el token de un solo uso al administrador local. No se envió ningún correo.",
        );
      } else if (mode === "invitation") {
        await refreshWorkspaces(result.workspace_id);
        setMessage(
          "Invitación aceptada. Elige el espacio en el selector de espacios de trabajo.",
        );
      } else if (mode === "verify") {
        await refresh();
        setMessage(
          "Verificación local completada. Puedes iniciar sesión y activar la prueba. No se ha verificado la propiedad de un buzón real.",
        );
      } else {
        setMessage(
          "Contraseña actualizada. Inicia sesión de nuevo con la contraseña nueva.",
        );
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
        <span className="eyebrow">PILOTO SAAS LOCAL</span>
        <h1>{title}</h1>
        <p className="saas-local-notice">
          <ShieldCheck size={18} /> Solo outbox local. La verificación simula el
          flujo de la cuenta; no demuestra la propiedad del buzón ni envía
          correo.
        </p>
        {mode === "invitation" && !session.authenticated ? (
          <p>
            Primero inicia sesión con la identidad a la que se dirigió la
            invitación. <Link to="/">Iniciar sesión</Link>
          </p>
        ) : (
          <form className="saas-form" onSubmit={submit}>
            <ErrorNotice message={error} />
            {message && (
              <p className="saas-success" role="status">
                {message}
              </p>
            )}
            {mode === "register" && (
              <Field label="Usuario">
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
              <Field label="Email">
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
              <Field label="Nombre del espacio">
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
                label="Token de un solo uso"
                hint="Obtén este token del outbox local protegido del administrador."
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
                label="Contraseña nueva"
                hint="Usa una contraseña única de al menos 12 caracteres."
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
              {busy ? <Spinner /> : action}
            </Button>
          </form>
        )}
        <nav
          className="saas-account-links"
          aria-label="Acciones de la cuenta local"
        >
          <Link to="/">
            {session.authenticated ? "Volver al panel" : "Iniciar sesión"}
          </Link>
          {mode !== "verify" && (
            <Link to="/account/verify">Verificar cuenta</Link>
          )}
          {mode === "reset" && (
            <Link to="/account/reset-confirm">Ya tengo un token de cambio</Link>
          )}
        </nav>
      </Card>
    </div>
  );
}
