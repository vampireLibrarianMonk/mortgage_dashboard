import { useEffect, useState } from "react";
import { subscriptionRenewals } from "../../api";
import { describeError } from "../../hooks/useSubscriptions";
import { formatCents } from "../../money";
import type { SubRenewal } from "../../types";

interface Props {
  /** Changes after each successful mutation so the list refetches. */
  revision: number;
  onOpen: (id: string) => void;
}

export default function SubscriptionRenewals({ revision, onOpen }: Props) {
  const [days, setDays] = useState(30);
  const [rows, setRows] = useState<SubRenewal[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    subscriptionRenewals(days)
      .then((r) => {
        if (!live) return;
        setRows(r.renewals);
        setError(null);
      })
      .catch((e) => {
        if (!live) return;
        setRows(null);
        setError(describeError(e));
      });
    return () => {
      live = false;
    };
  }, [days, revision]);

  return (
    <section aria-label="Upcoming renewals">
      <div className="sub-toolbar">
        <label>
          Look ahead{" "}
          <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
            <option value={30}>30 days</option>
            <option value={60}>60 days</option>
            <option value={90}>90 days</option>
            <option value={180}>180 days</option>
          </select>
        </label>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {!error && rows === null && <p className="loading">Loading renewals…</p>}
      {rows !== null && rows.length === 0 && <p className="sub-empty">No renewals in the next {days} days.</p>}
      {rows !== null && rows.length > 0 && (
        <table className="sub-table">
          <caption>Renewals in the next {days} days</caption>
          <thead>
            <tr>
              <th scope="col">Date</th>
              <th scope="col">Service</th>
              <th scope="col">Price</th>
              <th scope="col">Date confidence</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={`${r.subscription_id}-${r.date}`}>
                <td>{r.date}</td>
                <td>
                  <button type="button" className="sub-link" onClick={() => onOpen(r.subscription_id)}>
                    {r.service_name}
                  </button>
                </td>
                <td>{r.price_cents === null ? "Price unknown" : formatCents(r.price_cents, r.currency)}</td>
                <td>{r.confidence === "confirmed" ? "Confirmed" : "Estimated"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
