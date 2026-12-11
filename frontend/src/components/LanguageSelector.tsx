import { Globe } from "lucide-react";
import { languages, useI18n, type Locale } from "../lib/i18n";

export function LanguageSelector() {
  const { locale, setLocale, t } = useI18n();
  return (
    <label className="language-selector">
      <Globe size={17} aria-hidden="true" />
      <select
        aria-label={t("Language")}
        value={locale}
        onChange={(event) => setLocale(event.currentTarget.value as Locale)}
      >
        {languages.map((language) => (
          <option
            key={language.value}
            value={language.value}
            lang={language.value}
          >
            {language.label}
          </option>
        ))}
      </select>
    </label>
  );
}
