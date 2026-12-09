import { formatCents } from "../../money";
import type { SubSummary } from "../../types";

/** Summary cards, one group per currency (currencies are never added together). */
export default function SubscriptionSummary({ summary }: { summary: SubSummary | null }) {
  if (!summary) return null;
  const codes = Object.keys(summary.currencies).sort();
  if (codes.length === 0) {
    return <p className="sub-empty">No subscriptions yet. Use “Add subscription” to start tracking.</p>;
  }
  return (
    <div className="sub-summary">
      {codes.map((code) => {
        const s = summary.currencies[code];
        const incomplete = s.incomplete.unknown_price + s.incomplete.unknown_auto_renew;
        return (
          <section key={code} aria-label={`Summary in ${code}`} className="sub-summary-group">
            <h3>{code}</h3>
            <div className="sub-cards">
              <div className="sub-card">
                <span className="sub-card-label">Current access</span>
                <strong>{s.current_access_count}</strong>
                {s.unknown_access_count > 0 && (
                  <span className="sub-card-note">{s.unknown_access_count} unknown</span>
                )}
              </div>
              <div className="sub-card">
                <span className="sub-card-label">Monthly run rate</span>
                <strong>{formatCents(s.monthly_run_rate_cents, code)}</strong>
                {incomplete > 0 && <span className="sub-card-note">{incomplete} incomplete</span>}
              </div>
              <div className="sub-card">
                <span className="sub-card-label">Annualized</span>
                <strong>{formatCents(s.annualized_cents, code)}</strong>
                {incomplete > 0 && <span className="sub-card-note">{incomplete} incomplete</span>}
              </div>
              <div className="sub-card">
                <span className="sub-card-label">Next 30 days</span>
                <strong>{formatCents(s.renewals_next_30_cents, code)}</strong>
                <span className="sub-card-note">
                  {s.renewals_next_30} renewal{s.renewals_next_30 === 1 ? "" : "s"}
                </span>
              </div>
              <div className="sub-card">
                <span className="sub-card-label">Paid this year</span>
                <strong>{formatCents(s.actual_ytd_cents, code)}</strong>
              </div>
              <div className="sub-card">
                <span className="sub-card-label">Needs review</span>
                <strong>{s.needs_review_count}</strong>
              </div>
            </div>
            {incomplete > 0 && (
              <p className="sub-card-note">
                Incomplete: {s.incomplete.unknown_price} without a price, {s.incomplete.unknown_auto_renew}{" "}
                with unknown auto-renew. These are left out of the run rate.
              </p>
            )}
          </section>
        );
      })}
    </div>
  );
}
