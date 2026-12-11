import { useI18n } from "./i18n";
import type { DashboardData } from "./types";

const titles: Record<string, string> = {
  "human-approval": "Runs awaiting approval: {count}",
  "failed-runs": "Failed runs in 24 hours: {count}",
  "unknown-usage": "Calls with unknown usage: {count}",
  "overage-due": "Overage invoices awaiting payment: {count}",
};

export function useAlertCopy() {
  const { locale, t } = useI18n();
  return (alert: DashboardData["alerts"][number]) => {
    const title = Object.hasOwn(titles, alert.id)
      ? titles[alert.id]
      : undefined;
    return {
      title:
        title && alert.count !== undefined
          ? t(title, {
              count: new Intl.NumberFormat(locale).format(alert.count),
            })
          : alert.title,
      description: t(alert.description),
    };
  };
}
