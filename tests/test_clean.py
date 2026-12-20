import pytest

from extract import clean_amount, clean_co_number, clean_date, clean_days, clean_field, clean_status, is_blank


# Money: brackets/minus/decrease wording make it negative; blanks become None
@pytest.mark.parametrize("raw, evidence, want", [
    ("$1,779.00", None, 1779.0),                                         # CO-01
    ("(17,180.23)", None, -17180.23),                                    # CO-02
    ("$_(17,180.23)___", None, -17180.23),                               # CO-02 with the form's underlines
    ("780,000.00", None, 780000.0),                                      # CO-03
    ("-18,542.00", None, -18542.0),
    ("38,615.00", "will be decreased by this Change Order", -38615.0),   # decrease only in the wording
    ("1,779.00", "will be increased/decreased by", 1779.0),              # form prints both words: no signal
    ("Deduct $42,350.00", None, -42350.0),
    ("credit of $500", None, -500.0),
    (1097.27, None, 1097.27),
    ("$____", None, None),
    (None, None, None),
])
def test_clean_amount(raw, evidence, want):
    assert clean_amount(raw, evidence) == want


# Days: "unchanged" is 0, words and digits both work, brackets alone mean negative
@pytest.mark.parametrize("raw, want", [
    ("unchanged", 0), ("__0__ Days", 0), ("90", 90), ("twenty (20) working days", 20),
    ("twenty-one (21) days", 21), ("(5)", -5), ("decreased by five (5) days", -5), (None, None), ("TBD", None),
])
def test_clean_days(raw, want):
    assert clean_days(raw) == want


# Dates: every format seen in the samples becomes YYYY-MM-DD; unreadable becomes None, never a guess
@pytest.mark.parametrize("raw, want", [
    ("April 11, 2025", "2025-04-11"), ("10/16/2026", "2026-10-16"), ("10/14/19", "2019-10-14"),
    ("5/14/2024", "2024-05-14"), ("Thursday, April 3, 2025", "2025-04-03"), ("11 November 2025", "2025-11-11"),
    ("2024-09-27", "2024-09-27"), ("sometime in May", None), ("", None),
])
def test_clean_date(raw, want):
    assert clean_date(raw) == want


# Change order numbers: words to digits, leading zeros and labels dropped, real identifiers kept
@pytest.mark.parametrize("raw, want", [
    ("SIX", "6"), ("02", "2"), ("3", "3"), ("Change Order No. 015", "15"), ("COR 22", "22"),
    ("CO#7", "7"), ("PCO-4", "PCO-4"), ("#__", None),
])
def test_clean_co_number(raw, want):
    assert clean_co_number(raw) == want


# Status: synonyms map to the three allowed values; anything unknown is None, not a guess
def test_clean_status():
    assert clean_status("Executed") == "approved"
    assert clean_status("partially signed") == "pending"
    assert clean_status("VOID") == "rejected"
    assert clean_status("looks fine") is None


# Blank form lines and placeholders are not values
@pytest.mark.parametrize("raw", [None, "", "   ", "______", "#__", "$ ___", "SIGN", "n/a", "N/A"])
def test_placeholders_are_blank(raw):
    assert is_blank(raw)
    assert clean_field("contract_number", raw) is None
