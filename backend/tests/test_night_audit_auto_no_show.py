"""Opt-in automatic no-show and early close for the night audit."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from core.night_audit_hardened import auto_no_show_covers, early_close_allowed
from domains.pms.night_audit.schemas import NightAuditScheduleRequest

IST = ZoneInfo("Europe/Istanbul")


@pytest.mark.parametrize(
    ("status", "scope", "expected"),
    [
        ("confirmed", "off", False),
        ("guaranteed", "off", False),
        ("confirmed", None, False),
        ("confirmed", "non_guaranteed", True),
        ("guaranteed", "non_guaranteed", False),
        ("confirmed", "all", True),
        ("guaranteed", "all", True),
        ("confirmed", "unknown", False),
    ],
)
def test_auto_no_show_scope(status, scope, expected):
    assert auto_no_show_covers({"status": status}, scope) is expected


def test_early_close_needs_setting_and_time():
    now = datetime(2026, 12, 28, 23, 30, tzinfo=IST)
    assert early_close_allowed("2026-12-28", now, None) is False
    assert early_close_allowed("2026-12-28", now, "23:00") is True
    assert early_close_allowed("2026-12-28", now, "23:45") is False


def test_early_close_never_for_future_or_bad_values():
    now = datetime(2026, 12, 28, 23, 30, tzinfo=IST)
    assert early_close_allowed("2026-12-29", now, "18:00") is False
    assert early_close_allowed("2026-12-28", now, "12:00") is False
    assert early_close_allowed("2026-12-28", now, "aa:bb") is False


def test_schedule_request_validates_new_fields():
    req = NightAuditScheduleRequest(auto_no_show="non_guaranteed", early_close_from="23:00")
    assert req.auto_no_show == "non_guaranteed"
    assert NightAuditScheduleRequest().auto_no_show == "off"
    assert NightAuditScheduleRequest().early_close_from is None
    with pytest.raises(ValueError):
        NightAuditScheduleRequest(auto_no_show="everyone")
    with pytest.raises(ValueError):
        NightAuditScheduleRequest(early_close_from="14:00")
