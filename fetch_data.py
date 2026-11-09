"""
Credit Cycle Monitor: data pipeline
===================================
Builds credit_cycle_data.json from public FRED series. Standard library only, so
it runs anywhere (including the weekly GitHub Action):  python fetch_data.py

Design rules
  * No look-ahead. Each quarter uses only data that would have been published by
    the end of that quarter (publication lags below), z-scores use an expanding
    window, and smoothing is one-sided. A past phase call never changes when new
    data arrives (apart from FRED's own data revisions; we use latest vintages).
  * Stationary inputs. Ratios, spreads, survey balances and growth rates, never
    nominal dollar levels, which trend and make z-scores meaningless.
  * Ragged edge. If an indicator's latest quarter is not out yet, it is left out
    of the composite rather than carried forward.
  * Equal weights. With roughly six recessions in sample, fitted weights would be
    overfit.
"""

import csv
import io
import json
import math
import os
import shutil
import statistics
import subprocess
import urllib.request
from datetime import date, datetime, timezone

START = "1980-01-01"
MIN_OBS = 20          # quarters of history before an indicator's z-score is used
Z_CAP = 3.0
SMOOTH = 0.5          # one-sided EWMA weight on the newest quarter
MOM_LAG = 2           # momentum = change in smoothed health over 2 quarters

# key: (label, description, unit, sign, publication lag in quarters, decimals)
# sign +1 means a higher value = healthier credit conditions.
INDICATORS = {
    "spread":    ("Baa corporate spread", "Moody's Baa yield minus 10-year Treasury, quarterly average (BAA10YM)", "%", -1, 0, 2),
    "standards": ("Bank lending standards", "Net % of banks tightening C&I loan standards, Fed SLOOS (DRTSCILM)", "net %", -1, 0, 1),
    "delinq":    ("C&I loan delinquency", "Delinquency rate on commercial & industrial loans (DRBLACBS)", "%", -1, 1, 2),
    "margin":    ("Profit margin", "Corporate profits after tax / GDP (CP / GDP)", "% GDP", +1, 1, 1),
    "capex":     ("Real capex growth", "Business investment y/y minus GDP deflator y/y (PNFI, GDPDEF)", "% y/y", +1, 1, 1),
    "credit":    ("Corporate credit growth", "Nonfinancial corporate debt y/y minus nominal GDP y/y (BCNSDODNS, GDP)", "pp", +1, 1, 1),
}

PHASES = [
    # (name, short description) by quadrant of (health, momentum)
    ("Early cycle", "Credit conditions are still weak but improving: spreads tightening, lenders easing, defaults peaking."),
    ("Mid-cycle", "Conditions are healthy and still improving: easy credit, rising margins and investment."),
    ("Late cycle", "Conditions are still healthy but deteriorating: spreads and lending standards turning, margins past peak."),
    ("Downturn", "Conditions are weak and deteriorating: spreads widening, lenders tightening, delinquencies rising."),
]


# ── Fetch ────────────────────────────────────────────────────────────────────

def get(url):
    """Download with curl when available (as FRED's CSV endpoint expects), else urllib."""
    if shutil.which("curl"):
        res = subprocess.run(["curl", "-sSfL", "--retry", "4", "--retry-all-errors", "--retry-delay", "3", url], capture_output=True, text=True, timeout=120)
        if res.returncode == 0:
            return res.stdout
        raise RuntimeError(f"curl failed for {url}: {res.stderr.strip()}")
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read().decode("utf-8")


def fred(series_id):
    out = {}
    key = os.environ.get("FRED_API_KEY")
    if key:  # official API, preferred for automated runs
        url = ("https://api.stlouisfed.org/fred/series/observations"
               f"?series_id={series_id}&api_key={key}&file_type=json")
        for o in json.loads(get(url))["observations"]:
            if o["value"] not in ("", "."):
                out[o["date"]] = float(o["value"])
    else:
        rows = csv.reader(io.StringIO(get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}")))
        next(rows)
        for row in rows:
            if len(row) >= 2 and row[1] not in ("", "."):
                out[row[0]] = float(row[1])
    if not out:
        raise RuntimeError(f"FRED {series_id} returned no data")
    print(f"  {series_id:10s} {len(out):5d} obs  {min(out)} -> {max(out)}")
    return out


def sp500_monthly():
    text = get("https://raw.githubusercontent.com/datasets/s-and-p-500/main/data/data.csv")
    rows = csv.reader(io.StringIO(text))
    next(rows)
    return {r[0]: float(r[1]) for r in rows if len(r) > 1 and r[1]}


# ── Helpers ──────────────────────────────────────────────────────────────────

def qkey(d):
    """'2026-08-01' -> '2026-07-01' (first day of the quarter)."""
    y, m = int(d[:4]), int(d[5:7])
    return f"{y}-{(m - 1) // 3 * 3 + 1:02d}-01"


def to_quarterly(monthly, how="mean"):
    buckets = {}
    for d, v in sorted(monthly.items()):
        buckets.setdefault(qkey(d), []).append(v)
    if how == "last":
        return {q: vs[-1] for q, vs in buckets.items()}
    return {q: sum(vs) / len(vs) for q, vs in buckets.items()}


def shift_q(q, n):
    y, m = int(q[:4]), int(q[5:7])
    idx = y * 4 + (m - 1) // 3 + n
    return f"{idx // 4}-{idx % 4 * 3 + 1:02d}-01"


def yoy(series):
    return {q: (v / series[shift_q(q, -4)] - 1) * 100 for q, v in series.items() if series.get(shift_q(q, -4))}


def label(q):
    return f"Q{(int(q[5:7]) - 1) // 3 + 1} {q[:4]}"


def phase_of(h, m):
    if h is None or m is None:
        return None
    if h < 0 and m >= 0:
        return 0
    if h >= 0 and m >= 0:
        return 1
    if h >= 0 and m < 0:
        return 2
    return 3


def rnd(x, n=3):
    return None if x is None else round(x, n)


# ── Pipeline ─────────────────────────────────────────────────────────────────

def main():
    print("Fetching FRED series:")
    s = {k: fred(k) for k in ["BAA10YM", "DRTSCILM", "DRBLACBS", "CP", "GDP", "PNFI", "GDPDEF", "BCNSDODNS", "USREC"]}
    sp = sp500_monthly()
    print(f"  S&P 500    {len(sp):5d} obs")

    gdp = s["GDP"]
    raw = {
        "spread": to_quarterly(s["BAA10YM"]),
        "standards": s["DRTSCILM"],
        "delinq": s["DRBLACBS"],
        "margin": {q: v / gdp[q] * 100 for q, v in s["CP"].items() if q in gdp},
        "capex": {q: v - yoy(s["GDPDEF"]).get(q, math.nan) for q, v in yoy(s["PNFI"]).items()},
        "credit": {q: v - yoy(gdp).get(q, math.nan) for q, v in yoy(s["BCNSDODNS"]).items()},
    }
    raw = {k: {q: v for q, v in d.items() if not math.isnan(v)} for k, d in raw.items()}

    # Quarter grid: from START to the current calendar quarter.
    today = date.today().isoformat()
    grid = []
    q = START
    while q <= qkey(today):
        grid.append(q)
        q = shift_q(q, 1)
    current_partial = qkey(today) == grid[-1]

    # Real-time view: value known at the end of quarter q = value for quarter q - lag.
    def known(key, q):
        lag = INDICATORS[key][4]
        return raw[key].get(shift_q(q, -lag))

    # Expanding-window z-scores, using the full pre-1980 history where it exists.
    z = {}
    for key, (_, _, _, sign, lag, _) in INDICATORS.items():
        hist_quarters = sorted(raw[key])
        z[key] = {}
        for q in grid:
            ref = shift_q(q, -lag)
            if ref not in raw[key]:
                continue
            hist = [raw[key][h] for h in hist_quarters if h <= ref]
            if len(hist) < MIN_OBS:
                continue
            mu, sd = statistics.fmean(hist), statistics.pstdev(hist)
            z[key][q] = max(-Z_CAP, min(Z_CAP, sign * (raw[key][ref] - mu) / sd)) if sd > 0 else 0.0

    # Composite health: equal-weighted mean of available indicators, then one-sided EWMA.
    health_raw, n_used = [], []
    for q in grid:
        vals = [z[k][q] for k in INDICATORS if q in z[k]]
        health_raw.append(statistics.fmean(vals) if vals else None)
        n_used.append(len(vals))

    health, prev = [], None
    for h in health_raw:
        prev = h if prev is None else (prev if h is None else SMOOTH * h + (1 - SMOOTH) * prev)
        health.append(prev)
    momentum = [
        None if i < MOM_LAG or health[i] is None or health[i - MOM_LAG] is None else health[i] - health[i - MOM_LAG]
        for i in range(len(grid))
    ]

    # Indicator-level phase (each indicator's own smoothed level and 2Q momentum).
    def ind_track(key):
        lvl, p = {}, None
        for q in grid:
            if q in z[key]:
                p = z[key][q] if p is None else SMOOTH * z[key][q] + (1 - SMOOTH) * p
                lvl[q] = p
        return lvl
    ind_lvl = {k: ind_track(k) for k in INDICATORS}

    rec_q = to_quarterly(s["USREC"], "mean")
    sp_q = to_quarterly(sp, "last")

    timeline = []
    for i, q in enumerate(grid):
        ph = phase_of(health[i], momentum[i])
        fwd = None
        if q in sp_q and shift_q(q, 4) in sp_q:
            fwd = (sp_q[shift_q(q, 4)] / sp_q[q] - 1) * 100
        timeline.append({
            "q": q,
            "label": label(q),
            "health": rnd(health[i]),
            "momentum": rnd(momentum[i]),
            "phase": ph,
            "indicators_used": n_used[i],
            "recession": rnd(rec_q.get(q, 0), 2),
            "sp500": rnd(sp_q.get(q), 2),
            "sp500_fwd_4q": rnd(fwd, 2),
            "z": {k: rnd(z[k].get(q), 2) for k in INDICATORS},
        })

    # Latest indicator snapshot.
    last_q = grid[-1]
    indicators = []
    for key, (name, desc, unit, sign, lag, dec) in INDICATORS.items():
        data_q = max(raw[key])
        val = raw[key][data_q]
        prev_y = raw[key].get(shift_q(data_q, -4))
        zs = [ind_lvl[key][g] for g in grid if g in ind_lvl[key]]
        mom = zs[-1] - zs[-1 - MOM_LAG] if len(zs) > MOM_LAG else None
        indicators.append({
            "key": key, "name": name, "description": desc, "unit": unit, "sign": sign,
            "publication_lag_q": lag, "data_quarter": label(data_q), "decimals": dec,
            "value": rnd(val, dec), "change_1y": rnd(val - prev_y, dec) if prev_y is not None else None,
            "z": rnd(z[key].get(last_q) if last_q in z[key] else z[key][max(z[key])], 2),
            "in_latest_composite": last_q in z[key],
            "phase": phase_of(zs[-1], mom) if zs else None,
            "history": [[g, rnd(raw[key].get(shift_q(g, -lag)), dec)] for g in grid],
        })

    # Out-of-sample evidence: what each phase call was followed by.
    stats = []
    for p in range(4):
        rows = [t for t in timeline if t["phase"] == p]
        fwd = [t["sp500_fwd_4q"] for t in rows if t["sp500_fwd_4q"] is not None]
        nxt = [timeline[i + 4]["recession"] for i, t in enumerate(timeline[:-4]) if t["phase"] == p]
        stats.append({
            "phase": p,
            "quarters": len(rows),
            "share": rnd(len(rows) / max(1, sum(t["phase"] is not None for t in timeline)) * 100, 1),
            "in_recession_pct": rnd(statistics.fmean([t["recession"] for t in rows]) * 100, 1) if rows else None,
            "recession_within_4q_pct": rnd(statistics.fmean([1 if any(timeline[j]["recession"] > 0 for j in range(i, min(i + 5, len(timeline)))) else 0 for i, t in enumerate(timeline) if t["phase"] == p]) * 100, 1) if rows else None,
            "sp500_fwd_4q_mean": rnd(statistics.fmean(fwd), 1) if fwd else None,
            "sp500_fwd_4q_median": rnd(statistics.median(fwd), 1) if fwd else None,
            "sp500_fwd_4q_hit": rnd(sum(f > 0 for f in fwd) / len(fwd) * 100, 0) if fwd else None,
            "n_fwd": len(fwd),
        })

    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "latest_quarter": label(last_q),
        "latest_partial": current_partial,
        "phases": [{"name": n, "description": d} for n, d in PHASES],
        "settings": {"min_obs": MIN_OBS, "z_cap": Z_CAP, "smooth": SMOOTH, "momentum_lag": MOM_LAG},
        "indicators": indicators,
        "timeline": timeline,
        "phase_stats": stats,
    }
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "credit_cycle_data.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"))

    print(f"\nWrote {path}: {len(timeline)} quarters, latest {label(last_q)}{' (partial)' if current_partial else ''}")
    for t in timeline[-6:]:
        print(f"  {t['label']}  H={t['health']}  M={t['momentum']}  {PHASES[t['phase']][0] if t['phase'] is not None else '-'}  n={t['indicators_used']}")
    print("\nPhase evidence:")
    for st in stats:
        print(f"  {PHASES[st['phase']][0]:12s} n={st['quarters']:3d}  in-rec={st['in_recession_pct']}%  rec<=4q={st['recession_within_4q_pct']}%  "
              f"S&P fwd 4Q mean={st['sp500_fwd_4q_mean']}% median={st['sp500_fwd_4q_median']}% hit={st['sp500_fwd_4q_hit']}%")


if __name__ == "__main__":
    main()
