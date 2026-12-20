# Change-order extraction pipeline

Turns a messy construction change order (PDF or pasted text) into one validated JSON object with a
confidence score per field and a `needs_review` flag.

## Running it

```
make setup                          # Python environment + libraries
cp .env.example .env                # then put your key in .env (git-ignored)
make extract FILE=pdf/CO-02.pdf     # JSON on stdout
make extract FILE=some_pasted.txt   # pasted text works the same way
make test                           # 82 tests, no key or model calls needed
make samples                        # re-run all six PDFs into outputs/
make compare                        # score outputs/ against the hand-made answer key
```

| Variable | Default | Notes |
|---|---|---|
| `LLM_API_KEY` | none | Any OpenAI-compatible API |
| `LLM_BASE_URL` | `https://api.anthropic.com/v1/` | e.g. `https://api.openai.com/v1` |
| `LLM_MODEL` | `claude-sonnet-5-5` | Must accept images |
| `LLM_SAMPLES` | `3` | How many times the model is asked per document |

`python extract.py FILE --explain` also prints, per field, how its confidence was built.

**How the committed outputs were made.** There was no API key on the machine this was built on, so
`outputs/` was produced through a fallback in `extract.py` that uses a locally logged-in `claude`
command-line tool (Claude Sonnet) when `LLM_API_KEY` is not set. The instructions, clean-up, checks and
scoring are the same code either way. The `LLM_API_KEY` path is written to the OpenAI chat-completions
format but has **not been run end to end**; please treat a first run with your key as part of the review.

## What's in the repo

```
extract.py                        the whole pipeline, in seven commented sections
schema/change_order.schema.json   the published output schema
outputs/                          results for the six sample PDFs
expected/                         answer key, written by hand from the page images
compare.py                        scores outputs against the answer key
tests/                            82 tests
pdf/                              the six sample documents
```

## Output

Each field is `{"value": ..., "confidence": 0-1}`, plus `needs_review` and `review_reasons` (the plain-
language reasons for review, empty when there are none). A field that isn't in the document is `null`.
Blank form lines and placeholders (`____`, `#__`, `SIGN`) count as not in the document.

Field decisions that needed a judgement call:

- **amount**: the price change made by *this* change order. Increase positive, decrease negative.
- **schedule_impact_days**: `0` when the document says time is unchanged, `null` when time isn't
  mentioned at all (CO-06).
- **approval_status**: `approved` only when every party the form requires has signed. Partly signed is
  `pending` (CO-04: architect and contractor signed, owner didn't, and the form says it isn't valid
  until all three sign).
- **contract_number**: only an identifier labelled as a contract or PO number. Project numbers and bid
  numbers don't count (CO-04's "RFB 2023-144", CO-05's "IT24.7").
- **date**: the date on the change order form, not the contract date or signature dates.
- **change_order_number**: text, so identifiers like `PCO-4` fit. "SIX" becomes `"6"`, "02" becomes `"2"`.

## Approach

The model **reads**; the code **decides**. `extract.py` runs these steps:

1. **Read.** PyMuPDF takes the text layer of every page and renders the first 8 pages as pictures. A page
   is marked as a scan when one picture covers most of it or it has almost no text. CO-03's scanned text
   layer reads "ROGNLIN'S" as `RCX;NL!N' S`, so it can't be trusted.
2. **Ask the model three times.** It gets the text and the pictures (signatures, ticked boxes and
   handwriting only exist in the pictures). For each field it returns the value **as written**, one or
   two **word-for-word quotes** as evidence, the page and its own confidence. It also copies supporting
   facts that exist only for checking: the contract sums before and after, the contract date, the cost
   lines and the signature blocks.
3. **Clean in code.** `(17,180.23)` → `-17180.23`, `10/16/2026` → `2026-10-16`, `SIX` → `6`,
   `unchanged` → `0`. The sign comes from brackets, a minus sign, or wording that points one way only
   ("decreased by", "deduct", "credit"). Forms that print "increased/decreased" give no signal.
4. **Check the evidence.** Each quote has to actually appear in the document text, and the value has to
   be readable from the quote. That catches invented quotes, and real quotes paired with invented values.
5. **Validate.** All arithmetic is recomputed in code; the model never adds anything up.

   | Rule | Level | Caught in the samples |
   |---|---|---|
   | sum before + amount = sum after | error | CO-02: 676,835.23 − 17,180.23 = 659,655.00, form says 643,655.00 |
   | cost lines add up to their stated total | error | CO-06: 66,882 + 11,161 markup = 78,043, total says 77,583 |
   | contract dated before the change order | error | CO-01: contract Nov 6 2025, change order Apr 11 2025 |
   | amount's sign matches "increase"/"decrease" | error | |
   | "approved" needs every required signature | error | |
   | something changes (price or time) | error | |
   | ranges: amount under 100M, days within 2 years, date not in the future | error | |
   | original + previous changes = prior sum; backup total = amount | warning | |

6. **Score.** For each field:

   `confidence = agreement × model's own confidence × evidence × check penalties`

   - **agreement**: the share of the three answers that gave the winning value.
   - **evidence**: 1.0 if the quote is found and contains the value; 0.85 if it can't be checked
     (scanned page, or approval judged from signatures); 0.5 if the quote is missing or doesn't contain
     the value.
   - **penalties**: ×0.5 for each failed error check that involves the field, ×0.8 for each warning.

   `needs_review` is true when any error check fails or any field scores below 0.6.
7. **Schema check, then print.** The result is checked against the schema right before printing, so a
   malformed result is never output.

## Results on the six samples

The answer key (`expected/`) was written by hand from the page images before comparing. For judgement
fields it lists every acceptable answer, e.g. "Bill Dewees" or "DeWees Construction Inc." for CO-06's
requester. Names are compared ignoring case and punctuation; amounts, dates, days and status must match
exactly.

**54/54 fields match the key.** Four documents are flagged for review:

| Doc | needs_review | Lowest-scoring field | Why flagged |
|---|---|---|---|
| CO-01 | yes | date 0.48 | contract dated after the change order |
| CO-02 | yes | amount 0.49 | totals don't add up |
| CO-03 | no | requested_by 0.69 | (scanned: every field is capped at 0.85 because it can't be checked) |
| CO-04 | yes | requested_by 0.43 | the three answers disagreed on who requested it |
| CO-05 | no | approval_status 0.80 | |
| CO-06 | yes | amount 0.41 | cost lines don't add up; requester uncertain |

CO-01, CO-02 and CO-06 are flagged for genuine problems *in the documents*: the model read those fields
correctly, but a person should still look before anyone pays from them.

## Do the confidence scores mean something?

What can be said honestly at this stage:

- **Each factor is independent evidence, not the model grading itself.** The model's own confidence is
  only one of four factors. The other three come from outside the model: whether it gives the same
  answer three times, whether its quote really is in the document, and whether the numbers agree with
  each other. A model can be confidently wrong; it can't make a document's totals add up.
- **The low scores land where the real uncertainty is.** The lowest scores in the samples are on fields
  next to a real contradiction in the document (CO-01, CO-02, CO-06), on who requested the change (rarely
  stated outright: in CO-04 the three answers disagreed), and on the scan (CO-03), where nothing can be
  verified.
- **The tests show the mechanics work.** Disagreement, an invented quote and a failed check each push a
  field below the review line (`tests/test_pipeline.py`), and every committed field is either correct or
  in a flagged document (`tests/test_outputs.py`).

What can't be claimed yet: **that a given score is a calibrated probability.** All 54 fields were
correct, so these samples contain no mistakes to show that low scores predict them. The weights (0.85,
0.5, ×0.5 and the 0.6 threshold) are reasoned choices, not values fitted to data. Showing calibration
needs a labelled set with real mistakes in it, for example a few hundred change orders that reviewers
have corrected: group fields by score, check that accuracy rises with the score, and fit a mapping from
score to observed accuracy.

## Failure modes

- **Approval comes from looking at signatures.** The model decides whether a mark is a signature and
  which blocks the form requires. It's the least checkable field, so it never scores above 0.85 on PDFs.
- **Who requested the change is often implied, not stated** (a contractor's proposal attached, "Ordered
  by Engineer" ticked). Expect this field to cause most review flags.
- **Packets with competing numbers.** CO-04's first attachment (PCO-01) says −35,209 and 75 days; the
  change order itself says −18,542 and 90 days. The instructions tell the model to prefer the form. A
  packet without a clear form would be ambiguous.
- **Scans can't be verified.** Values read from a scan may be right, but quotes can't be checked against
  reliable text, so they're capped at 0.85 and pulled down further by any doubt.
- **The same mistake three times passes.** If all three answers make the same misreading, and no
  arithmetic or date rule involves that field (e.g. a misspelled project name copied from an attachment),
  nothing catches it.
- **Only the first 8 pages are shown as pictures.** A signature page at the end of a long packet would be
  missed. Very long documents could also exceed the model's input limit, because the full text is sent.
- **US date order is assumed** (`5-6-25` is May 6). Non-US documents would need a locale setting.
- **Cost and speed.** Three model calls with page pictures per document. Answers are saved in `.cache/`
  (git-ignored), so re-runs of the same document cost nothing.
