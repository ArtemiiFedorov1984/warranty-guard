"""Tests for remaining warranty days and status priority (SCRUM-22)."""

from datetime import date, timedelta

import pytest

from warranty import get_days_remaining, get_warranty_status, sort_by_warranty_priority

TODAY = date(2026, 12, 12)


@pytest.mark.parametrize(
    "offset, status",
    [
        (31, "Active"),
        (30, "Expiring Soon"),
        (1, "Expiring Soon"),
        (0, "Expiring Soon"),
        (-1, "Expired"),
    ],
)
def test_days_remaining_and_status_boundaries(offset, status):
    expiration = TODAY + timedelta(days=offset)
    assert get_days_remaining(expiration, TODAY) == offset
    assert get_warranty_status(expiration, TODAY) == status


def test_days_remaining_accepts_iso_string():
    assert get_days_remaining("2026-12-15", TODAY) == 3


def test_status_changes_with_current_date():
    expiration = "2027-01-20"
    assert get_warranty_status(expiration, date(2026, 12, 12)) == "Active"
    assert get_warranty_status(expiration, date(2026, 12, 25)) == "Expiring Soon"
    assert get_warranty_status(expiration, date(2027, 1, 21)) == "Expired"


def test_sort_groups_and_orders_by_earliest_expiration():
    def purchase(name, offset):
        return {"name": name, "expiration_date": (TODAY + timedelta(days=offset)).isoformat()}

    items = [
        purchase("expired-old", -10),
        purchase("active-far", 200),
        purchase("soon-late", 25),
        purchase("active-near", 40),
        purchase("soon-early", 5),
        purchase("expired-recent", -1),
    ]
    ordered = [i["name"] for i in sort_by_warranty_priority(items, TODAY)]
    assert ordered == [
        "soon-early", "soon-late", "active-near", "active-far",
        "expired-old", "expired-recent",
    ]


def test_sort_boundary_days_land_in_correct_groups():
    def purchase(name, offset):
        return {"name": name, "expiration_date": (TODAY + timedelta(days=offset)).isoformat()}

    items = [purchase("day31", 31), purchase("day0", 0), purchase("dayminus1", -1), purchase("day30", 30)]
    ordered = [i["name"] for i in sort_by_warranty_priority(items, TODAY)]
    assert ordered == ["day0", "day30", "day31", "dayminus1"]
