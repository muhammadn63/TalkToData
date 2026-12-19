# Evaluation results (nyc311, hybrid)

- Model: `gpt-4o-mini`
- Mode: hybrid
- Run: 2026-12-18 19:42
- Average tool calls per question: 4.0
- Runs: 3 (scores: 14, 13, 15)
- **Average: 14.0/15 (93%)**

| Difficulty | Correct (all runs combined) |
|---|---|
| easy | 15/15 |
| medium | 17/18 |
| hard | 10/12 |

## Failures

- #314 For each borough, what percentage of requests are noise complaints? (failed 2/3 runs)
- #308 How many noise complaints were there in each borough? (failed 1/3 runs)
