import { useEffect, useState, type FormEvent } from "react";
import {
  CalendarClock,
  CheckCircle2,
  CreditCard,
  FileCheck2,
  Info,
  Receipt,
  RefreshCw,
  ShieldCheck,
  Wallet,
} from "lucide-react";
import { api, ApiError } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import { useWorkspace } from "../lib/workspace";
import { TrialPanel } from "../components/TrialPanel";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorNotice,
  Field,
  Modal,
  PageHeader,
  Spinner,
} from "../components/ui";
import "./agents-settings.css";

type Plan = {
  id: string;
  code: string;
  version: string;
  name: string;
  price_minor: number;
  currency: string;
  included_tokens: number;
  included_requests: number;
  overage_per_million_tokens_minor: number;
  overage_per_request_minor: number;
  enabled: boolean;
};
type Subscription = {
  id: string;
  owner: number;
  mode: string;
  plan: string;
  status: string;
  cancel_at_period_end: boolean;
  next_overage_limit_minor: number;
};
type Invoice = {
  id: string;
  period: string;
  kind: string;
  status: string;
  amount_minor: number;
  currency: string;
  raw_overage_minor: string | null;
  settlement_kind: string;
  issued_at: string;
  paid_at: string | null;
};
type Period = {
  id: string;
  subscription: string;
  plan: string;
  starts_at: string;
  ends_at: string;
  paid_at: string | null;
  closed_at: string | null;
  overage_limit_minor: number;
  used_tokens: number;
  reserved_tokens: number;
  used_calls: number;
  reserved_calls: number;
  invoices: Invoice[];
};
type Payment = {
  id: string;
  invoice: string;
  mode: string;
  amount_minor: number;
  currency: string;
  recorded_at: string;
};
type Page<T> = { results: T[]; count: number };
type Action =
  | { kind: "subscribe"; plan: Plan }
  | { kind: "cap"; subscription: Subscription; plan: Plan }
  | { kind: "cancel"; subscription: Subscription }
  | { kind: "renew"; subscription: Subscription }
  | { kind: "close"; period: Period }
  | { kind: "payment"; invoice: Invoice; owner?: number };
const billingErrors: Record<string, string> = {
  account_blocked: "This billing account is blocked.",
  billing_conflict: "The billing record has changed. Refresh and try again.",
  billing_disabled:
    "Subscription enforcement is disabled by the server operator.",
  invalid_amount: "The invoice amount is invalid.",
  invalid_configuration:
    "Billing configuration is invalid. Contact an administrator.",
  invalid_currency: "The currency code is invalid.",
  invalid_payment_reference: "The payment reference is invalid.",
  invalid_period: "The billing period is invalid.",
  invalid_plan: "This plan is unavailable.",
  invoice_not_open: "This invoice is no longer open for payment.",
  not_found: "The billing record was not found.",
  outstanding_overage: "Settle the outstanding overage before renewing.",
  payment_conflict: "This payment conflicts with an existing record.",
  payment_mismatch:
    "The verified amount or currency does not match the invoice.",
  period_conflict:
    "The requested billing period conflicts with an existing period.",
  period_not_ended: "The billing period has not ended.",
  plan_conflict: "This plan conflicts with an existing version.",
  staff_required: "This action requires a platform finance operator.",
  subscription_canceled: "This subscription is canceled.",
  subscription_conflict: "This subscription conflicts with an existing record.",
  unpaid_period: "The base invoice must be paid before closing the period.",
  usage_unsettled: "Reconcile unresolved usage before closing the period.",
};

const billingModes: Record<string, string> = {
  live: "Production",
  test: "Testing",
};
const billingTabs = {
  invoices: "Invoices",
  periods: "Periods",
  payments: "Payments",
};
type BillingMessage = {
  source: string;
  params?: Record<string, string | number>;
};

class BillingAmountError extends Error {
  constructor(
    readonly currency: string,
    readonly precision: number,
  ) {
    super(
      "Enter a nonnegative {currency} amount with no more than {precision} decimal places.",
    );
  }
}

function message(error: unknown): BillingMessage {
  if (error instanceof BillingAmountError)
    return {
      source: error.message,
      params: { currency: error.currency, precision: error.precision },
    };
  if (error instanceof ApiError) {
    const data = error.data;
    const code =
      data && typeof data === "object" && "code" in data
        ? String(data.code)
        : "";
    if (Object.hasOwn(billingErrors, code))
      return { source: billingErrors[code] };
    if (error.status === 400)
      return { source: "Review the billing details and try again." };
    if (error.status === 401 || error.status === 403)
      return {
        source: "You do not have permission to perform this billing action.",
      };
    if (error.status === 404)
      return { source: "The billing record was not found." };
    if (error.status === 429)
      return { source: "Too many requests. Wait before trying again." };
    if (error.status >= 500)
      return { source: "Billing is temporarily unavailable. Try again later." };
  }
  return {
    source:
      error instanceof Error
        ? error.message
        : "The request could not be completed.",
  };
}
const digits = (currency: string) => {
  try {
    return (
      new Intl.NumberFormat("en", {
        style: "currency",
        currency,
      }).resolvedOptions().maximumFractionDigits ?? 2
    );
  } catch {
    return 2;
  }
};
function formatMoney(locale: string, value: number, currency: string) {
  const major = value / 10 ** digits(currency);
  try {
    return new Intl.NumberFormat(locale, {
      style: "currency",
      currency,
      maximumFractionDigits: digits(currency),
    }).format(major);
  } catch {
    return `${new Intl.NumberFormat(locale, { minimumFractionDigits: digits(currency), maximumFractionDigits: digits(currency) }).format(major)} ${currency}`;
  }
}
function minorUnits(value: string, currency: string) {
  const precision = digits(currency);
  if (
    !new RegExp(`^\\d+${precision ? `(?:\\.\\d{0,${precision}})?` : ""}$`).test(
      value,
    )
  )
    throw new BillingAmountError(currency, precision);
  const [whole, fraction = ""] = value.split(".");
  const amount = Number(whole + fraction.padEnd(precision, "0"));
  if (!Number.isSafeInteger(amount) || amount > 10 ** 12)
    throw new Error("The amount is outside the supported billing limit.");
  return amount;
}
export default function Billing() {
  const { t, locale } = useI18n();
  const money = (value: number, currency: string) =>
    formatMoney(locale, value, currency);
  const dateFormat = new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeZone: "UTC",
  });
  const date = (value: string) => dateFormat.format(new Date(value));
  const timestampFormat = new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeStyle: "medium",
    timeZone: "UTC",
  });
  const timestamp = (value: string) => timestampFormat.format(new Date(value));
  const numberFormat = new Intl.NumberFormat(locale);
  const number = (value: number) => numberFormat.format(value);
  const { session } = useSession();
  const { workspace, can } = useWorkspace();
  const canReadBilling = can("billing_read");
  const canManageBilling = can("billing_manage");
  const canAttestPayment =
    !workspace && session.billing.can_attest_payments === true;
  const [plans, setPlans] = useState<Plan[]>([]);
  const [subscriptions, setSubscriptions] = useState<Subscription[]>([]);
  const [periods, setPeriods] = useState<Period[]>([]);
  const [invoices, setInvoices] = useState<Invoice[]>([]);
  const [payments, setPayments] = useState<Payment[]>([]);
  const [invoiceCount, setInvoiceCount] = useState(0);
  const [paymentCount, setPaymentCount] = useState(0);
  const [invoiceOffset, setInvoiceOffset] = useState(0);
  const [paymentOffset, setPaymentOffset] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<BillingMessage | null>(null);
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);
  const [tab, setTab] = useState("invoices");
  const [action, setAction] = useState<Action | null>(null);
  const [cap, setCap] = useState("0");
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<BillingMessage | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [invoiceLookup, setInvoiceLookup] = useState("");
  const [lookupLoading, setLookupLoading] = useState(false);
  const [payment, setPayment] = useState({
    provider: "manual",
    merchant_account: "",
    external_payment_id: "",
    evidence_ref: "",
  });

  useEffect(() => {
    if (!canReadBilling) return;
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    Promise.all([
      api<Page<Plan>>("billing-plans/?limit=100", {
        signal: controller.signal,
      }),
      api<Page<Subscription>>("billing-subscriptions/?scope=mine&limit=100", {
        signal: controller.signal,
      }),
      api<Page<Period>>("billing-periods/?scope=mine&limit=100", {
        signal: controller.signal,
      }),
      api<Page<Invoice>>(
        `billing-invoices/?scope=mine&limit=20&offset=${invoiceOffset}`,
        { signal: controller.signal },
      ),
      api<Page<Payment>>(
        `billing-payments/?scope=mine&limit=20&offset=${paymentOffset}`,
        { signal: controller.signal },
      ),
    ])
      .then(
        ([
          planData,
          subscriptionData,
          periodData,
          invoiceData,
          paymentData,
        ]) => {
          setPlans(planData.results);
          setSubscriptions(subscriptionData.results);
          setPeriods(periodData.results);
          setInvoices(invoiceData.results);
          setInvoiceCount(invoiceData.count);
          setPayments(paymentData.results);
          setPaymentCount(paymentData.count);
        },
      )
      .catch((error) => {
        if (!controller.signal.aborted) setError(message(error));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [canReadBilling, revision, invoiceOffset, paymentOffset]);

  const subscription = subscriptions.find(
    (item) =>
      item.owner === (workspace?.owner_id ?? session?.user?.id) &&
      item.mode === session?.billing?.mode,
  );
  const plan = plans.find((item) => item.id === subscription?.plan);
  const ownedPeriods = periods.filter(
    (period) => period.subscription === subscription?.id,
  );
  const now = Date.now();
  const currentPeriod = ownedPeriods.find(
    (period) =>
      Boolean(period.paid_at) &&
      new Date(period.starts_at).getTime() <= now &&
      new Date(period.ends_at).getTime() > now,
  );
  const enabled = Boolean(session?.billing?.enabled);

  function openAction(next: Action) {
    if (!(next.kind === "payment" ? canAttestPayment : canManageBilling))
      return;
    setAction(next);
    setFormError(null);
    setConfirmed(false);
    setCap(
      next.kind === "cap"
        ? (
            next.subscription.next_overage_limit_minor /
            10 ** digits(next.plan.currency)
          ).toFixed(digits(next.plan.currency))
        : "0",
    );
    setPayment({
      provider: "manual",
      merchant_account: "",
      external_payment_id: "",
      evidence_ref: "",
    });
  }
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (
      !action ||
      !(action.kind === "payment" ? canAttestPayment : canManageBilling)
    )
      return;
    setSaving(true);
    setFormError(null);
    try {
      if (action.kind === "subscribe")
        await api("billing-subscriptions/", {
          method: "POST",
          body: {
            plan_id: action.plan.id,
            overage_limit_minor: minorUnits(cap, action.plan.currency),
          },
        });
      else if (action.kind === "cap")
        await api(
          `billing-subscriptions/${action.subscription.id}/set-overage-limit/`,
          {
            method: "POST",
            body: {
              overage_limit_minor: minorUnits(cap, action.plan.currency),
            },
          },
        );
      else if (action.kind === "cancel")
        await api(`billing-subscriptions/${action.subscription.id}/cancel/`, {
          method: "POST",
          body: {},
        });
      else if (action.kind === "renew")
        await api(`billing-subscriptions/${action.subscription.id}/renew/`, {
          method: "POST",
          body: {},
        });
      else if (action.kind === "close")
        await api(`billing-periods/${action.period.id}/close/`, {
          method: "POST",
          body: {},
        });
      else {
        if (!confirmed)
          throw new Error(
            "Confirm that you independently verified the payment.",
          );
        if (
          !/^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(payment.provider) ||
          !/^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/.test(
            payment.merchant_account,
          ) ||
          [payment.external_payment_id, payment.evidence_ref].some(
            (value) => !/^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$/.test(value),
          )
        )
          throw new Error(
            "Payment references must be bounded identifiers without spaces, credentials or raw provider payloads.",
          );
        await api(`billing-invoices/${action.invoice.id}/record-payment/`, {
          method: "POST",
          body: {
            ...payment,
            amount_minor: action.invoice.amount_minor,
            currency: action.invoice.currency,
          },
        });
      }
      const descriptions = {
        subscribe:
          "Subscription requested. Fund its base invoice to activate the period.",
        cap: "The spending limit for newly created periods was updated.",
        cancel:
          "Cancellation scheduled. Funded service remains available until its period ends.",
        renew:
          "The next period’s base invoice is ready. No payment was collected.",
        close: "The period was closed and its overage invoice is ready.",
        payment: "Payment attestation recorded.",
      };
      setNotice(descriptions[action.kind]);
      setAction(null);
      setRevision((value) => value + 1);
    } catch (error) {
      setFormError(message(error));
    } finally {
      setSaving(false);
    }
  }

  async function lookupInvoice(event: FormEvent) {
    event.preventDefault();
    if (!canAttestPayment) return;
    setError(null);
    setNotice("");
    if (
      !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(
        invoiceLookup.trim(),
      )
    ) {
      setError({ source: "Enter the complete invoice UUID." });
      return;
    }
    setLookupLoading(true);
    try {
      const invoice = await api<Invoice>(
        `billing-invoices/${invoiceLookup.trim()}/`,
      );
      const period = await api<Period>(`billing-periods/${invoice.period}/`);
      const ownerSubscription = await api<Subscription>(
        `billing-subscriptions/${period.subscription}/`,
      );
      if (ownerSubscription.mode !== session.billing.mode)
        throw new Error(
          "This invoice belongs to another billing environment. It cannot be changed from the current environment.",
        );
      if (invoice.status !== "open" || invoice.amount_minor === 0)
        throw new Error(
          "Only an open invoice with a positive balance can receive a payment attestation.",
        );
      openAction({ kind: "payment", invoice, owner: ownerSubscription.owner });
    } catch (error) {
      setError(message(error));
    } finally {
      setLookupLoading(false);
    }
  }

  if (!canReadBilling)
    return (
      <div className="as-page">
        <PageHeader title={t("Subscription & billing")} />
        <Card>
          <EmptyState
            icon={CreditCard}
            title={t("Billing access required")}
            description={t(
              "Contact your workspace owner for access to billing.",
            )}
          />
        </Card>
      </div>
    );

  const actionTitle = !action
    ? ""
    : {
        subscribe: "Start subscription",
        cap: "Future spending limit",
        cancel: "Schedule cancellation?",
        renew: "Request the next period?",
        close: "Close billing period?",
        payment: "Record verified payment",
      }[action.kind];
  return (
    <div className="as-page">
      <TrialPanel />
      <PageHeader
        title={t("Subscription & billing")}
        description={t(
          "Understand your included usage, spending limits and payment records.",
        )}
        actions={
          <Button
            variant="secondary"
            onClick={() => setRevision((value) => value + 1)}
            disabled={loading}
          >
            <RefreshCw size={16} /> {t("Refresh")}
          </Button>
        }
      />
      <div className="as-info-banner">
        <ShieldCheck size={20} />
        <p>
          <strong>
            {session?.billing?.mode === "live"
              ? t("Live billing records")
              : t("Test billing environment")}
          </strong>{" "}
          ·{" "}
          {t(
            "Payments are verified externally and recorded by an administrator. Checkout and automatic card charges are not connected.",
          )}
        </p>
      </div>
      {!enabled && (
        <div className="as-warning-banner">
          <Info size={20} />
          <p>
            {t(
              "Subscription enforcement is disabled by the server operator. Starting or renewing a subscription is unavailable; existing records and financial cleanup remain accessible.",
            )}
          </p>
        </div>
      )}
      {notice && (
        <div className="as-success" role="status">
          <CheckCircle2 size={18} />
          {t(notice)}
        </div>
      )}
      {error && <ErrorNotice message={t(error.source, error.params)} />}
      {loading && !plans.length ? (
        <div className="as-loading">
          <Spinner />
        </div>
      ) : error && !plans.length ? null : (
        <>
          <div className="as-billing-overview">
            <Card>
              <div className="as-card-heading">
                <div>
                  <span className="as-eyebrow">{t("Your subscription")}</span>
                  <h2>{plan?.name ?? t("No active plan")}</h2>
                </div>
                <span className="as-stat-icon">
                  <CreditCard size={23} />
                </span>
              </div>
              {subscription ? (
                <>
                  <div className="as-plan-current-price">
                    {plan ? money(plan.price_minor, plan.currency) : "—"}
                    <span>{t("/ calendar month")}</span>
                  </div>
                  <div className="as-inline-status">
                    <Badge status={subscription.status} />
                    {subscription.cancel_at_period_end && (
                      <span className="as-note">
                        {t("Cancellation scheduled")}
                      </span>
                    )}
                  </div>
                  <p className="as-copy">
                    {currentPeriod
                      ? t("Funded through {date} (UTC).", {
                          date: date(currentPeriod.ends_at),
                        })
                      : t(
                          "No funded period is currently available. An active label alone does not confirm paid access.",
                        )}
                  </p>
                  <div className="as-button-row">
                    <Button
                      variant="secondary"
                      disabled={
                        !canManageBilling ||
                        !enabled ||
                        subscription.cancel_at_period_end
                      }
                      onClick={() =>
                        openAction({ kind: "renew", subscription })
                      }
                    >
                      {t("Request renewal")}
                    </Button>
                    <Button
                      variant="ghost"
                      disabled={
                        !canManageBilling || subscription.cancel_at_period_end
                      }
                      onClick={() =>
                        openAction({ kind: "cancel", subscription })
                      }
                    >
                      {t("Cancel subscription")}
                    </Button>
                  </div>
                </>
              ) : (
                <p className="as-copy">
                  {t(
                    "Choose a published plan below. Your subscription begins with an internal invoice and requires a confirmed payment.",
                  )}
                </p>
              )}
            </Card>
            <Card>
              <div className="as-card-title">
                <Wallet size={20} />
                <h2>{t("Additional spending limit")}</h2>
              </div>
              <strong className="as-large-value">
                {currentPeriod && plan
                  ? money(currentPeriod.overage_limit_minor, plan.currency)
                  : "—"}
              </strong>
              <p className="as-copy">
                {t(
                  "Maximum extra charge authorized for the current period. Actual usage is preserved; the invoice remains within this limit.",
                )}
              </p>
              {subscription && plan && (
                <>
                  <p className="as-note">
                    {t("New periods: {amount} maximum additional charge.", {
                      amount: money(
                        subscription.next_overage_limit_minor,
                        plan.currency,
                      ),
                    })}
                  </p>
                  <Button
                    variant="secondary"
                    disabled={!canManageBilling}
                    onClick={() =>
                      openAction({ kind: "cap", subscription, plan })
                    }
                  >
                    {t("Set future limit")}
                  </Button>
                </>
              )}
            </Card>
          </div>
          {currentPeriod && plan && (
            <Card>
              <div className="as-card-heading">
                <div>
                  <h2>{t("Current period usage")}</h2>
                  <p>
                    {date(currentPeriod.starts_at)} –{" "}
                    {date(currentPeriod.ends_at)} · UTC
                  </p>
                </div>
                <Badge status="active" />
              </div>
              <div className="as-usage-grid">
                <div>
                  <span>{t("Reported tokens")}</span>
                  <strong>{number(currentPeriod.used_tokens)}</strong>
                  <small>
                    {t("{count} included", {
                      count: number(plan.included_tokens),
                    })}
                  </small>
                  <progress
                    max={Math.max(
                      plan.included_tokens,
                      currentPeriod.used_tokens,
                      1,
                    )}
                    value={currentPeriod.used_tokens}
                    aria-label={t("Reported token usage")}
                  />
                </div>
                <div>
                  <span>{t("Dispatched requests")}</span>
                  <strong>{number(currentPeriod.used_calls)}</strong>
                  <small>
                    {t("{count} included · retries also count", {
                      count: number(plan.included_requests),
                    })}
                  </small>
                  <progress
                    max={Math.max(
                      plan.included_requests,
                      currentPeriod.used_calls,
                      1,
                    )}
                    value={currentPeriod.used_calls}
                    aria-label={t("Dispatched request usage")}
                  />
                </div>
                <div>
                  <span>{t("Unsettled reservations")}</span>
                  <strong>{number(currentPeriod.reserved_tokens)}</strong>
                  <small>
                    {t("Tokens held · Requests awaiting dispatch: {count}", {
                      count: number(currentPeriod.reserved_calls),
                    })}
                  </small>
                  <p className="as-note">
                    {t(
                      "Unknown provider usage remains held until reconciliation.",
                    )}
                  </p>
                </div>
              </div>
            </Card>
          )}
          {!subscription && (
            <section>
              <div className="as-section-heading">
                <h2>{t("Choose a plan")}</h2>
                {canAttestPayment && (
                  <a
                    className="as-text-link"
                    href="/admin/billing/planversion/"
                  >
                    {t("Manage plan versions →")}
                  </a>
                )}
              </div>
              {plans.some((item) => item.enabled) ? (
                <div className="as-plan-grid">
                  {plans
                    .filter((item) => item.enabled)
                    .map((item) => (
                      <Card key={item.id}>
                        <span className="as-eyebrow">
                          {item.code} · {item.version}
                        </span>
                        <h3>{item.name}</h3>
                        <div className="as-plan-current-price">
                          {money(item.price_minor, item.currency)}
                          <span>{t("/ month")}</span>
                        </div>
                        <ul className="as-plan-features">
                          <li>
                            <CheckCircle2 size={16} />
                            {t("Included tokens: {count}", {
                              count: number(item.included_tokens),
                            })}
                          </li>
                          <li>
                            <CheckCircle2 size={16} />
                            {t("Dispatched requests: {count}", {
                              count: number(item.included_requests),
                            })}
                          </li>
                          <li>
                            <CheckCircle2 size={16} />
                            {t("{amount} / extra million tokens", {
                              amount: money(
                                item.overage_per_million_tokens_minor,
                                item.currency,
                              ),
                            })}
                          </li>
                          <li>
                            <CheckCircle2 size={16} />
                            {t("{amount} / extra request", {
                              amount: money(
                                item.overage_per_request_minor,
                                item.currency,
                              ),
                            })}
                          </li>
                        </ul>
                        <Button
                          variant="primary"
                          disabled={!canManageBilling || !enabled}
                          onClick={() =>
                            openAction({ kind: "subscribe", plan: item })
                          }
                        >
                          {t("Choose plan")}
                        </Button>
                      </Card>
                    ))}
                </div>
              ) : (
                <Card>
                  <EmptyState
                    icon={CreditCard}
                    title={t("No plans published yet")}
                    description={t(
                      "Your administrator can publish a versioned subscription plan with included usage and explicit overage rates.",
                    )}
                  />
                </Card>
              )}
            </section>
          )}
          {canAttestPayment && (
            <Card>
              <details className="as-admin-payment">
                <summary>
                  <ShieldCheck size={18} />
                  {t("Record a verified payment for another account")}
                </summary>
                <form className="as-form" onSubmit={lookupInvoice}>
                  <p className="as-note">
                    {t(
                      "Look up the exact invoice from independently verified payment evidence. The account and environment are checked before opening the attestation form.",
                    )}
                  </p>
                  <div className="as-lookup-row">
                    <Field label={t("Invoice UUID")}>
                      <input
                        className="as-input as-monospace"
                        required
                        value={invoiceLookup}
                        onChange={(event) =>
                          setInvoiceLookup(event.target.value)
                        }
                        placeholder={t("Complete invoice identifier")}
                      />
                    </Field>
                    <Button type="submit" disabled={lookupLoading}>
                      {lookupLoading ? t("Looking up…") : t("Find invoice")}
                    </Button>
                  </div>
                </form>
              </details>
            </Card>
          )}
          <Card>
            <div
              className="as-tabs as-card-tabs"
              role="tablist"
              aria-label={t("Billing history")}
            >
              {(Object.keys(billingTabs) as (keyof typeof billingTabs)[]).map(
                (value) => (
                  <button
                    key={value}
                    role="tab"
                    aria-selected={tab === value}
                    className={tab === value ? "active" : ""}
                    onClick={() => setTab(value)}
                  >
                    {value === "invoices" ? (
                      <Receipt size={17} />
                    ) : value === "periods" ? (
                      <CalendarClock size={17} />
                    ) : (
                      <FileCheck2 size={17} />
                    )}
                    {t(billingTabs[value])}
                  </button>
                ),
              )}
            </div>
            {tab === "invoices" && (
              <>
                {invoices.length ? (
                  <div className="as-table-wrap">
                    <table className="as-data-table">
                      <thead>
                        <tr>
                          <th>{t("Invoice")}</th>
                          <th>{t("Issued · UTC")}</th>
                          <th>{t("Type")}</th>
                          <th>{t("Amount")}</th>
                          <th>{t("Status")}</th>
                          <th>
                            <span className="as-sr-only">{t("Actions")}</span>
                          </th>
                        </tr>
                      </thead>
                      <tbody>
                        {invoices.map((invoice) => (
                          <tr key={invoice.id}>
                            <td>
                              <span className="as-monospace" title={invoice.id}>
                                {invoice.id.slice(0, 8)}
                              </span>
                            </td>
                            <td>
                              <time dateTime={invoice.issued_at}>
                                {timestamp(invoice.issued_at)}
                              </time>
                            </td>
                            <td>
                              {invoice.kind === "base"
                                ? t("Subscription")
                                : t("Metered overage")}
                            </td>
                            <td>
                              <strong>
                                {money(invoice.amount_minor, invoice.currency)}
                              </strong>
                            </td>
                            <td>
                              <Badge status={invoice.status} />
                              {invoice.settlement_kind === "zero_balance" && (
                                <small className="as-table-detail">
                                  {t("Zero balance · no payment needed")}
                                </small>
                              )}
                            </td>
                            <td>
                              {canAttestPayment &&
                                invoice.status === "open" &&
                                invoice.amount_minor > 0 && (
                                  <Button
                                    variant="secondary"
                                    onClick={() =>
                                      openAction({ kind: "payment", invoice })
                                    }
                                  >
                                    {t("Record payment")}
                                  </Button>
                                )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <EmptyState
                    icon={Receipt}
                    title={t("No invoices yet")}
                    description={t(
                      "Subscription and metered overage invoices will appear here.",
                    )}
                  />
                )}
                <div className="as-pagination">
                  <span>
                    {t("Invoices: {count} · amounts in their stated currency", {
                      count: number(invoiceCount),
                    })}
                  </span>
                  <div>
                    <Button
                      variant="secondary"
                      disabled={invoiceOffset === 0 || loading}
                      onClick={() =>
                        setInvoiceOffset((value) => Math.max(0, value - 20))
                      }
                    >
                      {t("Previous")}
                    </Button>
                    <Button
                      variant="secondary"
                      disabled={invoiceOffset + 20 >= invoiceCount || loading}
                      onClick={() => setInvoiceOffset((value) => value + 20)}
                    >
                      {t("Next")}
                    </Button>
                  </div>
                </div>
              </>
            )}
            {tab === "periods" &&
              (ownedPeriods.length ? (
                <div className="as-table-wrap">
                  <table className="as-data-table">
                    <thead>
                      <tr>
                        <th>{t("Period · UTC")}</th>
                        <th>{t("Base payment")}</th>
                        <th>{t("Reported tokens")}</th>
                        <th>{t("Requests")}</th>
                        <th>{t("Overage limit")}</th>
                        <th>{t("Status")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {ownedPeriods.map((period) => {
                        const periodPlan = plans.find(
                          (item) => item.id === period.plan,
                        );
                        const ended = new Date(period.ends_at).getTime() <= now;
                        return (
                          <tr key={period.id}>
                            <td>
                              {date(period.starts_at)} – {date(period.ends_at)}
                            </td>
                            <td>
                              <Badge
                                status={period.paid_at ? "paid" : "pending"}
                              >
                                {period.paid_at ? t("Paid") : t("Unfunded")}
                              </Badge>
                            </td>
                            <td>{number(period.used_tokens)}</td>
                            <td>{number(period.used_calls)}</td>
                            <td>
                              {periodPlan
                                ? money(
                                    period.overage_limit_minor,
                                    periodPlan.currency,
                                  )
                                : "—"}
                            </td>
                            <td>
                              {period.closed_at ? (
                                <Badge status="completed">{t("Closed")}</Badge>
                              ) : ended &&
                                period.paid_at &&
                                canManageBilling ? (
                                <Button
                                  variant="secondary"
                                  onClick={() =>
                                    openAction({ kind: "close", period })
                                  }
                                >
                                  {t("Close period")}
                                </Button>
                              ) : (
                                <Badge status={ended ? "expired" : "active"}>
                                  {ended ? t("Ended") : t("Open")}
                                </Badge>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              ) : (
                <EmptyState
                  icon={CalendarClock}
                  title={t("No billing periods yet")}
                  description={t(
                    "A subscription creates a calendar period with frozen prices and a fixed spending limit.",
                  )}
                />
              ))}
            {tab === "payments" && (
              <>
                {payments.length ? (
                  <div className="as-table-wrap">
                    <table className="as-data-table">
                      <thead>
                        <tr>
                          <th>{t("Payment record")}</th>
                          <th>{t("Recorded · UTC")}</th>
                          <th>{t("Invoice")}</th>
                          <th>{t("Environment")}</th>
                          <th>{t("Amount")}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {payments.map((item) => (
                          <tr key={item.id}>
                            <td className="as-monospace" title={item.id}>
                              {item.id.slice(0, 8)}
                            </td>
                            <td>
                              <time dateTime={item.recorded_at}>
                                {timestamp(item.recorded_at)}
                              </time>
                            </td>
                            <td className="as-monospace" title={item.invoice}>
                              {item.invoice.slice(0, 8)}
                            </td>
                            <td>
                              <Badge status={item.mode}>
                                {t(billingModes[item.mode] ?? item.mode)}
                              </Badge>
                            </td>
                            <td>{money(item.amount_minor, item.currency)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <EmptyState
                    icon={FileCheck2}
                    title={t("No confirmed payments")}
                    description={t(
                      "Externally verified payments recorded by staff will appear here.",
                    )}
                  />
                )}
                <div className="as-pagination">
                  <span>
                    {t("Payment records: {count}", {
                      count: number(paymentCount),
                    })}
                  </span>
                  <div>
                    <Button
                      variant="secondary"
                      disabled={paymentOffset === 0 || loading}
                      onClick={() =>
                        setPaymentOffset((value) => Math.max(0, value - 20))
                      }
                    >
                      {t("Previous")}
                    </Button>
                    <Button
                      variant="secondary"
                      disabled={paymentOffset + 20 >= paymentCount || loading}
                      onClick={() => setPaymentOffset((value) => value + 20)}
                    >
                      {t("Next")}
                    </Button>
                  </div>
                </div>
              </>
            )}
          </Card>
          <p className="as-footnote">
            {t(
              "Internal billing records · Overage is rounded once per period · Unknown usage must be reconciled before closing.",
            )}
          </p>
        </>
      )}
      {action && (
        <Modal
          title={t(actionTitle)}
          onClose={() => {
            if (!saving) setAction(null);
          }}
        >
          <form className="as-form" onSubmit={submit}>
            {formError && (
              <ErrorNotice message={t(formError.source, formError.params)} />
            )}
            {action.kind === "subscribe" && (
              <>
                <p>
                  {t(
                    "{plan} costs {amount} per calendar month. This creates a base invoice; no payment is collected by this console.",
                    {
                      plan: action.plan.name,
                      amount: money(
                        action.plan.price_minor,
                        action.plan.currency,
                      ),
                    },
                  )}
                </p>
                <Field
                  label={t("Maximum additional charge ({currency})", {
                    currency: action.plan.currency,
                  })}
                  hint={t(
                    "Zero means no paid overage. This cap is fixed for the period once created.",
                  )}
                >
                  <input
                    className="as-input"
                    type="number"
                    min={0}
                    step={10 ** -digits(action.plan.currency)}
                    required
                    value={cap}
                    onChange={(event) => setCap(event.target.value)}
                  />
                </Field>
                <p className="as-note">
                  {t(
                    "Rates: {tokenRate} per extra million tokens and {requestRate} per extra dispatched request.",
                    {
                      tokenRate: money(
                        action.plan.overage_per_million_tokens_minor,
                        action.plan.currency,
                      ),
                      requestRate: money(
                        action.plan.overage_per_request_minor,
                        action.plan.currency,
                      ),
                    },
                  )}
                </p>
              </>
            )}
            {action.kind === "cap" && (
              <>
                <p>
                  {t(
                    "This limit applies only when a later period is created. Existing current or future periods keep their agreed limits.",
                  )}
                </p>
                <Field
                  label={t("Maximum additional charge ({currency})", {
                    currency: action.plan.currency,
                  })}
                >
                  <input
                    className="as-input"
                    type="number"
                    min={0}
                    step={10 ** -digits(action.plan.currency)}
                    required
                    value={cap}
                    onChange={(event) => setCap(event.target.value)}
                  />
                </Field>
              </>
            )}
            {action.kind === "cancel" && (
              <p>
                {t(
                  "New renewals will stop and unpaid base invoices will be voided. Already funded periods remain usable until they end. Existing overage obligations and unresolved usage are retained.",
                )}
              </p>
            )}
            {action.kind === "renew" && (
              <p>
                {t(
                  "Prepare the next calendar period and its base invoice. The server checks outstanding overage debt first. No payment is collected automatically.",
                )}
              </p>
            )}
            {action.kind === "close" && (
              <p>
                {t(
                  "Close {start} – {end} (UTC) and issue its overage invoice. The period must have ended and all invocation reservations must be settled. The invoice will stay within its authorized spending limit.",
                  {
                    start: date(action.period.starts_at),
                    end: date(action.period.ends_at),
                  },
                )}
              </p>
            )}
            {action.kind === "payment" && (
              <>
                <div className="as-warning-banner">
                  <Info size={19} />
                  <p>
                    {t(
                      "This is an operator attestation of an externally verified payment. It does not contact a payment provider or charge a card.",
                    )}
                  </p>
                </div>
                <p className="as-note">
                  {t("Invoice:")}{" "}
                  <span className="as-monospace">{action.invoice.id}</span>
                  <br />
                  {t("Owner: #{owner} · {environment} environment", {
                    owner:
                      action.owner ??
                      workspace?.owner_id ??
                      session.user?.id ??
                      "—",
                    environment: t(
                      billingModes[session.billing.mode] ??
                        session.billing.mode,
                    ),
                  })}
                </p>
                <Field label={t("Exact invoice amount")}>
                  <input
                    className="as-input"
                    readOnly
                    value={money(
                      action.invoice.amount_minor,
                      action.invoice.currency,
                    )}
                  />
                </Field>
                <Field label={t("Provider identifier")}>
                  <input
                    className="as-input"
                    required
                    maxLength={64}
                    value={payment.provider}
                    onChange={(event) =>
                      setPayment({ ...payment, provider: event.target.value })
                    }
                  />
                </Field>
                <Field label={t("Merchant account identifier")}>
                  <input
                    className="as-input"
                    required
                    maxLength={128}
                    value={payment.merchant_account}
                    onChange={(event) =>
                      setPayment({
                        ...payment,
                        merchant_account: event.target.value,
                      })
                    }
                  />
                </Field>
                <Field label={t("External payment ID")}>
                  <input
                    className="as-input"
                    required
                    maxLength={128}
                    value={payment.external_payment_id}
                    onChange={(event) =>
                      setPayment({
                        ...payment,
                        external_payment_id: event.target.value,
                      })
                    }
                  />
                </Field>
                <Field
                  label={t("Verification evidence reference")}
                  hint={t(
                    "Use a non-secret reference. Never include card data or credentials.",
                  )}
                >
                  <input
                    className="as-input"
                    required
                    maxLength={128}
                    value={payment.evidence_ref}
                    onChange={(event) =>
                      setPayment({
                        ...payment,
                        evidence_ref: event.target.value,
                      })
                    }
                  />
                </Field>
                <label className="as-checkbox-label">
                  <input
                    type="checkbox"
                    checked={confirmed}
                    onChange={(event) => setConfirmed(event.target.checked)}
                  />
                  {t(
                    "I independently verified this exact payment, amount, currency and invoice.",
                  )}
                </label>
              </>
            )}
            <div className="as-modal-actions">
              <Button
                type="button"
                variant="secondary"
                disabled={saving}
                onClick={() => setAction(null)}
              >
                {t("Back")}
              </Button>
              <Button
                type="submit"
                variant={action.kind === "cancel" ? "danger" : "primary"}
                disabled={saving || (action.kind === "payment" && !confirmed)}
              >
                {saving
                  ? t("Saving…")
                  : action.kind === "payment"
                    ? t("Record verified payment")
                    : action.kind === "subscribe"
                      ? t("Create base invoice")
                      : action.kind === "close"
                        ? t("Close period")
                        : t("Confirm")}
              </Button>
            </div>
          </form>
        </Modal>
      )}
    </div>
  );
}
