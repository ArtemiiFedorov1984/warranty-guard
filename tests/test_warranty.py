
"""Tests for warranty expiration and status."""

from datetime import date

import pytest

from warranty import calculate_expiration_date, get_warranty_status


def test_normal_warranty():
    result = calculate_expiration_date("2026-05-15", 24)
    assert result == date(2028, 5, 15)


def test_leap_year():
    result = calculate_expiration_date("2024-01-31", 1)
    assert result == date(2024, 2, 29)


def test_non_leap_year():
    result = calculate_expiration_date("2025-01-31", 1)
    assert result == date(2025, 2, 28)


def test_year_transition():
    result = calculate_expiration_date("2026-12-15", 2)
    assert result == date(2027, 2, 15)


def test_active_warranty():
    status = get_warranty_status(
        date(2028, 5, 15),
        today=date(2026, 12, 4)
    )
    assert status == "Active"


def test_expired_warranty():
    status = get_warranty_status(
        date(2025, 5, 15),
        today=date(2026, 12, 4)
    )
    assert status == "Expired"



def test_warranty_expiring_on_expiration_day():
    status = get_warranty_status(
        date(2026, 12, 4),
        today=date(2026, 12, 4)
    )
    assert status == "Expiring Soon"


def test_warranty_expired_next_day():
    status = get_warranty_status(
        date(2026, 12, 4),
        today=date(2026, 12, 5)
    )
    assert status == "Expired"


def test_zero_warranty_rejected():
    with pytest.raises(ValueError):
        calculate_expiration_date("2026-05-15", 0)


def test_negative_warranty_rejected():
    with pytest.raises(ValueError):
        calculate_expiration_date("2026-05-15", -12)


def test_invalid_warranty_type_rejected():
    with pytest.raises(TypeError):
        calculate_expiration_date("2026-05-15", 2.5)


def test_boolean_warranty_rejected():
    with pytest.raises(TypeError):
        calculate_expiration_date("2026-05-15", True)


def test_expiring_soon_one_day_before():
    status = get_warranty_status(
        date(2027, 1, 2),
        today=date(2027, 1, 1)
    )
    assert status == "Expiring Soon"


def test_expiring_soon_at_30_days():
    status = get_warranty_status(
        date(2026, 12, 31),
        today=date(2026, 12, 1)
    )
    assert status == "Expiring Soon"


def test_active_at_31_days():
    status = get_warranty_status(
        date(2026, 12, 31),
        today=date(2026, 11, 30)
    )
    assert status == "Active"
