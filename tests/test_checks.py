import datetime as dt

from extract import check

TODAY = dt.date(2026, 12, 19)
OK_VALUES = {"amount": 1779.0, "schedule_impact_days": 0, "date": "2025-04-11", "approval_status": "pending"}


# Returns the names of the rules that failed
def failed(values, facts):
    return {p.rule for p in check(values, facts, TODAY)}


# A consistent document passes every rule
def test_consistent_document_passes():
    facts = {"contract_sum_before": "$442,120.00", "contract_sum_after": "$443,899.00",
             "contract_date": "January 6, 2025", "price_direction": "increase"}
    assert failed(OK_VALUES, facts) == set()


# CO-02: 676,835.23 - 17,180.23 is 659,655.00, but the form says 643,655.00
def test_totals_dont_add_up():
    values = dict(OK_VALUES, amount=-17180.23)
    assert "totals_dont_add_up" in failed(values, {"contract_sum_before": "676,835.23", "contract_sum_after": "643,655.00"})


# CO-01: the contract is dated after the change order
def test_contract_after_change_order():
    assert "contract_after_change_order" in failed(OK_VALUES, {"contract_date": "November 6, 2025"})


# CO-06: the backup cost lines add up to 78,043, not the stated 77,583
def test_cost_lines_dont_add_up():
    values = dict(OK_VALUES, amount=77583.0)
    facts = {"line_items": ["5,800.00", "42,851.00", "7,500.00", "3,251.00", "0", "2,800.00", "4,680.00", "11,161.00"],
             "line_items_total": "77,583.00"}
    assert "cost_lines_dont_add_up" in failed(values, facts)


# The document says "decrease" but the amount came out positive
def test_sign_vs_wording():
    assert "sign_vs_wording" in failed(OK_VALUES, {"price_direction": "decrease"})


# "Approved" needs every required signature; optional blocks (like surety) don't count
def test_approval_vs_signatures():
    values = dict(OK_VALUES, approval_status="approved")
    signatures = [{"party": "Architect", "required": True, "signed": True},
                  {"party": "Surety", "required": False, "signed": False}]
    assert "approved_but_unsigned" not in failed(values, {"signatures": signatures})
    signatures.append({"party": "Owner", "required": True, "signed": False})
    assert "approved_but_unsigned" in failed(values, {"signatures": signatures})


# Values that can't be real: huge amount, over two years of delay, a date in the future
def test_ranges():
    values = {"amount": 5e8, "schedule_impact_days": 1000, "date": "2028-01-01", "approval_status": "pending"}
    assert {"amount_range", "days_range", "date_in_future"} <= failed(values, {})


# A change order where neither price nor time changes is suspicious
def test_nothing_changes():
    values = dict(OK_VALUES, amount=None, schedule_impact_days=None)
    assert "nothing_changes" in failed(values, {})


# Errors (not warnings) are what force review
def test_levels():
    problems = check(dict(OK_VALUES, amount=None), {}, TODAY)
    assert [(p.rule, p.level) for p in problems] == [("amount_missing", "warning")]
