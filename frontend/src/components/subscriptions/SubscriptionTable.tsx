import { useMemo, useState } from "react";
import type { Subscription } from "../../types";
import SubscriptionStatus from "./SubscriptionStatus";
import { priceText } from "./subscriptionText";

type SortKey = "service_name" | "status" | "price" | "next_renewal";
type ArchivedFilter = "no" | "yes" | "all";

interface Props {
  subs: Subscription[];
  selectedId: string | null;
  onOpen: (id: string) => void;
}

export default function SubscriptionTable({ subs, selectedId, onOpen }: Props) {
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [category, setCategory] = useState("");
  const [archived, setArchived] = useState<ArchivedFilter>("no");
  const [sortKey, setSortKey] = useState<SortKey>("service_name");
  const [ascending, setAscending] = useState(true);

  const statuses = useMemo(
    () => Array.from(new Set(subs.map((s) => s.evaluation.display))).sort(),
    [subs],
  );
  const categories = useMemo(
    () => Array.from(new Set(subs.map((s) => s.category).filter((c): c is string => !!c))).sort(),
    [subs],
  );

  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const filtered = subs.filter((s) => {
      if (archived === "no" && s.archived) return false;
      if (archived === "yes" && !s.archived) return false;
      if (status === "__review") {
        if (s.evaluation.needs_review_reasons.length === 0) return false;
      } else if (status && s.evaluation.display !== status) return false;
      if (category && s.category !== category) return false;
      if (needle) {
        const hay = [s.service_name, s.provider, s.plan, s.category, s.subscriber].join(" ").toLowerCase();
        if (!hay.includes(needle)) return false;
      }
      return true;
    });
    const key = (s: Subscription): string | number => {
      switch (sortKey) {
        case "status":
          return s.evaluation.display;
        case "price":
          return s.monthly_equivalent_cents ?? -1;
        case "next_renewal":
          return s.next_renewal?.date ?? "9999-99-99";
        default:
          return s.service_name.toLowerCase();
      }
    };
    const sorted = [...filtered].sort((a, b) => {
      const ka = key(a);
      const kb = key(b);
      return ka < kb ? -1 : ka > kb ? 1 : 0;
    });
    return ascending ? sorted : sorted.reverse();
  }, [subs, q, status, category, archived, sortKey, ascending]);

  const toggleSort = (k: SortKey) => {
    if (k === sortKey) setAscending(!ascending);
    else {
      setSortKey(k);
      setAscending(true);
    }
  };

  const header = (k: SortKey, label: string) => (
    <th scope="col" aria-sort={sortKey === k ? (ascending ? "ascending" : "descending") : "none"}>
      <button type="button" className="sub-sort" onClick={() => toggleSort(k)}>
        {label}
        <span aria-hidden="true">{sortKey === k ? (ascending ? " ▲" : " ▼") : ""}</span>
      </button>
    </th>
  );

  return (
    <section aria-label="All subscriptions">
      <div className="sub-toolbar">
        <label>
          Search{" "}
          <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Name, plan, category" />
        </label>
        <label>
          Status{" "}
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">All</option>
            <option value="__review">Needs review</option>
            {statuses.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>
        <label>
          Category{" "}
          <select value={category} onChange={(e) => setCategory(e.target.value)}>
            <option value="">All</option>
            {categories.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </label>
        <label>
          Archived{" "}
          <select value={archived} onChange={(e) => setArchived(e.target.value as ArchivedFilter)}>
            <option value="no">Hide archived</option>
            <option value="yes">Only archived</option>
            <option value="all">Show all</option>
          </select>
        </label>
      </div>
      {rows.length === 0 ? (
        <p className="sub-empty">{subs.length === 0 ? "No subscriptions yet." : "No subscriptions match these filters."}</p>
      ) : (
        <table className="sub-table">
          <caption>
            Subscriptions ({rows.length} shown). Sorted by {sortKey.replace("_", " ")},{" "}
            {ascending ? "ascending" : "descending"}.
          </caption>
          <thead>
            <tr>
              {header("service_name", "Service")}
              {header("status", "Status")}
              {header("price", "Price")}
              {header("next_renewal", "Next renewal")}
            </tr>
          </thead>
          <tbody>
            {rows.map((s) => (
              <tr key={s.id} className={s.id === selectedId ? "selected" : undefined}>
                <td>
                  <button
                    type="button"
                    className="sub-link"
                    aria-current={s.id === selectedId ? "true" : undefined}
                    onClick={() => onOpen(s.id)}
                  >
                    {s.service_name}
                  </button>
                  {s.plan && <div className="sub-sub">{s.plan}</div>}
                </td>
                <td>
                  <SubscriptionStatus sub={s} />
                </td>
                <td>{priceText(s)}</td>
                <td>
                  {s.next_renewal
                    ? `${s.next_renewal.date} (${s.next_renewal.confidence === "confirmed" ? "confirmed" : "estimated"})`
                    : "None"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
