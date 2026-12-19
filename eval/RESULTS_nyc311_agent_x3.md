# Evaluation results (nyc311, agent)

- Model: `gpt-4o-mini`
- Mode: agent
- Run: 2026-12-18 19:38
- Average tool calls per question: 4.8
- Runs: 3 (scores: 14, 15, 14)
- **Average: 14.3/15 (96%)**

| Difficulty | Correct (all runs combined) |
|---|---|
| easy | 15/15 |
| medium | 18/18 |
| hard | 10/12 |

## Failures

- #314 For each borough, what percentage of requests are noise complaints? (failed 2/3 runs)
