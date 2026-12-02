"""Command-line console for user-driven transaction categorization.

A single POST /console endpoint takes a command string and returns output lines,
like a shell. All bank/categorization work is driven here — the app GUI no longer
has a Plaid panel. Categorization is entirely user-driven (no LLM).

Commands:
  help
  status                         show connected banks + txn counts
  sync                           pull transactions from all linked banks (>= 2026-04-01)
  list [uncategorized|<category>]   list transactions (default: uncategorized), capped
  categories                     list all categories (grouped) with current counts
  merchants [uncategorized]      list distinct merchants w/ counts + totals
  cat <merchant substring> <Category>   categorize all matching txns (creates a rule)
  rule ls                        list merchant rules
  rule rm <pattern>              remove a rule
  summary [year]                 per-category totals (month + year), regenerates actuals
  undo                           revert the last mutating command
  plaid [status|items|balances [slug]|link]   Plaid diagnostics (config, items,
                                 balances, link-token mint). This console is the
                                 only Plaid diagnostic surface; there is no GUI panel.
"""
from __future__ import annotations

import datetime as dt
import shlex
from collections import defaultdict
from pathlib import Path

from fastapi import APIRouter, File, UploadFile
from pydantic import BaseModel

import balances_store
import credential_store as store
import txn_store as ts
from actuals import (
    BUDGET_CATEGORIES,
    INITIAL_HOUSE_REPAIR,
    UNBUDGETED,
    export_actuals,
)
from plaid_client import PlaidConfigError, build_client, credentials_available, get_plaid_env

router = APIRouter(prefix="/console", tags=["console"])

HISTORY = Path(__file__).resolve().parent / "console_history.log"
START_DATE = dt.date(2026, 4, 1)
LIST_CAP = 50


class Command(BaseModel):
    command: str


def _log(cmd: str) -> None:
    try:
        with HISTORY.open("a", encoding="utf-8") as f:
            f.write(f"{dt.datetime.now().isoformat(timespec='seconds')}  {cmd}\n")
    except OSError:
        pass


def _fmt(n: float) -> str:
    return f"${n:,.2f}"


# --- command implementations (each returns list[str] output lines) ------------

def _cmd_help(_args) -> list[str]:
    return [
        "commands:",
        "  help                              this help",
        "  status                            connected banks + counts",
        "  sync                              pull transactions from linked banks",
        "  list [uncategorized|<Category>]   list transactions (default uncategorized)",
        "  categories                        list all categories (grouped) + counts",
        "  merchants [uncategorized]         distinct merchants + counts/totals",
        "  cat <merchant text> <Category> [@mask]  categorize all matching (creates a rule;",
        "                                    @mask scopes it to one account, e.g. @0000)",
        "  set <match text> <Category> [@mask] [$amt]  one-off categorize, NO rule created",
        "  rule ls | rule rm <pattern>       manage merchant rules",
        "  label <match text> = <label> [$amt]  attach a note to matching txns",
        "  summary [year]                    per-category totals; refresh Budget vs Actual",
        "  budget [<YYYY-MM>|year [YYYY]]     budget vs actual, month by month (ascii)",
        "  import [go]                       preview (or `go` to load) statement files in dump/",
        "  orders [go]                       preview (or `go` to apply) order-PDF splits in dump/",
        "  undo                              revert the last change",
        "  plaid [status|items|balances|link]  Plaid diagnostics (no GUI panel)",
    ]


def _cmd_status(_args) -> list[str]:
    items = store.list_items()
    txns = ts.load_transactions()
    uncat = sum(1 for t in txns if t["category"] == "Uncategorized")
    lines = [f"plaid configured: {credentials_available()}"]
    lines.append(f"banks: {', '.join(i['name'] for i in items) or '(none)'}")
    lines.append(f"transactions: {len(txns)} total, {uncat} uncategorized")
    lines.append(f"rules: {len(ts.load_rules())}")
    return lines


def _cmd_categories(_args) -> list[str]:
    """List the categories the console understands, grouped, with a live count of
    how many transactions currently sit in each (split children counted by their
    own category; Split parents excluded so totals aren't double-counted)."""
    txns = ts.load_transactions()
    counts: dict[str, int] = defaultdict(int)
    for t in txns:
        if t.get("category") == "Split" and t.get("split_children"):
            for c in t["split_children"]:
                counts[c.get("category", "Uncategorized")] += 1
        else:
            counts[t.get("category", "Uncategorized")] += 1

    def fmt(names: list[str]) -> list[str]:
        return [f"  {n:<22} {counts.get(n, 0):>4}" for n in names]

    # "Initial House Repair" is excluded from the budget like the special buckets,
    # but unlike them it carries its own tracked running total (see actuals.py),
    # so it gets its own group rather than being lumped with Ignore/Transfer.
    tracked_excluded = ["Initial House Repair"]

    # Extended (non-budget) spending categories = everything the store knows that
    # isn't one of the 7 budget cats or a tracking-only/special bucket.
    special = set(UNBUDGETED) | {
        "Split", "Rewards", "Income", "Gifts", "Ignore", "Review", "Reference", "Uncategorized",
    }
    extended = [
        c for c in ts.CATEGORIES
        if c not in BUDGET_CATEGORIES and c not in special and c not in tracked_excluded
    ]

    lines = ["categories (with current transaction counts):", "", "budget categories:"]
    lines += fmt(list(BUDGET_CATEGORIES))
    lines += ["", "other spending categories:"]
    lines += fmt(extended)
    lines += ["", "tracked separately (excluded from budget, own running total):"]
    lines += fmt(tracked_excluded)
    lines += ["", "tracking / special (excluded from budget totals):"]
    lines += fmt([c for c in ts.CATEGORIES if c in special])
    return lines


def _cmd_sync(_args) -> list[str]:
    if not credentials_available():
        return ["plaid not configured (PLAID_CLIENT_ID/SECRET missing)."]
    try:
        client = build_client()
    except PlaidConfigError as e:
        return [f"error: {e}"]

    from plaid.model.transactions_get_request import TransactionsGetRequest
    from plaid.model.transactions_get_request_options import TransactionsGetRequestOptions

    items = store.list_items()
    if not items:
        return ["no linked banks. (linking is done via the Plaid connect flow.)"]

    out = []
    collected = []
    end = dt.date.today()
    for it in items:
        slug = it["slug"]
        token = store.get_access_token(slug)
        if not token:
            out.append(f"{slug}: no token, skipped")
            continue
        offset, total = 0, None
        try:
            while True:
                resp = client.transactions_get(TransactionsGetRequest(
                    access_token=token, start_date=START_DATE, end_date=end,
                    options=TransactionsGetRequestOptions(count=500, offset=offset),
                ))
                total = resp["total_transactions"]
                # Map account_id -> last-4 mask so each transaction records which
                # account it belongs to (needed to ignore internal transfers by
                # account, e.g. NFCU 0003 <-> USAA 0000 bill funding).
                masks = {a["account_id"]: a.get("mask") for a in resp["accounts"]}
                for t in resp["transactions"]:
                    posted = t["date"]
                    # authorized_date is when the card was actually swiped; the
                    # posted date can lag 1-3 days and push a late-month purchase
                    # into the next month. Bucket by authorized_date when present
                    # (card purchases), falling back to posted date (bank items).
                    auth = t.get("authorized_date")
                    effective = auth or posted
                    acct_id = t.get("account_id")
                    collected.append({
                        "transaction_id": t["transaction_id"],
                        "date": str(posted),
                        "authorized_date": str(auth) if auth else None,
                        "year": effective.year, "month": effective.month,
                        "name": t["name"], "merchant": t.get("merchant_name") or "",
                        "amount": float(t["amount"]),
                        "bank": slug,
                        "account_id": acct_id,
                        "account_mask": masks.get(acct_id),
                        # Pending state + the id of the pending row a posted txn
                        # supersedes. transactions_get returns BOTH the pending and
                        # (later) the posted copy of the same charge as separate
                        # rows; upsert uses these to skip pending and reconcile the
                        # posted one over any stale pending row (see txn_store).
                        "pending": bool(t.get("pending", False)),
                        "pending_transaction_id": t.get("pending_transaction_id"),
                    })
                offset += len(resp["transactions"])
                if offset >= total or not resp["transactions"]:
                    break
            out.append(f"{slug}: fetched {offset}")
            # Snapshot the latest balance per account (single slot, overwritten;
            # NOT a history). Feeds the Timeline Builder's funding/account-dip
            # lines. Best-effort: a balance failure must not fail the sync.
            try:
                from plaid.model.accounts_balance_get_request import AccountsBalanceGetRequest
                bresp = client.accounts_balance_get(AccountsBalanceGetRequest(access_token=token))
                now_iso = dt.datetime.now().isoformat(timespec="seconds")
                n_bal = 0
                for a in bresp["accounts"]:
                    cur = a["balances"].get("current")
                    if cur is None:
                        continue
                    balances_store.upsert_balance(
                        bank=slug, mask=a.get("mask"), balance=float(cur), as_of=now_iso,
                        account_id=a.get("account_id"), name=a.get("name"),
                    )
                    n_bal += 1
                if n_bal:
                    out.append(f"{slug}: balances updated ({n_bal})")
            except Exception as e:  # noqa: BLE001 - balances are best-effort
                out.append(f"{slug}: balance snapshot skipped: {e}")
        except Exception as e:
            out.append(f"{slug}: sync error: {e}")

    ts.snapshot()
    added, skipped = ts.upsert_transactions(collected)
    out.append(f"added {added} new, {skipped} already known.")
    uncat = sum(1 for t in ts.load_transactions() if t["category"] == "Uncategorized")
    out.append(f"{uncat} uncategorized - use `list` then `cat <merchant> <Category>`.")
    return out


def _cmd_list(args) -> list[str]:
    txns = ts.load_transactions()
    # Join all args so multi-word categories work (e.g. "Other Home Costs").
    which = " ".join(args) if args else "uncategorized"
    if which.lower() == "uncategorized":
        sel = [t for t in txns if t["category"] == "Uncategorized"]
        title = "uncategorized"
    else:
        sel = [t for t in txns if t["category"].lower() == which.lower()]
        title = which
    sel.sort(key=lambda t: abs(t["amount"]), reverse=True)
    lines = [f"{len(sel)} {title} transaction(s) (top {min(LIST_CAP, len(sel))} by amount):"]
    for t in sel[:LIST_CAP]:
        name = (t["name"] or t["merchant"])[:44]
        note = f"  <{t['label']}>" if t.get("label") else ""
        lines.append(f"  {t['date']}  {_fmt(t['amount']):>12}  {name}{note}")
    return lines


def _cmd_merchants(args) -> list[str]:
    txns = ts.load_transactions()
    only_uncat = bool(args) and args[0].lower() == "uncategorized"
    agg = defaultdict(lambda: [0, 0.0, ""])
    for t in txns:
        if only_uncat and t["category"] != "Uncategorized":
            continue
        key = (t["merchant"] or t["name"] or "").strip()[:40]
        agg[key][0] += 1
        agg[key][1] += t["amount"]
        agg[key][2] = t["category"]
    rows = sorted(agg.items(), key=lambda kv: abs(kv[1][1]), reverse=True)
    lines = [f"{len(rows)} merchant(s){' (uncategorized)' if only_uncat else ''}:"]
    for name, (cnt, total, cat) in rows[:LIST_CAP]:
        lines.append(f"  {cnt:3}x {_fmt(total):>12}  [{cat}]  {name}")
    return lines


def _cmd_cat(args) -> list[str]:
    # Optional trailing @<mask> scopes the rule to one account (last-4), e.g.
    #   cat usaa funds transfer Ignore @0000
    # A scoped rule only touches transactions on that account.
    mask = None
    if args and args[-1].startswith("@") and len(args[-1]) > 1:
        mask = args[-1][1:]
        args = args[:-1]
    if len(args) < 2:
        return ["usage: cat <merchant text> <Category> [@<account_mask>]"]

    # Categories can be multiple words (e.g. "Other Home Costs"). Match the
    # longest trailing run of tokens that forms a known category, so the rest is
    # the pattern. Fall back to the single last token for the error message.
    category = None
    pattern = None
    for split in range(1, len(args)):
        candidate = " ".join(args[split:])
        if candidate in ts.CATEGORIES:
            category = candidate
            pattern = " ".join(args[:split])
            break
    if category is None:
        return [f"unknown category '{args[-1]}'. valid: {', '.join(ts.CATEGORIES)}"]

    ts.snapshot()
    n = ts.add_rule(pattern, category, account_mask=mask)
    # Also push the rule into itemized split children (matched on item name), so a
    # `cat` on an item name categorizes Amazon/order line items, not just top-level
    # rows. Only Uncategorized children are touched - hand-set ones are preserved.
    m = ts.recategorize_split_children(only_uncategorized=True)
    scope = f" on account {mask}" if mask else ""
    extra = f"; {m} split item(s)" if m else ""
    return [f"rule '{pattern.lower()}'{scope} -> {category}; categorized {n} transaction(s){extra}."]


def _cmd_set(args) -> list[str]:
    # One-off categorize specific transactions WITHOUT creating a rule:
    #   set <match text> <Category> [@<mask>] [$<amount>]
    # Use when the description is too generic for a rule (e.g. a one-time bill
    # that looks like an ordinary transfer). Optional $amount pins a single row.
    mask = None
    amount = None
    # Strip optional trailing @mask and $amount in any order.
    while args and (args[-1].startswith("@") or args[-1].startswith("$")):
        tok = args[-1]
        if tok.startswith("@") and len(tok) > 1:
            mask = tok[1:]
        elif tok.startswith("$") and len(tok) > 1:
            try:
                amount = float(tok[1:])
            except ValueError:
                return ["bad amount after '$' (e.g. $70.04 or $-610)"]
        args = args[:-1]
    if len(args) < 2:
        return ["usage: set <match text> <Category> [@<mask>] [$<amount>]"]
    category = None
    match_text = None
    for split in range(1, len(args)):
        candidate = " ".join(args[split:])
        if candidate in ts.CATEGORIES:
            category = candidate
            match_text = " ".join(args[:split])
            break
    if category is None:
        return [f"unknown category '{args[-1]}'. valid: {', '.join(ts.CATEGORIES)}"]
    ts.snapshot()
    n = ts.set_category(match_text, category, amount=amount, account_mask=mask)
    where = []
    if mask:
        where.append(f"account {mask}")
    if amount is not None:
        where.append(f"amount {amount}")
    scope = f" ({', '.join(where)})" if where else ""
    return [f"set {n} transaction(s) matching '{match_text.lower()}'{scope} -> {category} (no rule created)."]


def _cmd_label(args) -> list[str]:
    # label <match text> = <label> [@<mask>] [$<amount>]
    #   label transfer from alice = bidet reimbursement - John Doe $-610
    #   label usaa funds transfer = internal move @0001
    # Optional trailing @mask / $amount narrow which transactions get the note.
    # A label is a human note only; it does not change category or totals.
    amount = None
    mask = None
    while args and (args[-1].startswith("@") or args[-1].startswith("$")):
        tok = args[-1]
        if tok.startswith("@") and len(tok) > 1:
            mask = tok[1:]
        elif tok.startswith("$") and len(tok) > 1:
            try:
                amount = float(tok[1:])
            except ValueError:
                return ["bad amount after '$' (e.g. $-610)"]
        args = args[:-1]
    if "=" not in args:
        return ["usage: label <match text> = <label> [@<mask>] [$<amount>]"]
    eq = args.index("=")
    match_text = " ".join(args[:eq]).strip()
    label = " ".join(args[eq + 1:]).strip()
    if not match_text or not label:
        return ["usage: label <match text> = <label> [@<mask>] [$<amount>]"]
    ts.snapshot()
    n = ts.set_label(match_text, label, amount=amount, account_mask=mask)
    return [f"labeled {n} transaction(s) as '{label}'."]


def _cmd_rule(args) -> list[str]:
    if not args:
        return ["usage: rule ls | rule rm <pattern>"]
    if args[0] == "ls":
        rules = ts.load_rules()
        if not rules:
            return ["(no rules)"]
        return [
            f"  {r['pattern']}"
            + (f" @{r['account_mask']}" if r.get("account_mask") else "")
            + f" -> {r['category']}"
            for r in rules
        ]
    if args[0] == "rm" and len(args) >= 2:
        ts.snapshot()
        ok = ts.remove_rule(" ".join(args[1:]))
        return ["removed." if ok else "no such rule."]
    return ["usage: rule ls | rule rm <pattern>"]


def _cmd_summary(args) -> list[str]:
    txns = ts.load_transactions()
    year = args[0] if args else None
    by_year_cat = defaultdict(lambda: defaultdict(float))
    unbud = defaultdict(float)
    repair = defaultdict(float)  # Initial House Repair, tracked separately
    for t in txns:
        y = str(t["year"])
        if year and y != year:
            continue
        c = t["category"]
        if c in BUDGET_CATEGORIES:
            by_year_cat[y][c] += t["amount"]
        elif c in UNBUDGETED:
            unbud[y] += t["amount"]
        elif c == INITIAL_HOUSE_REPAIR:
            repair[y] += t["amount"]
    # Regenerate the aggregates JSON the Budget vs Actual view reads.
    export_actuals(txns)
    lines = ["per-category totals (also refreshed Budget vs Actual):"]
    for y in sorted(by_year_cat):
        lines.append(f"  {y}:")
        for c in BUDGET_CATEGORIES:
            v = by_year_cat[y].get(c, 0.0)
            if v:
                lines.append(f"    {c:14} {_fmt(v)}")
        if unbud.get(y):
            lines.append(f"    {'(unbudgeted)':14} {_fmt(unbud[y])}")
    if len(lines) == 1:
        lines.append("  (no categorized spending yet)")
    # Initial House Repair is excluded from the budget above; report its own
    # running total (per year + grand total) so it stays visible.
    if repair:
        lines.append("")
        lines.append("Initial House Repair (excluded from budget — one-time move-in repairs):")
        for y in sorted(repair):
            lines.append(f"    {y:14} {_fmt(repair[y])}")
        if len(repair) > 1:
            lines.append(f"    {'grand total':14} {_fmt(sum(repair.values()))}")
    return lines


def _cmd_import(args) -> list[str]:
    """Import statement files staged in the dump/ directory.

    Usage:
      import                preview what would be imported (dry run - writes nothing)
      import go             perform the import (snapshots first, so `undo` reverts it)

    Files are read from the repo `dump/` folder (drop the PayPal `statement-*.zip`
    or the individual PDFs there). Parsing is handled by the pluggable importer
    framework; the same preview/commit logic backs the GUI upload button.
    """
    from importers import service

    dump_dir = Path(__file__).resolve().parent.parent / "dump"
    if not dump_dir.is_dir():
        return [f"no dump directory at {dump_dir}"]

    # Gather stageable files (zips and pdfs), expanding zips into members.
    staged: list[tuple[str, bytes]] = []
    staged_names: list[str] = []
    for p in sorted(dump_dir.iterdir()):
        if not p.is_file() or p.name == ".gitkeep":
            continue
        if p.suffix.lower() not in (".zip", ".pdf", ".csv"):
            continue
        staged_names.append(p.name)
        staged.extend(service.collect_files(p.name, p.read_bytes()))

    if not staged:
        return [f"no statement files in {dump_dir} (drop a PayPal statement-*.zip or .pdf there)"]

    preview = service.preview_files(staged)

    do_commit = bool(args) and args[0].lower() in ("go", "commit", "load", "confirm")

    lines = [f"staged from dump/: {', '.join(staged_names)}"]
    for pf in preview.files:
        if pf.error:
            lines.append(f"  {pf.filename}: ERROR {pf.error}")
        else:
            lines.append(f"  {pf.filename}: {len(pf.txns)} transaction(s) via {pf.reader}")
    for prob in preview.problems:
        lines.append(f"  ! {prob}")

    lines.append("")
    lines.append(f"would import {preview.import_count} transaction(s) on/after {service.DATA_START}:")
    for r in preview.to_import[:LIST_CAP]:
        tag = "  [offset->Ignore]" if r.get("category") == "Ignore" else ""
        lines.append(f"  {r['date']}  {_fmt(r['amount']):>12}  {r['name'][:44]}{tag}")
    if preview.import_count > LIST_CAP:
        lines.append(f"  ... and {preview.import_count - LIST_CAP} more")

    if preview.pre_start:
        lines.append(f"excluding {len(preview.pre_start)} transaction(s) before data start "
                     f"{service.DATA_START} (partial history, would skew budgets)")
    if preview.reconciled:
        lines.append(f"reconciling {len(preview.reconciled)} opaque 'PAYPAL PURCHASE' bank row(s) "
                     f"-> Ignore (superseded by itemized detail):")
        for m in preview.reconciled[:LIST_CAP]:
            lines.append(f"  {m.paypal_date}  {_fmt(m.amount):>12}  {m.paypal_name[:40]}")

    if do_commit:
        lines.append("")
        lines.append("committing...")
        lines.extend(f"  {s}" for s in service.commit(preview))
        lines.append("done. run `summary` to refresh Budget vs Actual, `undo` to revert.")
    else:
        lines.append("")
        lines.append("dry run - nothing written. run `import go` to commit.")
    return lines


def _cmd_orders(args) -> list[str]:
    """Itemize transactions from order-details PDFs staged in dump/.

    Usage:
      orders                preview: file each order PDF into processed_document/,
                            match it to a stored transaction, and show the split
                            it would apply (writes no split - dry run)
      orders go             apply the ready splits (snapshots first; `undo` reverts)

    Drop the retailer "Order details" PDFs (Walmart, Amazon, ...) into dump/. The
    vendor is detected automatically. Each order is matched to the transaction it
    paid for (by total + date) and split into per-item categories; shipping/tax
    are distributed across items so the split sums to the transaction total. Item
    categories come from your merchant rules (matched on item name), so this
    learns as you categorize.
    """
    from importers import order_service
    from importers import orders as orders_mod

    repo = Path(__file__).resolve().parent.parent
    dump_dir = repo / "dump"
    processed_root = repo / "processed_document"
    if not dump_dir.is_dir():
        return [f"no dump directory at {dump_dir}"]

    do_commit = bool(args) and args[0].lower() in ("go", "commit", "apply", "confirm")

    # Read order PDFs from dump/ (skip PayPal statements + non-order files).
    order_details = []
    lines: list[str] = []
    seen_any = False
    for p in sorted(dump_dir.iterdir()):
        if not p.is_file() or p.suffix.lower() != ".pdf" or p.name.startswith("statement-"):
            continue
        data = p.read_bytes()
        reader = orders_mod.order_reader_for(p.name, data)
        if reader is None:
            continue  # not an order doc we recognize
        seen_any = True
        # File it into processed_document/<slug>/ (raw + renamed), then plan.
        res = orders_mod.process_order_file(p, processed_root)
        if res.status != "processed":
            lines.append(f"  {p.name}: {res.status}"
                         + (f" ({'; '.join(res.warnings)})" if res.warnings else ""))
            continue
        order_details.append((p, res))

    if not seen_any:
        return [f"no order-details PDFs in {dump_dir} "
                "(drop a Walmart/Amazon 'Order details' PDF there)"]

    lines.insert(0, f"found {len(order_details)} order(s) to itemize:")

    # `orders go` applies high-confidence (vendor-named) matches. Add `confirm`
    # (`orders go confirm`) to also apply amount+date-only matches (needs-confirm).
    include_unconfirmed = len(args) > 1 and args[1].lower() in ("confirm", "force", "all")

    ready_plans, confirm_plans, tip_plans = [], [], []
    for p, res in order_details:
        order = res.order
        plan = order_service.plan_split(order)
        # Fallback: an order billed as goods + a separate "Amazon Tips" charge
        # won't match a single charge. Retry as a two-charge (goods + tip) split.
        if plan.status == "no-match" and (getattr(order, "tip", 0.0) or 0.0) > 0:
            tsplit = order_service.plan_grocery_tip_split(order)
            if tsplit.status == "ready-tip-split":
                plan = tsplit
        lines.append("")
        lines.append(f"{res.slug or p.name}  [{plan.status}]")
        if plan.status == "ready-tip-split":
            g, tx = plan.matched_txn, plan.tip_txn
            lines.append(f"  -> goods {g['date']} {_fmt(g['amount'])} {g.get('name','')[:20]} "
                         f"+ tip {tx['date']} {_fmt(tx['amount'])} (2 charges):")
            for ch in plan.children:
                lines.append(f"       {_fmt(ch.amount):>11}  {ch.category:12} {ch.note[:40]}")
            for ch in plan.tip_children:
                lines.append(f"       {_fmt(ch.amount):>11}  {ch.category:12} {ch.note[:40]}")
            tip_plans.append(plan)
        elif plan.status in ("ready", "needs-confirm"):
            m = plan.matched_txn
            lines.append(f"  -> {m['date']} {_fmt(m['amount'])} {m.get('name','')[:24]} "
                         f"(split into {len(plan.children)} item(s)):")
            for ch in plan.children:
                lines.append(f"       {_fmt(ch.amount):>11}  {ch.category:12} {ch.note[:40]}")
            if plan.status == "ready":
                ready_plans.append(plan)
            else:
                confirm_plans.append(plan)
                lines.append("     (matched by amount+date only - `orders go confirm` to apply)")
        elif plan.status == "ambiguous":
            lines.append(f"  ! {len(plan.candidates)} transactions match ${order.total:.2f} - "
                         "resolve manually:")
            for c in plan.candidates:
                lines.append(f"       {c['date']} {_fmt(c['amount'])} {c.get('name','')[:24]} "
                             f"(id {c['transaction_id'][:12]})")
        else:
            lines.append(f"  ! {'; '.join(plan.warnings) or plan.status}")

    to_apply = ready_plans + (confirm_plans if include_unconfirmed else [])
    if do_commit:
        lines.append("")
        if not to_apply and not tip_plans:
            lines.append("nothing ready to apply."
                         + (f" ({len(confirm_plans)} need `orders go confirm`)" if confirm_plans else ""))
        else:
            lines.append("applying splits...")
            for plan in to_apply:
                try:
                    order_service.apply_split(plan)
                    lines.append(f"  split {plan.order.vendor} ${plan.order.total:.2f} "
                                 f"into {len(plan.children)} item(s)")
                except Exception as e:  # noqa: BLE001
                    lines.append(f"  error splitting {plan.order.vendor} "
                                 f"${plan.order.total:.2f}: {e}")
            for plan in tip_plans:
                try:
                    order_service.apply_grocery_tip_split(plan)
                    lines.append(f"  split {plan.order.vendor} ${plan.order.total:.2f} "
                                 f"as goods + tip (2 charges)")
                except Exception as e:  # noqa: BLE001
                    lines.append(f"  error splitting {plan.order.vendor} (tip-split): {e}")
            lines.append("done. `list Uncategorized` to categorize items, "
                         "`summary` to refresh, `undo` to revert.")
    else:
        lines.append("")
        msg = f"dry run - no splits written. {len(ready_plans)} ready"
        if confirm_plans:
            msg += f", {len(confirm_plans)} need confirm"
        lines.append(msg + ". run `orders go` to apply.")
    return lines


def _cmd_undo(_args) -> list[str]:
    return ["reverted last change." if ts.undo() else "nothing to undo."]


def _cmd_plaid(args) -> list[str]:
    """Plaid diagnostics. This is the only Plaid diagnostic surface (no GUI panel).

    Subcommands:
      plaid | plaid status        config, environment, connected items
      plaid items                 list connected banks with per-item token/cursor state
      plaid balances [slug]       current account balances (all items, or one slug)
      plaid link                  mint a link_token to verify the auth path works
    """
    sub = args[0].lower() if args else "status"

    if sub == "status":
        lines = [
            f"configured: {credentials_available()}",
            f"environment: {get_plaid_env()}",
        ]
        items = store.list_items()
        lines.append(f"connected banks: {', '.join(i['name'] for i in items) or '(none)'}")
        return lines

    if sub == "items":
        items = store.list_items()
        if not items:
            return ["(no connected banks)"]
        lines = [f"{len(items)} item(s):"]
        for it in items:
            slug = it["slug"]
            has_token = store.get_access_token(slug) is not None
            cursor = store.get_cursor(slug)
            cursor_state = "fresh (no cursor)" if not cursor else "synced"
            lines.append(f"  {slug}  ({it['name']})  token={'yes' if has_token else 'MISSING'}  {cursor_state}")
        return lines

    if sub == "balances":
        if not credentials_available():
            return ["plaid not configured (PLAID_CLIENT_ID/SECRET missing)."]
        try:
            client = build_client()
        except PlaidConfigError as e:
            return [f"error: {e}"]
        from plaid.model.accounts_balance_get_request import AccountsBalanceGetRequest

        items = store.list_items()
        if len(args) >= 2:
            wanted = args[1].lower()
            items = [i for i in items if i["slug"] == wanted]
            if not items:
                return [f"no connected bank '{args[1]}'."]
        if not items:
            return ["(no connected banks)"]

        lines = []
        for it in items:
            slug = it["slug"]
            token = store.get_access_token(slug)
            if not token:
                lines.append(f"{slug}: no token, skipped")
                continue
            try:
                resp = client.accounts_balance_get(AccountsBalanceGetRequest(access_token=token))
            except Exception as e:
                lines.append(f"{slug}: balance error: {e}")
                continue
            lines.append(f"{slug} ({it['name']}):")
            for a in resp["accounts"]:
                bal = a["balances"]
                cur = bal["current"]
                sub_t = str(a["subtype"]) if a.get("subtype") else str(a["type"])
                cur_str = _fmt(cur) if cur is not None else "n/a"
                lines.append(f"  {a['name'][:30]:30} [{sub_t}]  {cur_str:>14}")
        return lines

    if sub == "link":
        if not credentials_available():
            return ["plaid not configured (PLAID_CLIENT_ID/SECRET missing)."]
        try:
            client = build_client()
        except PlaidConfigError as e:
            return [f"error: {e}"]
        from plaid.model.country_code import CountryCode
        from plaid.model.link_token_create_request import LinkTokenCreateRequest
        from plaid.model.link_token_create_request_user import LinkTokenCreateRequestUser
        from plaid.model.products import Products
        try:
            resp = client.link_token_create(LinkTokenCreateRequest(
                user=LinkTokenCreateRequestUser(client_user_id="mortgage-dashboard-user"),
                client_name="Mortgage Dashboard",
                products=[Products("transactions")],
                country_codes=[CountryCode("US")],
                language="en",
            ))
            token = resp["link_token"]
            return [
                f"link_token_create OK (env={get_plaid_env()}, products=[transactions])",
                f"token length: {len(token)} (auth path reachable)",
            ]
        except Exception as e:
            return [f"link_token_create FAILED (env={get_plaid_env()}): {e}"]

    return ["usage: plaid [status | items | balances [slug] | link]"]


# --- budget vs actual (month-by-month ascii report) ---------------------------

def _budget_targets() -> tuple[dict[str, float], str] | tuple[None, None]:
    """Monthly budget target per BUDGET_CATEGORY, from the active profile.

    Mirrors the frontend's profile->category mapping (BudgetVsActual.tsx) so the
    console and the web view agree. Returns (targets, address) or (None, None) if
    no profile is saved.
    """
    import profiles_store as ps
    from calculations import calculate
    from models import CalculateRequest

    profs = ps.list_profiles()
    if not profs:
        return None, None
    prof = ps.load_profile(profs[0]["id"])  # most-recently-updated
    if not prof:
        return None, None
    resp = calculate(CalculateRequest(**prof["data"]))
    targets = {
        "Mortgage": resp.planned_mortgage_outflow_monthly,
        "Household": resp.household_monthly,
        "Utilities": resp.utilities_monthly,
        "Vehicle": resp.vehicle_monthly,
        "ChildCare": resp.child_care_monthly,
        "PetCare": resp.pet_care_monthly,
        "Discretionary": resp.discretionary_total_monthly,
    }
    return targets, prof["address"]


def _bar(actual: float, budget: float, width: int = 14) -> str:
    """A tiny ascii usage bar showing actual as a fraction of budget. Over-budget
    fills completely and is flagged with '!'."""
    if budget <= 0:
        return " " * width
    frac = actual / budget
    filled = min(width, int(round(frac * width)))
    over = frac > 1.0
    return "[" + ("#" * filled).ljust(width) + "]" + ("!" if over else "")


def _month_actuals() -> dict[str, dict]:
    """month-key -> {'categories': {...7...}, 'unbudgeted_outflow': x} from the
    live transaction store (recomputed here so it's always current, not stale)."""
    txns = ts.load_transactions()
    by_month = defaultdict(lambda: defaultdict(float))
    unbud = defaultdict(float)
    for t in txns:
        mk = f"{int(t['year']):04d}-{int(t['month']):02d}"
        for c, amt in _split_lines(t):
            if c in BUDGET_CATEGORIES:
                by_month[mk][c] += amt
            elif c in UNBUDGETED:
                unbud[mk] += amt
    return {mk: {"categories": {c: round(by_month[mk].get(c, 0.0), 2) for c in BUDGET_CATEGORIES},
                 "unbudgeted_outflow": round(unbud.get(mk, 0.0), 2)}
            for mk in sorted(set(by_month) | set(unbud))}


def _split_lines(t: dict):
    """(category, amount) lines a txn contributes - distributing split children.
    Mirrors actuals._category_amounts so the report matches the exported json."""
    if t.get("category") == "Split" and t.get("split_children"):
        for ch in t["split_children"]:
            yield ch.get("category"), float(ch.get("amount", 0.0))
    else:
        yield t.get("category"), float(t.get("amount", 0.0))


def _month_data_span() -> dict[str, tuple[str, str]]:
    """month-key -> (earliest ISO date, latest ISO date) of transactions in it.

    Used to flag a *partial* month: if the data starts well after the 1st (the
    bank sync history window began mid-month) the month is incomplete, so a big
    "under budget" is an artifact of missing days, not real underspend."""
    span: dict[str, list[str]] = {}
    for t in ts.load_transactions():
        d = t.get("date")
        if not d:
            continue
        mk = f"{int(t['year']):04d}-{int(t['month']):02d}"
        lo_hi = span.setdefault(mk, [d, d])
        if d < lo_hi[0]:
            lo_hi[0] = d
        if d > lo_hi[1]:
            lo_hi[1] = d
    return {mk: (lo, hi) for mk, (lo, hi) in span.items()}


def _partial_note(mk: str, span: dict[str, tuple[str, str]]) -> str:
    """A ' (partial ...)' suffix when a month's data doesn't cover the full month.

    Two cases:
    - Data STARTS after the 3rd: the bank sync history window began mid-month, so
      the early days are missing (e.g. June starts 2026-06-18).
    - The month is the LATEST/in-progress one: it's still accruing, so its total
      is naturally short of a full month.

    Note we compare on the transaction's own month (mk = its authorized_date
    bucket). The earliest date is taken from rows bucketed to this month; a row
    whose posted date spilled into the next calendar month does not make an
    otherwise-complete historical month look "in progress" - only the newest
    month in the data is treated as in-progress."""
    lohi = span.get(mk)
    if not lohi:
        return ""
    lo, _hi = lohi
    # Earliest in-month day: only count dates that actually fall in this month
    # (a posted date can spill into the next month while the bucket stays here).
    start_day = int(lo[8:10]) if lo[:7] == mk else 1
    if start_day > 3:
        return f"  (partial - data from {lo})"
    # In-progress: only the most recent month present in the data.
    if mk == max(span):
        return "  (in progress - current month, still accruing)"
    return ""


def _cmd_budget(args) -> list[str]:
    """Budget vs Actual, month by month, as ascii tables.

    Usage:
      budget                     one row per month: total actual vs monthly budget
      budget <YYYY-MM>           per-category breakdown for that month
      budget year [YYYY]         per-category YTD totals vs (months x monthly budget)
    """
    targets, address = _budget_targets()
    if targets is None:
        return ["no saved profile - the budget targets come from a saved profile.",
                "save one in the dashboard first, then re-run `budget`."]
    monthly_total = sum(targets.values())
    months = _month_actuals()
    if not months:
        return ["no categorized spending yet. run `sync` then categorize, or `summary`."]

    txns = ts.load_transactions()
    uncat = sum(1 for t in txns if t["category"] == "Uncategorized")

    # budget year [YYYY] -> per-category YTD table
    if args and args[0].lower() in ("year", "ytd"):
        yr = args[1] if len(args) > 1 else max(mk[:4] for mk in months)
        ym = {mk: v for mk, v in months.items() if mk.startswith(yr)}
        if not ym:
            return [f"no actuals for {yr}."]
        n = len(ym)
        agg = {c: round(sum(v["categories"][c] for v in ym.values()), 2) for c in BUDGET_CATEGORIES}
        return _category_table(f"YTD {yr}  ({n} month{'s' if n != 1 else ''} of data)  {address}",
                               agg, {c: targets[c] * n for c in BUDGET_CATEGORIES}, uncat)

    # budget <YYYY-MM> -> per-category table for one month
    if args and len(args[0]) == 7 and args[0][4] == "-":
        mk = args[0]
        if mk not in months:
            return [f"no actuals for {mk}. available: {', '.join(months)}"]
        partial = _partial_note(mk, _month_data_span())
        return _category_table(f"{mk}  {address}{partial}", months[mk]["categories"], targets,
                               uncat, unbudgeted=months[mk]["unbudgeted_outflow"])

    # default: month-by-month totals
    span = _month_data_span()
    lines = [f"Budget vs Actual - monthly  ({address})",
             f"monthly budget target: {_fmt(monthly_total)}", ""]
    hdr = f"  {'month':7}  {'actual':>12}  {'budget':>12}  {'variance':>13}  usage"
    lines.append(hdr)
    lines.append("  " + "-" * (len(hdr) - 2))
    any_partial = False
    for mk, v in months.items():
        act = round(sum(v["categories"].values()), 2)
        var = act - monthly_total
        flag = "over" if var > 0 else "under"
        partial = _partial_note(mk, span)
        if partial:
            any_partial = True
        lines.append(f"  {mk:7}  {_fmt(act):>12}  {_fmt(monthly_total):>12}  "
                     f"{('+' if var > 0 else '')}{_fmt(var):>12} {flag:>5}  {_bar(act, monthly_total)}{partial}")
    lines.append("")
    lines.append(f"  tip: `budget {next(iter(months))}` for a category breakdown; "
                 "`budget year` for YTD.")
    if any_partial:
        lines.append("  note: a partial/in-progress month covers only some days, so its "
                     "'under budget' is expected (incomplete data), not real underspend.")
    if uncat:
        lines.append(f"  note: {uncat} transaction(s) still Uncategorized - not counted "
                     "in any category above.")
    repair_total = _initial_house_repair_total()
    if repair_total:
        lines.append("")
        lines.append(f"  Initial House Repair (one-time move-in repairs, excluded from "
                     f"budget above): {_fmt(repair_total)} to date")
    return lines


def _initial_house_repair_total() -> float:
    """Live running total of the Initial House Repair category (split-aware)."""
    total = 0.0
    for t in ts.load_transactions():
        for c, amt in _split_lines(t):
            if c == INITIAL_HOUSE_REPAIR:
                total += amt
    return round(total, 2)


def _category_table(title: str, actual: dict, budget: dict, uncat: int,
                    unbudgeted: float = 0.0) -> list[str]:
    """Per-category actual-vs-budget ascii table for one period."""
    lines = [title, ""]
    hdr = f"  {'category':13}  {'actual':>12}  {'budget':>12}  {'variance':>13}  usage"
    lines.append(hdr)
    lines.append("  " + "-" * (len(hdr) - 2))
    ta = tb = 0.0
    for c in BUDGET_CATEGORIES:
        a, b = actual.get(c, 0.0), budget.get(c, 0.0)
        ta += a
        tb += b
        var = a - b
        lines.append(f"  {c:13}  {_fmt(a):>12}  {_fmt(b):>12}  "
                     f"{('+' if var > 0 else '')}{_fmt(var):>12}  {_bar(a, b)}")
    lines.append("  " + "-" * (len(hdr) - 2))
    tvar = ta - tb
    lines.append(f"  {'TOTAL':13}  {_fmt(ta):>12}  {_fmt(tb):>12}  "
                 f"{('+' if tvar > 0 else '')}{_fmt(tvar):>12}  {_bar(ta, tb)}")
    if unbudgeted:
        lines.append(f"  (plus {_fmt(unbudgeted)} unbudgeted outflow - transfers, no budget line)")
    if uncat:
        lines.append(f"  note: {uncat} transaction(s) still Uncategorized - not counted above.")
    return lines


DISPATCH = {
    "help": _cmd_help, "status": _cmd_status, "sync": _cmd_sync, "list": _cmd_list,
    "categories": _cmd_categories,
    "merchants": _cmd_merchants, "cat": _cmd_cat, "set": _cmd_set, "rule": _cmd_rule,
    "label": _cmd_label,
    "summary": _cmd_summary, "budget": _cmd_budget, "undo": _cmd_undo, "plaid": _cmd_plaid,
    "import": _cmd_import, "orders": _cmd_orders,
}


@router.post("/")
def run_command(body: Command):
    raw = body.command.strip()
    if not raw:
        return {"output": []}
    _log(raw)
    try:
        parts = shlex.split(raw)
    except ValueError:
        parts = raw.split()
    cmd, args = parts[0].lower(), parts[1:]
    fn = DISPATCH.get(cmd)
    if not fn:
        return {"output": [f"unknown command '{cmd}'. type `help`."]}
    try:
        return {"output": fn(args)}
    except Exception as e:
        return {"output": [f"error: {e}"]}


# --- Statement import (GUI upload) --------------------------------------------
#
# The console `import` command works off files staged in dump/. The GUI instead
# uploads a file directly. Both share the same importer service, so behaviour
# (data-start filter, offset handling, reconciliation) is identical. Two stateless
# endpoints: /import/preview shows what a commit would do (writes nothing),
# /import/commit performs it. The upload is re-sent to commit rather than held in
# server memory, keeping the endpoints stateless.

# Cap uploads at a sane size - a year of PayPal PDFs is well under this.
_MAX_UPLOAD_BYTES = 25 * 1024 * 1024


def _preview_to_dict(preview) -> dict:
    """Serialize an ImportPreview for the frontend."""
    from importers import service

    return {
        "files": [
            {"filename": pf.filename, "reader": pf.reader,
             "count": len(pf.txns), "error": pf.error}
            for pf in preview.files
        ],
        "problems": preview.problems,
        "import_count": preview.import_count,
        "data_start": str(service.DATA_START),
        "to_import": [
            {"date": r["date"], "amount": r["amount"], "name": r["name"],
             "category": r.get("category")}
            for r in preview.to_import
        ],
        "pre_start_count": len(preview.pre_start),
        "offsets_count": len(preview.offsets),
        "reconciled": [
            {"date": m.paypal_date, "amount": m.amount, "name": m.paypal_name}
            for m in preview.reconciled
        ],
    }


async def _read_upload(upload: UploadFile) -> tuple[str, bytes]:
    data = await upload.read()
    if len(data) > _MAX_UPLOAD_BYTES:
        raise ValueError(f"upload too large ({len(data)} bytes; max {_MAX_UPLOAD_BYTES})")
    return upload.filename or "upload", data


@router.post("/import/preview")
async def import_preview(file: UploadFile = File(...)):
    """Parse an uploaded statement file/zip and return a preview (writes nothing)."""
    from importers import service

    try:
        name, data = await _read_upload(file)
        files = service.collect_files(name, data)
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    if not files:
        return {"ok": False, "error": "no importable files found in upload"}
    preview = service.preview_files(files)
    return {"ok": True, "preview": _preview_to_dict(preview)}


@router.post("/import/commit")
async def import_commit(file: UploadFile = File(...)):
    """Parse an uploaded statement file/zip and commit it to the store."""
    from importers import service

    try:
        name, data = await _read_upload(file)
        files = service.collect_files(name, data)
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    if not files:
        return {"ok": False, "error": "no importable files found in upload"}
    _log(f"import/commit {name}")
    preview = service.preview_files(files)
    summary = service.commit(preview)
    return {"ok": True, "preview": _preview_to_dict(preview), "summary": summary}


# --- Order-details split (GUI upload) -----------------------------------------
#
# Upload a retailer "Order details" PDF; the vendor reader is detected
# automatically, the order is matched to a stored transaction, and a per-item
# split is proposed. /orders/preview shows the plan (writes nothing);
# /orders/commit files the PDF into processed_document/ and applies the split.


def _order_plan_to_dict(plan) -> dict:
    """Serialize an OrderSplitPlan for the frontend."""
    o = plan.order
    return {
        "vendor": o.vendor,
        "order_no": o.order_no,
        "date": o.date.isoformat() if o.date else None,
        "total": o.total,
        "status": plan.status,
        "warnings": plan.warnings,
        "matched": None if not plan.matched_txn else {
            "transaction_id": plan.matched_txn["transaction_id"],
            "date": plan.matched_txn.get("date"),
            "amount": plan.matched_txn.get("amount"),
            "name": plan.matched_txn.get("name"),
        },
        "children": [
            {"amount": c.amount, "category": c.category, "note": c.note}
            for c in plan.children
        ],
        "candidates": [
            {"transaction_id": c["transaction_id"], "date": c.get("date"),
             "amount": c.get("amount"), "name": c.get("name")}
            for c in plan.candidates
        ],
    }


@router.post("/orders/preview")
async def orders_preview(file: UploadFile = File(...)):
    """Parse an uploaded order-details PDF and return the proposed split (no write)."""
    from importers import order_service
    from importers import orders as orders_mod

    try:
        name, data = await _read_upload(file)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    order = orders_mod.read_order(name, data)
    if order is None:
        return {"ok": False, "error": "no order reader recognized this PDF"}
    plan = order_service.plan_split(order)
    return {"ok": True, "plan": _order_plan_to_dict(plan)}


@router.post("/orders/commit")
async def orders_commit(file: UploadFile = File(...)):
    """File an uploaded order PDF into processed_document/ and apply its split."""
    from importers import order_service
    from importers import orders as orders_mod

    try:
        name, data = await _read_upload(file)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    order = orders_mod.read_order(name, data)
    if order is None:
        return {"ok": False, "error": "no order reader recognized this PDF"}
    plan = order_service.plan_split(order)
    # ready (vendor-named) and needs-confirm (amount+date match) are both
    # applicable - a GUI commit is the user's explicit confirmation. no-match /
    # ambiguous / no-total cannot be auto-applied.
    if plan.status not in ("ready", "needs-confirm"):
        return {"ok": False, "plan": _order_plan_to_dict(plan),
                "error": f"cannot apply: {plan.status}"}

    # File the raw PDF into processed_document/<slug>/ for provenance, then split.
    repo = Path(__file__).resolve().parent.parent
    tmp = repo / "dump" / f"_upload_{name}"
    try:
        tmp.write_bytes(data)
        orders_mod.process_order_file(tmp, repo / "processed_document")
    finally:
        tmp.unlink(missing_ok=True)

    _log(f"orders/commit {name}")
    order_service.apply_split(plan)
    return {"ok": True, "plan": _order_plan_to_dict(plan),
            "summary": [f"split {order.vendor} ${order.total:.2f} into {len(plan.children)} item(s)"]}
