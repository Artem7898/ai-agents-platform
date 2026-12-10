import { ApiError } from "./api";

const messages: Record<string, string> = {
  trial_not_started:
    "Activa la prueba después de completar la verificación local.",
  trial_required: "Activa la prueba o restaura el acceso financiado.",
  trial_expired:
    "La prueba de 14 días ha finalizado. Las ejecuciones guardadas se conservan.",
  trial_run_limit: "Se alcanzó el límite de ejecuciones de la prueba.",
  trial_call_limit: "Se alcanzó el límite de intentos del modelo.",
  trial_token_limit: "Se alcanzó el límite de tokens de la prueba.",
  trial_platform_cost_limit:
    "Se alcanzó el presupuesto de modelos de la plataforma.",
  trial_cost_limit: "Se alcanzó el presupuesto de modelos de la plataforma.",
  trial_member_limit: "Se alcanzó el límite de miembros de la prueba.",
  trial_workflow_limit:
    "Se alcanzó el límite de definiciones de workflow de la prueba.",
  workspace_inactive:
    "El espacio está cerrado o inactivo. Las nuevas acciones están bloqueadas.",
  workspace_execution_revoked:
    "Los permisos de ejecución han cambiado. Revisa el acceso del equipo.",
  managed_execution_disabled:
    "El servidor ha desactivado las nuevas ejecuciones del piloto local.",
  managed_probe_requires_metering:
    "Esta comprobación requiere una autorización con medición de uso.",
  run_not_waiting_access:
    "La ejecución ya no está en espera de acceso. Actualiza su estado.",
  local_identity_verification_required:
    "Completa la verificación local de la cuenta antes de activar la prueba.",
};
export function saasReason(code: string | null | undefined) {
  if (!code) return "";
  return (
    messages[code] ??
    "El servidor requiere acceso vigente y límites disponibles para continuar."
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
      return "El token no es válido, ha caducado o ya fue utilizado.";
    if (cause.status === 0)
      return "No se pudo conectar con el servidor. Comprueba la conexión y reintenta la misma petición.";
    if (cause.status === 403)
      return "No tienes permiso para esta acción en el espacio seleccionado.";
    if (cause.status === 429)
      return "Hay demasiadas solicitudes. Espera antes de volver a intentarlo.";
    if (cause.status === 400)
      return "Revisa los datos y los requisitos de la contraseña e inténtalo de nuevo.";
    if (cause.status === 409)
      return "La acción no está disponible en el estado actual. Actualiza el acceso y los límites.";
  }
  return "No se pudo completar la solicitud. Actualiza la página y vuelve a intentarlo.";
}
