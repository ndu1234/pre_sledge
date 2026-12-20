import json
from pathlib import Path

import pytest

from compare import compare_folder
from extract import schema_errors

ROOT = Path(__file__).resolve().parent.parent
OUTPUTS = sorted((ROOT / "outputs").glob("*.json"))


# There is a committed output for each of the six sample PDFs
def test_every_sample_has_an_output():
    assert [p.stem for p in OUTPUTS] == [p.stem for p in sorted((ROOT / "pdf").glob("*.pdf"))]


# Every committed output follows the schema, and needs_review agrees with its reasons
@pytest.mark.parametrize("path", OUTPUTS, ids=lambda p: p.stem)
def test_output_follows_schema(path):
    out = json.loads(path.read_text())
    assert schema_errors(out) == []
    assert out["needs_review"] == bool(out["review_reasons"])


# The documents with known problems in them are flagged for review
@pytest.mark.parametrize("name", ["CO-01", "CO-02", "CO-06"])
def test_known_problems_are_flagged(name):
    assert json.loads((ROOT / "outputs" / f"{name}.json").read_text())["needs_review"]


# Every field is either correct (per the answer key) or its document is flagged for a person to check
def test_no_silent_mistakes():
    rows = compare_folder(ROOT / "outputs")
    assert len(rows) == 54
    silent = [(doc, field, got) for doc, field, got, _, correct, review, _ in rows if not correct and not review]
    assert silent == []
