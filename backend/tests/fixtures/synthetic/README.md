# Synthetic screenplay evaluation fixtures

These are original scripts with manually labeled changes. The generator renders the scripts and computes offsets from the labeled excerpts without consulting a model. Regenerate the PDFs and label catalog from `backend/` with `uv run --locked python tests/fixtures/synthetic/build_fixtures.py`.

Each label can cite multiple spans across physical PDF pages. Offsets count Unicode code points in the page text after splitting on whitespace and joining tokens with one space. The first offset is inclusive and the end offset is exclusive. Map predicted block spans to that same page coordinate system before scoring.

Match predictions to expected events of the same category when at least one span overlaps on the same page. Maximize the number of one-to-one matches, then maximize total overlap length across matched spans. Use source order to break remaining ties. Count unmatched predictions as false positives and unmatched expected events as misses. Report predictions overlapping the dialogue-only negatives separately. A repeated prediction cannot match an already matched event.

Use the screenplay and prose fixtures for tuning. Reserve the holdout fixture and its labels for evaluation.
