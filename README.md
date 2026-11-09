# Credit Cycle Monitor

Where the US credit cycle stands right now: six FRED indicators combined into a real-time phase call (Early, Mid, Late, Downturn), with the historical record of what followed each phase since 1980.

## Model

- **Inputs:** Baa–Treasury spread, bank lending standards (Fed SLOOS), C&I loan delinquencies, profits/GDP, real capex growth, corporate debt growth relative to GDP. All are stationary transforms, with no nominal dollar levels.
- **No look-ahead:** publication lags are applied, z-scores use expanding windows, smoothing is one-sided, and unpublished data is excluded, never carried forward. A past phase call never changes when new data arrives (apart from FRED's own revisions).
- **Health** = equal-weighted mean of the z-scores (one-sided EWMA). **Momentum** = 2-quarter change. The phase is the quadrant they fall in.

The site shows the latest call, a phase clock, history with NBER recessions and the S&P 500, every indicator with its own z-score and phase, and a table of what followed each phase (recession within 4 quarters, next-4-quarter S&P returns).

## Run

```bash
python fetch_data.py          # rebuilds credit_cycle_data.json (standard library only)
python -m http.server 8000    # then open http://localhost:8000
```

Set `FRED_API_KEY` to use the official FRED API; without it the script reads FRED's public CSV endpoint. A GitHub Action refreshes the data every Monday. Add `FRED_API_KEY` as a repository secret for the most reliable runs.

Not investment advice.
