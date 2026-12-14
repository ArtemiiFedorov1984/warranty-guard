"""Dashboard search over one owner's purchases with calculated warranty details."""

import re
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from unicodedata import normalize

from warranty import STATUS_PRIORITY, sort_by_warranty_priority


MAX_QUERY_LENGTH = 100
SEARCH_FIELDS = ("name", "brand", "model", "retailer")
SORT_OPTIONS = {
    "priority": "Warranty Priority (Default)",
    "name_asc": "Product Name — A to Z",
    "name_desc": "Product Name — Z to A",
    "purchase_date_desc": "Purchase Date — Newest First",
    "purchase_date_asc": "Purchase Date — Oldest First",
    "expiration_date_asc": "Warranty Expiration — Earliest First",
    "expiration_date_desc": "Warranty Expiration — Latest First",
}
EXACT, PARTIAL, FUZZY = range(3)


def normalized(value: str | None) -> str:
    return normalize("NFC", " ".join((value or "").split()).casefold())


def _similar(query: str, candidate: str) -> bool:
    # For 4–5 letters allow a missing/extra letter but reject a substitution.
    # From 6 letters allow a substitution, tightening again for longer words.
    if abs(len(query) - len(candidate)) > 1 or not candidate.replace(" ", "").isalpha():
        return False
    if len(query) <= 5:
        threshold = 0.88
    elif len(query) <= 7:
        threshold = 0.83
    else:
        threshold = 0.875
    matcher = SequenceMatcher(None, query, candidate, autojunk=False)
    if matcher.ratio() < threshold:
        return False

    # A high ratio can hide several edits in a long word. Allow one extra
    # or missing letter, one substitution, or one adjacent transposition.
    if len(query) != len(candidate):
        common = sum(block.size for block in matcher.get_matching_blocks())
        return common == min(len(query), len(candidate))
    changes = [i for i, letter in enumerate(query) if letter != candidate[i]]
    if len(changes) != 2:
        return len(changes) == 1
    first, last = changes
    return last == first + 1 and query[first:last + 1] == candidate[first:last + 1][::-1]


def match_tier(item: dict, query: str) -> int | None:
    """Return the best tier across all fields for a nonempty normalized query."""
    fields = [normalized(item.get(key)) for key in SEARCH_FIELDS]
    if query in fields:
        return EXACT
    if any(query in field for field in fields):
        return PARTIAL

    # Keep very short searches and model numbers literal. Compare phrases
    # with complete fields and single words with tokens in longer names.
    letters = query.replace(" ", "")
    if len(letters) < 4 or not letters.isalpha():
        return None
    for field in fields:
        if " " in query:
            if _similar(query, field):
                return FUZZY
        elif any(_similar(query, word.group()) for word in re.finditer(r"\w+", field)):
            return FUZZY
    return None


def _date_bound(value: str) -> date | None:
    """Accept only the canonical format emitted by a date control."""
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


@dataclass
class PurchaseSearch:
    q: str
    category: str
    status: str
    sort: str
    expires_from: date | None = None
    expires_to: date | None = None
    error: str | None = None

    @classmethod
    def from_args(cls, args, categories):
        sort = args.get("sort")
        start = args.get("expires_from", "")
        end = args.get("expires_to", "")
        search = cls(
            q=args.get("q", ""),
            category=args.get("category", ""),
            status=args.get("status", ""),
            sort=sort if sort in SORT_OPTIONS else "priority",
            expires_from=_date_bound(start) if start else None,
            expires_to=_date_bound(end) if end else None,
        )

        if len(search.q) > MAX_QUERY_LENGTH:
            search.error = f"Use at most {MAX_QUERY_LENGTH} characters for your search."
        elif search.category and search.category not in categories:
            search.error = "Select a supported category."
        elif search.status and search.status not in STATUS_PRIORITY:
            search.error = "Select a supported warranty status."
        elif (start and not search.expires_from) or (end and not search.expires_to):
            search.error = "Enter valid expiration dates in YYYY-MM-DD format."
        elif search.expires_from and search.expires_to and search.expires_from > search.expires_to:
            search.error = "The expiration start date must be on or before the end date."
        return search

    def includes(self, item: dict) -> bool:
        if self.category and item["category"] != self.category:
            return False
        if self.status and item["status"] != self.status:
            return False
        if not self.expires_from and not self.expires_to:
            return True
        expiration = date.fromisoformat(item["expiration_date"])
        return (not self.expires_from or expiration >= self.expires_from) and (
            not self.expires_to or expiration <= self.expires_to
        )

    def results(self, purchases: list[dict], today: date, *, suggestions=False) -> list[dict]:
        """Stable sorts retain the database's descending ID order for equal keys."""
        if self.error:
            return []
        query = normalized(self.q)
        matches = []
        tiers = {}
        for item in purchases:
            if not self.includes(item):
                continue
            if query:
                tier = match_tier(item, query)
                if tier is None:
                    continue
                tiers[item["id"]] = tier
            matches.append(item)

        if suggestions or self.sort == "priority":
            matches = sort_by_warranty_priority(matches, today)
            if query:
                matches.sort(key=lambda item: tiers[item["id"]])
        else:
            field, direction = self.sort.rsplit("_", 1)
            convert = normalized if field == "name" else date.fromisoformat
            matches.sort(key=lambda item: convert(item[field]), reverse=direction == "desc")
        return matches
