PY ?= .venv/bin/python

# Optional: put LLM_API_KEY / LLM_BASE_URL / LLM_MODEL in a .env file (git-ignored) instead of exporting them
-include .env
export

.PHONY: setup extract samples compare test

# Create the Python environment and install the libraries
setup:
	python3 -m venv .venv
	.venv/bin/pip install -q -r requirements.txt

# make extract FILE=pdf/CO-01.pdf  ->  prints the JSON for one document
extract:
	@test -n "$(FILE)" || (echo "usage: make extract FILE=<path>" >&2; exit 2)
	@$(PY) extract.py "$(FILE)"

# Run every PDF in pdf/ and save the results in outputs/
samples:
	@mkdir -p outputs
	@for f in pdf/*.pdf; do n=$$(basename "$$f" .pdf); $(PY) extract.py "$$f" > "outputs/$$n.json" || exit 1; done

# Score outputs/ against the answer key in expected/
compare:
	@$(PY) compare.py outputs

# Run the tests (no model calls, no key needed)
test:
	@$(PY) -m pytest -q
