# Checking the QA judge

Original judge `gpt-6-luna` (the model under test) · second judge `gpt-6.2-sol` · same instructions, question, rubric and answer; only the model differs.

Runs graded by the LLM judge: 1059 of the QA runs (left out, graded without the judge: 21 declined or failed (graded without the judge)).
Re-graded by the second judge: 1059.

## Agreement between the two judges

| | gpt-6.2-sol: pass | gpt-6.2-sol: fail |
|---|---|---|
| gpt-6-luna: pass | 870 | 18 |
| gpt-6-luna: fail | 18 | 153 |

Agreement **96.6%**, Cohen's kappa **0.87** (36 disagreements).

- baseline: agreement 95.8%, kappa 0.85, original passed 432, second passed 434 of 520
- agent: agreement 97.4%, kappa 0.90, original passed 456, second passed 454 of 539

## QA results under each judge

Runs the judge did not grade (declined, unanswerable) keep their original outcome.

| Judge | Baseline accuracy | Agent accuracy | Lead | Baseline pass^3 | Agent pass^3 |
|---|---|---|---|---|---|
| gpt-6-luna | 81.1% | 84.9% | +3.9 pts | 74.7% | 79.5% |
| gpt-6.2-sol | 81.4% | 84.6% | +3.2 pts | 75.3% | 78.9% |

## Agreement with people

66 runs pre-labelled by an AI model (Claude) under written labelling rules, then reviewed item by item by two team members, who both confirmed every label; the review was not blind and not independent of the AI labels (36 the judges disagreed on, 30 sampled where they agreed).

- gpt-6-luna vs people, all labelled runs: 42/66 (63.6%) · kappa 0.27 · failed runs people passed: 23 · passed runs people failed: 1
- gpt-6.2-sol vs people, all labelled runs: 40/66 (60.6%) · kappa 0.21 · failed runs people passed: 24 · passed runs people failed: 2
- Where the judges disagreed, people sided with gpt-6-luna on 19 and with gpt-6.2-sol on 17 of 36
- Where the judges agreed, people agreed with them on 23/30 (76.7%)
