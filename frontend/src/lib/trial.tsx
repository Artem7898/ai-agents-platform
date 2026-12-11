import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";
import { api } from "./api";
import { saasError } from "./local-saas";
import { useWorkspace } from "./workspace";

export interface TrialStatus {
  workspace_id: string;
  state: "not_started" | "active" | "expired" | "exhausted" | "paid" | "legacy";
  starts_at: string | null;
  ends_at: string | null;
  policy_version: string;
  limits: {
    runs: number;
    calls: number;
    tokens: number;
    members: number;
    workflows?: number;
    concurrent_commands: number;
    platform_cost_minor?: number;
  };
  usage: {
    runs: number;
    calls: number;
    reserved_calls: number;
    tokens: number;
    reserved_tokens: number;
    platform_cost_minor?: number;
    reserved_platform_cost_minor?: number;
    members?: number;
    workflows?: number;
  };
  can_start: boolean;
  can_execute: boolean;
  local_verification: boolean;
  reason: string | null;
}
const TrialContext = createContext<{
  status: TrialStatus | null;
  loading: boolean;
  error: string;
  refresh: () => Promise<void>;
}>({ status: null, loading: false, error: "", refresh: async () => {} });

export function TrialProvider({ children }: { children: ReactNode }) {
  const { enabled, workspace } = useWorkspace();
  const [status, setStatus] = useState<TrialStatus | null>(null);
  const [loading, setLoading] = useState(
    enabled && workspace?.enrollment_mode === "managed",
  );
  const [error, setError] = useState("");
  const managed = enabled && workspace?.enrollment_mode === "managed";
  const refresh = useCallback(async () => {
    if (!managed) return;
    try {
      const result = await api<TrialStatus>("trial/");
      setStatus(result);
      setError("");
    } catch (cause) {
      setError(saasError(cause));
    } finally {
      setLoading(false);
    }
  }, [managed, workspace?.id, workspace?.active]);
  useEffect(() => {
    if (!managed) return;
    let active = true;
    const controller = new AbortController();
    api<TrialStatus>("trial/", { signal: controller.signal })
      .then((value) => {
        if (active) {
          setStatus(value);
          setError("");
        }
      })
      .catch((cause) => {
        if (active) setError(saasError(cause));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    const timer = window.setInterval(() => {
      if (!document.hidden) refresh().catch(() => {});
    }, 30_000);
    return () => {
      active = false;
      controller.abort();
      clearInterval(timer);
    };
  }, [managed, refresh]);
  return (
    <TrialContext.Provider value={{ status, loading, error, refresh }}>
      {children}
    </TrialContext.Provider>
  );
}
export const useTrial = () => useContext(TrialContext);
