import copy
from pathlib import Path

from extract import FIELDS, Page, build_output, load_document, schema_errors

ROOT = Path(__file__).resolve().parent.parent
TEXT = """CHANGE ORDER No. 4      Contract No.: PW-23-118      Date: 08/19/2024
Project: Elm Street Water Main
Requested by: Delgado & Sons
The Contract Sum will be decreased by $2,500.00. Contract time unchanged."""
PAGES = [Page(number=1, text=TEXT, png=None)]


# A made-up model answer for the text above; pass changes per field to make it wrong in a specific way
def fake_answer(**changes):
    fields = {
        "project_name": {"value": "Elm Street Water Main", "evidence": ["Project: Elm Street Water Main"], "page": 1, "confidence": 0.95},
        "contract_number": {"value": "PW-23-118", "evidence": ["Contract No.: PW-23-118"], "page": 1, "confidence": 0.95},
        "change_order_number": {"value": "4", "evidence": ["CHANGE ORDER No. 4"], "page": 1, "confidence": 0.95},
        "date": {"value": "08/19/2024", "evidence": ["Date: 08/19/2024"], "page": 1, "confidence": 0.95},
        "requested_by": {"value": "Delgado & Sons", "evidence": ["Requested by: Delgado & Sons"], "page": 1, "confidence": 0.9},
        "description": {"value": "Price decrease.", "evidence": ["decreased by $2,500.00"], "page": 1, "confidence": 0.9},
        "amount": {"value": "$2,500.00", "evidence": ["will be decreased by", "$2,500.00"], "page": 1, "confidence": 0.95},
        "schedule_impact_days": {"value": "unchanged", "evidence": ["Contract time unchanged"], "page": 1, "confidence": 0.95},
        "approval_status": {"value": "pending", "evidence": None, "page": 1, "confidence": 0.95},
    }
    for field, change in changes.items():
        fields[field] = {**fields[field], **change}
    return {"fields": fields, "facts": {"price_direction": "decrease"}}


# Runs build_output on copies of the given answers and checks the result follows the schema
def run(*answers):
    result, _ = build_output([copy.deepcopy(a) for a in answers], PAGES)
    assert schema_errors(result) == []
    return result


# Three consistent, verified answers: clean values, high confidence, no review
def test_clean_document():
    out = run(fake_answer(), fake_answer(), fake_answer())
    assert out["amount"]["value"] == -2500.0          # "decreased by" makes it negative
    assert out["date"]["value"] == "2024-08-19"
    assert out["schedule_impact_days"]["value"] == 0
    assert out["amount"]["confidence"] >= 0.9
    assert out["needs_review"] is False and out["review_reasons"] == []


# "Not in the document" comes back as null, never a guess
def test_absent_field_is_null():
    no_contract = {"contract_number": {"value": None, "evidence": None}}
    out = run(fake_answer(**no_contract), fake_answer(**no_contract), fake_answer(**no_contract))
    assert out["contract_number"]["value"] is None


# A blank form placeholder from the model is turned into null
def test_placeholder_becomes_null():
    out = run(*[fake_answer(change_order_number={"value": "#__"})] * 3)
    assert out["change_order_number"]["value"] is None


# When the three answers disagree, the majority wins but confidence drops and the document is flagged
def test_disagreement_lowers_confidence():
    out = run(fake_answer(),
              fake_answer(amount={"value": "$25,000.00", "evidence": ["$25,000.00"]}),
              fake_answer(amount={"value": "$2,050.00", "evidence": ["$2,050.00"]}))
    assert out["amount"]["value"] == -2500.0
    assert out["amount"]["confidence"] < 0.6
    assert out["needs_review"]


# An invented quote (not in the document) halves confidence and sends the document to review
def test_invented_quote_is_caught():
    made_up = {"project_name": {"value": "Oak Street Sewer", "evidence": ["Project: Oak Street Sewer"]}}
    out = run(*[fake_answer(**made_up)] * 3)
    assert out["project_name"]["confidence"] < 0.6
    assert out["needs_review"]


# A failed check forces review even when every field is read confidently
def test_failed_check_forces_review():
    answer = fake_answer()
    answer["facts"].update(contract_sum_before="10,000.00", contract_sum_after="9,000.00")   # 10,000 - 2,500 is not 9,000
    out = run(answer, answer, answer)
    assert out["needs_review"]
    assert any(r.startswith("totals_dont_add_up") for r in out["review_reasons"])


# Every field is always present in the output, even if the model left it out
def test_missing_field_in_answer():
    answer = fake_answer()
    del answer["fields"]["requested_by"]
    out = run(answer, answer, answer)
    assert set(FIELDS) <= set(out)
    assert out["requested_by"]["value"] is None


# Reading: PDFs give text + pictures and mark scans; text files become one page
def test_load_document(tmp_path):
    co03 = load_document(ROOT / "pdf" / "CO-03.pdf")
    assert len(co03) == 9 and all(p.scanned for p in co03) and co03[0].png
    co05 = load_document(ROOT / "pdf" / "CO-05.pdf")
    assert not any(p.scanned for p in co05)
    pasted = tmp_path / "pasted.txt"
    pasted.write_text(TEXT)
    pages = load_document(pasted)
    assert len(pages) == 1 and pages[0].png is None and "PW-23-118" in pages[0].text
