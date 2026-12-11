export const number = (value: number, locale = "en") =>
  new Intl.NumberFormat(locale, {
    notation: value >= 1000000 ? "compact" : "standard",
    maximumFractionDigits: 1,
  }).format(value);
export function money(
  value: number | string | null,
  currency: string | null,
  minor = false,
  locale = "en",
) {
  if (value === null || !currency) return "—";
  try {
    const formatter = new Intl.NumberFormat(locale, {
      style: "currency",
      currency,
      maximumFractionDigits: 6,
    });
    const digits =
      new Intl.NumberFormat(locale, {
        style: "currency",
        currency,
      }).resolvedOptions().maximumFractionDigits ?? 2;
    return formatter.format(Number(value) / (minor ? 10 ** digits : 1));
  } catch {
    return `${value} ${currency}`;
  }
}
export function duration(seconds: number | null, locale = "en") {
  if (seconds === null) return "—";
  if (locale !== "en") {
    const unit = (value: number, name: "hour" | "minute" | "second") =>
      new Intl.NumberFormat(locale, {
        style: "unit",
        unit: name,
        unitDisplay: "short",
      }).format(value);
    const minutes = Math.floor(seconds / 60);
    if (minutes >= 60)
      return `${unit(Math.floor(minutes / 60), "hour")} ${unit(minutes % 60, "minute")}`;
    if (minutes >= 1)
      return `${unit(minutes, "minute")} ${unit(Math.round(seconds % 60), "second")}`;
    return unit(Math.max(0, Math.round(seconds)), "second");
  }
  if (seconds < 60) return `${Math.max(0, Math.round(seconds))}s`;
  const minutes = Math.floor(seconds / 60);
  return minutes >= 60
    ? `${Math.floor(minutes / 60)}h ${minutes % 60}m`
    : `${minutes}m ${Math.round(seconds % 60)}s`;
}
