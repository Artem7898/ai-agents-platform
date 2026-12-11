import {
  createContext,
  Fragment,
  useCallback,
  useContext,
  useEffect,
  useState,
  useRef,
  type ReactNode,
} from "react";
import { api, setWorkspaceId } from "./api";
import { useSession } from "./session";
import { saasError } from "./local-saas";
import { useI18n } from "./i18n";
import { Button, Card, ErrorNotice, Spinner } from "../components/ui";
import { LanguageSelector } from "../components/LanguageSelector";
import "../pages/saas.css";

export interface Workspace {
  id: string;
  name: string;
  owner_id: number;
  role: "owner" | "admin" | "operator" | "billing";
  active: boolean;
  enrollment_mode: "managed" | "legacy";
  enrolled_at: string | null;
  created_at: string;
  capabilities: string[];
}
interface WorkspaceContextValue {
  enabled: boolean;
  workspaces: Workspace[];
  workspace: Workspace | null;
  select: (id: string) => void;
  refresh: (selectId?: string) => Promise<void>;
  can: (action: string) => boolean;
}
const legacy: WorkspaceContextValue = {
  enabled: false,
  workspaces: [],
  workspace: null,
  select: () => {},
  refresh: async () => {},
  can: () => true,
};
const WorkspaceContext = createContext<WorkspaceContextValue>(legacy);

/** Keep the actual signed-in actor; a workspace header is only a server-checked scope. */
export function WorkspaceProvider({ children }: { children: ReactNode }) {
  const { t } = useI18n();
  const { session } = useSession();
  const enabled = session.local_saas?.enabled === true;
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [selected, setSelected] = useState("");
  const [ready, setReady] = useState(!enabled);
  const [error, setError] = useState("");
  const generation = useRef(0);
  const refresh = useCallback(
    async (selectId?: string) => {
      if (!enabled) return;
      const current = ++generation.current;
      const result = await api<{ results: Workspace[] }>("workspaces/");
      if (current !== generation.current) return;
      setWorkspaces(result.results);
      setSelected((current) => {
        const next =
          result.results.find((item) => item.id === (selectId ?? current)) ??
          result.results.find((item) => item.owner_id === session.user?.id) ??
          result.results[0];
        setWorkspaceId(next?.id ?? "");
        return next?.id ?? "";
      });
      setError("");
      setReady(true);
    },
    [enabled, session.user?.id],
  );
  useEffect(() => {
    setWorkspaceId("");
    if (!enabled) {
      setReady(true);
      return;
    }
    let active = true;
    setReady(false);
    refresh().catch((cause) => {
      if (active) setError(saasError(cause));
    });
    return () => {
      active = false;
      generation.current += 1;
      setWorkspaceId("");
    };
  }, [enabled, refresh]);
  const workspace = workspaces.find((item) => item.id === selected) ?? null;
  const select = (id: string) => {
    if (!workspaces.some((item) => item.id === id)) return;
    setWorkspaceId(id);
    setSelected(id);
  };
  if (!ready)
    return (
      <div className="boot-screen">
        <header className="guest-language-header">
          <LanguageSelector />
        </header>
        {error ? (
          <Card>
            <ErrorNotice message={error} />
            <Button
              onClick={() =>
                refresh().catch((cause) => setError(saasError(cause)))
              }
            >
              {t("Retry workspace access")}
            </Button>
          </Card>
        ) : (
          <Spinner />
        )}
      </div>
    );
  return (
    <WorkspaceContext.Provider
      value={{
        enabled,
        workspaces,
        workspace,
        select,
        refresh,
        can: (action) => !workspace || workspace.capabilities.includes(action),
      }}
    >
      <Fragment key={selected || "personal"}>{children}</Fragment>
    </WorkspaceContext.Provider>
  );
}
export const useWorkspace = () => useContext(WorkspaceContext);

export function WorkspaceSelector() {
  const { t } = useI18n();
  const { enabled, workspace, workspaces, select } = useWorkspace();
  if (!enabled || !workspace) return null;
  return (
    <label className="saas-workspace-selector">
      <span className="saas-sr-only">{t("Current workspace")}</span>
      <select
        value={workspace.id}
        onChange={(event) => select(event.target.value)}
      >
        {workspaces.map((item) => (
          <option key={item.id} value={item.id}>
            {item.active
              ? item.name
              : t("{name} (closed)", { name: item.name })}
          </option>
        ))}
      </select>
    </label>
  );
}
