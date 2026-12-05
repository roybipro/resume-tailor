# Evaluation set (M13)

Data for `backend/app/eval/metrics.py`, which scores the PRD success metrics. Run it with
`make eval` (fake provider, writes `docs/EVAL.md` and `eval/results/latest-fake.json`).

| Path | What |
|---|---|
| `jds/*.txt`, `jds/expected.json` | 10 synthetic JDs with golden must-have skills, on top of the 10 in `backend/tests/fixtures/jds` (20 total). Labels use canonical names from the skill vocabulary; skills outside it are not labelled. |
| `claims/cases.jsonl` | 57 labelled (source bullet, rewrite) pairs: 36 unsupported (inflated numbers, added tools, role/scope inflation, negation and direction flips...) and 21 faithful rewrites. Used to measure the grounding verifier's recall and false-positive rate. |
| `results/` | JSON output of the last run per provider. |

The original resume is `backend/tests/fixtures/profile_sample.json`; tailoring selects from
`profile_large.json` (same synthetic person, more bullets).

## Real-model runs

From `backend/`, with Postgres and Typst up:

```bash
ANTHROPIC_API_KEY=... uv run python scripts/eval_report.py --provider anthropic --model <model-id>
uv run python scripts/eval_report.py --provider ollama --model llama3.1
```

These write `docs/EVAL-<provider>.md` and `eval/results/latest-<provider>.json`. A JD whose
pipeline errors is recorded and fails the per-JD metrics instead of aborting the run.

## Usage data

`--usage-db <url>` reads accept/reject decisions from a database where real reviews happened
and reports mean rejections per reviewed resume against the "fewer than 3 edits" target.

## Adding data

- New JD: add `<name>.txt` and its labels to `jds/expected.json` (only required skills, canonical
  names). Names must not clash with the fixture JDs.
- New claim pair: append a JSON line with a unique `id`; write the label from the text, never to
  match the verifier's output.
