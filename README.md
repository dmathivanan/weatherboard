# 52 Woodland storm planner

A planner for the next storm at 52 Woodland Ave, San Anselmo. Served by GitHub
Pages from `docs/`. No hardware at home, no live loop.

The product changed on 2026-10-14. It used to be a live monitor polled every 15
minutes (which GitHub's cron turned into every ~3 hours). It is now a **planner**:
a job runs every six hours and writes the forecast inputs, and the pages turn
those inputs into a Bridge Street crest, a sump load, a tier and a checklist with
clock-time deadlines, all computed in the browser so the sliders are live.

## How it fits together

```
config.json            thresholds, pump specs, town stage lines, bias factors, checklist
analysis/              last winter's data and the fitted models (see analysis/report.md)
  update_data.py       extends the raw inputs in imports/ and analysis/cache/ to now
  storm.py             what happened in a storm: rain, creek, sump (see CLAUDE.md)
  export_models.py     -> docs/data/models.json         coefficients the pages run
                       -> docs/data/storms_2025_26.json the calibration catalog
fetchers.py            one function per feed; raises on failure, isolated by safe()
forecast.py            the 6-hour job
                       -> docs/data/forecast.json       forecast inputs + wetness + prefill
                       -> docs/data/rain_daily.json     station rain per local day (ledger)
docs/
  index.html           landing page
  planner.html         the planner
  wetness.html         the ground wetness index
  storms.html          the storm catalog (forecast vs predicted vs actual)
  data/storms.json     this season's storm catalog, written by analysis/storm.py
  assets/planner.js    the models, tier ladder and checklist, client-side
  creek.html, storm.html   legacy live pages (browser-fetched gauges, alerts, radar)
  report.html          the winter 2025-26 analysis write-up
.github/workflows/forecast.yml   runs forecast.py every 6 h and commits docs/data/
```

### The six-hour job (`forecast.py`)

Pulls, each isolated so one dead feed never blanks the file:

| Source | What | Notes |
|---|---|---|
| NWS grid | QPF periods + active alerts for the house | `api.weather.gov` |
| Open-Meteo | hourly rain, 7 days, plus ECMWF / GFS / HRRR 24 h | **bias-corrected per `qpf_bias`**: ×1.35 for the first 24 h, sliding to ×2.0 at 72 h and held at ×2.0 beyond (extrapolated: the factors were measured at 1 and 3 days) |
| CNRFC | 6-hourly point QPF, days 1–6 | no Marin point exists; Napa (`APC`) and Venado (`VENC1`) bracket the house |
| CW3E | maximum forecast AR Scale at the coast off Marin | the JSON behind the AR Scale plume map, points 38.0N/123.0W and 37.5N/122.5W |
| USGS 11460000 | Ross stage and flow, last 7 days | baseflow = 10th percentile of the week |
| NOAA CO-OPS 9414290 | predicted Bay high and low tides, 8 days (San Francisco, ft above MLLW) | shown beside the creek crest; not in any model |
| Open-Meteo, per model | ECMWF IFS and AIFS, GFS, ICON, GEM: each model's own hourly rain, up to 16 days | raw, for comparison (`model_hourly`); not in any model |
| NOAA CPC | 6-10 day, 8-14 day and monthly outlooks at the house (lean and probability) | read from NOAA's map service (`cpc_outlook`) |
| Open-Meteo ensembles | GEFS to 35 days, ECMWF ensemble to 15, ECMWF extended range to 46: daily rain for every member | raw, for odds over a week or a trip (`ensembles`); not in any model |
| Ambient | station rain per local day | needs `AMBIENT_APP_KEY` / `AMBIENT_API_KEY` |

Then it computes the **ground wetness index**: the antecedent precipitation index
(API, 0.9/day decay) that both creek models were fitted on, rebuilt from the
station's daily totals. `rain_daily.json` is a ledger that grows through the
season; the job re-reads the last three days each run (further back if earlier
runs could not read the station) and fills any gap from Open-Meteo's analysis,
marking those days as model. When a run cannot read the station the ledger keeps
its last values and `wetness.station_rain_stale` says so. Ross baseflow gives a loose
cross-check (`baseflow_to_api`, R² 0.50) and is the fallback when the station is
unreachable. `saturated_api_in` (5.2 in, the index when the January 2026 storm
began) sets 100 % on the wetness bar.

Finally it picks the wettest 48 h in the horizon and writes `prefill`: the
48-hour total, peak hourly rate, onset / heaviest hour / end, the index, the AR
category and whether a Flood Watch is up. The planner starts from those and the
chips under each slider offer the other sources' numbers.

### The planner (`planner.html`, `assets/planner.js`)

All from `models.json`:

- **Bridge Street crest**, in two steps (`models.json → crest`, written by `analysis/crest_refit.py`):
  1. `level_at_burst = 0.42 + 0.73 × level_at_start + 0.68 × rain_before_burst × saturation + 1.43 × rain_in_the_3h_before × saturation`:
     the creek level when the storm's heaviest 2 hours begin (`crest.level`, typical error 0.5 ft).
  2. `peak_ft = 1.51 + 0.31 × total_in + 0.13 × API + 0.08 × heaviest_6h_in × saturation + 0.90 × heaviest_2h_in × saturation × level_at_burst`,
  where `saturation = min((rain since Oct 1 + this storm's rain before its heaviest 6 h) / 10 in, 1)`
  (R² 0.84, n = 194 storms, winters 2018-19 to 2026-27, highest crest 15.91 ft).
  The last term is why: on Dec 29, 2026 a 1.7-inch burst landed on a creek already at 7 ft and
  the crest reached 15.91 ft, where the earlier three-term model (total, API, heaviest 6 h)
  said 8.7 ft. The band is 35 % of the predicted crest, at least 1.2 ft; it held 95 % of storms when
  each winter was left out of the fit. It still runs low on the biggest crests (0.6 ft on average
  for crests of 6 ft or more, about 3 ft on Dec 29, 2026 with the rain known), and the planner says so.
  `level_at_start` is the last Bridge Street reading in `forecast.json`, carried forward to the
  onset by the creek's measured fall-back between storms (toward 2.1 ft, time constant 25 h;
  `crest.level.recession`). The planner shows it in a box that can be overtyped with the current
  reading on a storm day. Rain between now and the onset is not counted in it.
  Rain before Nov 2025 is Marin County's gauge at San Anselmo
  fire station 19 (the Bridge Street site) scaled 6 % up to the house station, which it tracks at
  r = 0.995. The heaviest 6 and 2 hours come from the hourly forecast behind each plan.
  `python analysis/crest_refit.py fit` prints it against the alternatives. Last winter's two-input
  fit (`event_peak`: 1.19 + 0.93 × total + 0.33 × API, n = 24) is kept for the report page only.
- **Creek water at the back of the house** (`config.json → planner.street_water`): a rule of thumb from
  two events, not a fit. On Dec 29, 2026 water reached the back garage 81 to 91 min after Bridge Street
  passed 13 ft, 58 to 68 min after 15 ft, and 31 to 41 min after the gauge stopped rising at 15.91 ft
  (it went silent for half an hour there: the creek was out of its banks). On Oct 24, 2021 a 13.80 ft
  crest did not reach the house. The planner shows "possible" when the top of the crest range reaches
  15 ft and "likely" when the crest itself does, with clock times; `creek.html` runs the same clock on
  the live readings (`app.js` `streetWaterLive`). Add each new event to the config block.
- **Rate-based cross-check**: the Layer 3A rising-limb model fed an estimated
  heaviest-6-hour rain (`r6h_from_storm`, R² 0.83).
- **Ross equivalent** from `bridge = 0.767 × ross − 1.96` (R² 0.997), with the
  fitted range flagged.
- **Distance to 6.5 and 13 ft**, and the rain still needed to reach each.
- **Sump at the peak rate**: peak 15-minute inflow from the heaviest 10 minutes
  (`0.31 × peak_1h`) and the index (R² 0.89), then the pit identity
  `run_s = 14 / (1 − Qin/Qp)` and runs per hour from run + refill. The
  run-level model (10 min of rain ending 5 min after the run starts, R² 0.72)
  gives the typical run, and its stressed-run variant the worst single run
  with a band (report §3).
- **Tier** on the `config.json` ladder, each rule fed the planner's equivalent
  (the 48-h total × 0.8 stands in for the heaviest 24 h).
- **Checklist** from `config.json → planner.checklist`: each item is anchored to
  rain onset or the creek crest (heaviest hour + the median 0.8 h lag) with an
  offset in hours and a minimum tier.

**Plan the 3 days starting** moves the pre-fill from the next 72 h to the 72 h
that begin on a chosen date (a date box, one chip per forecast day, or
`planner.html?from=YYYY-MM-DD`), for a storm later in the week. `planWindow` in
`planner.js` runs the job's wettest-48-h search over `forecast.json`'s hourly
table for those days. Start dates stop at today + 5, the last one for which a
7-day forecast still holds a full 48-hour storm. Hours past 3 days use the
3-day bias factor, and the page says how many there are.

In every view the wetness the models see is the index **at the storm's onset**:
today's value decayed 0.9× a day, plus the corrected rain forecast to fall
before then (`forecast.py api_at_lead`, mirrored in `planWindow`). The wetness
page still shows today's index.

**Bay high tides** lists the predicted high tides around the planned storm,
how far each falls from the expected creek crest, and any NWS coastal flood
alert. It is information for the lower creek and the low bayside roads, and is
deliberately in neither the crest model nor the tier ladder:
`analysis/tide_check.py` compares a year of San Francisco tides with the two
gauges and finds no tidal signal (dry-weather Ross moves 0.004 in per foot of
tide, and sat flat through the October 2026 king tides).

**The weeks ahead** sets each model's own daily rain side by side (raw), next
to the NWS grid and the planner's corrected figure. Below that, the ensembles
give odds by week out to six weeks, and for any range of dates you enter
(kept in the browser; `planner.html?odds=2026-12-15..2026-12-27` works too):
the middle run's total and the share of runs with 1 in or more, 3 in or more,
and at least one 1-inch day. Each row also shows what is normal for those
dates, from `data/rain_normals.json` (the Kentfield co-op gauge since 1990,
`analysis/rain_normals.py`), because raw ensemble rain on a 25-50 km grid runs
at about half of what the gauge here catches. NOAA's 6-10 day, 8-14 day and
monthly outlooks for the house follow. None of it feeds the crest, the sump
numbers or the tier.

`node analysis/tier_check.js` prints the tier the planner would show, for the
default plan and every start date it offers, using the page's own code. It is
what a scheduled check runs to decide whether to send an alert.

**Save this plan** stores the inputs and outputs in the browser; `storms.html`
lists saved plans under the storm tables. The tables themselves need no hand
entry: `data/storms.json` holds one row per storm of 0.10 in or more this
season, in the same shape as last winter's catalog, and is rebuilt from the
station, the creek gauges and the pump log every time
`analysis/update_data.py` runs. The PumpFuse live feed stays out on purpose;
the app's own alerts cover the pump.

## Setup

1. Repo → Settings → Secrets → Actions: `AMBIENT_APP_KEY`, `AMBIENT_API_KEY`,
   optionally `FLOODBOARD_CONTACT` (an email for the User-Agent).
2. Repo → Settings → Pages → Deploy from branch `main`, folder `/docs`.
3. Actions → **forecast** → Run workflow once; the log's last line prints the
   48-h total, peak rate, index and any feed errors. After that it runs on its
   own. It is scheduled every three hours because GitHub's cron is best-effort and
   drops about half the slots, so in practice a run lands roughly every six hours.
4. Locally: `pip install requests python-dotenv`, put the Ambient keys in `.env`,
   `python forecast.py`, then serve `docs/` with any static server.

Re-run `python analysis/export_models.py` after any refit (it needs pandas and
pyarrow and reads `analysis/timeline.parquet` + `events.csv`).

The raw inputs are tracked: station rain (`imports/station.csv`), the pump log
(`imports/PumpFuse.csv`), Bridge Street stage and the USGS month files.
`python analysis/update_data.py` brings them up to now; new pump runs come from
an app export merged with `update_data.py pump <file>`.

## What was retired

- `poller.py` and the 15-minute `poll.yml`. `docs/data/latest.json` and
  `history.csv` stay as the last snapshot (the legacy live pages overlay fresh
  gauge reads on them) but no longer grow.
- The sump adapter (`fetch_sump`): the PumpFuse PF03 has no local API, and the
  planner does not need one.
- `rainfall.html`, which only read the archive.
- The dead CNRFC (`restricted/graphicalRVF_csv.php`, 401) and CW3E
  (`ar_scale_summary.json`, 404) endpoints, replaced as in the table above.
- Pushover tier-change pushes, which lived in the poller.

## Pump capacity is a derived number, not a measured one

The 84 GPM used throughout is the **nameplate** figure for the Zoeller N140.
Geometry (a 36-inch pit, 4.41 gal per inch, an *assumed* 4.5-inch float travel)
gives 85.0 GPM, and the 14-second shortest run gives the same drawdown volume,
so the three agree. But the float travel is assumed: at 4.0 in delivered drops
to 75.5 GPM and at 3.0 in to 56.7 GPM, and every inflow and stress figure
scales with it. Measuring the actual float travel is the single highest-value
calibration left.

## December 2005

Water entered this basement from the north side in the 2005 flood, before the
sump existed. The defense against creek flooding on that side is physical
barriers, not the pump; the checklist's Act-tier items are about the barriers.
See `analysis/report.md` §7 for what is and is not known about that event.

## Tiers

Quiet < Watch < Prepare < Act < Emergency; the highest satisfied rule wins
(`config.json → tiers`, rebuilt from the winter 2025-26 replay, report §6).
