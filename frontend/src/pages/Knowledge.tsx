import {
  BookOpen,
  Database,
  FileSearch,
  HardDrive,
  Info,
  LockKeyhole,
  Network,
  ShieldCheck,
} from "lucide-react";
import { Link } from "react-router-dom";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import { Badge, Card, PageHeader } from "../components/ui";
import "./agents-settings.css";

export default function Knowledge() {
  const { t } = useI18n();
  const { session } = useSession();
  const configured = Boolean(session.capabilities.knowledge_search_configured);
  return (
    <div className="as-page">
      <PageHeader
        title={t("Knowledge & memory")}
        description={t(
          "Understand the knowledge services your agents can actually access.",
        )}
      />
      <div className="as-info-banner">
        <Info size={20} />
        <p>
          {t(
            "Knowledge search is connected separately for each account. Document ingestion, index statistics and persistent agent memory are not connected to this console.",
          )}
        </p>
      </div>
      <div className="as-mini-stats">
        <Card>
          <span className="as-stat-icon">
            <FileSearch size={22} />
          </span>
          <div>
            <strong>{t(configured ? "Configured" : "Not configured")}</strong>
            <span>{t("Internal knowledge search")}</span>
          </div>
        </Card>
        <Card>
          <span className="as-stat-icon as-mint">
            <Database size={22} />
          </span>
          <div>
            <strong>{t("Unavailable")}</strong>
            <span>{t("Index and document statistics")}</span>
          </div>
        </Card>
        <Card>
          <span className="as-stat-icon as-amber">
            <HardDrive size={22} />
          </span>
          <div>
            <strong>{t("Not connected")}</strong>
            <span>{t("Persistent agent memory")}</span>
          </div>
        </Card>
      </div>
      <div className="as-settings-grid">
        <Card>
          <div className="as-card-heading">
            <div className="as-card-title">
              <BookOpen size={22} />
              <h2>{t("Internal knowledge search")}</h2>
            </div>
            <Badge status={configured ? "configured" : "pending"}>
              {t(configured ? "Configured" : "Not configured")}
            </Badge>
          </div>
          <p className="as-copy">
            {t(
              "Agents can search the knowledge service connected for your account. Choose which agents may use search; permissions are checked on every request.",
            )}
          </p>
          <div
            className="as-connection-diagram"
            aria-label={t(
              "An authorized agent searches the knowledge service connected for this account",
            )}
          >
            <span>
              <BookOpen size={20} />
              {t("Agent")}
            </span>
            <span aria-hidden="true">→</span>
            <span>
              <ShieldCheck size={20} />
              {t("Allowed tool")}
            </span>
            <span aria-hidden="true">→</span>
            <span>
              <Database size={20} />
              {t("Search service")}
            </span>
          </div>
          <p className="as-note">
            {t(
              "Configuration does not establish service health or index readiness. Search behavior must be verified in an actual workflow.",
            )}
          </p>
          <Link className="as-text-link" to="/agents">
            {t("Manage agent tool access →")}
          </Link>
        </Card>
        <Card>
          <div className="as-card-title">
            <LockKeyhole size={22} />
            <h2>{t("Controlled access")}</h2>
          </div>
          <ul className="as-knowledge-list">
            <li>
              <ShieldCheck size={19} />
              <div>
                <strong>{t("Explicit tool permissions")}</strong>
                <p>
                  {t(
                    "An agent can use only its selected tools. The search service must authorize documents for your account before returning any content.",
                  )}
                </p>
              </div>
            </li>
            <li>
              <Network size={19} />
              <div>
                <strong>{t("Operator-managed endpoint")}</strong>
                <p>
                  {t(
                    "The server operator configures the trusted search service. Its address and credentials are not edited in agent prompts.",
                  )}
                </p>
              </div>
            </li>
            <li>
              <FileSearch size={19} />
              <div>
                <strong>{t("Source references")}</strong>
                <p>
                  {t(
                    "Search results include document identifiers and versions. Use run results and events to inspect the sources and how the workflow continued.",
                  )}
                </p>
              </div>
            </li>
          </ul>
          <Link className="as-text-link" to="/runs">
            {t("Inspect runs and traces →")}
          </Link>
        </Card>
      </div>
      <Card>
        <div className="as-card-title">
          <Network size={22} />
          <h2>{t("Connect your knowledge service")}</h2>
        </div>
        <div className="as-setup-steps">
          <div>
            <span>1</span>
            <h3>{t("Configure the service")}</h3>
            <p>
              {t(
                "Ask your administrator to connect a read-only search service for your account and confirm which documents it may return.",
              )}
            </p>
          </div>
          <div>
            <span>2</span>
            <h3>{t("Grant agent access")}</h3>
            <p>
              {t(
                "Select the search tool on an agent using a runtime that supports tool calling.",
              )}
            </p>
          </div>
          <div>
            <span>3</span>
            <h3>{t("Verify a workflow")}</h3>
            <p>
              {t(
                "Run a representative query and check the source references, tool event and final response. Confirm that another account’s documents are excluded.",
              )}
            </p>
          </div>
        </div>
        <p className="as-footnote">
          {t(
            "Upload, indexing, connectors and memory management will need a dedicated backend integration before they can appear as working controls.",
          )}
        </p>
      </Card>
    </div>
  );
}
