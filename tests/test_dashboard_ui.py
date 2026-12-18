"""Shared dashboard navigation and status tests."""

import pytest

from scripts.dashboard_ui import PAGES, render_navigation
from scripts.dashboard_operations import unit_property


@pytest.mark.parametrize(
    "current",
    [page[0] for page in PAGES],
)
def test_navigation_all_pages(current):
    page = render_navigation(current)

    assert page.count('aria-current="page"') == 1
    assert page.count("<a href=") == 6

    for _, _, label in PAGES:
        assert f">{label}</a>" in page


def test_navigation_preserves_history_window():
    page = render_navigation("network", hours=6)

    assert 'href="/history?hours=6"' in page
    assert 'href="/network?hours=6"' in page
    assert 'href="/incidents?hours=6"' in page


def test_navigation_rejects_invalid_window():
    with pytest.raises(ValueError, match="Unsupported"):
        render_navigation("history", hours=1000)


def test_operations_property_display():
    available = {
        "available": True,
        "properties": {
            "ActiveState": "active",
            "NextElapseUSecRealtime": "",
            "ExecMainStatus": "0",
        },
    }

    assert unit_property(
        available, "ActiveState"
    ) == "active"

    assert unit_property(
        available, "NextElapseUSecRealtime"
    ) == "Not reported"

    assert unit_property(
        available, "ExecMainStatus"
    ) == "0"

    assert unit_property(
        {"available": False, "properties": {}},
        "ActiveState",
    ) == "Unavailable"
