#!/usr/bin/env python3
"""
TEST ONLY: a candidate Bridge Street crest model. Nothing here is live.

The live model (models.json -> crest, crest_refit.py) uses the storm total, the
wetness index at onset and the heaviest 6 hours. On Dec 29, 2026 it gave 8.7 ft
against a crest of 15.91 ft. This candidate adds one term: the heaviest 2 hours
times the creek level when those 2 hours begin, so a burst that lands on a creek
that is already high counts for more.

The creek level at the burst is not known ahead of time, so it is estimated in
two steps (the "forecast-time" version):

    level at burst = f(level at the start of the plan, rain between then and the burst)
    crest          = live terms + b4 x heaviest 2 h x saturation x level at burst

    python analysis/crest_v2_test.py fit                 # both steps, left-out-season errors, old against new
    python analysis/crest_v2_test.py replay F.json ...   # what each archived forecast.json would have shown

It reads the same files as crest_refit.py and writes nothing.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import crest_refit as cr                                             # noqa: E402

PT = "America/Los_Angeles"
BASE = ["total_rain_in", "api_at_start", "pk6_satlead"]              # the live model's terms
V2 = BASE + ["pk2_x_level"]
LEVEL = ["level0", "rain_between_sat", "rain_last3_sat"]             # step 1: creek level at the burst
ANCHORS_H = (None, 12, 6, 3)                                         # plan starts: storm onset, or this long before the burst
MAX_STALE = pd.Timedelta(hours=13)                                   # the gauge reports 12 h apart when flat


def _last(stage, t):
    s = stage[:t]
    return float(s.iloc[-1]) if len(s) and t - s.index[-1] <= MAX_STALE else np.nan


def build():
    """One row per storm (crest_refit's table) plus what the candidate needs, and
    the step-1 training rows (several plan starts per storm)."""
    rain, stage = cr.load_rain(), cr.load_stage()
    grid = rain.resample("5min").sum()
    T = cr.features(pd.read_csv(cr.TABLE))
    extra, lev = [], []
    for i, r in T.iterrows():
        a = pd.Timestamp(r.start, tz=PT).tz_convert("UTC")
        idx = rain[a:].index
        gap = np.where(np.diff(idx.values).astype("timedelta64[m]").astype(int) > cr.GAP_H * 60)[0]
        e = idx[gap[0]] if len(gap) else idx[-1]
        w = grid[a:e]
        r2 = w.rolling(24, min_periods=1).sum()
        t2 = max(r2.idxmax() - pd.Timedelta(hours=2), a)             # start of the heaviest 2 hours
        sat = r.sat_lead
        extra.append(dict(peak_2h_in=float(r2.max()), level_at_burst=_last(stage, t2),
                          lead2_in=float(w[:t2 - pd.Timedelta(minutes=5)].sum())))
        for h in ANCHORS_H:
            t0 = a if h is None else t2 - pd.Timedelta(hours=h)
            if h is not None and t0 <= a:
                continue                                             # that start is before the storm: the onset row covers it
            lev.append(dict(storm=i, season=r.season, anchor="onset" if h is None else f"{h}h",
                            level0=_last(stage, t0 - pd.Timedelta(minutes=5)) if h is None else _last(stage, t0),
                            rain_between_sat=float(grid[t0:t2 - pd.Timedelta(minutes=5)].sum()) * sat,
                            rain_last3_sat=float(grid[max(t0, t2 - pd.Timedelta(hours=3)):t2 - pd.Timedelta(minutes=5)].sum()) * sat,
                            level_at_burst=_last(stage, t2)))
    T = pd.concat([T, pd.DataFrame(extra)], axis=1)
    T["pk2_sat"] = T.peak_2h_in * T.sat_lead
    T["pk2_x_level"] = T.pk2_sat * T.level_at_burst
    L = pd.DataFrame(lev).dropna()
    return T, L


def fit_level(L):
    beta, _ = cr.ols(L, LEVEL, y="level_at_burst")
    return beta


def level_hat(beta, level0, rain_between_sat, rain_last3_sat):
    return beta[0] + beta[1] * level0 + beta[2] * rain_between_sat + beta[3] * rain_last3_sat


def two_step(T, L, train):
    """Fit both steps on the storms in `train`; return the betas."""
    bl = fit_level(L[L.storm.isin(train)])
    A = T.loc[train].copy()
    on = L[(L.anchor == "onset") & L.storm.isin(train)].set_index("storm")
    A["pk2_x_level"] = A.pk2_sat * level_hat(bl, on.level0, on.rain_between_sat, on.rain_last3_sat).reindex(A.index)
    A = A.dropna(subset=["pk2_x_level"])
    bc, _ = cr.ols(A, V2)
    return bl, bc


def predict_two_step(T, L, bl, bc, rows, anchor="onset"):
    on = L[L.anchor == anchor].set_index("storm")
    lv = level_hat(bl, on.level0, on.rain_between_sat, on.rain_last3_sat).reindex(rows)
    X = T.loc[rows].copy()
    X["pk2_x_level"] = X.pk2_sat * lv
    return pd.Series(cr.predict(bc, X, V2), index=rows)


def fit():
    T, L = build()
    rm = lambda e: float(np.sqrt(np.nanmean(e ** 2)))
    big = T.crest_ft >= 6
    old = json.load(open(cr.ROOT / "docs/data/models.json"))["crest"]["beta"]
    p_old = pd.Series(cr.predict(np.array(old), T, BASE), index=T.index)
    # left-out-season predictions, every step refitted without that winter
    p_base, p_obs, p_fc, p_day = (pd.Series(index=T.index, dtype=float) for _ in range(4))
    for yr in sorted(T.season.unique()):
        tr, te = T.index[T.season != yr], T.index[T.season == yr]
        b0, _ = cr.ols(T.loc[tr], BASE)
        p_base[te] = cr.predict(b0, T.loc[te], BASE)
        b1, _ = cr.ols(T.loc[tr].dropna(subset=["pk2_x_level"]), V2)
        p_obs[te] = cr.predict(b1, T.loc[te], V2)
        bl, bc = two_step(T, L, tr)
        p_fc[te] = predict_two_step(T, L, bl, bc, te, "onset")
        p_day[te] = predict_two_step(T, L, bl, bc, te, "3h").fillna(p_fc[te])
    bl, bc = two_step(T, L, T.index)
    f_fc = predict_two_step(T, L, bl, bc, T.index, "onset")
    lev_res = L.level_at_burst - level_hat(bl, L.level0, L.rain_between_sat, L.rain_last3_sat)
    print(f"{len(T)} storms. Step 1 (creek level at the burst), {len(L)} rows: beta {np.round(bl, 4).tolist()}"
          f"  typical error {rm(lev_res):.2f} ft (from onset {rm(lev_res[L.anchor == 'onset']):.2f}, from 3 h before {rm(lev_res[L.anchor == '3h']):.2f})")
    print(f"Step 2 (crest), fitted on the step-1 estimate: beta {np.round(bc, 4).tolist()}")
    print(f"live beta {old}\n")
    print(f"{'left-out-season errors, ft':46s} {'all':>5s} {'>=6ft':>6s} {'bias>=6':>8s} {'in band':>8s}")
    for name, p in (("live form (refit each fold)", p_base), ("new, creek level observed at the burst", p_obs),
                    ("new, forecast-time (level from onset + rain)", p_fc), ("new, day-of (gauge 3 h before the burst)", p_day)):
        e = T.crest_ft - p
        band = np.maximum(cr.BAND_MIN_FT, cr.BAND_FRAC * p)
        print(f"{name:46s} {rm(e):5.2f} {rm(e[big]):6.2f} {e[big].mean():+8.2f} {100 * (e.abs() <= band).mean():7.0f}%")
    show = T[(T.crest_ft >= 8) | (T.season == T.season.max())].copy()
    show["live"], show["new_fitted"], show["new_left_out"], show["live_left_out"] = p_old, f_fc, p_fc, p_base
    print("\ncrests of 8 ft or more, and this season (new = forecast-time version; left_out = fitted without that winter)")
    print(show[["start", "total_rain_in", "peak_2h_in", "level_at_burst", "crest_ft", "live", "new_fitted", "new_left_out"]]
          .round(2).to_string(index=False))
    return T, L, bl, bc


# ------------------------------------------------ replay an archived forecast
def replay(paths):
    """What the live model and the candidate would have shown for each archived
    forecast.json: the job's own storm window, the planner's corrected hourly rain."""
    T, L = build()
    bl, bc = two_step(T, L, T.index[~T.start.str.startswith("2026-12-28")])     # fitted WITHOUT the Dec 28-29 storm
    bl2, bc2 = two_step(T, L, T.index)
    M = json.load(open(cr.ROOT / "docs/data/models.json"))
    old = M["crest"]
    print("candidate fitted without the Dec 28-29 storm ('blind') and with it ('fitted')")
    print(f"{'forecast run':18s} {'window from':>12s} {'total':>6s} {'pk6':>5s} {'pk2':>5s} {'creek':>6s} {'lvl@burst':>9s} | {'live':>5s} {'blind':>6s} {'fitted':>6s}")
    for p in paths:
        F = json.load(open(p))
        pre, hourly = F.get("prefill") or {}, F.get("hourly") or []
        rain = [(h.get("omc_in") if h.get("omc_in") is not None else h.get("nws_in") or 0.0) for h in hourly]
        i = next((k for k, h in enumerate(hourly) if h["t"] >= (pre.get("onset") or "")[:16]), None)
        if i is None or not pre.get("onset"):
            print(f"{F.get('generated_local', p)[:16]:18s} no storm window")
            continue
        stop = min(i + 48, F.get("prefill_horizon_h") or 72)
        v = np.array(rain[i:max(stop, i + 1)], float)
        six = [v[k:k + 6].sum() for k in range(max(1, len(v) - 5))]
        k6 = int(np.argmax(six)); pk6 = float(six[k6]); lead6 = float(v[:k6].sum())
        two = [v[k:k + 2].sum() for k in range(max(1, len(v) - 1))]
        k2 = int(np.argmax(two)); pk2 = float(two[k2])
        season = (pre.get("season_rain_in") or 0) + float(np.sum(rain[:i]))
        sat = min((season + lead6) / old["sat_cap_in"], 1.0)
        total, api = float(pre.get("total_48h_in") or v.sum()), float(pre.get("api_in") or 0)
        creek = (F.get("creek_now") or {}).get("bridge_stage_ft")
        between = float(np.sum(rain[:i + k2]))                       # from now to the burst
        last3 = float(np.sum(rain[max(0, i + k2 - 3):i + k2]))
        live = old["beta"][0] + old["beta"][1] * total + old["beta"][2] * api + old["beta"][3] * pk6 * sat
        out = []
        for b_l, b_c in ((bl, bc), (bl2, bc2)):
            lvl = level_hat(b_l, creek if creek is not None else 2.0, between * sat, last3 * sat)
            out.append((lvl, b_c[0] + b_c[1] * total + b_c[2] * api + b_c[3] * pk6 * sat + b_c[4] * pk2 * sat * lvl))
        print(f"{F.get('generated_local', '')[:16]:18s} {pre['onset'][5:16]:>12s} {total:6.2f} {pk6:5.2f} {pk2:5.2f} "
              f"{creek if creek is not None else float('nan'):6.2f} {out[1][0]:9.2f} | {live:5.2f} {out[0][1]:6.2f} {out[1][1]:6.2f}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "fit"
    if cmd == "fit":
        fit()
    elif cmd == "replay":
        replay(sys.argv[2:])
    else:
        raise SystemExit(__doc__)
