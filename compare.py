import json
import sys
from pathlib import Path

from extract import FIELDS, matches

EXPECTED = Path(__file__).resolve().parent / "expected"


# True if the extracted value matches the key, which holds one answer or a list of acceptable answers
def is_correct(field, got, key_entry) -> bool:
    options = key_entry if isinstance(key_entry, list) else [key_entry]
    return any(matches(field, got, option) for option in options)


# Compares every output in a folder with the answer key; one row per field
def compare_folder(outputs: Path, expected: Path = EXPECTED):
    rows = []
    for key_file in sorted(expected.glob("*.json")):
        out_file = outputs / key_file.name
        if not out_file.exists():
            continue
        key, out = json.loads(key_file.read_text()), json.loads(out_file.read_text())
        for field in FIELDS:
            got = out[field]["value"]
            rows.append((key_file.stem, field, got, out[field]["confidence"], is_correct(field, got, key[field]),
                         out["needs_review"], key[field]))
    return rows


# Command line: python compare.py [OUTPUT_FOLDER] prints the score and every wrong field
def main():
    rows = compare_folder(Path(sys.argv[1] if len(sys.argv) > 1 else "outputs"))
    wrong = [r for r in rows if not r[4]]
    print(f"{len(rows) - len(wrong)}/{len(rows)} fields correct")
    for doc, field, got, conf, _, review, want in wrong:
        print(f"  WRONG {doc} {field}: got {got!r} (confidence {conf}), key {want!r}, "
              f"{'flagged for review' if review else 'NOT flagged'}")


if __name__ == "__main__":
    main()
