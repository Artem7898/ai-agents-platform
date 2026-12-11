import { ShieldCheck } from "lucide-react";
import { useI18n } from "../lib/i18n";

export function RecoveryReviewLink({ enabled }: { enabled: boolean }) {
  const { t } = useI18n();
  if (!enabled) return null;
  // This review screen is served by Django, so use full navigation rather than
  // sending it through the console's client-side routes.
  return (
    <a className="nav-item" href="/console/side-effects/">
      <ShieldCheck size={21} strokeWidth={1.6} aria-hidden="true" />
      <span>{t("External operations")}</span>
    </a>
  );
}
