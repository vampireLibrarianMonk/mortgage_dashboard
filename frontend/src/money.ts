// Money helpers for the Subscriptions tab. Amounts are integer cents end to end;
// formatting and parsing use string and integer math only (no floating point).

/** Format integer cents, e.g. 123456 -> "$1,234.56" (USD) or "1,234.56 EUR". */
export function formatCents(cents: number, currency = "USD"): string {
  const negative = cents < 0;
  const abs = Math.abs(Math.trunc(cents));
  const whole = String(Math.floor(abs / 100)).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const frac = String(abs % 100).padStart(2, "0");
  const body = `${whole}.${frac}`;
  const text = currency === "USD" ? `$${body}` : `${body} ${currency}`;
  return negative ? `-${text}` : text;
}

/** Parse a dollars string ("12", "12.5", "$1,234.56") to integer cents, or null if invalid. */
export function parseDollarsToCents(text: string): number | null {
  const cleaned = text.trim().replace(/^\$\s*/, "").replace(/,/g, "");
  const m = /^(\d{1,9})(?:\.(\d{1,2}))?$/.exec(cleaned);
  if (!m) return null;
  return Number(m[1]) * 100 + Number((m[2] ?? "").padEnd(2, "0") || "0");
}

/** Integer cents to an editable dollars string, e.g. 1250 -> "12.50". */
export function centsToInput(cents: number): string {
  const abs = Math.abs(Math.trunc(cents));
  return `${cents < 0 ? "-" : ""}${Math.floor(abs / 100)}.${String(abs % 100).padStart(2, "0")}`;
}

/** Today's local date as YYYY-MM-DD. */
export function todayISO(): string {
  const d = new Date();
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  return `${d.getFullYear()}-${mm}-${dd}`;
}
