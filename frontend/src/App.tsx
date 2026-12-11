import {
  Component,
  lazy,
  Suspense,
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import {
  Link,
  NavLink,
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router-dom";
import {
  Activity,
  ArrowRight,
  Bell,
  BookOpen,
  Bot,
  Check,
  ChevronDown,
  Command,
  CreditCard,
  ClipboardCheck,
  ExternalLink,
  LayoutDashboard,
  ListTree,
  LogOut,
  Menu,
  Network,
  Plus,
  Search,
  Settings as SettingsIcon,
  ShieldCheck,
  Workflow,
  Users,
  X,
} from "lucide-react";
import {
  Button,
  Card,
  ErrorNotice,
  Field,
  Modal,
  Spinner,
} from "./components/ui";
import { DashboardProvider, useDashboard } from "./lib/dashboard";
import { NewRunProvider, useNewRun } from "./lib/run-dialog";
import { useSession } from "./lib/session";
import {
  WorkspaceProvider,
  WorkspaceSelector,
  useWorkspace,
} from "./lib/workspace";
import { TrialProvider, useTrial } from "./lib/trial";
import { RecoveryReviewLink } from "./components/RecoveryReviewLink";
import { LanguageSelector } from "./components/LanguageSelector";
import { useAlertCopy } from "./lib/alert-copy";
import { useI18n } from "./lib/i18n";
const Dashboard = lazy(() => import("./pages/Dashboard"));
const Agents = lazy(() => import("./pages/Agents"));
const Connections = lazy(() => import("./pages/Connections"));
const Workflows = lazy(() => import("./pages/Workflows"));
const Runs = lazy(() => import("./pages/Runs"));
const Triage = lazy(() => import("./pages/Triage"));
const Knowledge = lazy(() => import("./pages/Knowledge"));
const Observability = lazy(() => import("./pages/Observability"));
const Billing = lazy(() => import("./pages/Billing"));
const Settings = lazy(() => import("./pages/Settings"));
const WorkspacePage = lazy(() => import("./pages/Workspace"));
const LocalAccount = lazy(() => import("./pages/LocalAccount"));

const navigation = [
  {
    to: "/",
    label: "Dashboard",
    icon: LayoutDashboard,
    title: "Dashboard Overview",
    description: "Monitor agents, workflows and infrastructure",
  },
  {
    to: "/agents",
    label: "Agents",
    icon: Bot,
    title: "Your agents",
    description: "Configure models, instructions and allowed tools",
  },
  {
    to: "/workflows",
    label: "Workflow Builder",
    icon: Workflow,
    title: "Workflow Builder",
    description: "Design and manage durable agent workflows",
  },
  {
    to: "/connections",
    label: "Model Connections",
    icon: Network,
    title: "Model connections",
    description: "Connect providers, explore models and manage fallback routes",
  },
  {
    to: "/triage",
    label: "Tickets",
    icon: ClipboardCheck,
    title: "Tickets",
    description: "Review ticket classifications and confirm each request",
  },
  {
    to: "/runs",
    label: "Runs / Traces",
    icon: ListTree,
    title: "Runs & traces",
    description: "Follow execution, inspect events and resolve approvals",
  },
  {
    to: "/knowledge",
    label: "Knowledge & Memory",
    icon: BookOpen,
    title: "Knowledge & memory",
    description: "Understand your connected knowledge capabilities",
  },
  {
    to: "/observability",
    label: "Observability",
    icon: Activity,
    title: "Observability",
    description: "Inspect queue health, usage and execution signals",
  },
  {
    to: "/billing",
    label: "Billing & Usage",
    icon: CreditCard,
    title: "Billing & usage",
    description: "Manage subscriptions, consent limits and invoices",
  },
  {
    to: "/workspace",
    label: "Workspace",
    icon: Users,
    title: "Workspace",
    description: "Manage the team, permissions and local pilot access",
  },
  {
    to: "/settings",
    label: "Settings",
    icon: SettingsIcon,
    title: "Workspace settings",
    description: "Manage your profile, security and runtime configuration",
  },
];

function visibleNavigation(
  localSaas: boolean,
  can: (action: string) => boolean,
) {
  return navigation.filter((item) => {
    if (item.to === "/workspace") return localSaas;
    const action = (
      {
        "/": "runs_read",
        "/observability": "runs_read",
        "/knowledge": "definitions_read",
        "/agents": "definitions_read",
        "/workflows": "definitions_read",
        "/connections": "connections_read",
        "/runs": "runs_read",
        "/triage": "review",
        "/billing": "billing_read",
      } as Record<string, string>
    )[item.to];
    return !action || can(action);
  });
}

function Brand() {
  const { t } = useI18n();
  return (
    <div className="brand">
      <span className="brand-mark">
        <svg width="28" height="28" viewBox="0 0 32 32" aria-hidden="true">
          <path
            d="M7 25L15.5 6H20L25 25H20.8L19.6 20H12.6L10.4 25Z"
            fill="white"
          />
          <path d="M14.2 16.5H18.9L17.3 10.5Z" fill="#8965d4" />
          <path
            d="M22 7L25 10M9 11L12 8"
            stroke="white"
            strokeWidth="2.3"
            strokeLinecap="round"
          />
        </svg>
      </span>
      <span>
        <strong>AgentOps</strong>
        <small>{t("AI AGENTS PLATFORM")}</small>
      </span>
    </div>
  );
}

function Login() {
  const { t } = useI18n();
  const { session, login, error: connectionError, refresh } = useSession();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await login(username, password);
      setPassword("");
    } catch (error) {
      setError(error instanceof Error ? error.message : "Unable to sign in.");
      setPassword("");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="login-screen">
      <div className="login-brand-panel">
        <Brand />
        <div className="login-illustration">
          <div className="orbit orbit-one" />
          <div className="orbit orbit-two" />
          <div className="orbit orbit-three" />
          <div className="login-node login-node-one">
            <Bot size={25} />
          </div>
          <div className="login-node login-node-two">
            <Workflow size={27} />
          </div>
          <div className="login-node login-node-three">
            <ShieldCheck size={25} />
          </div>
          <div className="login-orb">
            <Activity size={46} strokeWidth={1.4} />
          </div>
        </div>
        <h1>
          {t("Your agents.")}
          <br />
          {t("One clear view.")}
        </h1>
        <p>
          {t("Build reliable workflows. Follow every run.")}
          <br />
          {t("Keep usage and decisions in sight.")}
        </p>
        <span className="login-panel-footer">
          {t("A workspace for thoughtful automation.")}
        </span>
      </div>
      <div className="login-form-panel">
        <div className="login-mobile-brand">
          <Brand />
        </div>
        <form className="login-form" onSubmit={submit}>
          <span className="eyebrow">{t("WELCOME TO AGENTOPS")}</span>
          <h2>{t("Good to see you again.")}</h2>
          <p>{t("Sign in to your workspace to continue.")}</p>
          <ErrorNotice message={error || connectionError} />
          {connectionError && (
            <Button
              onClick={() => {
                refresh().catch((error) => setError(error.message));
              }}
            >
              {t("Reconnect")}
            </Button>
          )}
          <Field label={t("Username")}>
            <input
              name="username"
              autoComplete="username"
              value={username}
              onChange={(event) => setUsername(event.target.value)}
              required
              maxLength={150}
              autoFocus
            />
          </Field>
          <Field label={t("Password")}>
            <input
              name="password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              required
              maxLength={1024}
            />
          </Field>
          <Button
            type="submit"
            variant="primary"
            disabled={busy || Boolean(connectionError)}
            className="sign-in-button"
          >
            {busy ? <Spinner /> : t("Sign in")}
            {!busy && <ArrowRight size={18} />}
          </Button>
          {session.local_saas?.enabled ? (
            <nav
              className="login-help saas-account-links"
              aria-label={t("Local account")}
            >
              <Link to="/account/register">{t("Create a local account")}</Link>
              <Link to="/account/reset">{t("Change password")}</Link>
              <Link to="/account/verify">{t("Verify account")}</Link>
            </nav>
          ) : (
            <p className="login-help">
              {t("Need an account or help signing in?")}
              <br />
              {t("Contact your workspace administrator.")}
            </p>
          )}
          <div className="login-security">
            <ShieldCheck size={15} />
            {t("Secure session · Credentials stay in your workspace")}
          </div>
        </form>
      </div>
    </div>
  );
}

function SearchDialog({ close }: { close: () => void }) {
  const { t, locale } = useI18n();
  const [query, setQuery] = useState("");
  const { data } = useDashboard();
  const navigate = useNavigate();
  const { enabled, can } = useWorkspace();
  const pages = visibleNavigation(enabled, can).filter((item) =>
    t(item.label)
      .toLocaleLowerCase(locale)
      .includes(query.toLocaleLowerCase(locale)),
  );
  const runs =
    data?.recent_runs.filter((run) =>
      `${run.workflow_name} ${run.id}`
        .toLowerCase()
        .includes(query.toLowerCase()),
    ) ?? [];
  const go = (path: string) => {
    navigate(path);
    close();
  };
  return (
    <Modal title={t("Find your way")} onClose={close}>
      <label className="search-dialog-input">
        <Search size={19} />
        <input
          autoFocus
          aria-label={t("Search pages or recent runs")}
          placeholder={t("Search pages or recent runs…")}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
      </label>
      <div className="search-results">
        <span className="eyebrow">{t("PAGES")}</span>
        {pages.map((item) => (
          <button key={item.to} onClick={() => go(item.to)}>
            <item.icon size={18} />
            <span>{t(item.label)}</span>
            <ArrowRight size={14} />
          </button>
        ))}
        {runs.length > 0 && <span className="eyebrow">{t("RECENT RUNS")}</span>}
        {runs.map((run) => (
          <button key={run.id} onClick={() => go(`/runs/${run.id}`)}>
            <ListTree size={18} />
            <span>
              {run.workflow_name}
              <small>#{run.id.slice(0, 8)}</small>
            </span>
            <ArrowRight size={14} />
          </button>
        ))}
        {!pages.length && !runs.length && (
          <p className="muted">{t("No matching page or recent run.")}</p>
        )}
      </div>
    </Modal>
  );
}

function Layout() {
  const { t } = useI18n();
  const alertCopy = useAlertCopy();
  const { session, logout } = useSession();
  const { enabled: localSaas, workspace, can } = useWorkspace();
  const { status: trial, loading: trialLoading } = useTrial();
  const menu = visibleNavigation(localSaas, can);
  const { data, error: dashboardError } = useDashboard();
  const { open } = useNewRun();
  const location = useLocation();
  const navigate = useNavigate();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [search, setSearch] = useState(false);
  const [notifications, setNotifications] = useState(false);
  const [account, setAccount] = useState(false);
  const [logoutError, setLogoutError] = useState("");
  const alertRef = useRef<HTMLDivElement>(null);
  const accountRef = useRef<HTMLDivElement>(null);
  const mobileClose = useRef<HTMLButtonElement>(null);
  const current =
    navigation.find(
      (item) => item.to !== "/" && location.pathname.startsWith(item.to),
    ) ?? navigation[0];
  const user = session.user!;
  const name = `${user.first_name} ${user.last_name}`.trim() || user.username;
  const initials = name
    .split(/\s+/)
    .slice(0, 2)
    .map((part) => part[0])
    .join("")
    .toUpperCase();
  useEffect(() => {
    setMobileOpen(false);
    setAccount(false);
    setNotifications(false);
  }, [location.pathname]);
  useEffect(() => {
    document.title = `${t(current.title)} · AgentOps`;
  }, [current.title, t]);
  useEffect(() => {
    const keydown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setSearch(true);
      }
      if (event.key === "Escape") {
        setMobileOpen(false);
        setAccount(false);
        setNotifications(false);
      }
    };
    const click = (event: MouseEvent) => {
      if (!alertRef.current?.contains(event.target as Node))
        setNotifications(false);
      if (!accountRef.current?.contains(event.target as Node))
        setAccount(false);
    };
    document.addEventListener("keydown", keydown);
    document.addEventListener("click", click);
    return () => {
      document.removeEventListener("keydown", keydown);
      document.removeEventListener("click", click);
    };
  }, []);
  useEffect(() => {
    if (mobileOpen) mobileClose.current?.focus();
  }, [mobileOpen]);
  const ready =
    data?.metrics.system_health.status === "ready" && !dashboardError;
  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">
        {t("Skip to content")}
      </a>
      {mobileOpen && (
        <div
          className="navigation-backdrop"
          onClick={() => setMobileOpen(false)}
        />
      )}
      <aside
        className={`sidebar ${mobileOpen ? "sidebar-open" : ""}`}
        role={mobileOpen ? "dialog" : undefined}
        aria-modal={mobileOpen || undefined}
        aria-label={t("Main navigation")}
      >
        <div className="sidebar-brand">
          <Brand />
          <button
            ref={mobileClose}
            className="icon-button close-navigation"
            aria-label={t("Close navigation")}
            onClick={() => setMobileOpen(false)}
          >
            <X size={20} />
          </button>
        </div>
        <nav className="main-navigation">
          {menu.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.to === "/"}
              className={({ isActive }) =>
                `nav-item ${isActive ? "nav-active" : ""}`
              }
            >
              <item.icon size={21} strokeWidth={1.6} />
              <span>{t(item.label)}</span>
            </NavLink>
          ))}
          <RecoveryReviewLink
            enabled={session.capabilities.side_effects_enabled === true}
          />
        </nav>
        <div className="sidebar-bottom">
          <Link className="sidebar-health" to="/observability">
            <span className={`health-dot ${ready ? "" : "health-pending"}`} />
            {t(
              ready
                ? "API & database ready"
                : data
                  ? "Check workspace status"
                  : "Connecting to workspace",
            )}
          </Link>
          <Link className="sidebar-profile" to="/settings">
            <span className="avatar">{initials}</span>
            <span>
              <strong>{name}</strong>
              <small>
                {t(
                  workspace
                    ? {
                        owner: "Owner",
                        admin: "Administrator",
                        operator: "Operator",
                        billing: "Billing",
                      }[workspace.role]
                    : user.is_staff
                      ? "Workspace admin"
                      : "Workspace member",
                )}
              </small>
            </span>
            <ChevronDown size={15} />
          </Link>
        </div>
      </aside>
      <div className="main-shell" inert={mobileOpen}>
        <header className="topbar">
          <button
            className="icon-button open-navigation"
            aria-label={t("Open navigation")}
            onClick={() => setMobileOpen(true)}
          >
            <Menu size={22} />
          </button>
          <div className="topbar-title">
            <h1>{t(current.title)}</h1>
            <p>{t(current.description)}</p>
          </div>
          <div className="topbar-actions">
            <WorkspaceSelector />
            <LanguageSelector />
            <span
              className="environment-pill"
              title={t("This server's environment")}
            >
              {t(
                session.environment === "production"
                  ? "Production"
                  : "Development",
              )}
              <span className="environment-dot" />
            </span>
            <button
              className="icon-button"
              aria-label={t("Search workspace")}
              onClick={() => setSearch(true)}
              title={t("Search · Ctrl/⌘ K")}
            >
              <Search size={21} />
            </button>
            <div className="popover-anchor" ref={alertRef}>
              <button
                className="icon-button notification-button"
                aria-label={t("Workspace alerts")}
                aria-expanded={notifications}
                onClick={() => {
                  setNotifications(!notifications);
                  setAccount(false);
                }}
              >
                <Bell size={20} />
                {Boolean(data?.alerts.length) && (
                  <span className="notification-count">
                    {data!.alerts.length > 9 ? "9+" : data!.alerts.length}
                  </span>
                )}
              </button>
              {notifications && (
                <div className="popover alerts-popover">
                  <div className="popover-heading">
                    <strong>{t("Workspace alerts")}</strong>
                    <span>{data?.alerts.length ?? 0}</span>
                  </div>
                  {data?.alerts.length ? (
                    data.alerts.map((alert) => {
                      const copy = alertCopy(alert);
                      return (
                        <Link to={alert.href} key={alert.id}>
                          <span
                            className={`alert-indicator alert-${alert.kind}`}
                          />
                          <div>
                            <strong>{copy.title}</strong>
                            <small>{copy.description}</small>
                          </div>
                          <ExternalLink size={13} />
                        </Link>
                      );
                    })
                  ) : (
                    <div className="popover-empty">
                      <Check size={20} />
                      {t("No workspace alerts right now.")}
                    </div>
                  )}
                </div>
              )}
            </div>
            <div className="popover-anchor account-anchor" ref={accountRef}>
              <button
                className="avatar avatar-button"
                aria-label={t("Account menu")}
                aria-expanded={account}
                onClick={() => {
                  setAccount(!account);
                  setNotifications(false);
                }}
              >
                {initials}
              </button>
              {account && (
                <div className="popover account-popover">
                  <strong>{name}</strong>
                  <small>{user.username}</small>
                  <button
                    onClick={() => {
                      navigate("/settings");
                      setAccount(false);
                    }}
                  >
                    <SettingsIcon size={16} />
                    {t("Account settings")}
                  </button>
                  <button
                    onClick={() => {
                      logout().catch((error) => setLogoutError(error.message));
                    }}
                  >
                    <LogOut size={16} />
                    {t("Sign out")}
                  </button>
                </div>
              )}
            </div>
            <Button
              variant="primary"
              onClick={() => open()}
              className="new-run-button"
              aria-label={t("New run")}
              disabled={
                workspace?.active === false ||
                !can("runs_execute") ||
                (workspace?.enrollment_mode === "managed" &&
                  (trialLoading || !trial?.can_execute))
              }
            >
              <Plus size={19} />
              <span>{t("New run")}</span>
            </Button>
          </div>
        </header>
        <main id="main-content" className="main-content" tabIndex={-1}>
          <ErrorNotice message={logoutError} />
          <Suspense
            fallback={
              <div className="dashboard-loading">
                <Spinner />
                <span>{t("Opening page…")}</span>
              </div>
            }
          >
            <Routes>
              <Route
                path="/"
                element={
                  workspace?.role === "billing" ? (
                    <Navigate to="/billing" replace />
                  ) : (
                    <Dashboard />
                  )
                }
              />
              <Route path="/agents" element={<Agents />} />
              <Route path="/connections" element={<Connections />} />
              <Route path="/workflows" element={<Workflows />} />
              <Route path="/triage" element={<Triage />} />
              <Route path="/runs" element={<Runs />} />
              <Route path="/runs/:id" element={<Runs />} />
              <Route path="/knowledge" element={<Knowledge />} />
              <Route path="/observability" element={<Observability />} />
              <Route path="/billing" element={<Billing />} />
              <Route path="/settings" element={<Settings />} />
              {localSaas && (
                <>
                  <Route path="/workspace" element={<WorkspacePage />} />
                  <Route
                    path="/account/verify"
                    element={<LocalAccount mode="verify" />}
                  />
                  <Route
                    path="/account/verification-request"
                    element={<LocalAccount mode="verification-request" />}
                  />
                  <Route
                    path="/account/invitation"
                    element={<LocalAccount mode="invitation" />}
                  />
                  <Route
                    path="/account/reset"
                    element={<LocalAccount mode="reset" />}
                  />
                  <Route
                    path="/account/reset-confirm"
                    element={<LocalAccount mode="reset-confirm" />}
                  />
                </>
              )}
              <Route
                path="*"
                element={
                  <Card>
                    <div className="empty-state">
                      <Command size={30} />
                      <h2>{t("This page does not exist")}</h2>
                      <p>
                        {t("Choose a section from the navigation to continue.")}
                      </p>
                      <Link className="button button-primary" to="/">
                        {t("Back to dashboard")}
                      </Link>
                    </div>
                  </Card>
                }
              />
            </Routes>
          </Suspense>
        </main>
      </div>
      {search && <SearchDialog close={() => setSearch(false)} />}
    </div>
  );
}

export class AppErrorBoundary extends Component<
  { children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? <AppFailure /> : this.props.children;
  }
}

function AppFailure() {
  const { t } = useI18n();
  return (
    <div className="app-failure">
      <Card>
        <h1>{t("We could not display this page.")}</h1>
        <p>{t("Your saved workspace data is still on the server.")}</p>
        <Button variant="primary" onClick={() => window.location.reload()}>
          {t("Reload workspace")}
        </Button>
      </Card>
    </div>
  );
}

function GuestLayout({ children }: { children: ReactNode }) {
  const { t } = useI18n();
  useEffect(() => {
    document.title = `${t("Sign in")} · AgentOps`;
  }, [t]);
  return (
    <div className="guest-shell">
      <header className="guest-language-header">
        <LanguageSelector />
      </header>
      {children}
    </div>
  );
}

export default function App() {
  const { t } = useI18n();
  const { session, loading } = useSession();
  if (loading)
    return (
      <div className="boot-screen">
        <Brand />
        <Spinner />
        <span>{t("Opening your workspace…")}</span>
      </div>
    );
  if (!session.authenticated || !session.user)
    return (
      <GuestLayout>
        {session.local_saas?.enabled ? (
          <Suspense
            fallback={
              <div className="boot-screen">
                <Spinner />
              </div>
            }
          >
            <Routes>
              <Route
                path="/account/register"
                element={<LocalAccount mode="register" />}
              />
              <Route
                path="/account/verify"
                element={<LocalAccount mode="verify" />}
              />
              <Route
                path="/account/reset"
                element={<LocalAccount mode="reset" />}
              />
              <Route
                path="/account/reset-confirm"
                element={<LocalAccount mode="reset-confirm" />}
              />
              <Route
                path="/account/invitation"
                element={<LocalAccount mode="invitation" />}
              />
              <Route path="*" element={<Login />} />
            </Routes>
          </Suspense>
        ) : (
          <Login />
        )}
      </GuestLayout>
    );
  return (
    <WorkspaceProvider>
      <TrialProvider>
        <DashboardProvider>
          <NewRunProvider>
            <Layout />
          </NewRunProvider>
        </DashboardProvider>
      </TrialProvider>
    </WorkspaceProvider>
  );
}
