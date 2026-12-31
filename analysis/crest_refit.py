#!/usr/bin/env python3
"""
Bridge Street crest model on the long record.

Last winter's crest model (models.json -> event_peak) was fitted on winter
2025-26 alone, whose highest crest was 7.38 ft. Marin County's gauge at San
Anselmo fire station 19 (the same site as the Bridge Street stage gauge) has
5-minute rain and creek stage back to October 2018, with winters 2019-20 and
2023-24 missing. Its rain tracks the house station closely (storm totals
r = 0.995, house about 6% higher), so it stands in for the station before the
station existed.

    python analysis/crest_refit.py fetch    # county rain + older stage -> imports/
    python analysis/crest_refit.py table    # one row per storm -> analysis/cache/crest_storms.csv
    python analysis/crest_refit.py fit      # candidate models, leave-one-season-out errors

The live model (models.json -> crest) has two steps, because a burst that lands
on a creek that is already high counts for more (Dec 29, 2026: 15.91 ft):

    level at burst = a0 + a1 x level at the start + a2 x rain before the burst x sat
                     + a3 x rain in the 3 h before the burst x sat
    crest          = b0 + b1 x total + b2 x wetness + b3 x heaviest 6 h x sat
                     + b4 x heaviest 2 h x sat x level at burst

Rain: county gauge x HOUSE_PER_COUNTY before the station's rain record starts,
the house station after. A storm is rain split by a 6-hour dry gap, as everywhere
else. Nothing here writes models.json; export_models.py does that.

Host needed: marin.onerain.com
"""
import importlib.util
import re
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent.parent
IMPORTS = ROOT / "imports"
COUNTY_RAIN = IMPORTS / "county_rain_san_anselmo.csv"     # datetime_utc, rain_in (5-min, wet steps only)
STAGE_HIST = IMPORTS / "bridge_street_history.csv"        # datetime_utc, stage_ft (before bridge_street.csv)
STAGE = IMPORTS / "bridge_street.csv"
STATION = IMPORTS / "station.csv"
TABLE = ROOT / "analysis" / "cache" / "crest_storms.csv"
LEVEL_ROWS = ROOT / "analysis" / "cache" / "crest_level_rows.csv"   # step-1 training rows, several plan starts per storm

RAIN_DEVICE = (4, "bd7bf388-d109-4347-9464-76d1877507d6")   # Precipitation Increment, site 16807
FIRST = "2018-09-01"
HOUSE_FROM = pd.Timestamp("2025-11-01", tz="UTC")           # station rain record is whole from here
HOUSE_PER_COUNTY = 1.06                                     # house / county, 33 storms 2025-26
GAP_H, MIN_STORM_IN, SAT_CAP_IN = 6, 0.30, 10.0
ANCHORS_H = (12, 6, 3)                                      # plan starts this long before the burst, besides the onset
ISO = "%Y-%m-%dT%H:%M:%SZ"


# ------------------------------------------------------------------- fetch
def _downloader():
    spec = importlib.util.spec_from_file_location("dl", IMPORTS / "download_bridge_street.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _get(dl, sess, device, start, end, bin_s):
    dl.DEVICE_ID, dl.DEVICE_UUID = device
    url = dl.graph_url(start, end).replace("bin=0", f"bin={bin_s}")
    for attempt in range(3):
        try:
            r = sess.get(url, timeout=120)
            r.raise_for_status()
            return r.text
        except requests.RequestException:
            time.sleep(5 * (attempt + 1))
    return ""


def fetch():
    dl = _downloader()
    stage_device = (dl.DEVICE_ID, dl.DEVICE_UUID)
    sess = requests.Session()
    sess.headers.update(dl.UA)
    now = pd.Timestamp.now(tz="America/Los_Angeles").tz_localize(None)
    months = pd.date_range(FIRST, now, freq="MS")
    rain, stage = {}, {}
    stage_until = pd.to_datetime(pd.read_csv(STAGE)["datetime_utc"], utc=True, format="ISO8601").min()
    for m in months:
        a, b = f"{m:%Y-%m-%d} 00:00:00", f"{m + pd.offsets.MonthBegin(1):%Y-%m-%d} 00:00:00"
        html = _get(dl, sess, RAIN_DEVICE, a, b, 300)
        block = re.search(r'"units": "in", data: (\[\[.*?\]\])', html)
        for ep, v in re.findall(r"\[(\d{12,}),(-?\d+(?:\.\d+)?)\]", block.group(1) if block else ""):
            if float(v) > 0:
                rain[int(ep)] = float(v)
        if m.tz_localize("America/Los_Angeles") < stage_until:
            html = _get(dl, sess, stage_device, a, b, 0)
            for ep, v in re.findall(r"\[(\d{12,}),(-?\d+(?:\.\d+)?)\]", html):
                if ("." in v and len(v.split(".")[1]) > 2) or float(v) in dl.THRESHOLDS:
                    continue                      # flood-category guide lines
                stage[int(ep)] = float(v)
        time.sleep(1)
    for path, d, col, keep in ((COUNTY_RAIN, rain, "rain_in", None), (STAGE_HIST, stage, "stage_ft", stage_until)):
        s = pd.Series(d).sort_index()
        s.index = pd.to_datetime(s.index, unit="ms", utc=True)
        if keep is not None:
            s = s[s.index < keep]
        pd.DataFrame({"datetime_utc": s.index.strftime(ISO), col: s.to_numpy()}).to_csv(
            path, index=False, lineterminator="\n")
        print(f"{path.name}: {len(s)} rows  {s.index.min():%Y-%m-%d} -> {s.index.max():%Y-%m-%d}")


# ------------------------------------------------------------------- table
def _utc(col):
    return pd.to_datetime(col, utc=True, format="ISO8601")


def load_rain():
    """5-minute rain on the house scale, UTC, wet steps only."""
    c = pd.read_csv(COUNTY_RAIN)
    c = pd.Series(c["rain_in"].to_numpy(), index=_utc(c["datetime_utc"]))
    s = pd.read_csv(STATION)
    s = pd.Series(s["Yearly Rain (in)"].to_numpy(), index=pd.to_datetime(s["Date"], utc=True)).sort_index()
    s = s[~s.index.duplicated()].diff()
    s[(s < 0) | (s > 2)] = 0                         # counter reset, or a jump across an outage
    house = s.fillna(0).resample("5min").sum()
    rain = pd.concat([c[c.index < HOUSE_FROM] * HOUSE_PER_COUNTY, house[house.index >= HOUSE_FROM]])
    return rain[rain > 0].sort_index()


def load_stage():
    parts = [pd.read_csv(p) for p in (STAGE_HIST, STAGE)]
    b = pd.concat(parts)
    b = pd.Series(b["stage_ft"].to_numpy(), index=_utc(b["datetime_utc"])).sort_index()
    return b[~b.index.duplicated()]


def season_of(t):
    """Water year label by its starting year, in Pacific time (Oct 1 on)."""
    p = t.tz_convert("America/Los_Angeles")
    return p.year if p.month >= 10 else p.year - 1


def table():
    rain, stage = load_rain(), load_stage()
    grid = rain.resample("5min").sum()                # continuous, zeros filled
    decay, acc, out = 0.9 ** (5 / 1440.0), 0.0, np.empty(len(grid))
    for i, v in enumerate(grid.to_numpy()):           # wetness index: rain decaying 10% a day
        acc = acc * decay + v
        out[i] = acc
    api = pd.Series(out, index=grid.index)
    ids = (rain.index.to_series().diff() > pd.Timedelta(hours=GAP_H)).cumsum()
    five = pd.Timedelta(minutes=5)
    rows, lev = [], []
    for _, g in rain.groupby(ids):
        a, e, tot = g.index.min(), g.index.max(), float(g.sum())
        if tot < MIN_STORM_IN:
            continue
        w = grid[a:e]
        r6 = w.rolling(72, min_periods=1).sum()
        r2 = w.rolling(24, min_periods=1).sum()
        r1 = w.rolling(12, min_periods=1).sum()
        t6 = r6.idxmax()                              # end of the heaviest 6 hours
        t2 = max(r2.idxmax() - pd.Timedelta(hours=2) + five, a)    # first 5-min step of the heaviest 2 hours
        yr = season_of(a)
        s0 = pd.Timestamp(year=yr, month=10, day=1, tz="America/Los_Angeles").tz_convert("UTC")
        season_before = float(grid[s0:a - five].sum())
        lead = float(w[:t6 - pd.Timedelta(hours=6)].sum())         # storm rain before the heaviest 6 h
        resp = stage[a:e + pd.Timedelta(hours=GAP_H)]
        before = stage[:a]
        if resp.empty or before.empty or (a - before.index[-1]) > pd.Timedelta(days=20):
            continue                                  # no creek record for this storm
        at_burst = float(stage[:t2].iloc[-1])         # the gauge reports on change, so the last reading is the level
        sat = min((season_before + lead) / SAT_CAP_IN, 1.0)
        for h in (None,) + ANCHORS_H:                 # step-1 rows: the onset, and later plan starts inside the storm
            t0 = a if h is None else t2 - pd.Timedelta(hours=h)
            if h is not None and t0 <= a:
                continue
            lev.append(dict(storm=len(rows), season=yr, anchor="onset" if h is None else f"{h}h",
                            level0=round(float(before.iloc[-1]) if h is None else float(stage[:t0].iloc[-1]), 2),
                            rain_between_sat=round(float(grid[t0:t2 - five].sum()) * sat, 3),
                            rain_last3_sat=round(float(grid[max(t0, t2 - pd.Timedelta(hours=3)):t2 - five].sum()) * sat, 3),
                            level_at_burst=round(at_burst, 2)))
        rows.append(dict(
            start=a.tz_convert("America/Los_Angeles").strftime("%Y-%m-%d %H:%M"), season=yr,
            total_rain_in=round(tot, 2), peak_1h_in=round(float(r1.max()), 2), peak_6h_in=round(float(r6.max()), 2),
            api_at_start=round(float(api[:a - five].iloc[-1]) if a > api.index[0] else 0.0, 3),
            season_rain_before_in=round(season_before, 2), lead_rain_in=round(lead, 2),
            stage_before_ft=float(before.iloc[-1]), crest_ft=float(resp.max()),
            crest_at=resp.idxmax().tz_convert("America/Los_Angeles").strftime("%Y-%m-%d %H:%M"),
            rain_source="house" if a >= HOUSE_FROM else "county",
            peak_2h_in=round(float(r2.max()), 2), lead2_in=round(float(w[:t2 - five].sum()), 2),
            last3_in=round(float(grid[max(a, t2 - pd.Timedelta(hours=3)):t2 - five].sum()), 2),
            level_at_burst_ft=round(at_burst, 2)))
    T = pd.DataFrame(rows)
    T.to_csv(TABLE, index=False, lineterminator="\n")
    pd.DataFrame(lev).to_csv(LEVEL_ROWS, index=False, lineterminator="\n")
    print(f"{TABLE.name}: {len(T)} storms, seasons {sorted(int(y) for y in T.season.unique())}, "
          f"crests >= 6 ft: {(T.crest_ft >= 6).sum()}, highest {T.crest_ft.max()} ft; {LEVEL_ROWS.name}: {len(lev)} rows")
    return T


# --------------------------------------------------------------------- fit
def features(T, cap=SAT_CAP_IN):
    T = T.copy()
    T["sat"] = np.minimum(T.season_rain_before_in / cap, 1.0)
    T["sat_lead"] = np.minimum((T.season_rain_before_in + T.lead_rain_in) / cap, 1.0)
    T["pk6_sat"] = T.peak_6h_in * T.sat
    T["pk6_satlead"] = T.peak_6h_in * T.sat_lead
    if "peak_2h_in" in T:
        T["pk2_sat"] = T.peak_2h_in * T.sat_lead
        T["pk2_x_level_obs"] = T.pk2_sat * T.level_at_burst_ft
    return T


def ols(T, cols, y="crest_ft"):
    X = np.column_stack([np.ones(len(T))] + [T[c].to_numpy() for c in cols])
    beta, *_ = np.linalg.lstsq(X, T[y].to_numpy(), rcond=None)
    return beta, X


def predict(beta, T, cols):
    return beta[0] + sum(b * T[c].to_numpy() for b, c in zip(beta[1:], cols))


def loso(T, cols):
    """Leave one season out: every storm predicted by a fit that never saw its winter."""
    pred = pd.Series(index=T.index, dtype=float)
    for yr in sorted(T.season.unique()):
        tr, te = T[T.season != yr], T[T.season == yr]
        beta, _ = ols(tr, cols)
        pred[te.index] = predict(beta, te, cols)
    return pred


CANDIDATES = {
    "last winter's form: total + api": ["total_rain_in", "api_at_start"],
    "total + api + pk6*sat": ["total_rain_in", "api_at_start", "pk6_sat"],
    "total + api + pk6*sat(lead)  [live until Dec 2026]": ["total_rain_in", "api_at_start", "pk6_satlead"],
    "total + pk6*sat(lead)": ["total_rain_in", "pk6_satlead"],
    "total + api + pk6 + pk6*sat(lead)": ["total_rain_in", "api_at_start", "peak_6h_in", "pk6_satlead"],
    "+ pk2*sat x creek level observed at the burst": ["total_rain_in", "api_at_start", "pk6_satlead", "pk2_x_level_obs"],
}

# -------------------------------------------------------- the live model
BASE_COLS = ["total_rain_in", "api_at_start", "pk6_satlead"]
LIVE_COLS = BASE_COLS + ["pk2_x_level"]
LEVEL_COLS = ["level0", "rain_between_sat", "rain_last3_sat"]
BAND_FRAC, BAND_MIN_FT = 0.35, 1.2          # covers ~95% of left-out-season errors


def level_hat(beta, level0, rain_between_sat, rain_last3_sat):
    """Step 1: the creek level when the heaviest 2 hours begin."""
    return np.maximum(beta[0] + beta[1] * level0 + beta[2] * rain_between_sat + beta[3] * rain_last3_sat, 0.0)


def two_step(T, L, train):
    """Fit both steps on the storms in `train` (index labels of T)."""
    bl, _ = ols(L[L.storm.isin(train)], LEVEL_COLS, y="level_at_burst")
    return bl, ols(with_level(T.loc[train], L, bl), LIVE_COLS)[0]


def with_level(T, L, bl, anchor="onset"):
    """T with the step-1 estimate of the level at the burst, from the given plan start."""
    on = L[L.anchor == anchor].set_index("storm")
    lv = level_hat(bl, on.level0, on.rain_between_sat, on.rain_last3_sat).reindex(T.index)
    return T.assign(level_hat_ft=lv, pk2_x_level=T.pk2_sat * lv).dropna(subset=["pk2_x_level"])


def loso_two_step(T, L, anchor="onset"):
    pred = pd.Series(index=T.index, dtype=float)
    for yr in sorted(T.season.unique()):
        tr, te = T.index[T.season != yr], T.index[T.season == yr]
        bl, bc = two_step(T, L, tr)
        X = with_level(T.loc[te], L, bl, anchor)
        pred[X.index] = predict(bc, X, LIVE_COLS)
    return pred


def fit(T=None):
    T = features(pd.read_csv(TABLE) if T is None else T)
    L = pd.read_csv(LEVEL_ROWS)
    rmse = lambda e: float(np.sqrt(np.nanmean(e ** 2)))
    big = T.crest_ft >= 6
    print(f"{len(T)} storms, {big.sum()} with a crest of 6 ft or more; errors are observed - predicted, ft")
    for name, cols in CANDIDATES.items():
        beta, X = ols(T, cols)
        res = T.crest_ft - X @ beta
        e = T.crest_ft - loso(T, cols)
        print(f"\n{name}\n  beta {np.round(beta, 4).tolist()}  residual sd {res.std(ddof=len(beta)):.2f}"
              f"\n  left-out season: rmse {rmse(e):.2f}, big crests rmse {rmse(e[big]):.2f} bias {e[big].mean():+.2f}"
              f" worst {e[big].abs().max():.2f}; by season "
              + ", ".join(f"{yr} {rmse(e[T.season == yr]):.2f}" for yr in sorted(T.season.unique())))
    print("\ncreek falling back between storms:", {k: v for k, v in recession_fit().items() if k != "_note"})
    bl, bc = two_step(T, L, T.index)
    print(f"\nLIVE: two steps, the level at the burst estimated from the level at the start and the rain before it"
          f"\n  level beta {np.round(bl, 4).tolist()}\n  crest beta {np.round(bc, 4).tolist()}")
    for label, anchor in (("planned from the onset", "onset"), ("planned 3 h before the burst (gauge reading)", "3h")):
        p = loso_two_step(T, L, anchor)
        e = T.crest_ft - p
        band = np.maximum(BAND_MIN_FT, BAND_FRAC * p)
        ok = e.notna()
        print(f"  left-out season, {label}: rmse {rmse(e):.2f}, big crests rmse {rmse(e[big]):.2f} bias {np.nanmean(e[big]):+.2f},"
              f" inside the band {100 * (e[ok].abs() <= band[ok]).mean():.0f}% (n={int(ok.sum())})")
    return T


def recession_fit():
    """How the creek falls back between storms: level after h dry hours =
    base + (level - base) x exp(-h / tau). The planner uses it to carry the last
    gauge reading forward to the start of a storm that is hours or days away."""
    rain = load_rain().resample("1h").sum()
    st = load_stage().resample("1h").last().ffill(limit=24)   # the gauge reports on change
    idx = rain.index.intersection(st.index)
    rain, st = rain.reindex(idx).fillna(0), st.reindex(idx)
    parts = []
    for h in (6, 12, 18, 24, 36, 48, 72):
        ahead = rain[::-1].rolling(h, min_periods=h).sum()[::-1].shift(-1)      # rain in the next h hours
        ok = (st > 2.3) & (ahead < 0.03) & (rain.rolling(3).sum() < 0.05) & st.shift(-h).notna()
        parts.append(pd.DataFrame(dict(h=h, l0=st[ok], lh=st.shift(-h)[ok]))[::3])
    D = pd.concat(parts)
    best = None
    for base in np.arange(1.2, 2.31, 0.05):
        for tau in np.arange(6, 80, 1):
            e = float(np.sqrt(((D.lh - (base + (D.l0 - base).clip(lower=0) * np.exp(-D.h / tau))) ** 2).mean()))
            if best is None or e < best[0]:
                best = (e, float(base), float(tau))
    return {"base_ft": round(best[1], 2), "tau_h": round(best[2], 0), "rmse_ft": round(best[0], 2), "n": int(len(D)),
            "_note": "dry spells of 6 to 72 h starting above 2.3 ft; level after h hours = base + (level - base) x exp(-h / tau)"}


def saturation(season_before_in, lead_in, cap=SAT_CAP_IN):
    return min((season_before_in + lead_in) / cap, 1.0)


def crest_shape(model, total, peak_6h, lead, peak_1h=None, peak_2h=None, lead2=None, last3=None):
    """What the two-step model needs beyond the heaviest 6 h, estimated when the
    caller lacks it (as planner.js crestShape does): the heaviest 2 h sits in the
    middle of the heaviest 6."""
    s = model.get("shape") or {}
    if peak_2h is None:
        peak_2h = (s.get("pk2_per_pk1", 0) * peak_1h + s.get("pk2_per_pk6", 0) * peak_6h) if peak_1h is not None \
            else s.get("pk2_share_of_pk6", 0.5) * peak_6h
        peak_2h = min(max(peak_2h, peak_1h or 0.0), peak_6h)
    if lead2 is None:
        lead2 = lead + (peak_6h - peak_2h) / 2
    if last3 is None:
        last3 = min(lead2, (peak_6h - peak_2h) / 2)
    return peak_2h, lead2, last3


def crest_predict(model, total, api, peak_6h, lead, season_before, level0=None, peak_1h=None,
                  peak_2h=None, lead2=None, last3=None):
    """The crest the planner would show. level0 is the creek level at the start of
    the plan; lead2 and last3 are the rain before the heaviest 2 hours (all of it,
    and its last 3 hours)."""
    b = model["beta"]
    sat = saturation(season_before, lead, model["sat_cap_in"])
    pt = b[0] + b[1] * total + b[2] * api + b[3] * peak_6h * sat
    if len(b) > 4:
        lv = model["level"]
        peak_2h, lead2, last3 = crest_shape(model, total, peak_6h, lead, peak_1h, peak_2h, lead2, last3)
        level = float(level_hat(lv["beta"], lv["quiet_level_ft"] if level0 is None else level0, lead2 * sat, last3 * sat))
        pt += b[4] * peak_2h * sat * level
    return pt


def crest_predict_row(model, r):
    """crest_predict for one row of the storm table (the hindcast)."""
    return crest_predict(model, r.total_rain_in, r.api_at_start, r.peak_6h_in, r.lead_rain_in, r.season_rain_before_in,
                         level0=r.stage_before_ft, peak_2h=r.peak_2h_in, lead2=r.lead2_in, last3=r.last3_in)


def crest_band(model, pt):
    return max(model["band_min_ft"], model["band_frac"] * pt)


def live_model():
    """The crest model the planner runs (models.json -> crest), fitted on every storm in the table."""
    T = features(pd.read_csv(TABLE))
    L = pd.read_csv(LEVEL_ROWS)
    bl, beta = two_step(T, L, T.index)
    X = with_level(T, L, bl)
    res = X.crest_ft - predict(beta, X, LIVE_COLS)
    e = T.crest_ft - loso_two_step(T, L)
    big = T.crest_ft >= 6
    rmse = lambda v: round(float(np.sqrt(np.nanmean(v ** 2))), 2)
    lres = L.level_at_burst - level_hat(bl, L.level0, L.rain_between_sat, L.rain_last3_sat)
    sh = T[T.peak_6h_in > 0]
    c, *_ = np.linalg.lstsq(sh[["peak_1h_in", "peak_6h_in"]].to_numpy(), sh.peak_2h_in.to_numpy(), rcond=None)
    wet = T[T.sat_lead >= 1]
    return {
        "beta": [round(float(v), 4) for v in beta],
        "cols": ["total_rain_in", "api_at_start", "peak_6h_in x saturation",
                 "peak_2h_in x saturation x level_at_burst_ft"],
        "level": {"beta": [round(float(v), 4) for v in bl],
                  "cols": ["level_at_start_ft", "rain_before_burst_in x saturation", "rain_3h_before_burst_in x saturation"],
                  "quiet_level_ft": round(float(wet.stage_before_ft.median()), 2),
                  "recession": recession_fit(), "rmse_ft": rmse(lres), "n": int(len(L)),
                  "_note": ("Creek level when the heaviest 2 hours begin, from the level at the start of the plan and "
                            "the rain between. The level at the start is the last gauge reading carried forward to "
                            "the onset by `recession`; quiet_level_ft (the median level before a storm once the "
                            "ground is saturated) stands in when there is no reading.")},
        "shape": {"pk2_per_pk1": round(float(c[0]), 3), "pk2_per_pk6": round(float(c[1]), 3),
                  "pk2_share_of_pk6": round(float((sh.peak_2h_in / sh.peak_6h_in).median()), 3),
                  "_note": "heaviest 2 h from the peak hour and the heaviest 6 h, for a plan typed in by hand"},
        "sat_cap_in": SAT_CAP_IN, "band_frac": BAND_FRAC, "band_min_ft": BAND_MIN_FT,
        "n": int(len(T)), "seasons": f"{int(T.season.min())}-{int(T.season.max()) + 1}",
        "r2": round(float(1 - res.var() / X.crest_ft.var()), 4),
        "residual_sd": round(float(res.std(ddof=len(beta))), 3),
        "left_out_season_rmse_ft": rmse(e), "left_out_season_rmse_big_ft": rmse(e[big]),
        "big_storm_bias_ft": round(float(np.nanmean(e[big])), 2),
        "fitted_max": {"crest_ft": float(T.crest_ft.max()), "total_rain_in": float(T.total_rain_in.max()),
                       "peak_6h_in": float(T.peak_6h_in.max())},
        "_note": ("Bridge Street crest = b0 + b1 x storm total + b2 x wetness index at onset + b3 x heaviest 6 h x "
                  "saturation + b4 x heaviest 2 h x saturation x creek level when those 2 hours begin (from `level`). "
                  "Saturation = min((rain since Oct 1 + this storm's rain before its heaviest 6 h) / sat_cap_in, 1). "
                  "Fitted by analysis/crest_refit.py on the county gauge at San Anselmo since 2018 and the house "
                  "station since Nov 2025. The band is band_frac x the crest, at least band_min_ft. With each winter "
                  "left out of the fit, crests of 6 ft or more still came in big_storm_bias_ft above the model on "
                  "average, and Dec 29, 2026 (15.91 ft) by about 3 ft with the rain known."),
    }


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "fit"
    if cmd == "fetch":
        fetch()
    elif cmd == "table":
        table()
    elif cmd == "fit":
        fit()
    else:
        raise SystemExit(__doc__)
