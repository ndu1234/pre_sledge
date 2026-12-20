from extract import CANNOT_CHECK, NOT_SUPPORTED, VERIFIED, Page, evidence_score, quote_in_text, value_in_quote

FORM_TEXT = """CONTRACT CHANGE ORDER NO.: 1
DATE: 10/16/2026
PROJECT NAME: 24-216 Bridge 158
Contract Sum will be increased/decreased by this Change Order
$_(17,180.23)_________
Change Order# SIX
The Contract Time will be unchanged"""

TEXT_PAGES = [Page(number=1, text=FORM_TEXT, png=b"picture")]
SCANNED_PAGES = [Page(number=1, text="RCX;NL!N' S, INC. CHANGE 0RDER", png=b"picture", scanned=True)]


# A real quote is found even when spacing and punctuation differ from the PDF text
def test_quote_found_despite_spacing():
    assert quote_in_text("Contract Sum will be  increased/decreased by", FORM_TEXT)
    assert quote_in_text("PROJECT NAME: 24-216 Bridge 158", FORM_TEXT)


# An invented quote is not found
def test_invented_quote_not_found():
    assert not quote_in_text("The Contract Sum will be decreased by $9,999.00", FORM_TEXT)


# The value must be readable from the quote: right numbers pass, wrong numbers fail
def test_value_must_be_in_quote():
    assert value_in_quote("amount", -17180.23, "$_(17,180.23)_________")
    assert not value_in_quote("amount", -17108.23, "$_(17,180.23)_________")
    assert value_in_quote("date", "2026-10-16", "DATE: 10/16/2026")
    assert not value_in_quote("date", "2026-06-10", "DATE: 10/16/2026")
    assert value_in_quote("change_order_number", "6", "Change Order# SIX")
    assert value_in_quote("schedule_impact_days", 0, "The Contract Time will be unchanged")
    assert value_in_quote("requested_by", "Engineer", "(X) Ordered by Engineer")


# Verified quote scores 1.0, invented quote 0.5, real quote with the wrong value 0.5
def test_evidence_score_levels():
    assert evidence_score("date", "2026-10-16", ["DATE: 10/16/2026"], 1, TEXT_PAGES)[0] == VERIFIED
    assert evidence_score("date", "2026-10-16", ["DATE: 16 Oct 2026"], 1, TEXT_PAGES)[0] == NOT_SUPPORTED
    assert evidence_score("amount", -99.0, ["$_(17,180.23)_________"], 1, TEXT_PAGES)[0] == NOT_SUPPORTED


# Scans and signature judgements can't be checked, so they get the middle score
def test_unverifiable_cases():
    assert evidence_score("contract_number", "009430", ["CONTRACT NO: 009430"], 1, SCANNED_PAGES)[0] == CANNOT_CHECK
    assert evidence_score("approval_status", "pending", None, 1, TEXT_PAGES)[0] == CANNOT_CHECK


# A null value ("not in the document") isn't penalised for having no quote
def test_null_value_has_nothing_to_check():
    assert evidence_score("contract_number", None, None, None, TEXT_PAGES)[0] == 1.0
