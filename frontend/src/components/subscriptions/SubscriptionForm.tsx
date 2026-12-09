import { useState, type FormEvent } from "react";
import { centsToInput, parseDollarsToCents } from "../../money";
import type {
  SubAutoRenew,
  SubClassification,
  SubConfidence,
  SubInterval,
  SubStatus,
  Subscription,
  SubscriptionCreate,
  SubscriptionPatch,
} from "../../types";

interface Values {
  service_name: string;
  provider: string;
  plan: string;
  category: string;
  classification: SubClassification;
  subscriber: string;
  status: SubStatus;
  auto_renew: SubAutoRenew;
  price: string;
  currency: string;
  interval: SubInterval;
  custom_count: string;
  custom_unit: "week" | "month";
  start_date: string;
  trial_ends_on: string;
  access_expires_on: string;
  next_renewal_date: string;
  next_renewal_confidence: "" | SubConfidence;
  payment_source: string;
  management_url: string;
  notes: string;
}

function initial(s: Subscription | null): Values {
  return {
    service_name: s?.service_name ?? "",
    provider: s?.provider ?? "",
    plan: s?.plan ?? "",
    category: s?.category ?? "",
    classification: s?.classification ?? "unknown",
    subscriber: s?.subscriber ?? "",
    status: s?.status ?? "active",
    auto_renew: s?.auto_renew ?? "unknown",
    price: s?.price_cents != null ? centsToInput(s.price_cents) : "",
    currency: s?.currency ?? "USD",
    interval: s?.interval ?? "monthly",
    custom_count: s?.custom_count != null ? String(s.custom_count) : "",
    custom_unit: s?.custom_unit ?? "month",
    start_date: s?.start_date ?? "",
    trial_ends_on: s?.trial_ends_on ?? "",
    access_expires_on: s?.access_expires_on ?? "",
    next_renewal_date: s?.next_renewal_date ?? "",
    next_renewal_confidence: s?.next_renewal_confidence ?? "",
    payment_source: s?.payment_source ?? "",
    management_url: s?.management_url ?? "",
    notes: s?.notes ?? "",
  };
}

type Errors = Partial<Record<keyof Values, string>>;

function validate(v: Values): Errors {
  const e: Errors = {};
  if (!v.service_name.trim()) e.service_name = "Service name is required.";
  if (v.price.trim() && parseDollarsToCents(v.price) === null) {
    e.price = "Enter a price like 9.99 (digits and at most two decimals).";
  }
  if (!/^[A-Za-z]{3}$/.test(v.currency.trim())) e.currency = "Use a 3-letter currency code.";
  if (v.interval === "custom") {
    const n = Number(v.custom_count);
    if (!Number.isInteger(n) || n < 1) e.custom_count = "Enter a whole number of 1 or more.";
  }
  if (v.management_url.trim() && !/^https?:\/\/\S+$/i.test(v.management_url.trim())) {
    e.management_url = "URL must start with http:// or https://.";
  }
  if (v.payment_source.replace(/\D/g, "").length > 4) {
    e.payment_source = "Use a masked label (at most 4 digits), not an account number.";
  }
  if (v.next_renewal_confidence && !v.next_renewal_date) {
    e.next_renewal_date = "Enter the renewal date or clear the confidence.";
  }
  return e;
}

const blank = (s: string): string | null => (s.trim() === "" ? null : s.trim());

function buildFields(v: Values): SubscriptionCreate {
  const cents = v.price.trim() ? parseDollarsToCents(v.price) : null;
  const custom = v.interval === "custom";
  return {
    service_name: v.service_name.trim(),
    provider: blank(v.provider),
    plan: blank(v.plan),
    category: blank(v.category),
    classification: v.classification,
    subscriber: blank(v.subscriber),
    auto_renew: v.auto_renew,
    price_cents: cents,
    currency: v.currency.trim().toUpperCase(),
    interval: v.interval,
    custom_count: custom ? Number(v.custom_count) : null,
    custom_unit: custom ? v.custom_unit : null,
    start_date: blank(v.start_date),
    trial_ends_on: blank(v.trial_ends_on),
    access_expires_on: blank(v.access_expires_on),
    next_renewal_date: blank(v.next_renewal_date),
    next_renewal_confidence: v.next_renewal_date.trim() ? blank(v.next_renewal_confidence) as SubConfidence | null : null,
    payment_source: blank(v.payment_source),
    management_url: blank(v.management_url),
    notes: blank(v.notes),
  };
}

interface Props {
  /** Null to create a new subscription. */
  existing: Subscription | null;
  onCreate: (body: SubscriptionCreate) => Promise<boolean>;
  onUpdate: (id: string, body: SubscriptionPatch) => Promise<boolean>;
  onCancel: () => void;
}

export default function SubscriptionForm({ existing, onCreate, onUpdate, onCancel }: Props) {
  const [v, setV] = useState<Values>(() => initial(existing));
  const [errors, setErrors] = useState<Errors>({});
  const [busy, setBusy] = useState(false);
  const set = <K extends keyof Values>(k: K, val: Values[K]) => setV((p) => ({ ...p, [k]: val }));

  const submit = async (ev: FormEvent) => {
    ev.preventDefault();
    const found = validate(v);
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    setBusy(true);
    try {
      const fields = buildFields(v);
      if (!existing) {
        await onCreate({ ...fields, status: v.status });
      } else {
        const before = buildFields(initial(existing));
        const changed: Record<string, unknown> = {};
        for (const key of Object.keys(fields) as (keyof SubscriptionCreate)[]) {
          if (fields[key] !== before[key]) changed[key] = fields[key];
        }
        if (Object.keys(changed).length === 0) {
          onCancel();
          return;
        }
        await onUpdate(existing.id, { ...changed, expected_version: existing.version });
      }
    } finally {
      setBusy(false);
    }
  };

  const err = (k: keyof Values) =>
    errors[k] ? (
      <span id={`sub-err-${k}`} className="sub-field-error" role="alert">
        {errors[k]}
      </span>
    ) : null;
  const aria = (k: keyof Values) => ({
    "aria-invalid": errors[k] ? true : undefined,
    "aria-describedby": errors[k] ? `sub-err-${k}` : undefined,
  });

  return (
    <form className="sub-form" onSubmit={submit} noValidate aria-label={existing ? "Edit subscription" : "Add subscription"}>
      <h3>{existing ? `Edit ${existing.service_name}` : "Add subscription"}</h3>
      <div className="sub-form-grid">
        <label>
          Service name *
          <input value={v.service_name} maxLength={80} required onChange={(e) => set("service_name", e.target.value)} {...aria("service_name")} />
          {err("service_name")}
        </label>
        <label>
          Provider
          <input value={v.provider} maxLength={80} onChange={(e) => set("provider", e.target.value)} />
        </label>
        <label>
          Plan
          <input value={v.plan} maxLength={80} onChange={(e) => set("plan", e.target.value)} />
        </label>
        <label>
          Category
          <input value={v.category} maxLength={40} onChange={(e) => set("category", e.target.value)} />
        </label>
        <label>
          Classification
          <select value={v.classification} onChange={(e) => set("classification", e.target.value as SubClassification)}>
            <option value="unknown">Unknown</option>
            <option value="mandatory">Mandatory</option>
            <option value="discretionary">Discretionary</option>
          </select>
        </label>
        <label>
          Subscriber (who uses it)
          <input value={v.subscriber} maxLength={40} onChange={(e) => set("subscriber", e.target.value)} />
        </label>
        {!existing && (
          <label>
            Status
            <select value={v.status} onChange={(e) => set("status", e.target.value as SubStatus)}>
              <option value="active">Active</option>
              <option value="trial">Trial</option>
              <option value="paused">Paused</option>
              <option value="cancelled">Cancelled</option>
              <option value="expired">Expired</option>
              <option value="unknown">Unknown</option>
            </select>
          </label>
        )}
        <label>
          Auto-renew
          <select value={v.auto_renew} onChange={(e) => set("auto_renew", e.target.value as SubAutoRenew)}>
            <option value="unknown">Unknown</option>
            <option value="on">On</option>
            <option value="off">Off</option>
          </select>
        </label>
        <label>
          Price (leave blank if unknown)
          <input inputMode="decimal" value={v.price} onChange={(e) => set("price", e.target.value)} {...aria("price")} />
          {err("price")}
        </label>
        <label>
          Currency
          <input value={v.currency} maxLength={3} onChange={(e) => set("currency", e.target.value)} {...aria("currency")} />
          {err("currency")}
        </label>
        <label>
          Billing interval
          <select value={v.interval} onChange={(e) => set("interval", e.target.value as SubInterval)}>
            <option value="weekly">Weekly</option>
            <option value="monthly">Monthly</option>
            <option value="quarterly">Quarterly</option>
            <option value="semiannual">Every 6 months</option>
            <option value="annual">Annual</option>
            <option value="custom">Custom</option>
          </select>
        </label>
        {v.interval === "custom" && (
          <>
            <label>
              Every (number)
              <input inputMode="numeric" value={v.custom_count} onChange={(e) => set("custom_count", e.target.value)} {...aria("custom_count")} />
              {err("custom_count")}
            </label>
            <label>
              Unit
              <select value={v.custom_unit} onChange={(e) => set("custom_unit", e.target.value as "week" | "month")}>
                <option value="week">Weeks</option>
                <option value="month">Months</option>
              </select>
            </label>
          </>
        )}
        <label>
          Start date
          <input type="date" value={v.start_date} onChange={(e) => set("start_date", e.target.value)} />
        </label>
        <label>
          Trial ends on
          <input type="date" value={v.trial_ends_on} onChange={(e) => set("trial_ends_on", e.target.value)} />
        </label>
        <label>
          Access ends on
          <input type="date" value={v.access_expires_on} onChange={(e) => set("access_expires_on", e.target.value)} />
        </label>
        <label>
          Next renewal date
          <input type="date" value={v.next_renewal_date} onChange={(e) => set("next_renewal_date", e.target.value)} {...aria("next_renewal_date")} />
          {err("next_renewal_date")}
        </label>
        <label>
          Renewal date confidence
          <select value={v.next_renewal_confidence} onChange={(e) => set("next_renewal_confidence", e.target.value as "" | SubConfidence)}>
            <option value="">Not set</option>
            <option value="confirmed">Confirmed</option>
            <option value="estimated">Estimated</option>
          </select>
        </label>
        <label>
          Payment source (masked label)
          <input value={v.payment_source} maxLength={40} placeholder="e.g. Card ending 1234" onChange={(e) => set("payment_source", e.target.value)} {...aria("payment_source")} />
          {err("payment_source")}
        </label>
        <label>
          Management URL
          <input type="url" value={v.management_url} onChange={(e) => set("management_url", e.target.value)} {...aria("management_url")} />
          {err("management_url")}
        </label>
        <label className="sub-form-wide">
          Notes
          <textarea value={v.notes} maxLength={500} rows={3} onChange={(e) => set("notes", e.target.value)} />
        </label>
      </div>
      <div className="sub-actions">
        <button type="submit" disabled={busy}>
          {busy ? "Saving…" : existing ? "Save changes" : "Add subscription"}
        </button>
        <button type="button" onClick={onCancel} disabled={busy}>
          Cancel
        </button>
      </div>
    </form>
  );
}
