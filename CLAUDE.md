# CivicScope

Public construction tracker. FastAPI, SQLite and plain JavaScript with no build step. Read
README.md for the product rules and file map.

## Commands

```
python -m civicscope demo                  # made-up data, resets data/demo.db
python -m civicscope refresh               # live Los Angeles data, up to a few minutes
python -m civicscope serve
python -m pytest -q                        # about 3 seconds, no network
python -m pytest -q tests/test_ui.py       # needs playwright; CIVICSCOPE_TEST_BROWSER sets the browser path
```

## Rules that must hold

- `resolve.py` is a pure function and the only place that decides events and status. Never
  write `stage`, `status_since` or `events` anywhere else.
- `ledger.ingest` then `ledger.settle` is the only write path. Refresh, manual evidence and
  corrections all use it.
- Who may confirm what lives in `vocab.py`. Do not special-case it elsewhere.
- Every claim carries words found in its document (`is_verbatim`). This applies to any AI
  extractor too, which must return `ClaimDraft` objects like `extract.py`.
- Planned dates and news never move a status. A failed check never changes a project.
- When the matcher is unsure, it asks (`review_items`). Prefer a question to a wrong match.
- A refresh over unchanged documents must record zero changes.
- Obey refusals and robots.txt. Do not add a source that needs a workaround. Do not request or
  store the names of private individuals.
- Page scripts build text with `h()` in `static/js/lib.js`, never `innerHTML`. The content
  policy blocks inline scripts and styles.

## Notes

- `demo_data/scenario.json` drives the acceptance tests. Changing the story changes them.
- The city portal is slow to sort grouped inspection rows, so that query is unsorted on purpose.
- Schema changes after release need a new step in `MIGRATIONS` in `db.py`.
- Works on Windows: use `encoding="utf-8"` for files, and close connections before deleting a database.
