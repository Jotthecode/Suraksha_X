# Crime-risk Random Forest on real NCRB data - Evaluation Report

Generated: 2026-12-05T11:12:01.629096+00:00

Data: NCRB district-wise crimes against women + Census 2011 (Mendeley DOI 10.17632/whrdh8c5zb.1, CC BY 4.0).

Task: forecast next reported year's risk class (rate per 100k women) from earlier years + census. Train target years 2002-2015 (n=5871); test target years [2019, 2020] (n=984, never seen in training).

Risk classes: terciles of the training rate, cut-offs [20.86, 39.31] crimes per 100,000 women.

| metric | value |
|---|---|
| accuracy | 0.7703 |
| weighted F1 | 0.7646 |
| macro F1 | 0.7192 |
| macro AUC-ROC (OvR) | 0.9021 |
| baseline: last year's class (accuracy / weighted F1) | 0.7724 / 0.7696 |

| class | precision | recall | F1 | support |
|---|---|---|---|---|
| Low Risk | 0.819 | 0.592 | 0.687 | 206 |
| Medium Risk | 0.596 | 0.591 | 0.594 | 252 |
| High Risk | 0.832 | 0.926 | 0.877 | 526 |

Confusion matrix (rows true, cols predicted: Low, Medium, High):
```
    Low Risk   122    68    16
 Medium Risk    21   149    82
   High Risk     6    33   487
```

Feature importances:

- rate_prev: 0.352
- rate_prev2: 0.213
- rate_hist_mean: 0.185
- rate_trend: 0.051
- share_cruelty: 0.038
- share_dowry: 0.038
- share_assault: 0.037
- share_rape: 0.036
- share_kidnap: 0.036
- years_since_prev: 0.014
