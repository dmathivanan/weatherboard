#!/usr/bin/env python3
"""
Bridge Street crest model on the long record.

The planner's crest model (models.json -> event_peak) was fitted on winter
2025-26 alone, whose highest crest was 7.38 ft. Marin County's gauge at San
Anselmo fire station 19 (the same site as the Bridge Street stage gauge) has
5-minute rain and creek stage back to October 2018, with winters 2019-20 and
2023-24 missing. Its rain tracks the house station closely (storm totals
r = 0.995, house about 6% higher), so it stands in for the station before the
station existed.

    python analysis/crest_refit.py fetch    # county rain + older stage -> imports/
    python analysis/crest_refit.py table    # one row per storm -> analysis/cache/crest_storms.csv
    python analysis/crest_refit.py fit      # candidate models, leave-one-season-out errors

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

RAIN_DEVICE = (4, "bd7bf388-d109-4347-9464-76d1877507d6")   # Precipitation Increment, site 16807
FIRST = "2018-09-01"
HOUSE_FROM = pd.Timestamp("2025-11-01", tz="UTC")           # station rain record is whole from here
HOUSE_PER_COUNTY = 1.06                                     # house / county, 33 storms 2025-26
GAP_H, MIN_STORM_IN, SAT_CAP_IN = 6, 0.30, 10.0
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
    rows = []
    for _, g in rain.groupby(ids):
        a, e, tot = g.index.min(), g.index.max(), float(g.sum())
        if tot < MIN_STORM_IN:
            continue
        w = grid[a:e]
        r6 = w.rolling(72, min_periods=1).sum()
        r1 = w.rolling(12, min_periods=1).sum()
        t6 = r6.idxmax()                              # end of the heaviest 6 hours
        yr = season_of(a)
        s0 = pd.Timestamp(year=yr, month=10, day=1, tz="America/Los_Angeles").tz_convert("UTC")
        season_before = float(grid[s0:a - pd.Timedelta(minutes=5)].sum())
        lead = float(w[:t6 - pd.Timedelta(hours=6)].sum())         # storm rain before the heaviest 6 h
        resp = stage[a:e + pd.Timedelta(hours=GAP_H)]
        before = stage[:a]
        if resp.empty or before.empty or (a - before.index[-1]) > pd.Timedelta(days=20):
            continue                                  # no creek record for this storm
        rows.append(dict(
            start=a.tz_convert("America/Los_Angeles").strftime("%Y-%m-%d %H:%M"), season=yr,
            total_rain_in=round(tot, 2), peak_1h_in=round(float(r1.max()), 2), peak_6h_in=round(float(r6.max()), 2),
            api_at_start=round(float(api[:a - pd.Timedelta(minutes=5)].iloc[-1]) if a > api.index[0] else 0.0, 3),
            season_rain_before_in=round(season_before, 2), lead_rain_in=round(lead, 2),
            stage_before_ft=float(before.iloc[-1]), crest_ft=float(resp.max()),
            crest_at=resp.idxmax().tz_convert("America/Los_Angeles").strftime("%Y-%m-%d %H:%M"),
            rain_source="house" if a >= HOUSE_FROM else "county"))
    T = pd.DataFrame(rows)
    T.to_csv(TABLE, index=False, lineterminator="\n")
    print(f"{TABLE.name}: {len(T)} storms, seasons {sorted(T.season.unique())}, "
          f"crests >= 6 ft: {(T.crest_ft >= 6).sum()}, highest {T.crest_ft.max()} ft")
    return T


# --------------------------------------------------------------------- fit
def features(T, cap=SAT_CAP_IN):
    T = T.copy()
    T["sat"] = np.minimum(T.season_rain_before_in / cap, 1.0)
    T["sat_lead"] = np.minimum((T.season_rain_before_in + T.lead_rain_in) / cap, 1.0)
    T["pk6_sat"] = T.peak_6h_in * T.sat
    T["pk6_satlead"] = T.peak_6h_in * T.sat_lead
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
    "current form: total + api": ["total_rain_in", "api_at_start"],
    "total + api + pk6*sat": ["total_rain_in", "api_at_start", "pk6_sat"],
    "total + api + pk6*sat(lead)": ["total_rain_in", "api_at_start", "pk6_satlead"],
    "total + pk6*sat(lead)": ["total_rain_in", "pk6_satlead"],
    "api + pk6 + pk6*sat(lead)": ["api_at_start", "peak_6h_in", "pk6_satlead"],
    "total + api + pk6 + pk6*sat(lead)": ["total_rain_in", "api_at_start", "peak_6h_in", "pk6_satlead"],
}


def fit(T=None):
    T = features(pd.read_csv(TABLE) if T is None else T)
    rmse = lambda e: float(np.sqrt((e ** 2).mean()))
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
    return T


# -------------------------------------------------------- the live model
LIVE_COLS = ["total_rain_in", "api_at_start", "pk6_satlead"]
BAND_FRAC, BAND_MIN_FT = 0.35, 1.2          # covers ~90% of left-out-season errors


def saturation(season_before_in, lead_in, cap=SAT_CAP_IN):
    return min((season_before_in + lead_in) / cap, 1.0)


def crest_predict(model, total, api, peak_6h, lead, season_before):
    b = model["beta"]
    return b[0] + b[1] * total + b[2] * api + b[3] * peak_6h * saturation(season_before, lead, model["sat_cap_in"])


def crest_band(model, pt):
    return max(model["band_min_ft"], model["band_frac"] * pt)


def live_model():
    """The crest model the planner runs (models.json -> crest), fitted on every storm in the table."""
    T = features(pd.read_csv(TABLE))
    beta, X = ols(T, LIVE_COLS)
    res = T.crest_ft - X @ beta
    e = T.crest_ft - loso(T, LIVE_COLS)
    big = T.crest_ft >= 6
    rmse = lambda v: round(float(np.sqrt((v ** 2).mean())), 2)
    return {
        "beta": [round(float(v), 4) for v in beta],
        "cols": ["total_rain_in", "api_at_start", "peak_6h_in x saturation"],
        "sat_cap_in": SAT_CAP_IN, "band_frac": BAND_FRAC, "band_min_ft": BAND_MIN_FT,
        "n": int(len(T)), "seasons": f"{int(T.season.min())}-{int(T.season.max()) + 1}",
        "r2": round(float(1 - res.var() / T.crest_ft.var()), 4),
        "residual_sd": round(float(res.std(ddof=len(beta))), 3),
        "left_out_season_rmse_ft": rmse(e), "left_out_season_rmse_big_ft": rmse(e[big]),
        "fitted_max": {"crest_ft": float(T.crest_ft.max()), "total_rain_in": float(T.total_rain_in.max()),
                       "peak_6h_in": float(T.peak_6h_in.max())},
        "_note": ("Bridge Street crest = b0 + b1 x storm total + b2 x wetness index at onset + b3 x heaviest 6 h x "
                  "saturation, where saturation = min((rain since Oct 1 + this storm's rain before its heaviest "
                  "6 h) / sat_cap_in, 1). Fitted by analysis/crest_refit.py on the county gauge at San Anselmo "
                  "since 2018 and the house station since Nov 2025. The band is band_frac x the crest, at least "
                  "band_min_ft; it held about 90% of storms when each winter was left out of the fit."),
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
