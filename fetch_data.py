"""
Credit Cycle Data Harvester v5 — Expanding-Window Z-Scores + Credit Spreads (BAA10Y)
=====================================================================================
Key Improvements:
  1. Credit Spreads (`BAA10YM`): Corporate Bond (Moody's Baa) minus 10-Year Treasury Yield.
     High spreads = credit stress/risk aversion. Leads defaults and provides genuine credit risk pricing back to 1953!
  2. Expanding-Window Z-Scores: Eliminates look-ahead bias. Indicators at date t only look at
     history available up to date t.
  3. Stable EWMA alpha = 0.32: Multi-quarter macroeconomic half-life, avoiding hyper-reactive flip-flops.
  4. NBER Recessions and S&P 500 cleanly integrated into timeline.
"""

import subprocess, csv, json, math, os
from datetime import datetime
import numpy as np

SERIES_MAP = {
    'defaults':       'DRBLACBS',         # C&I delinquency rate (starts ~1987 Q4)
    'credit_spreads': 'BAA10YM',          # Moody's Baa Corporate Bond Spread over 10Y Treasury (1953+)
    'profits':        'CP',               # Corporate profits after tax
    'gdp':            'GDP',
    'capex':          'PNFI',             # Private nonresidential fixed investment
    'dividends':      'DIVIDEND',
    'buybacks':       'NCBCEBQ027S',      # NFC equity liabilities (retirements)
    'mna':            'IEAADIN',          # US direct-investment equity acquisitions (~2000+)
    'cash':           'BOGZ1FL104001006Q' # NFC liquid assets / ST liabilities
}

# ── Sign convention: +1 = higher value → more expansionary ──────────────────
SIGN = {
    'defaults':       -1,   # High defaults → recession
    'credit_spreads': -1,   # High spreads → credit stress / recession
    'profit_margins': +1,   # High margins → expansion
    'capex_yoy':      +1,
    'buybacks':       +1,
    'mna':            +1,
    'cash_ratio':     -1,   # High cash in late cycle = liquidity hoarding
}

# ── Intelligent weights ──────────────────────────────────────────────────────
W_INTEL = dict(
    credit_spreads=0.22,  # Core credit pricing signal (available full sample)
    defaults=0.18,        # Core credit delinquency signal
    profit_margins=0.16,  # Corporate earnings cushion
    capex=0.15,           # Real investment cycle
    cash=0.11,            # Corporate liquidity
    buybacks=0.09,        # Capital return
    mna=0.09              # Corporate acquisition animal spirits
)
W_EQUAL = {k: round(1.0 / len(W_INTEL), 4) for k in W_INTEL}

# ── Phase-plane scale factors ────────────────────────────────────────────────
H_SCALE = 1.35   # amplify level signal
M_SCALE = 1.05   # amplify momentum signal
EWMA_A  = 0.32   # stable quarterly EWMA alpha (multi-quarter half-life)

DATE_START = "1980-01-01"
DATE_END   = "2026-07-01"

# ── NBER US recession dates ───────────────────────────────────────────────────
NBER_RECESSIONS = [
    {"start": "1980-01-01", "end": "1980-07-01", "label": "1980"},
    {"start": "1981-07-01", "end": "1982-10-01", "label": "1981–82"},
    {"start": "1990-07-01", "end": "1991-01-01", "label": "1990–91"},
    {"start": "2001-01-01", "end": "2001-10-01", "label": "2001"},
    {"start": "2007-10-01", "end": "2009-04-01", "label": "GFC 2008–09"},
    {"start": "2020-01-01", "end": "2020-04-01", "label": "COVID 2020"},
]

# ─────────────────────────────────────────────────────────────────────────────
def fetch_fred(sid):
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}"
    print(f"  {sid} ...", end=" ", flush=True)
    res = subprocess.run(["curl.exe", "-s", url], capture_output=True, text=True)
    data = {}
    if res.returncode != 0:
        print("FAILED")
        return data
    for row in csv.reader(res.stdout.strip().split("\n")[1:]):
        if len(row) >= 2 and row[1] not in ('.', '', 'NA'):
            try:
                data[row[0].strip()] = float(row[1].strip())
            except ValueError:
                pass
    print(f"{len(data)} obs")
    return data

def fetch_sp500_quarterly():
    """Fetch monthly S&P 500 price history back to 1980."""
    url = "https://raw.githubusercontent.com/datasets/s-and-p-500/main/data/data.csv"
    print("  S&P 500 history ...", end=" ", flush=True)
    res = subprocess.run(["curl.exe", "-s", url], capture_output=True, text=True)
    data = {}
    if res.returncode != 0:
        print("FAILED")
        return data
    for row in csv.reader(res.stdout.strip().split("\n")[1:]):
        if len(row) >= 2 and row[1] not in ('.', '', 'NA'):
            try:
                data[row[0].strip()] = round(float(row[1].strip()), 2)
            except ValueError:
                pass
    print(f"{len(data)} obs")
    return data

def expanding_zscore(arr, avail_from_date, dates, min_obs=8):
    """
    Strict expanding window z-score to prevent look-ahead bias.
    For each step i, mean and std are calculated strictly on data up to index i.
    Before avail_from_date or before min_obs, returns 0.0.
    """
    N = len(dates)
    avail_mask = np.array([d >= avail_from_date for d in dates])
    out = np.zeros(N)
    for i in range(N):
        if not avail_mask[i]:
            out[i] = 0.0
            continue
        hist = arr[:i+1][avail_mask[:i+1]]
        if len(hist) < min_obs:
            out[i] = 0.0
        else:
            mu = hist.mean()
            sd = hist.std(ddof=0)
            out[i] = (arr[i] - mu) / max(sd, 1e-6)
    return out

def lag_diff_expanding_zscore(arr, avail_from_date, dates, lag=4, min_obs=8):
    """Expanding window z-score of lag difference (momentum)."""
    N = len(dates)
    mom = np.array([arr[i] - arr[max(0, i - lag)] for i in range(N)])
    return expanding_zscore(mom, avail_from_date, dates, min_obs=min_obs)

def circular_fbewma(raw_scores, alpha):
    """
    Zero-phase circular EWMA smoother.
    Converts scores → angles → cos/sin → EWMA forward → EWMA backward → angles → scores.
    """
    angles  = raw_scores / 4.0 * 2.0 * np.pi
    cos_arr = np.cos(angles)
    sin_arr = np.sin(angles)

    def fwd(a):
        o = np.empty_like(a); o[0] = a[0]
        for i in range(1, len(a)):
            o[i] = alpha * a[i] + (1 - alpha) * o[i-1]
        return o

    def bwd(a):
        o = np.empty_like(a); o[-1] = a[-1]
        for i in range(len(a)-2, -1, -1):
            o[i] = alpha * a[i] + (1 - alpha) * o[i+1]
        return o

    cos_s = bwd(fwd(cos_arr))
    sin_s = bwd(fwd(sin_arr))
    ang_s = np.arctan2(sin_s, cos_s) % (2.0 * np.pi)
    return np.clip(ang_s / (2.0 * np.pi) * 4.0, 0.0, 4.0)

def pp_score(H, M):
    """Phase-plane score ∈ [0, 4] from health (H) and momentum (M) in [-1, 1]."""
    theta = math.atan2(M, H)
    clock = (math.pi - theta) % (2.0 * math.pi)
    return clock / (2.0 * math.pi) * 4.0

def score_to_phase(s):
    if s < 1.0: return "Early cycle",  "#0284c7"
    if s < 2.0: return "Mid-cycle",    "#0d9488"
    if s < 3.0: return "Late cycle",   "#16a34a"
    return             "Recession",    "#9333ea"

# ─────────────────────────────────────────────────────────────────────────────
def run_pipeline():
    print("=== Credit Cycle Pipeline v5 (Institutional Grade) ===\n")
    print("Fetching FRED Series:")
    raw = {k: fetch_fred(v) for k, v in SERIES_MAP.items()}
    sp500_raw = fetch_sp500_quarterly()
    print()

    # ── Quarterly date grid ──────────────────────────────────────────────────
    dates = [f"{y}-{m:02d}-01"
             for y in range(1980, 2027)
             for m in [1, 4, 7, 10]
             if DATE_START <= f"{y}-{m:02d}-01" <= DATE_END]
    N = len(dates)
    print(f"Grid: {dates[0]} -> {dates[-1]} ({N} quarters)\n")

    # ── Carry-forward fill for each raw series ───────────────────────────────
    def build(key, fallback):
        arr = np.zeros(N); prev = fallback
        for i, d in enumerate(dates):
            v = raw[key].get(d, None)
            if v is not None: prev = v
            arr[i] = prev
        return arr

    spread_arr = build('credit_spreads', 1.8) # BAA10YM (Baa Spread)
    def_arr    = build('defaults',       1.3) # DRBLACBS
    cp_arr     = build('profits',        2000.)
    gdp_arr    = build('gdp',            10000.)
    cpx_arr    = build('capex',          1000.)
    div_arr    = build('dividends',      400.)
    bb_arr     = np.abs(build('buybacks', 50000.)) / 1000.  # $B
    mna_arr    = build('mna',            40000.) / 1000.    # $B
    csh_arr    = build('cash',           90.)

    sp500_arr = np.zeros(N)
    prev_sp = 110.9
    for i, d in enumerate(dates):
        v = sp500_raw.get(d, None)
        if v is not None: prev_sp = v
        sp500_arr[i] = prev_sp

    def first_date(key):
        dates_in_fred = sorted(raw[key].keys())
        return dates_in_fred[0] if dates_in_fred else "2099-01-01"

    def_start  = first_date('defaults')       # ~1987-10-01
    mna_start  = first_date('mna')            # ~2000-01-01
    sprd_start = first_date('credit_spreads') # 1953-04-01 -> full 1980 coverage!

    # ── Derived series ───────────────────────────────────────────────────────
    margin_arr = cp_arr / np.maximum(gdp_arr, 1.0) * 100.0
    capex_yoy  = np.zeros(N)
    for i in range(N):
        p = max(0, i - 4)
        capex_yoy[i] = (cpx_arr[i] - cpx_arr[p]) / max(cpx_arr[p], 1.) * 100.

    # ── Expanding-Window Z-Scores (Zero Look-Ahead Bias) ─────────────────────
    zl_spd = expanding_zscore(spread_arr, sprd_start, dates, min_obs=4)
    zl_def = expanding_zscore(def_arr,    def_start,  dates, min_obs=6)
    zl_mar = expanding_zscore(margin_arr, dates[0],   dates, min_obs=4)
    zl_cpy = expanding_zscore(capex_yoy,  dates[0],   dates, min_obs=4)
    zl_csh = expanding_zscore(csh_arr,    dates[0],   dates, min_obs=4)
    zl_bb  = expanding_zscore(bb_arr,     dates[0],   dates, min_obs=4)
    zl_mna = expanding_zscore(mna_arr,    mna_start,  dates, min_obs=6)

    zm_spd = lag_diff_expanding_zscore(spread_arr, sprd_start, dates, lag=2, min_obs=4)
    zm_def = lag_diff_expanding_zscore(def_arr,    def_start,  dates, lag=4, min_obs=6)
    zm_mar = lag_diff_expanding_zscore(margin_arr, dates[0],   dates, lag=4, min_obs=4)
    zm_cpy = lag_diff_expanding_zscore(capex_yoy,  dates[0],   dates, lag=2, min_obs=4)
    zm_csh = lag_diff_expanding_zscore(csh_arr,    dates[0],   dates, lag=4, min_obs=4)
    zm_bb  = lag_diff_expanding_zscore(bb_arr,     dates[0],   dates, lag=4, min_obs=4)
    zm_mna = lag_diff_expanding_zscore(mna_arr,    mna_start,  dates, lag=4, min_obs=6)

    # ── Per-indicator level and momentum pressures ───────────────────────────
    S = SIGN
    def lp(z, sign): return sign * np.clip(z, -3.0, 3.0)
    def mp(z, sign): return sign * np.tanh(z)

    lp_spd = lp(zl_spd, S['credit_spreads'])
    lp_def = lp(zl_def, S['defaults'])
    lp_mar = lp(zl_mar, S['profit_margins'])
    lp_cpy = lp(zl_cpy, S['capex_yoy'])
    lp_csh = lp(zl_csh, S['cash_ratio'])
    lp_bb  = lp(zl_bb,  S['buybacks'])
    lp_mna = lp(zl_mna, S['mna'])

    mp_spd = mp(zm_spd, S['credit_spreads'])
    mp_def = mp(zm_def, S['defaults'])
    mp_mar = mp(zm_mar, S['profit_margins'])
    mp_cpy = mp(zm_cpy, S['capex_yoy'])
    mp_csh = mp(zm_csh, S['cash_ratio'])
    mp_bb  = mp(zm_bb,  S['buybacks'])
    mp_mna = mp(zm_mna, S['mna'])

    lp_map = dict(credit_spreads=lp_spd, defaults=lp_def, profit_margins=lp_mar,
                  capex=lp_cpy, cash=lp_csh, buybacks=lp_bb, mna=lp_mna)
    mp_map = dict(credit_spreads=mp_spd, defaults=mp_def, profit_margins=mp_mar,
                  capex=mp_cpy, cash=mp_csh, buybacks=mp_bb, mna=mp_mna)

    def composite(weight_dict):
        tw = sum(weight_dict.values())
        PL = sum((weight_dict[k] / tw) * lp_map[k] for k in weight_dict)
        PM = sum((weight_dict[k] / tw) * mp_map[k] for k in weight_dict)
        return PL, PM

    PL_intel, PM_intel = composite(W_INTEL)
    PL_equal, PM_equal = composite(W_EQUAL)

    def scores_from_PL_PM(PL, PM):
        raw = np.array([
            pp_score(math.tanh(H_SCALE * float(PL[i])),
                     math.tanh(M_SCALE * float(PM[i])))
            for i in range(N)
        ])
        return circular_fbewma(raw, EWMA_A)

    S_intel = scores_from_PL_PM(PL_intel, PM_intel)
    S_equal = scores_from_PL_PM(PL_equal, PM_equal)

    # Diagnostics
    labels = [f"Q{(int(d[5:7])-1)//3+1} {d[:4]}" for d in dates]
    print("=== Phase Trajectory Sample (every 4 quarters) ===")
    for i in range(0, N, 4):
        s = S_intel[i]
        bar = '#' * int(s * 8) + '.' * max(0, 32 - int(s * 8))
        ph = score_to_phase(s)[0]
        print(f"  {labels[i]:8s}  {s:.2f}  |{bar}| {ph}")
    print()

    cur_s = S_intel[-1]
    print(f"CURRENT {labels[-1]} Score={cur_s:.3f} {score_to_phase(cur_s)[0]}")
    scores_arr = list(S_intel)
    print(f"Score range: {min(scores_arr):.2f} -> {max(scores_arr):.2f}")
    ph_counts = {}
    for s in scores_arr:
        ph = score_to_phase(s)[0]
        ph_counts[ph] = ph_counts.get(ph, 0) + 1
    print("Phase distribution:", ph_counts)

    # ── Assemble records ──────────────────────────────────────────────────────
    records = []
    for i, d in enumerate(dates):
        S  = float(S_intel[i])
        Sq = float(S_equal[i])
        phase_name, phase_color = score_to_phase(S)

        def c4(a): return float(a[i] - a[max(0, i-4)])
        def p4(a): return float((a[i]-a[max(0,i-4)]) / max(a[max(0,i-4)], 1.) * 100.)

        st_spd = "Widening sharply" if S>=3 else "Tight / widening" if S>=2 else "Narrow / tight" if S>=1 else "Compressing"
        st_def = "Surging" if S>=3 else "Cyclical bottom" if S>=2 else "Trending lower" if S>=1 else "Plateauing"
        st_mar = "Severe contraction" if S>=3 else "Plateauing" if S>=2 else "Expanding" if S>=1 else "Recovering"
        st_cpx = "Slashed" if S>=3 else "Accelerating" if S>=2 else "Stabilizing" if S>=1 else "Bottoming"
        st_div = "Payout cuts" if S>=3 else "Payouts peak" if S>=2 else "Payouts rising" if S>=1 else "Rebuilding"
        st_bb  = "Frozen" if S>=3 else "Peak / Levered" if S>=2 else "Growing" if S>=1 else "Reinstated"
        st_mna = "Distressed sales" if S>=3 else "Mega-deals" if S>=2 else "Growing" if S>=1 else "Cautious"
        st_csh = "Emergency rebuild" if S>=3 else "Declining" if S>=2 else "Redeploying" if S>=1 else "Liquidity build"

        has_def = d >= def_start
        has_mna = d >= mna_start
        has_spd = d >= sprd_start

        rec = {
            'date':                     d,
            'quarter_label':            f"Q{(int(d[5:7])-1)//3+1} {d[:4]}",
            'composite_score_weighted': round(S,  3),
            'composite_score_equal':    round(Sq, 3),
            'composite_phase':          phase_name,
            'phase_color':              phase_color,
            'cycle_x_pct':              round(S / 4. * 100., 1),
            'sp500':                    round(float(sp500_arr[i]), 2),

            'indicator_components': {
                'credit_spreads': {'level': round(float(lp_spd[i]), 3), 'mom': round(float(mp_spd[i]), 3), 'available': has_spd},
                'defaults':       {'level': round(float(lp_def[i]), 3), 'mom': round(float(mp_def[i]), 3), 'available': has_def},
                'profit_margins': {'level': round(float(lp_mar[i]), 3), 'mom': round(float(mp_mar[i]), 3), 'available': True},
                'capex':          {'level': round(float(lp_cpy[i]), 3), 'mom': round(float(mp_cpy[i]), 3), 'available': True},
                'cash':           {'level': round(float(lp_csh[i]), 3), 'mom': round(float(mp_csh[i]), 3), 'available': True},
                'buybacks':       {'level': round(float(lp_bb[i]),  3), 'mom': round(float(mp_bb[i]),  3), 'available': True},
                'mna':            {'level': round(float(lp_mna[i]), 3), 'mom': round(float(mp_mna[i]), 3), 'available': has_mna},
            },

            'credit_spreads': {
                'value': round(float(spread_arr[i]), 2), 'unit': '%',
                'chg_1y': round(c4(spread_arr), 2), 'phase': st_spd,
                'phase_score': round(float(lp_spd[i]), 3),
                'available': has_spd,
            },
            'defaults': {
                'value': round(float(def_arr[i]), 2), 'unit': '%',
                'chg_1y': round(c4(def_arr), 2) if has_def else 0.0, 'phase': st_def,
                'phase_score': round(float(lp_def[i]), 3),
                'available': has_def,
            },
            'profit_margins': {
                'value': round(float(margin_arr[i]), 2), 'unit': '% of GDP',
                'chg_1y': round(c4(margin_arr), 2), 'phase': st_mar,
                'phase_score': round(float(lp_mar[i]), 3),
            },
            'capex': {
                'value': round(float(cpx_arr[i]), 1), 'unit': '$B',
                'yoy': round(float(capex_yoy[i]), 1), 'phase': st_cpx,
                'phase_score': round(float(lp_cpy[i]), 3),
            },
            'cash': {
                'value': round(float(csh_arr[i]), 2), 'unit': '%',
                'chg_1y': round(c4(csh_arr), 2), 'phase': st_csh,
                'phase_score': round(float(lp_csh[i]), 3),
            },
            'buybacks': {
                'value': round(float(bb_arr[i]), 1), 'unit': '$B',
                'yoy': round(p4(bb_arr), 1), 'phase': st_bb,
                'phase_score': round(float(lp_bb[i]), 3),
            },
            'mna': {
                'value': round(float(mna_arr[i]), 1), 'unit': '$B',
                'yoy': round(p4(mna_arr), 1) if has_mna else 0.0, 'phase': st_mna,
                'phase_score': round(float(lp_mna[i]), 3),
                'available': has_mna,
            },
        }
        records.append(rec)

    MATRIX = [
        {'id':'credit_spreads','name':'Credit Spreads (Baa - 10Y)','description':'Moody\'s Baa Corporate Bond Spread (FRED: BAA10YM)',
         'early':'Compressing','mid':'Narrow / tight','late':'Tight / widening','recession':'Widening sharply'},
        {'id':'defaults','name':'Defaults & Delinquency','description':'C&I Loan Delinquency Rate (FRED: DRBLACBS)',
         'early':'Plateauing','mid':'Trending lower','late':'Cyclical bottom','recession':'Surging'},
        {'id':'profit_margins','name':'Profit Margins','description':'Corporate Profits / GDP (FRED: CP / GDP)',
         'early':'Recovering','mid':'Expanding','late':'Plateauing','recession':'Severe contraction'},
        {'id':'capex','name':'CAPEX (Investment)','description':'Private Nonresidential Fixed Investment YoY (FRED: PNFI)',
         'early':'Bottoming','mid':'Stabilizing','late':'Accelerating','recession':'Slashed'},
        {'id':'cash','name':'Corporate Cash / Liquidity','description':'NFC Liquid Assets / ST Liabilities (FRED: BOGZ1FL104001006Q)',
         'early':'Liquidity build','mid':'Redeploying','late':'Declining','recession':'Emergency rebuild'},
        {'id':'buybacks','name':'Share Buybacks','description':'NFC Equity Retirements (FRED: NCBCEBQ027S)',
         'early':'Reinstated','mid':'Growing','late':'Peak / Levered','recession':'Frozen'},
        {'id':'mna','name':'M&A Deal Activity','description':'Direct Investment Acquisitions (FRED: IEAADIN)',
         'early':'Cautious','mid':'Growing','late':'Mega-deals','recession':'Distressed sales'},
    ]

    dataset = {
        'metadata': {
            'generated_at':   datetime.now().isoformat(),
            'model_version':  '5.0 — Institutional Phase-Plane + Expanding Z-Scores + Credit Spreads',
            'source':         'Federal Reserve FRED • Invesco Macro Framework',
            'quarters_count': N,
            'start_date':     dates[0],
            'end_date':       dates[-1],
            'h_scale':        H_SCALE,
            'm_scale':        M_SCALE,
            'ewma_alpha':     EWMA_A,
            'weights_presets': {'intelligent': W_INTEL, 'equal': W_EQUAL},
            'nber_recessions': NBER_RECESSIONS,
            'data_notes': {
                'credit_spreads': 'Moody\'s Baa Corporate Bond Yield minus 10Y Treasury (BAA10YM) available 1953+',
                'defaults':       f'Available from {def_start}; expanding window z-score thereafter',
                'mna':            f'Available from {mna_start}; expanding window z-score thereafter',
            }
        },
        'invesco_matrix': MATRIX,
        'timeline':       records,
        'current':        records[-1],
    }

    script_dir = os.path.dirname(os.path.abspath(__file__))
    out_path = os.path.join(script_dir, "credit_cycle_data.json")
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(dataset, f, indent=2)
    print(f"\nWrote {out_path} ({N} records)")

if __name__ == '__main__':
    run_pipeline()
