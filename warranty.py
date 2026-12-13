
"""Warranty date and status calculations."""

import calendar
from datetime import date


def calculate_expiration_date(purchase_date: str | date, warranty_months: int) -> date:
    """Add calendar months to a purchase date, clamping to the month's last day.

    For example, a one-month warranty purchased on January 31 expires on
    February 28 (or February 29 in a leap year).
    """
    if isinstance(purchase_date, str):
        purchase_date = date.fromisoformat(purchase_date)
    if not isinstance(purchase_date, date):
        raise TypeError("purchase_date must be an ISO date string or date")
    if isinstance(warranty_months, bool) or not isinstance(warranty_months, int):
        raise TypeError("warranty_months must be an integer")
    if warranty_months <= 0:
        raise ValueError("warranty_months must be positive")

    month_index = purchase_date.month - 1 + warranty_months
    year = purchase_date.year + month_index // 12
    month = month_index % 12 + 1
    day = min(purchase_date.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def get_days_remaining(expiration_date: str | date, today: date | None = None) -> int:
    """Days until expiration (0 = expires today, negative = already expired)."""
    if isinstance(expiration_date, str):
        expiration_date = date.fromisoformat(expiration_date)

    if today is None:
        today = date.today()

    return (expiration_date - today).days


def get_warranty_coverage_percent(
    purchase_date: date, expiration_date: date, days_remaining: int
) -> float:
    """Share of the original calendar interval left, using the displayed day count."""
    duration = (expiration_date - purchase_date).days
    if duration <= 0:
        return 0
    return min(100, max(0, 100 * days_remaining / duration))


def get_warranty_status(expiration_date: str | date, today: date | None = None) -> str:
    """Return Active, Expiring Soon, or Expired."""
    days_remaining = get_days_remaining(expiration_date, today)

    if days_remaining < 0:
        return "Expired"

    if days_remaining <= 30:
        return "Expiring Soon"

    return "Active"


STATUS_PRIORITY = {"Expiring Soon": 0, "Active": 1, "Expired": 2}


def sort_by_warranty_priority(purchases, today=None, expiration_key="expiration_date"):
    """Order purchases: Expiring Soon, then Active, then Expired.

    Within each group the earliest expiration date comes first (SCRUM-22).
    """
    if today is None:
        today = date.today()

    def sort_key(purchase):
        expiration = purchase[expiration_key]
        if isinstance(expiration, str):
            expiration = date.fromisoformat(expiration)
        return (STATUS_PRIORITY[get_warranty_status(expiration, today)], expiration)

    return sorted(purchases, key=sort_key)
