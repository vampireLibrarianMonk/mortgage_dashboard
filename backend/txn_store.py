"""Encrypted transaction + merchant-rule store for the categorization console.

Holds raw transactions (id, date, year, month, name/merchant, amount, category)
and a user-owned merchant-rule map (pattern -> category). Everything is stored as
an AES-encrypted (Fernet) JSON blob on disk; the key lives in Windows Credential
Manager. This is a single-user, local tool, so the app backend reads/writes this
store directly (that is how the console does CRUD on transactions).

Categorization is entirely user-driven: rules are created by the user's console
commands. There is NO automatic/LLM categorization.
"""
from __future__ import annotations

import json
from pathlib import Path

from cryptography.fernet import Fernet

import credential_store as cred

DATA_DIR = Path(__file__).resolve().parent / "txn_data"
TXN_PATH = DATA_DIR / "transactions.json.enc"
RULES_PATH = DATA_DIR / "merchant_rules.json.enc"
KEY_TARGET = "mortgage_dashboard_txn_key"

# Categories the console/app understands. "Uncategorized" is the default state.
CATEGORIES = [
    "Mortgage", "Household", "Utilities", "Vehicle", "ChildCare",
    "PetCare", "Discretionary",
    # "Medical" (doctors, pharmacy, labs, clinics), "Skill Improvement"
    # (work/dev tools, courses), "Security" (home security/monitoring),
    # "Insurance" (home/auto/property), "Legal" (attorneys, background checks),
    # "Home Improvement" (contractor/renovation work, HVAC), "College Savings"
    # (529 contributions) and "Investments" (brokerage contributions) are
    # user-defined categories.
    "Medical", "Skill Improvement", "Security", "Insurance", "Legal",
    "Home Improvement", "College Savings", "Investments",
    # "Travel" holds work-event travel (e.g. Uber to a work event) that the
    # employer did not reimburse. Tracked outside the 7 budget categories.
    "Travel",
    # "Gifts" holds money received as gifts from family (e.g. transfers in from a
    # relative's account outside our own USAA/NFCU accounts). Not income and not
    # budget spend; tracked on its own.
    "Gifts",
    # ATM cash activity, tracked as three separate lines so each is traceable:
    # withdrawals (cash out), fees (surcharges), rebates (fee refunds).
    "ATM Withdrawals", "ATM Fees", "ATM Rebates",
    # "Other Home Costs" holds annual/one-off home expenses (contractor jobs,
    # appliances). Reimbursements (negative amounts) filed here net the cost down.
    "Other Home Costs",
    # "Initial House Repair" holds the one-time move-in repairs made right after
    # buying the house (roof, HVAC, plumbing, electrical, fireplace, etc.). These
    # are NOT recurring budget spend, so they are excluded from budget-vs-actual
    # reconciliation and instead tracked with their own running grand total +
    # per-line-item detail (a capital-improvement / cost-basis ledger that grows
    # as older emails, checks, and bank records are backfilled).
    "Initial House Repair",
    # "Split" marks a transaction that has been itemized into per-item children
    # (see split_transaction). The parent is a container only: its own amount is
    # excluded from actuals and the children carry the real categories/amounts.
    "Split",
    # "Rewards" is a funding/income stream: redeemed credit-card reward points.
    # On a points-funded split it appears as a negative child (points paid for
    # part of the consumed value); it can also tag a standalone rewards-redemption
    # deposit (e.g. NFCU/USAA cash-back credited to an account).
    "Rewards",
    "Income", "Transfer", "Ignore",
    # "Review" parks transactions the user wants to revisit (unclear/worrying
    # items) so they stay visible instead of being filed into a budget bucket.
    # "Reference" keeps zero-dollar / informational entries (e.g. $0 autopay
    # confirmations) on record without affecting any totals.
    "Review", "Reference", "Uncategorized",
]


def _key() -> bytes:
    existing = cred.get_secret(KEY_TARGET)
    if existing:
        return existing.encode("ascii")
    key = Fernet.generate_key()
    cred.set_secret(KEY_TARGET, key.decode("ascii"))
    return key


def _fernet() -> Fernet:
    return Fernet(_key())


def _read_enc(path: Path, default):
    if not path.exists():
        return default
    raw = _fernet().decrypt(path.read_bytes())
    return json.loads(raw.decode("utf-8"))


def _write_enc(path: Path, obj) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    data = json.dumps(obj).encode("utf-8")
    path.write_bytes(_fernet().encrypt(data))


# --- Transactions -------------------------------------------------------------

def load_transactions() -> list[dict]:
    return _read_enc(TXN_PATH, [])


# Every Initial House Repair row belongs to a property. Rows created without a
# profile (set_category, rule categorization on import, splits) default to a
# fixed default profile so they never fall into an invisible "unassigned"
# bucket; set_property can still re-point a row to another profile.
DEFAULT_REPAIR_PROFILE = "d316132a"
def _is_repair_row(t: dict) -> bool:
    if t.get("category") == "Initial House Repair":
        return True
    return t.get("category") == "Split" and any(
        c.get("category") == "Initial House Repair" for c in t.get("split_children", [])
    )
def save_transactions(txns: list[dict]) -> None:
    for t in txns:
        if not t.get("profile_id") and _is_repair_row(t):
            t["profile_id"] = DEFAULT_REPAIR_PROFILE
    _write_enc(TXN_PATH, txns)


def set_category(match_text: str, category: str, amount: float | None = None,
                 account_mask: str | None = None) -> int:
    """Set the category on specific matching transactions WITHOUT creating a rule.

    For one-off categorizations that should not auto-apply to future syncs (e.g. a
    generic "Transfer to Checking" that happens to be a one-time bill). Matches by
    case-insensitive substring on name/merchant, optionally narrowed by exact
    amount and/or account. Returns the count updated.
    """
    match_text = match_text.strip().lower()
    txns = load_transactions()
    n = 0
    for t in txns:
        text = f"{t.get('name','')} {t.get('merchant','')}".lower()
        if match_text not in text:
            continue
        if amount is not None and abs(t["amount"] - amount) >= 0.005:
            continue
        if account_mask and t.get("account_mask") != account_mask:
            continue
        t["category"] = category
        n += 1
    save_transactions(txns)
    return n


def set_label(match_text: str, label: str, amount: float | None = None,
              account_mask: str | None = None) -> int:
    """Attach a custom label (a human note) to matching transactions.

    Matches by case-insensitive substring against name/merchant, optionally
    narrowed to an exact amount and/or account. An empty label removes any
    existing label. Labels are informational only; they do not affect
    categorization or budget totals. Returns the count labeled.
    """
    match_text = match_text.strip().lower()
    txns = load_transactions()
    n = 0
    for t in txns:
        text = f"{t.get('name','')} {t.get('merchant','')}".lower()
        if match_text not in text:
            continue
        if amount is not None and abs(t["amount"] - amount) >= 0.005:
            continue
        if account_mask and t.get("account_mask") != account_mask:
            continue
        if label:
            t["label"] = label
        else:
            t.pop("label", None)
        n += 1
    save_transactions(txns)
    return n


def set_property(match_text: str, profile_id: str | None, amount: float | None = None,
                 account_mask: str | None = None, category: str | None = None) -> int:
    """Attach a property/profile tag (`profile_id`) to matching transactions.

    This binds a transaction to a specific saved profile (property), so a
    per-property ledger (e.g. Initial House Repair) can show each property's own
    items. Matches by case-insensitive substring on name/merchant, optionally
    narrowed by exact amount, account, and/or an exact category (handy to scope a
    bulk tag to just the repair rows). A falsy `profile_id` clears the tag.
    Returns the count tagged. profile_id is the stable 8-char id from
    profiles_store (not the mutable address)."""
    match_text = (match_text or "").strip().lower()
    txns = load_transactions()
    n = 0
    for t in txns:
        text = f"{t.get('name','')} {t.get('merchant','')}".lower()
        if match_text and match_text not in text:
            continue
        if amount is not None and abs(t["amount"] - amount) >= 0.005:
            continue
        if account_mask and t.get("account_mask") != account_mask:
            continue
        if category is not None and t.get("category") != category:
            continue
        if profile_id:
            t["profile_id"] = profile_id
        else:
            t.pop("profile_id", None)
        n += 1
    save_transactions(txns)
    return n


def repairs_by_profile() -> dict[str | None, list[dict]]:
    """Group Initial House Repair transactions by their profile_id (None =
    untagged/legacy). Convenience for inspection; the actuals export does the
    authoritative aggregation."""
    out: dict[str | None, list[dict]] = {}
    for t in load_transactions():
        if t.get("category") != "Initial House Repair":
            continue
        out.setdefault(t.get("profile_id"), []).append(t)
    return out


# Metadata fields that may be backfilled onto already-known transactions on
# re-sync (they were not captured by earlier versions of the sync). The user's
# category is never touched here. profile_id is intentionally NOT backfilled from
# incoming sync rows (which never carry it) so a manual property tag is preserved.
_BACKFILL_FIELDS = ("bank", "account_id", "account_mask", "merchant", "authorized_date")


def upsert_transactions(new_txns: list[dict]) -> tuple[int, int]:
    """Merge new transactions by transaction_id. Returns (added, skipped).

    Applies existing merchant rules to newly added transactions so known merchants
    are auto-categorized on arrival; unknown ones stay Uncategorized.

    For transactions already known, this backfills newly captured metadata (bank,
    account_id, account_mask, authorized_date) when it is missing, without
    disturbing the user's chosen category. When authorized_date is backfilled, the
    year/month bucket is recomputed from it (swipe date) so monthly actuals reflect
    when spending happened, not when it posted. This lets a re-sync enrich and
    re-bucket older rows in place.
    """
    existing = load_transactions()
    by_id = {t["transaction_id"]: t for t in existing}
    rules = load_rules()
    added = skipped = 0
    for t in new_txns:
        tid = t["transaction_id"]

        # A posted transaction that supersedes a pending one carries the pending
        # row's id in `pending_transaction_id`. transactions_get returns both the
        # pending and the posted copy of a charge as separate rows; without this,
        # the pending row (bare merchant name, no reference code, authorized==posted
        # date) would persist forever alongside the posted row - a phantom duplicate
        # that double-counts. Drop the superseded pending row now, preserving any
        # category/split the user had applied to it by carrying it to the posted row.
        superseded = t.get("pending_transaction_id")
        if superseded and superseded in by_id:
            stale = by_id.pop(superseded)
            _carry_user_edits(stale, t)

        # Never store a still-pending transaction. Its posted copy will arrive on a
        # later sync with the permanent id + real merchant name; storing the pending
        # copy only creates a duplicate to reconcile away.
        if t.get("pending"):
            skipped += 1
            continue

        if tid in by_id:
            cur = by_id[tid]
            for f in _BACKFILL_FIELDS:
                if not cur.get(f) and t.get(f):
                    cur[f] = t[f]
            # Re-bucket to the incoming sync's authoritative year/month (derived
            # from authorized_date when available). Category is left untouched.
            if t.get("year") and t.get("month"):
                cur["year"], cur["month"] = t["year"], t["month"]
            skipped += 1
            continue
        t.setdefault("category", _match_rule(t, rules) or "Uncategorized")
        by_id[tid] = t
        added += 1
    save_transactions(list(by_id.values()))
    return added, skipped


def _carry_user_edits(stale: dict, posted: dict) -> None:
    """When a posted transaction supersedes a stored pending row, carry the user's
    manual work (category, label, and any split) from the pending row onto the
    posted one - unless the posted row already carries its own. Amounts match (same
    charge), so a split's children still reconcile. Prevents losing categorization
    when a charge the user already filed while pending finally posts."""
    if stale.get("category") and stale["category"] != "Uncategorized" \
            and posted.get("category", "Uncategorized") == "Uncategorized":
        posted["category"] = stale["category"]
        if stale.get("split_children"):
            posted["split_children"] = stale["split_children"]
        if stale.get("split_order_no"):
            posted["split_order_no"] = stale["split_order_no"]
    if stale.get("label") and not posted.get("label"):
        posted["label"] = stale["label"]


# --- Merchant rules -----------------------------------------------------------

def load_rules() -> list[dict]:
    """Each rule: {pattern, category, account_mask?}.

    pattern       lowercase substring matched against "name merchant".
    category      target category.
    account_mask  optional last-4 of an account; when set, the rule only applies
                  to transactions on that account (e.g. scope "usaa funds transfer"
                  to account 0000 so it never touches other USAA checking accounts).
    """
    return _read_enc(RULES_PATH, [])


def save_rules(rules: list[dict]) -> None:
    _write_enc(RULES_PATH, rules)


def _rule_matches(rule: dict, txn: dict) -> bool:
    text = f"{txn.get('name','')} {txn.get('merchant','')}".lower()
    if rule["pattern"] not in text:
        return False
    mask = rule.get("account_mask")
    if mask and txn.get("account_mask") != mask:
        return False
    return True


def _rule_specificity(rule: dict) -> int:
    """Higher = more specific. Account-scoped rules outrank text-only ones, and
    longer patterns outrank shorter ones."""
    score = len(rule["pattern"])
    if rule.get("account_mask"):
        score += 1000  # an account-scoped rule always wins over a text-only one
    return score


def _rule_key(rule: dict) -> tuple:
    """Identity of a rule for dedupe/removal: (pattern, account_mask)."""
    return (rule["pattern"], rule.get("account_mask") or None)


def _match_rule(txn: dict, rules: list[dict]) -> str | None:
    """Return the category of the most specific rule matching this transaction.

    When more than one rule matches (e.g. "costco" and "costco gas", or a
    text-only rule and an account-scoped one), the most specific wins:
    account-scoped beats text-only, then longer pattern beats shorter.
    """
    best_cat = None
    best_score = -1
    for r in rules:
        if _rule_matches(r, txn):
            score = _rule_specificity(r)
            if score > best_score:
                best_cat = r["category"]
                best_score = score
    return best_cat


def add_rule(pattern: str, category: str, account_mask: str | None = None) -> int:
    """Add/replace a rule, then re-resolve every transaction.

    An optional account_mask scopes the rule to a single account (last-4). Rules
    are keyed by (pattern, account_mask), so a scoped rule and a text-only rule
    with the same pattern can coexist. Returns the number of transactions this
    rule now owns (it is the most specific match for them).
    """
    pattern = pattern.strip().lower()
    mask = account_mask.strip() if account_mask else None
    new_rule = {"pattern": pattern, "category": category}
    if mask:
        new_rule["account_mask"] = mask

    rules = load_rules()
    rules = [r for r in rules if _rule_key(r) != _rule_key(new_rule)]  # replace if exists
    rules.append(new_rule)
    save_rules(rules)

    txns = load_transactions()
    n = 0
    for t in txns:
        # Never let a merchant rule overwrite a Split parent. A split has been
        # itemized into children that carry the real categories; the parent is a
        # container tagged "Split". Re-resolving it to a merchant category would
        # both lose the split and double-count (parent + children) in actuals.
        if t.get("category") == SPLIT_CATEGORY or t.get("split_children"):
            continue
        matched = _match_rule(t, rules)
        if matched is not None:
            t["category"] = matched
            # Count the txns this specific new rule directly owns (it is the winner).
            if _rule_matches(new_rule, t) and matched == category:
                # Confirm no other rule outranks it for this txn.
                if _rule_specificity(new_rule) == max(
                    _rule_specificity(r) for r in rules if _rule_matches(r, t)
                ):
                    n += 1
    save_transactions(txns)
    return n


def remove_rule(pattern: str) -> bool:
    """Remove every rule with this pattern (scoped or not) and re-resolve.

    After removal, transactions that were owned by the removed rule are
    re-categorized from the remaining rules. If nothing else matches, they fall
    back to Uncategorized so a removed rule never leaves a stale category behind.
    """
    pattern = pattern.strip().lower()
    rules = load_rules()
    new = [r for r in rules if r["pattern"] != pattern]
    if len(new) == len(rules):
        return False
    save_rules(new)

    # Re-resolve any transaction that no longer has a matching rule.
    txns = load_transactions()
    for t in txns:
        # Split parents are containers - never re-resolve or reset them (see add_rule).
        if t.get("category") == SPLIT_CATEGORY or t.get("split_children"):
            continue
        matched = _match_rule(t, new)
        if matched is not None:
            t["category"] = matched
        elif t["category"] != "Uncategorized":
            # Only reset rows that a rule had set; leave nothing stale. We cannot
            # perfectly tell rule-set vs hand-set categories apart, but since all
            # categorization here is rule-driven, falling back is correct.
            text = f"{t.get('name','')} {t.get('merchant','')}".lower()
            if pattern in text:
                t["category"] = "Uncategorized"
    save_transactions(txns)
    return True


# --- Undo support -------------------------------------------------------------
# A small bounded snapshot stack of (transactions, rules) taken before each
# mutating command, so the console `undo` can revert the last change.

_UNDO_STACK: list[tuple[list[dict], list[dict]]] = []
_UNDO_MAX = 20


def snapshot() -> None:
    _UNDO_STACK.append((load_transactions(), load_rules()))
    if len(_UNDO_STACK) > _UNDO_MAX:
        _UNDO_STACK.pop(0)


def undo() -> bool:
    if not _UNDO_STACK:
        return False
    txns, rules = _UNDO_STACK.pop()
    save_transactions(txns)
    save_rules(rules)
    return True


# --- Transaction splitting ----------------------------------------------------
#
# A single payment is often a basket that crosses budget categories (a Walmart
# order with groceries + a tool + a toy). Splitting turns one transaction into a
# parent "container" plus per-item children. The parent keeps the real money
# movement and dedup identity but is categorized "Split" so its own amount is
# excluded from actuals; each child carries a slice of the amount and its own
# category, and the children sum to the parent. This mirrors how offset/transfer
# rows are kept out of budget spend, but with itemized detail underneath.

SPLIT_CATEGORY = "Split"

# How close child amounts must sum to the parent to be accepted (float cents).
_SPLIT_TOLERANCE = 0.01


def _normalize_children(children: list[dict]) -> list[dict]:
    """Validate/normalize split children. Each child: {amount, category, note?}."""
    out: list[dict] = []
    for c in children:
        if "amount" not in c or "category" not in c:
            raise ValueError("each split child needs 'amount' and 'category'")
        cat = str(c["category"]).strip()
        if cat not in CATEGORIES:
            raise ValueError(f"unknown category '{cat}' in split child")
        out.append({
            "amount": round(float(c["amount"]), 2),
            "category": cat,
            "note": str(c.get("note", "")).strip(),
        })
    return out


def split_transaction(transaction_id: str, children: list[dict],
                      order_no: str | None = None) -> dict:
    """Itemize one transaction into per-item children.

    The children's amounts must sum to the parent's amount (within a cent). On
    success the parent is marked category "Split" and gains a `split_children`
    list; its year/month/amount are untouched so it still reconciles and dedups.
    When `order_no` is given (the retailer order this split came from), it is
    stamped as `split_order_no` so the pipeline can tell an order was already
    itemized and never re-match it to a different charge. Returns the updated
    parent. Raises ValueError on a bad sum / unknown category / missing
    transaction. Caller is responsible for snapshot() (undo support).
    """
    kids = _normalize_children(children)
    if not kids:
        raise ValueError("a split needs at least one child")

    txns = load_transactions()
    by_id = {t["transaction_id"]: t for t in txns}
    parent = by_id.get(transaction_id)
    if parent is None:
        raise ValueError(f"no transaction '{transaction_id}'")

    parent_amt = round(float(parent["amount"]), 2)
    child_sum = round(sum(c["amount"] for c in kids), 2)
    if abs(child_sum - parent_amt) > _SPLIT_TOLERANCE:
        raise ValueError(
            f"split children sum to {child_sum:.2f} but transaction is {parent_amt:.2f}"
        )

    parent["category"] = SPLIT_CATEGORY
    parent["split_children"] = kids
    if order_no:
        parent["split_order_no"] = order_no
    save_transactions(txns)
    return parent


def unsplit_transaction(transaction_id: str, category: str = "Uncategorized") -> bool:
    """Remove a split, restoring the transaction to a single category.

    Returns False if the transaction is not split. Caller handles snapshot().
    """
    txns = load_transactions()
    by_id = {t["transaction_id"]: t for t in txns}
    parent = by_id.get(transaction_id)
    if parent is None or not parent.get("split_children"):
        return False
    parent.pop("split_children", None)
    # Also drop the order stamp: once un-itemized, this row no longer represents
    # that order, so the already-applied guard must not keep skipping it (a stale
    # stamp would strand the order, unable to re-match to its real charge).
    parent.pop("split_order_no", None)
    parent["category"] = category if category in CATEGORIES else "Uncategorized"
    save_transactions(txns)
    return True


def recategorize_split_children(only_uncategorized: bool = True) -> int:
    """Re-resolve split-child categories against the current merchant rules.

    Split children are categorized from their item name at split time (see
    order_service._allocate_children). When the user later adds item-name rules
    (via `cat`), previously-split children do not benefit - this applies the
    current rules to them retroactively.

    Matches each child's note (the item name) with the same rule engine used for
    top-level transactions. By default only children currently "Uncategorized" are
    touched (so a hand-set child category is never overwritten); pass
    only_uncategorized=False to re-resolve every child. A child's amount is never
    changed, so splits keep reconciling. Returns the count of children updated.
    Caller is responsible for snapshot() (undo support).
    """
    txns = load_transactions()
    rules = load_rules()
    n = 0
    for t in txns:
        if t.get("category") != SPLIT_CATEGORY or not t.get("split_children"):
            continue
        for c in t["split_children"]:
            if only_uncategorized and c.get("category") != "Uncategorized":
                continue
            pseudo = {"name": c.get("note", ""), "merchant": ""}
            matched = _match_rule(pseudo, rules)
            if matched and matched != c.get("category"):
                c["category"] = matched
                n += 1
    if n:
        save_transactions(txns)
    return n
