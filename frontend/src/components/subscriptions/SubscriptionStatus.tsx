import type { Subscription, SubDisplay } from "../../types";
import { reasonText } from "./subscriptionText";

const ICONS: Record<SubDisplay, string> = {
  Active: "✔",
  Trial: "◔",
  Paused: "❚❚",
  "Ending soon": "⏳",
  Cancelled: "✖",
  Expired: "○",
  Unknown: "?",
};

/** Status as an icon plus a text label (never color only), with a "Needs review" badge. */
export default function SubscriptionStatus({ sub }: { sub: Subscription }) {
  const display = sub.evaluation.display;
  const reasons = sub.evaluation.needs_review_reasons;
  return (
    <span className="sub-status">
      <span className={`sub-badge sub-${display.toLowerCase().replace(/\s+/g, "-")}`}>
        <span aria-hidden="true">{ICONS[display]} </span>
        {display}
      </span>
      {sub.archived && <span className="sub-badge sub-archived">Archived</span>}
      {reasons.length > 0 && (
        <span className="sub-badge sub-review" title={reasons.map(reasonText).join("; ")}>
          <span aria-hidden="true">⚠ </span>Needs review
        </span>
      )}
    </span>
  );
}
