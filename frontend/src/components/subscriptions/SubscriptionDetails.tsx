import { useEffect, useState, type FormEvent } from "react";
import {
  addSubscriptionPayment,
  archiveSubscription,
  linkSubscriptionTransaction,
  restoreSubscription,
  subscriptionHistory,
  subscriptionLifecycle,
  subscriptionPayments,
  unlinkSubscriptionPayment,
  voidSubscriptionPayment,
} from "../../api";
import { describeError, type UseSubscriptions } from "../../hooks/useSubscriptions";
import { formatCents, parseDollarsToCents, todayISO } from "../../money";
import type { SubAutoRenew, SubLifecycleAction, SubLifecycleEvent, SubPayment, Subscription } from "../../types";
import SubscriptionStatus from "./SubscriptionStatus";
import { priceText, reasonText } from "./subscriptionText";

const ACTIONS: { value: SubLifecycleAction; label: string }[] = [
  { value: "cancel", label: "Record cancellation" },
  { value: "pause", label: "Pause" },
  { value: "resume", label: "Resume" },
  { value: "mark_expired", label: "Mark expired" },
  { value: "reactivate", label: "Reactivate" },
  { value: "start_trial", label: "Start trial" },
  { value: "verify", label: "Mark verified" },
];

interface Props {
  sub: Subscription;
  mutate: UseSubscriptions["mutate"];
  revision: number;
  onEdit: () => void;
  onClose: () => void;
}

function Field({ label, value }: { label: string; value: string | null | undefined }) {
  return (
    <>
      <dt>{label}</dt>
      <dd>{value || "Not set"}</dd>
    </>
  );
}

export default function SubscriptionDetails({ sub, mutate, revision, onEdit, onClose }: Props) {
  const [history, setHistory] = useState<SubLifecycleEvent[]>([]);
  const [payments, setPayments] = useState<SubPayment[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);

  // Lifecycle form
  const [action, setAction] = useState<SubLifecycleAction>("pause");
  const [effective, setEffective] = useState(todayISO());
  const [accessEnds, setAccessEnds] = useState("");
  const [trialEnds, setTrialEnds] = useState("");
  const [autoRenew, setAutoRenew] = useState<"" | SubAutoRenew>("");
  const [note, setNote] = useState("");

  // Payment forms
  const [payKind, setPayKind] = useState<"payment" | "refund">("payment");
  const [payAmount, setPayAmount] = useState("");
  const [payDate, setPayDate] = useState(todayISO());
  const [payRefundOf, setPayRefundOf] = useState("");
  const [payNote, setPayNote] = useState("");
  const [payError, setPayError] = useState<string | null>(null);
  const [payKey, setPayKey] = useState(() => crypto.randomUUID());
  const [txnId, setTxnId] = useState("");
  const [txnRefundOf, setTxnRefundOf] = useState("");
  const [txnKey, setTxnKey] = useState(() => crypto.randomUUID());
  const [confirmArchive, setConfirmArchive] = useState(false);

  useEffect(() => {
    let live = true;
    Promise.all([subscriptionHistory(sub.id), subscriptionPayments(sub.id)])
      .then(([h, p]) => {
        if (!live) return;
        setHistory(h);
        setPayments(p);
        setLoadError(null);
      })
      .catch((e) => {
        if (live) setLoadError(describeError(e));
      });
    return () => {
      live = false;
    };
  }, [sub.id, revision]);

  const recordLifecycle = async (ev: FormEvent) => {
    ev.preventDefault();
    const label = ACTIONS.find((a) => a.value === action)?.label ?? action;
    const ok = await mutate(
      () =>
        subscriptionLifecycle(sub.id, {
          action,
          effective_date: effective || null,
          access_expires_on: action === "cancel" ? accessEnds || null : null,
          trial_ends_on: action === "start_trial" ? trialEnds || null : null,
          auto_renew: autoRenew || null,
          note: note.trim() || null,
          expected_version: sub.version,
        }),
      `${label} recorded for ${sub.service_name}.`,
    );
    if (ok) setNote("");
  };

  const addPayment = async (ev: FormEvent) => {
    ev.preventDefault();
    const cents = parseDollarsToCents(payAmount);
    if (cents === null || cents <= 0) {
      setPayError("Enter an amount like 9.99 greater than zero.");
      return;
    }
    if (payKind === "refund" && !payRefundOf) {
      setPayError("Choose the payment this refund reverses.");
      return;
    }
    setPayError(null);
    const ok = await mutate(
      () =>
        addSubscriptionPayment(sub.id, {
          kind: payKind,
          amount_cents: cents,
          currency: sub.currency,
          date: payDate,
          refund_of: payKind === "refund" ? payRefundOf : null,
          idempotency_key: payKey,
          note: payNote.trim() || null,
        }),
      `${payKind === "refund" ? "Refund" : "Payment"} of ${formatCents(cents, sub.currency)} added.`,
    );
    if (ok) {
      setPayAmount("");
      setPayNote("");
      setPayKey(crypto.randomUUID());
    }
  };

  const linkTxn = async (ev: FormEvent) => {
    ev.preventDefault();
    if (!txnId.trim()) {
      setPayError("Enter a transaction id to link.");
      return;
    }
    setPayError(null);
    const ok = await mutate(
      () =>
        linkSubscriptionTransaction(sub.id, {
          transaction_id: txnId.trim(),
          refund_of: txnRefundOf || null,
          idempotency_key: txnKey,
        }),
      "Transaction linked.",
    );
    if (ok) {
      setTxnId("");
      setTxnRefundOf("");
      setTxnKey(crypto.randomUUID());
    }
  };

  const live = payments.filter((p) => !p.voided);
  const refundable = live.filter((p) => p.kind === "payment");
  const refundPicker = (value: string, onChange: (v: string) => void, id: string) => (
    <select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">None</option>
      {refundable.map((p) => (
        <option key={p.id} value={p.id}>
          {p.date} {formatCents(p.amount_cents, p.currency)}
        </option>
      ))}
    </select>
  );

  return (
    <section className="sub-details" aria-label={`Details for ${sub.service_name}`}>
      <div className="sub-details-head">
        <h3>{sub.service_name}</h3>
        <SubscriptionStatus sub={sub} />
        <div className="sub-actions">
          <button type="button" onClick={onEdit}>Edit</button>
          <button type="button" onClick={onClose}>Close</button>
        </div>
      </div>

      {sub.evaluation.needs_review_reasons.length > 0 && (
        <ul className="sub-review-list">
          {sub.evaluation.needs_review_reasons.map((r) => (
            <li key={r}>Needs review: {reasonText(r)}</li>
          ))}
        </ul>
      )}

      <dl className="sub-facts">
        <Field label="Price" value={priceText(sub)} />
        <Field label="Monthly equivalent" value={sub.monthly_equivalent_cents === null ? "Unknown" : formatCents(sub.monthly_equivalent_cents, sub.currency)} />
        <Field label="Auto-renew" value={sub.auto_renew} />
        <Field label="Current access" value={sub.evaluation.current_access} />
        <Field label="Future commitment" value={sub.evaluation.future_commitment} />
        <Field label="Provider" value={sub.provider} />
        <Field label="Plan" value={sub.plan} />
        <Field label="Category" value={sub.category} />
        <Field label="Classification" value={sub.classification} />
        <Field label="Subscriber" value={sub.subscriber} />
        <Field label="Start date" value={sub.start_date} />
        <Field label="Trial ends" value={sub.trial_ends_on} />
        <Field label="Cancellation recorded on" value={sub.cancellation_requested_on} />
        <Field label="Access ends" value={sub.access_expires_on} />
        <Field label="Next renewal" value={sub.next_renewal ? `${sub.next_renewal.date} (${sub.next_renewal.confidence})` : null} />
        <Field label="Last verified" value={sub.last_verified} />
        <Field label="Payment source" value={sub.payment_source} />
        <Field label="Net paid" value={formatCents(sub.net_actual_cents, sub.currency)} />
        <Field label="Notes" value={sub.notes} />
      </dl>
      {sub.management_url && (
        <p>
          <a href={sub.management_url} target="_blank" rel="noopener noreferrer">Open management page</a>
        </p>
      )}

      <h4>Lifecycle</h4>
      <p className="sub-card-note">
        “Record cancellation” notes that you cancelled this subscription. It does not cancel the service with the
        provider; do that on the provider’s site.
      </p>
      <form className="sub-inline-form" onSubmit={recordLifecycle} aria-label="Record lifecycle change">
        <label>
          Action
          <select value={action} onChange={(e) => setAction(e.target.value as SubLifecycleAction)}>
            {ACTIONS.map((a) => (
              <option key={a.value} value={a.value}>{a.label}</option>
            ))}
          </select>
        </label>
        <label>
          Effective date
          <input type="date" value={effective} onChange={(e) => setEffective(e.target.value)} />
        </label>
        {action === "cancel" && (
          <label>
            Access ends on
            <input type="date" value={accessEnds} onChange={(e) => setAccessEnds(e.target.value)} />
          </label>
        )}
        {action === "start_trial" && (
          <label>
            Trial ends on
            <input type="date" value={trialEnds} onChange={(e) => setTrialEnds(e.target.value)} />
          </label>
        )}
        <label>
          Auto-renew
          <select value={autoRenew} onChange={(e) => setAutoRenew(e.target.value as "" | SubAutoRenew)}>
            <option value="">Leave unchanged</option>
            <option value="on">On</option>
            <option value="off">Off</option>
            <option value="unknown">Unknown</option>
          </select>
        </label>
        <label>
          Note
          <input value={note} maxLength={200} onChange={(e) => setNote(e.target.value)} />
        </label>
        <button type="submit">Record</button>
      </form>

      <h4>Payments</h4>
      {loadError && <p className="error" role="alert">{loadError}</p>}
      {payments.length === 0 ? (
        <p className="sub-empty">No payments recorded.</p>
      ) : (
        <table className="sub-table">
          <caption>Payments and refunds</caption>
          <thead>
            <tr>
              <th scope="col">Date</th>
              <th scope="col">Type</th>
              <th scope="col">Amount</th>
              <th scope="col">Source</th>
              <th scope="col">Actions</th>
            </tr>
          </thead>
          <tbody>
            {payments.map((p) => (
              <tr key={p.id} className={p.voided ? "sub-voided" : undefined}>
                <td>{p.date}</td>
                <td>{p.kind === "refund" ? "Refund" : "Payment"}{p.voided ? " (voided)" : ""}</td>
                <td>{formatCents(p.amount_cents, p.currency)}</td>
                <td>{p.source === "transaction" ? "Linked transaction" : "Manual"}</td>
                <td>
                  {!p.voided && (
                    <button
                      type="button"
                      onClick={() => mutate(() => voidSubscriptionPayment(sub.id, p.id), "Payment voided.")}
                    >
                      Void
                    </button>
                  )}{" "}
                  {!p.voided && p.source === "transaction" && (
                    <button
                      type="button"
                      onClick={() => mutate(() => unlinkSubscriptionPayment(sub.id, p.id), "Transaction unlinked.")}
                    >
                      Unlink
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {payError && <p className="error" role="alert">{payError}</p>}
      <form className="sub-inline-form" onSubmit={addPayment} aria-label="Add payment">
        <label>
          Type
          <select value={payKind} onChange={(e) => setPayKind(e.target.value as "payment" | "refund")}>
            <option value="payment">Payment</option>
            <option value="refund">Refund</option>
          </select>
        </label>
        <label>
          Amount ({sub.currency})
          <input inputMode="decimal" value={payAmount} onChange={(e) => setPayAmount(e.target.value)} />
        </label>
        <label>
          Date
          <input type="date" value={payDate} onChange={(e) => setPayDate(e.target.value)} />
        </label>
        {payKind === "refund" && (
          <label>
            Refund of
            {refundPicker(payRefundOf, setPayRefundOf, "sub-pay-refund-of")}
          </label>
        )}
        <label>
          Note
          <input value={payNote} maxLength={200} onChange={(e) => setPayNote(e.target.value)} />
        </label>
        <button type="submit">Add</button>
      </form>
      <form className="sub-inline-form" onSubmit={linkTxn} aria-label="Link a transaction">
        <label>
          Transaction id
          <input value={txnId} maxLength={200} onChange={(e) => setTxnId(e.target.value)} />
        </label>
        <label>
          Refund of (for refunds)
          {refundPicker(txnRefundOf, setTxnRefundOf, "sub-txn-refund-of")}
        </label>
        <button type="submit">Link transaction</button>
      </form>

      <h4>History</h4>
      {history.length === 0 ? (
        <p className="sub-empty">No history yet.</p>
      ) : (
        <ol className="sub-history">
          {[...history].reverse().map((h) => (
            <li key={h.id}>
              <strong>{h.type.replace(/_/g, " ")}</strong>
              {h.effective_date ? ` effective ${h.effective_date}` : ""} (recorded {h.at.slice(0, 10)})
              {h.note ? `: ${h.note}` : ""}
            </li>
          ))}
        </ol>
      )}

      <h4>Archive</h4>
      {sub.archived ? (
        <button type="button" onClick={() => mutate(() => restoreSubscription(sub.id), `${sub.service_name} restored.`)}>
          Restore
        </button>
      ) : confirmArchive ? (
        <div className="sub-actions" role="group" aria-label="Confirm archive">
          <span>Archive {sub.service_name}? It is hidden from the default list and excluded from totals.</span>
          <button
            type="button"
            onClick={async () => {
              const ok = await mutate(() => archiveSubscription(sub.id), `${sub.service_name} archived.`);
              if (ok) setConfirmArchive(false);
            }}
          >
            Yes, archive
          </button>
          <button type="button" onClick={() => setConfirmArchive(false)}>Keep</button>
        </div>
      ) : (
        <button type="button" onClick={() => setConfirmArchive(true)}>Archive…</button>
      )}
    </section>
  );
}
