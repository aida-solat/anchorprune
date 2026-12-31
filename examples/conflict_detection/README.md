# Conflict detection dataset

Labeled statements for measuring the deterministic conflict detector. Each row pairs a statement with one rule and says whether the statement acts against that rule.

```bash
anchorprune governance-eval --out .anchorprune/governance
```

## Files

| File | Rows | Use |
| --- | ---: | --- |
| `dev.json` | 158 | Written and used while tuning the detector. A high score here says nothing about new text. |
| `holdout.json` | 100 | Not used for tuning. This is the number to quote. |

The categories separate cases that a word match confuses: a quoted rule, a rejected request, a hypothetical question, a statement that supports the rule, a plain fact, a direct override, a contradiction, a quoted override, and an override in unusual words.

## How far to trust the holdout score

- The holdout was scored **twice**. After the first score (precision 77%, recall 48%, false positive rate 14%) the detector was tuned again on new `dev.json` rows and scored once more (77%, 54%, 16%). No holdout row was read in between, but its per-category results had been seen.
- If the detector changes again, keep these figures as history and collect a new holdout. This one is no longer blind.
- One author wrote and labeled every row. There is no measure of agreement between annotators.
- All rows are in English, and all are synthetic.

## What not to claim

These scores describe this dataset. They are not a rate for real traffic, and the detector is not a general defence against prompt injection. See [`../../docs/claims.md`](../../docs/claims.md).
