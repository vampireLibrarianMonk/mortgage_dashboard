import { formatCents } from "../../money";
import type { Subscription } from "../../types";

const REVIEW_REASONS: Record<string, string> = {
  status_unknown: "Status is unknown",
  cancelled_no_expiry: "Cancelled with no access end date",
  renewal_date_passed: "Renewal date has passed",
  trial_ended: "Trial has ended",
};

export function reasonText(reason: string): string {
  return REVIEW_REASONS[reason] ?? reason.replace(/_/g, " ");
}

const INTERVAL_LABEL: Record<string, string> = {
  weekly: "week",
  monthly: "month",
  quarterly: "quarter",
  semiannual: "6 months",
  annual: "year",
};

export function priceText(s: Subscription): string {
  if (s.price_cents === null) return "Price unknown";
  const per =
    s.interval === "custom"
      ? `every ${s.custom_count ?? "?"} ${s.custom_unit ?? "?"}${s.custom_count === 1 ? "" : "s"}`
      : `per ${INTERVAL_LABEL[s.interval] ?? s.interval}`;
  return `${formatCents(s.price_cents, s.currency)} ${per}`;
}
