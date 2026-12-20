import base64
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import jsonschema
import pymupdf
from rapidfuzz import fuzz

HERE = Path(__file__).resolve().parent

FIELDS = ["project_name", "contract_number", "change_order_number", "date", "requested_by",
          "description", "amount", "schedule_impact_days", "approval_status"]

SAMPLES = int(os.environ.get("LLM_SAMPLES", "3"))   # how many times we ask the model
REVIEW_BELOW = 0.6                                  # a field less certain than this goes to a person
PENALTY = {"error": 0.5, "warning": 0.8}            # a failed check multiplies its fields' confidence by this


# =====================================================================================================
# 1. READ THE DOCUMENT: text of each page + a picture of each page
# =====================================================================================================

MAX_IMAGE_PAGES = 8   # we send pictures of at most this many pages to the model
IMAGE_DPI = 110       # picture sharpness: enough to read print, handwriting and signatures


@dataclass
class Page:
    number: int            # 1, 2, 3 ...
    text: str              # the PDF's hidden text layer for this page
    png: bytes | None      # a picture of the page (None for pasted text)
    scanned: bool = False  # a photo of paper: its text layer came from automatic OCR and can't be trusted


# True if the page is a scan: almost no text, or one picture covering most of the page
def is_scanned(page) -> bool:
    if len(page.get_text().strip()) < 40:
        return True
    page_area = page.rect.width * page.rect.height
    for picture in page.get_image_info():
        x0, y0, x1, y1 = picture["bbox"]
        if (x1 - x0) * (y1 - y0) > 0.6 * page_area:
            return True
    return False


# Opens a PDF and returns its pages: text, picture (first 8 pages) and whether it's a scan
def load_pdf(path) -> list[Page]:
    pages = []
    with pymupdf.open(path) as pdf:
        for i, page in enumerate(pdf):
            png = page.get_pixmap(dpi=IMAGE_DPI).tobytes("png") if i < MAX_IMAGE_PAGES else None
            pages.append(Page(number=i + 1, text=page.get_text(), png=png, scanned=is_scanned(page)))
    return pages


# Loads a PDF as pages, or a text file (pasted change order) as a single page of text
def load_document(path) -> list[Page]:
    path = Path(path)
    if path.suffix.lower() == ".pdf":
        return load_pdf(path)
    return [Page(number=1, text=path.read_text(encoding="utf-8", errors="replace"), png=None)]


# =====================================================================================================
# 2. ASK THE MODEL: the instructions, then the API (LLM_API_KEY) or the local `claude` tool
# =====================================================================================================

INSTRUCTIONS = """You extract data from construction change orders. Be careful and literal.

A change order changes a construction contract's price, scope or schedule. A file is often a packet:
the change order form plus attachments (requests, proposals, emails, cost backup). Take the values of
THE CHANGE ORDER ITSELF. Use attachments only to fill gaps the form leaves.

NEVER GUESS. If a value is not in the document, the value is null. Blank form lines, "____", "#__",
"SIGN" and other placeholders are NOT values.

Fields:
- project_name: the project's name (not its address).
- contract_number: only a number labelled as a contract number or PO number. Project numbers, bid
  numbers and federal-aid numbers do not count.
- change_order_number: the change order's number, as written (e.g. "3", "02", "SIX").
- date: the date of the change order form itself (not the contract date, not signature dates), as written.
- requested_by: who requested, proposed or ordered the change, if the document says so. Only the name
  (or the role, e.g. "Engineer", if no name is given).
- description: one or two sentences on what changes.
- amount: the change to the contract price made by THIS change order, exactly as written, including
  brackets, minus signs or words like "decrease" / "deduct" / "credit".
- schedule_impact_days: the change to contract time, as written. "Unchanged" or "no additional time"
  counts as a value ("unchanged"). If time is not mentioned at all, null.
- approval_status: look at the signature blocks in the page pictures. "approved" if every party the
  form requires has signed; "rejected" if explicitly rejected; otherwise "pending".

For every field give:
- value: as described above, or null
- evidence: a list of one or two short quotes copied word for word from the document text, one of
  which contains the value as written. On forms the label and the value are often far apart, so give
  both, e.g. ["will be increased by", "$1,779.00"]. For "unchanged" quote the words that say so.
  null when the value is null.
- page: the page number where you found it
- confidence: from 0 to 1, how sure you are that the value is right

Also copy these supporting facts, as written, or null if absent. They are used to check the numbers:
- contract_sum_before: the contract sum before this change order (the "prior" / "current" contract amount)
- contract_sum_after: the new contract sum including this change order
- original_contract_sum and previous_changes_net: the original sum and the net of earlier change orders
- contract_date: the date of the original contract
- price_direction: "increase", "decrease" or "unchanged", only if the document says so for the price
  (a form that just prints "increased/decreased" with neither marked counts as null)
- line_items: the amounts of the itemised cost lines that make up this change (including any markup line),
  and line_items_total: the total those lines claim to add up to
- signatures: one entry per signature block: {"party": ..., "required": true/false, "signed": true/false,
  "date": ...}. required = the form says this party must sign for it to be valid.

Reply with ONLY one JSON object, no other text:
{"fields": {"project_name": {"value": ..., "evidence": ["..."], "page": 1, "confidence": 0.9}, ... all 9 fields ...},
 "facts": {"contract_sum_before": ..., "contract_sum_after": ..., "original_contract_sum": ...,
           "previous_changes_net": ..., "contract_date": ..., "price_direction": ...,
           "line_items": [...], "line_items_total": ..., "signatures": [...]}}"""

DEFAULT_BASE_URL = "https://api.anthropic.com/v1/"
DEFAULT_MODEL = "claude-sonnet-5-5"
CACHE = HERE / ".cache"   # saved model answers, so a re-run doesn't pay twice; git-ignored


# Joins all page texts under "PAGE n" headers, warning the model which pages are scans
def document_text(pages) -> str:
    note = " (SCANNED: this text is automatic OCR and may be garbled, trust the picture)"
    return "\n".join(f"===== PAGE {p.number}{note if p.scanned else ''} =====\n{p.text.strip()}" for p in pages)


# Pulls the JSON object out of the model's reply, even if it's wrapped in ```json fences
def parse_answer(text: str) -> dict:
    start = text.find("{")
    if start < 0:
        raise ValueError(f"model reply has no JSON: {text[:200]!r}")
    answer, _ = json.JSONDecoder().raw_decode(text[start:])
    if "fields" not in answer:
        raise ValueError("model reply has no 'fields'")
    return answer



def ask_api(pages) -> str:
    from openai import OpenAI

    client = OpenAI(api_key=os.environ["LLM_API_KEY"],
                    base_url=os.environ.get("LLM_BASE_URL") or DEFAULT_BASE_URL)
    content = [{"type": "text", "text": "Page pictures are attached in page order.\n\n" + document_text(pages)}]
    for p in pages:
        if p.png:
            data = base64.b64encode(p.png).decode()
            content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}})
    reply = client.chat.completions.create(
        model=os.environ.get("LLM_MODEL") or DEFAULT_MODEL,
        max_tokens=4096,
        messages=[{"role": "system", "content": INSTRUCTIONS}, {"role": "user", "content": content}],
    )
    return reply.choices[0].message.content or ""


# Asks the local `claude` tool (no key needed); it opens the page pictures from temporary files
def ask_claude_cli(pages) -> str:
    claude = shutil.which("claude")
    if not claude:
        raise RuntimeError("No LLM_API_KEY set and no `claude` command found.")
    with tempfile.TemporaryDirectory() as folder:
        picture_files = []
        for p in pages:
            if p.png:
                f = Path(folder) / f"page_{p.number:02d}.png"
                f.write_bytes(p.png)
                picture_files.append(str(f))
        message = (INSTRUCTIONS + "\n\nOpen each page picture with the Read tool before answering:\n"
                   + "\n".join(picture_files) + "\n\n" + document_text(pages))
        run = subprocess.run(
            [claude, "-p", "--model", os.environ.get("LLM_MODEL") or "sonnet",
             "--output-format", "json", "--allowedTools", "Read", "--add-dir", folder],
            input=message, capture_output=True, text=True, timeout=900, cwd=folder,
        )
    if run.returncode != 0:
        raise RuntimeError(f"claude tool failed: {run.stderr[:300]}")
    return json.loads(run.stdout)["result"]


# Describes which model will be asked: the API when LLM_API_KEY is set, otherwise the claude tool
def which_model() -> str:
    if os.environ.get("LLM_API_KEY"):
        return f"API {os.environ.get('LLM_BASE_URL') or DEFAULT_BASE_URL} / {os.environ.get('LLM_MODEL') or DEFAULT_MODEL}"
    return f"claude command-line tool / {os.environ.get('LLM_MODEL') or 'sonnet'}"


# Names the file an answer is saved in: same document + instructions + model + sample number = same file
def cache_file(pages, sample: int) -> Path:
    h = hashlib.sha256(f"{which_model()}|{sample}|{INSTRUCTIONS}|{document_text(pages)}".encode())
    for p in pages:
        if p.png:
            h.update(p.png)
    return CACHE / f"{h.hexdigest()[:32]}.json"


# Gets the model's answer for one sample: from the saved file if there is one, else asks (retries once)
def ask_model(pages, sample: int = 0) -> dict:
    saved = cache_file(pages, sample)
    if saved.exists():
        return json.loads(saved.read_text())
    ask = ask_api if os.environ.get("LLM_API_KEY") else ask_claude_cli
    for attempt in (1, 2):
        try:
            answer = parse_answer(ask(pages))
            break
        except (ValueError, json.JSONDecodeError):
            if attempt == 2:
                raise
    CACHE.mkdir(exist_ok=True)
    saved.write_text(json.dumps(answer, indent=1))
    return answer


# =====================================================================================================
# 3. CLEAN THE VALUES: from "as written" to the standard format
# =====================================================================================================

NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
    "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
PLACEHOLDER = re.compile(r"^[\s_#$.\-–—/:]*$|^(n/?a|none|tbd|sign|null|unknown)$", re.I)
DECREASE_WORDS = re.compile(r"\b(decrease[ds]?|deduct(ion|ed)?|credit|reduc(e|ed|tion))\b", re.I)
INCREASE_WORDS = re.compile(r"\b(increase[ds]?|add(ed|ition)?|extra)\b", re.I)
DATE_FORMATS = ["%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%m-%d-%y", "%B %d, %Y", "%b %d, %Y",
                "%B %d %Y", "%d %B %Y", "%A, %B %d, %Y"]


# True for "no value": None, blank form lines ("____", "#__") and placeholders ("SIGN", "n/a")
def is_blank(value) -> bool:
    return value is None or (isinstance(value, str) and bool(PLACEHOLDER.match(value.strip())))


# Turns a number written in words into digits: "SIX" -> 6, "twenty-one" -> 21, anything else -> None
def words_to_number(text: str):
    words = text.strip().lower().replace("-", " ").split()
    if not words or any(w not in NUMBER_WORDS for w in words):
        return None
    return sum(NUMBER_WORDS[w] for w in words)


# Reads the direction from words: -1 decrease, +1 increase, 0 if neither or both ("increased/decreased")
def sign_from_words(text: str) -> int:
    down, up = bool(DECREASE_WORDS.search(text)), bool(INCREASE_WORDS.search(text))
    return -1 if down and not up else 1 if up and not down else 0


# Money as a number, decrease negative: "(17,180.23)" -> -17180.23; sign from brackets, minus or wording
def clean_amount(value, evidence=None):
    if is_blank(value) or isinstance(value, bool):
        return None
    text = str(value)
    digits = re.search(r"\d[\d,]*(\.\d+)?", text.replace(" ", ""))
    if not digits:
        return None
    number = float(digits.group(0).replace(",", ""))
    if isinstance(value, (int, float)) and value < 0:
        sign = -1
    elif re.search(r"\(\s*[-$_\s]*\d", text) or re.search(r"(^|[\s$(_])-\s*\$?\s*\d", text):
        sign = -1   # "(17,180.23)" or "-17,180.23"
    else:
        sign = sign_from_words(text) or sign_from_words(evidence or "") or 1
    return round(sign * number, 2)


# Days as a whole number: "unchanged" -> 0, "twenty-one (21) days" -> 21, "(5)" -> -5
def clean_days(value):
    if is_blank(value) or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(round(value))
    text = str(value).strip().lower()
    if re.search(r"\b(unchanged|no change|no additional|none)\b", text):
        return 0
    found = re.search(r"\d+", text)
    if found:
        n = int(found.group(0))
        only_brackets = re.fullmatch(r"\(\s*\d+\s*\)\s*(calendar |working )?(days?)?", text)
        negative = text.startswith("-") or only_brackets or re.search(r"\b(decrease|reduc|shorten)", text)
        return -n if negative else n
    return words_to_number(re.sub(r"\b(calendar|working|days?)\b", "", text))


# Date as YYYY-MM-DD, reading US month-first order; None if it can't be read (better than a wrong date)
def clean_date(value):
    if is_blank(value):
        return None
    text = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", re.sub(r"\s+", " ", str(value).strip().rstrip(".")))
    for fmt in DATE_FORMATS:
        try:
            return dt.datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    return None


# Change order number as text: "SIX" -> "6", "02" -> "2", "COR 22" -> "22", "PCO-4" stays "PCO-4"
def clean_co_number(value):
    if is_blank(value):
        return None
    text = str(value).strip()
    text = re.sub(r"^(change\s*order(\s*request)?|c\.?\s*o\.?\s*r?\.?)(?![a-z])\s*(no\.?|number|#)?\s*[:#]?\s*",
                  "", text, flags=re.I).strip()
    if is_blank(text):
        return None
    as_word = words_to_number(text)
    if as_word is not None:
        return str(as_word)
    if re.fullmatch(r"#?\s*\d+", text):
        return str(int(re.sub(r"\D", "", text)))
    return text


# Status as one of approved / rejected / pending ("Executed" -> "approved"); None if unrecognised
def clean_status(value):
    if is_blank(value):
        return None
    text = str(value).strip().lower()
    if text in ("approved", "executed", "accepted", "signed"):
        return "approved"
    if text in ("rejected", "denied", "void", "voided", "cancelled", "canceled"):
        return "rejected"
    if text in ("pending", "unsigned", "partially signed", "submitted", "draft"):
        return "pending"
    return None


# Plain text with tidied spaces; blanks become None
def clean_text(value):
    if is_blank(value):
        return None
    return re.sub(r"\s+", " ", str(value)).strip() or None


# Cleans one field with the right cleaner; the evidence is only used for the amount's sign
def clean_field(field, value, evidence=None):
    if field == "amount":
        return clean_amount(value, evidence)
    return {
        "change_order_number": clean_co_number,
        "date": clean_date,
        "schedule_impact_days": clean_days,
        "approval_status": clean_status,
    }.get(field, clean_text)(value)


# =====================================================================================================
# 4. CHECK THE EVIDENCE: is the model's quote really in the document, and does it contain the value?
# =====================================================================================================

VERIFIED = 1.0        # the quote is in the document and the value is in the quote
CANNOT_CHECK = 0.85   # scanned page, or a judgement made from the page pictures (signatures)
NOT_SUPPORTED = 0.5   # the quote is missing from the document, or doesn't contain the value


# Lowercases and replaces punctuation with spaces, so "Bridge-158," and "bridge 158" compare equal
def simplify(text) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


# True if two values mean the same (names compared loosely, money to the cent, descriptions not compared)
def matches(field, got, want) -> bool:
    if got is None or want is None:
        return got is None and want is None
    if field == "description":
        return True
    if field == "amount":
        return abs(got - want) < 0.005
    if field in ("project_name", "requested_by"):
        a, b = simplify(got), simplify(want)
        return a == b or fuzz.token_set_ratio(a, b) >= 90
    return simplify(got) == simplify(want)


# True if the quote really is in the text (tolerates scrambled spacing and punctuation, not different words)
def quote_in_text(quote: str, text: str) -> bool:
    q, t = simplify(quote), simplify(text)
    if not q:
        return False
    if q in t:
        return True
    return len(q) >= 12 and fuzz.partial_ratio(q, t) >= 90


# True if the value could have been read from the quote (catches a real quote paired with an invented value)
def value_in_quote(field: str, value, quote: str) -> bool:
    if field == "amount":
        if abs(value) < 0.005 and re.search(r"unchanged|no (change|adjustment)", quote, re.I):
            return True
        numbers = [abs(clean_amount(n) or 0) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", quote)]
        return any(abs(n - abs(value)) < 0.005 for n in numbers)
    if field == "schedule_impact_days":
        if value == 0:
            return clean_days(quote) == 0 or bool(re.search(r"unchanged|\bno\b|none", quote, re.I))
        return str(abs(value)) in re.findall(r"\d+", quote) or clean_days(quote) == value
    if field == "date":
        pattern = (r"[A-Za-z]+\.? \d{1,2},? \d{4}|\d{1,2} [A-Za-z]+ \d{4}|"
                   r"\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\d{4}-\d{2}-\d{2}")
        return any(clean_date(d) == value for d in re.findall(pattern, quote))
    if field == "change_order_number":
        tokens = re.findall(r"[a-z]+|\d+", quote.lower())
        return simplify(value) in simplify(quote).split() or any(
            (t.isdigit() and str(int(t)) == value) or str(words_to_number(t)) == value for t in tokens)
    if field in ("description", "approval_status"):
        return True   # summaries and judgements: finding the quote is all we can check
    v, q = simplify(str(value)), simplify(quote)
    if v in q or fuzz.token_set_ratio(v, q) >= 85:
        return True
    if field == "requested_by":   # "ordered by Engineer" supports the value "Engineer"
        roles = [r for r in ("owner", "contractor", "engineer", "architect") if r in v]
        return any(r in q for r in roles)
    return False


# Scores how well the quotes back up the value: 1.0 verified, 0.85 can't check, 0.5 not supported
def evidence_score(field: str, value, quotes, page_number, pages) -> tuple[float, str]:
    if value is None:
        return 1.0, "not in document"
    is_pdf = any(p.png for p in pages)
    page = next((p for p in pages if p.number == page_number), None)
    on_scan = page.scanned if page else sum(p.scanned for p in pages) * 2 >= len(pages)
    if field == "approval_status" and is_pdf:
        return CANNOT_CHECK, "judged from page pictures"
    if field == "approval_status" and not quotes:
        return CANNOT_CHECK, "judged from missing signatures, nothing to quote"
    if not quotes:
        return (CANNOT_CHECK, "scanned page, no quote") if on_scan else (NOT_SUPPORTED, "no quote given")
    trusted_text = "\n".join(p.text for p in pages if not p.scanned)
    if all(quote_in_text(q, trusted_text) for q in quotes):
        if value_in_quote(field, value, " ... ".join(quotes)):
            return VERIFIED, "quote found and contains the value"
        return NOT_SUPPORTED, "quote found but the value isn't in it"
    if on_scan:
        return CANNOT_CHECK, "scanned page, can't check the quote"
    return NOT_SUPPORTED, "quote not found in the document"


# =====================================================================================================
# 5. VALIDATION CHECKS: do the values make sense, alone and together? (all arithmetic done here)
# =====================================================================================================

CENT = 0.011   # money comparisons allow for rounding to the cent


@dataclass
class Problem:
    rule: str
    level: str          # "error" (always review) or "warning"
    fields: tuple       # which output fields it concerns
    message: str


# Runs every rule (ranges, totals, sign, cost lines, dates, signatures) and returns the ones that fail
def check(values: dict, facts: dict, today: dt.date | None = None) -> list[Problem]:
    today = today or dt.date.today()
    facts = facts or {}
    problems = []
    amount = values.get("amount")
    days = values.get("schedule_impact_days")
    date = values.get("date")

    # ranges: is each value believable on its own?
    if amount is not None and abs(amount) >= 100_000_000:
        problems.append(Problem("amount_range", "error", ("amount",),
                                f"amount {amount:,.2f} is implausibly large"))
    if days is not None and abs(days) > 730:
        problems.append(Problem("days_range", "error", ("schedule_impact_days",),
                                f"schedule change of {days} days is more than 2 years"))
    if date is not None:
        d = dt.date.fromisoformat(date)
        if d > today + dt.timedelta(days=30):
            problems.append(Problem("date_in_future", "error", ("date",), f"date {date} is in the future"))
        if d.year < 1950:
            problems.append(Problem("date_too_old", "error", ("date",), f"date {date} is implausibly old"))

    # something must change
    if amount is None and days is None:
        problems.append(Problem("nothing_changes", "error", ("amount", "schedule_impact_days"),
                                "found neither a price change nor a time change"))
    elif amount is None:
        problems.append(Problem("amount_missing", "warning", ("amount",), "no price change found"))

    # totals add up: before + amount = after
    before, after = clean_amount(facts.get("contract_sum_before")), clean_amount(facts.get("contract_sum_after"))
    original, previous = clean_amount(facts.get("original_contract_sum")), clean_amount(facts.get("previous_changes_net"))
    if before is None and original is not None and previous is not None:
        before = original + previous
    if amount is not None and before is not None and after is not None and abs(before + amount - after) > CENT:
        problems.append(Problem("totals_dont_add_up", "error", ("amount",),
                                f"contract sum before ({before:,.2f}) + amount ({amount:,.2f}) = "
                                f"{before + amount:,.2f}, but the document says the new sum is {after:,.2f}"))
    if original is not None and previous is not None and clean_amount(facts.get("contract_sum_before")) is not None:
        stated_before = clean_amount(facts.get("contract_sum_before"))
        if abs(original + previous - stated_before) > CENT:
            problems.append(Problem("prior_sum_doesnt_add_up", "warning", ("amount",),
                                    f"original ({original:,.2f}) + previous changes ({previous:,.2f}) "
                                    f"is not the stated prior sum ({stated_before:,.2f})"))

    # the sign agrees with the words
    direction = str(facts.get("price_direction") or "").lower()
    if amount is not None and ((direction == "increase" and amount < 0) or (direction == "decrease" and amount > 0)
                               or (direction == "unchanged" and abs(amount) > CENT)):
        problems.append(Problem("sign_vs_wording", "error", ("amount",),
                                f"the document says the price {direction}s, but the amount is {amount:,.2f}"))

    # itemised costs add up to their total, and that total is the amount
    items = [x for x in (clean_amount(i) for i in facts.get("line_items") or []) if x is not None]
    items_total = clean_amount(facts.get("line_items_total"))
    if len(items) >= 2 and items_total is not None and abs(sum(items) - items_total) > CENT:
        problems.append(Problem("cost_lines_dont_add_up", "error", ("amount",),
                                f"the cost lines add up to {sum(items):,.2f}, but their stated total is {items_total:,.2f}"))
    if items_total is not None and amount is not None and abs(abs(items_total) - abs(amount)) > CENT:
        problems.append(Problem("cost_total_vs_amount", "warning", ("amount",),
                                f"the cost backup totals {items_total:,.2f}, but the change order amount is {amount:,.2f}"))

    # dates in order: the contract comes before its change orders
    contract_date = clean_date(facts.get("contract_date"))
    if contract_date and date and contract_date > date:
        problems.append(Problem("contract_after_change_order", "error", ("date",),
                                f"the contract is dated {contract_date}, after the change order ({date})"))

    # approval agrees with the signatures
    required = [s for s in facts.get("signatures") or [] if isinstance(s, dict) and s.get("required", True)]
    status = values.get("approval_status")
    if status == "approved" and required and not all(s.get("signed") for s in required):
        missing = ", ".join(str(s.get("party")) for s in required if not s.get("signed"))
        problems.append(Problem("approved_but_unsigned", "error", ("approval_status",),
                                f"status is approved, but required signatures are missing: {missing}"))
    if status == "pending" and required and all(s.get("signed") for s in required):
        problems.append(Problem("signed_but_pending", "warning", ("approval_status",),
                                "every required signature is there, but the status is pending"))
    return problems


# =====================================================================================================
# 6. CONFIDENCE: agreement x model's own rating x evidence x check penalties
# =====================================================================================================

# Takes one model answer for one field and returns its cleaned value, quotes, page and self-rating
def read_answer(answer: dict, field: str) -> dict:
    raw = answer["fields"].get(field) or {}
    quotes = raw.get("evidence")
    quotes = [quotes] if isinstance(quotes, str) else quotes or []
    quotes = [q.strip() for q in quotes if isinstance(q, str) and q.strip()]
    value = clean_field(field, raw.get("value"), " ".join(quotes))
    try:
        own = min(max(float(raw.get("confidence")), 0.0), 1.0)
    except (TypeError, ValueError):
        own = 0.5
    if value is None and not is_blank(raw.get("value")):
        own = 0.0   # the model gave something we couldn't read: don't trust it
    return {"value": value, "quotes": quotes, "page": raw.get("page"), "own": own}


# Groups the repeated answers that say the same thing; the biggest group wins
def vote(field: str, readings: list[dict]) -> tuple[dict, list[dict]]:
    groups = []
    for r in readings:
        for g in groups:
            if matches(field, r["value"], g[0]["value"]):
                g.append(r)
                break
        else:
            groups.append([r])
    winners = max(groups, key=lambda g: (len(g), sum(r["own"] for r in g), g[0]["value"] is not None))
    best = max(winners, key=lambda r: (bool(r["quotes"]), r["own"]))
    return best, winners


# Combines the answers into the final output (values, confidences, needs_review) plus an explanation
def build_output(answers: list[dict], pages) -> tuple[dict, list[str]]:
    result, explain = {}, []
    for field in FIELDS:
        readings = [read_answer(a, field) for a in answers]
        best, winners = vote(field, readings)
        agreement = len(winners) / len(readings)
        own = sum(r["own"] for r in winners) / len(winners)
        evidence, why = evidence_score(field, best["value"], best["quotes"], best["page"], pages)
        result[field] = {"value": best["value"], "confidence": agreement * own * evidence}
        explain.append(f"{field:21} {json.dumps(best['value'])[:30]:30} agree {len(winners)}/{len(readings)}  "
                       f"model {own:.2f}  evidence {evidence:.2f} ({why})")

    # the supporting facts come from the answer that agrees most with the winning values
    facts = max(answers, key=lambda a: sum(matches(f, read_answer(a, f)["value"], result[f]["value"])
                                           for f in FIELDS)).get("facts") or {}

    problems = check({f: result[f]["value"] for f in FIELDS}, facts)
    for p in problems:
        for field in p.fields:
            result[field]["confidence"] *= PENALTY[p.level]
        explain.append(f"check failed ({p.level}, x{PENALTY[p.level]} on {', '.join(p.fields) or '-'}): {p.message}")
    for field in FIELDS:
        result[field]["confidence"] = round(result[field]["confidence"], 3)

    reasons = [f"{p.rule}: {p.message}" for p in problems if p.level == "error"]
    reasons += [f"low confidence in {f}: {result[f]['value']!r} ({result[f]['confidence']})"
                for f in FIELDS if result[f]["confidence"] < REVIEW_BELOW]
    result["needs_review"] = bool(reasons)
    result["review_reasons"] = reasons
    return result, explain


# =====================================================================================================
# 7. SCHEMA CHECK, THEN PRINT
# =====================================================================================================

SCHEMA = json.loads((HERE / "schema" / "change_order.schema.json").read_text())
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)


# Lists every way a result breaks the schema; an empty list means it's valid
def schema_errors(result: dict) -> list[str]:
    errors = []
    for e in sorted(VALIDATOR.iter_errors(result), key=lambda e: list(e.path)):
        where = ".".join(str(p) for p in e.path) or "(top level)"
        errors.append(f"{where}: {e.message}")
    return errors


# Stops the program with an error if the result doesn't follow the schema
def check_output(result: dict) -> None:
    errors = schema_errors(result)
    if errors:
        raise ValueError("output does not match the schema:\n  " + "\n  ".join(errors))


# Runs the whole pipeline on one file: read, ask the model 3 times, combine, check, return the result
def extract(path: str, explain: bool = False) -> dict:
    pages = load_document(path)
    print(f"[extract] {path}: {len(pages)} page(s), asking {which_model()} x{SAMPLES}", file=sys.stderr)
    with ThreadPoolExecutor(max_workers=SAMPLES) as pool:
        answers = list(pool.map(lambda i: ask_model(pages, sample=i), range(SAMPLES)))
    result, lines = build_output(answers, pages)
    if explain:
        print("\n".join(lines), file=sys.stderr)
    check_output(result)   # the standard: nothing is printed unless it passes
    return result


# Command line: python extract.py FILE [--explain] prints the JSON for FILE
def main():
    args = sys.argv[1:]
    if not args or args[0].startswith("-"):
        sys.exit("usage: python extract.py FILE [--explain]")
    result = extract(args[0], explain="--explain" in args)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
