import { useState } from "react";
import { createSubscription, patchSubscription } from "../../api";
import { useSubscriptions } from "../../hooks/useSubscriptions";
import type { SubscriptionCreate, SubscriptionPatch } from "../../types";
import SubscriptionDetails from "./SubscriptionDetails";
import SubscriptionForm from "./SubscriptionForm";
import SubscriptionRenewals from "./SubscriptionRenewals";
import SubscriptionStatus from "./SubscriptionStatus";
import SubscriptionSummary from "./SubscriptionSummary";
import SubscriptionTable from "./SubscriptionTable";
import { reasonText } from "./subscriptionText";

type View = "overview" | "all" | "renewals";
const VIEWS: { id: View; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "all", label: "All subscriptions" },
  { id: "renewals", label: "Renewals" },
];

export default function SubscriptionsPage() {
  const { subs, summary, loading, error, notice, reload, mutate, revision } = useSubscriptions();
  const [view, setView] = useState<View>("overview");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [editing, setEditing] = useState<"new" | "edit" | null>(null);

  const selected = subs.find((s) => s.id === selectedId) ?? null;
  const needsReview = subs.filter((s) => !s.archived && s.evaluation.needs_review_reasons.length > 0);

  const open = (id: string) => {
    setSelectedId(id);
    setEditing(null);
  };

  const create = async (body: SubscriptionCreate) => {
    let createdId: string | null = null;
    const ok = await mutate(async () => {
      const made = await createSubscription(body);
      createdId = made.id;
    }, `${body.service_name} added.`);
    if (ok) {
      setEditing(null);
      if (createdId) setSelectedId(createdId);
    }
    return ok;
  };

  const update = async (id: string, body: SubscriptionPatch) => {
    const ok = await mutate(() => patchSubscription(id, body), "Changes saved.");
    if (ok) setEditing(null);
    return ok;
  };

  return (
    <div className="subscriptions-inner">
      <div className="sub-header">
        <h2>Subscriptions</h2>
        <nav aria-label="Subscription views" className="sub-views">
          {VIEWS.map((v) => (
            <button
              key={v.id}
              type="button"
              className={view === v.id ? "page-tab active" : "page-tab"}
              aria-current={view === v.id ? "page" : undefined}
              onClick={() => setView(v.id)}
            >
              {v.label}
            </button>
          ))}
        </nav>
        <button type="button" className="sub-add" onClick={() => { setEditing("new"); setSelectedId(null); }}>
          + Add subscription
        </button>
      </div>
      <p className="sub-card-note">
        Manual tracker. Amounts are what you enter; nothing here talks to a provider or changes a real subscription.
      </p>

      <div className="sub-messages" aria-live="polite" role="status">
        {notice && <p className="sub-notice">{notice}</p>}
        {error && <p className="error">{error}</p>}
      </div>

      {loading && <p className="loading">Loading subscriptions…</p>}
      {error && !loading && (
        <button type="button" onClick={() => void reload()}>Reload list</button>
      )}

      {editing === "new" && (
        <SubscriptionForm existing={null} onCreate={create} onUpdate={update} onCancel={() => setEditing(null)} />
      )}
      {editing === "edit" && selected && (
        <SubscriptionForm
          key={`${selected.id}-${selected.version}`}
          existing={selected}
          onCreate={create}
          onUpdate={update}
          onCancel={() => setEditing(null)}
        />
      )}

      {view === "overview" && (
        <>
          <SubscriptionSummary summary={summary} />
          {needsReview.length > 0 && (
            <section aria-label="Needs review">
              <h3>Needs review</h3>
              <ul className="sub-review-list">
                {needsReview.map((s) => (
                  <li key={s.id}>
                    <button type="button" className="sub-link" onClick={() => open(s.id)}>{s.service_name}</button>{" "}
                    <SubscriptionStatus sub={s} />: {s.evaluation.needs_review_reasons.map(reasonText).join("; ")}
                  </li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}
      {view === "all" && <SubscriptionTable subs={subs} selectedId={selectedId} onOpen={open} />}
      {view === "renewals" && <SubscriptionRenewals revision={revision} onOpen={open} />}

      {selected && editing !== "edit" && (
        <SubscriptionDetails
          key={selected.id}
          sub={selected}
          mutate={mutate}
          revision={revision}
          onEdit={() => setEditing("edit")}
          onClose={() => setSelectedId(null)}
        />
      )}
    </div>
  );
}
