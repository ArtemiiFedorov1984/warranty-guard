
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



def get_warranty_status(expiration_date: str | date, today: date | None = None) -> str:
    """Return Active, Expiring Soon, or Expired."""
    if isinstance(expiration_date, str):
        expiration_date = date.fromisoformat(expiration_date)

    if today is None:
        today = date.today()

    days_remaining = (expiration_date - today).days

    if days_remaining < 0:
        return "Expired"

    if days_remaining <= 30:
        return "Expiring Soon"

    return "Active"
