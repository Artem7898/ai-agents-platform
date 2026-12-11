import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

export const languages = [
  { value: "en", label: "English" },
  { value: "es", label: "Español" },
  { value: "ru", label: "Русский" },
] as const;

export type Locale = (typeof languages)[number]["value"];
type Parameters = Record<string, string | number>;
type Translations = Record<string, readonly [spanish: string, russian: string]>;
type Translator = (source: string, parameters?: Parameters) => string;

const storageKey = "agentops.locale";
const cookieName = "agentops_locale";
// The shell is shared by every route, so the language tables are available
// before a lazily loaded page first renders.
const catalogs = import.meta.glob<{ default: Translations }>("./i18n/*.ts", {
  eager: true,
});
const messages = new Map(
  Object.values(catalogs).flatMap(({ default: catalog }) =>
    Object.entries(catalog),
  ),
);

function isLocale(value: unknown): value is Locale {
  return languages.some((language) => language.value === value);
}

export function translate(
  locale: Locale,
  source: string,
  parameters?: Parameters,
): string {
  const options = messages.get(source);
  const copy =
    locale === "en" ? source : (options?.[locale === "es" ? 0 : 1] ?? source);
  return parameters
    ? copy.replace(/\{(\w+)\}/g, (token, key: string) =>
        Object.hasOwn(parameters, key) ? String(parameters[key]) : token,
      )
    : copy;
}

function getLocale(): Locale {
  if (typeof document === "undefined") return "en";
  const value = document.cookie.match(/(?:^|;\s*)agentops_locale=([^;]+)/)?.[1];
  if (isLocale(value)) return value;
  try {
    const saved = window.localStorage.getItem(storageKey);
    if (isLocale(saved)) return saved;
  } catch {
    // Storage can be disabled by the browser.
  }
  return "en";
}

function persistLocale(locale: Locale) {
  const secure = window.location.protocol === "https:" ? "; Secure" : "";
  document.cookie = `${cookieName}=${locale}; Path=/console; Max-Age=31536000; SameSite=Lax${secure}`;
  try {
    window.localStorage.setItem(storageKey, locale);
  } catch {
    // The same-site preference cookie also supports storage-restricted visits.
  }
}

const I18nContext = createContext<{
  locale: Locale;
  setLocale: (locale: Locale) => void;
  t: Translator;
}>({
  locale: "en",
  setLocale: () => {},
  t: (source, parameters) => translate("en", source, parameters),
});

export function I18nProvider({
  children,
  initialLocale,
}: {
  children: ReactNode;
  initialLocale?: Locale;
}) {
  const [locale, setLocale] = useState(() => initialLocale ?? getLocale());
  useEffect(() => {
    document.documentElement.lang = locale;
  }, [locale]);
  const value = useMemo(
    () => ({
      locale,
      setLocale(next: Locale) {
        if (isLocale(next)) {
          setLocale(next);
          persistLocale(next);
        }
      },
      t: (source: string, parameters?: Parameters) =>
        translate(locale, source, parameters),
    }),
    [locale],
  );
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n() {
  return useContext(I18nContext);
}
