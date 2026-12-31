/* 52 Woodland storm planner — shared client-side code.

   Every number on planner.html / wetness.html / storms.html is computed here
   from two committed files:
     data/models.json    coefficients exported from analysis/ (export_models.py)
     data/forecast.json  inputs written every 6 h by forecast.py
   Nothing is fetched live; the sliders are the live part. */

const TZ = "America/Los_Angeles";
const PAGES = [
  { id: "planner", href: "planner.html", label: "Planner" },
  { id: "wetness", href: "wetness.html", label: "Wetness" },
  { id: "storms",  href: "storms.html",  label: "Storms" },
  { id: "creek",   href: "creek.html",   label: "Creek (live)" },
  { id: "storm",   href: "storm.html",   label: "Radar" },
  { id: "report",  href: "report.html",  label: "Report" },
];
const TIER_ORDER = ["quiet", "watch", "prepare", "act", "emergency"];
const TIER_LABEL = { quiet: "Quiet", watch: "Watch", prepare: "Prepare", act: "Act",
                     emergency: "EMERGENCY" };

const $ = id => document.getElementById(id);
const fmt = (v, d = 2) => (v == null || v === "" || isNaN(v)) ? "–" : Number(v).toFixed(d);
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const clockOpts = { timeZone: TZ, weekday: "short", hour: "numeric", minute: "2-digit" };
const dateOpts = { timeZone: TZ, month: "short", day: "numeric" };
const whenStr = ms => new Date(ms).toLocaleString("en-US", clockOpts);
const dayStr = ms => new Date(ms).toLocaleString("en-US", dateOpts);

/* ---- nav ---- */
function renderNav(active) {
  const el = document.querySelector("header.top");
  if (!el) return;
  el.innerHTML =
    `<div class="top-in">
       <a class="brand" href="index.html">52 Storm Planner</a>
       <nav class="tabs">${PAGES.map(p =>
         `<a href="${p.href}"${p.id === active ? ' class="active"' : ''}>${p.label}</a>`).join("")}</nav>
       <span class="tierchip quiet" id="tierchip">–</span>
     </div>`;
}
function setTierChip(tier) {
  const c = $("tierchip"); if (!c) return;
  c.className = "tierchip " + tier;
  c.textContent = TIER_LABEL[tier] || tier;
}

/* ---- data ---- */
async function loadJSON(path) {
  const r = await fetch(path + "?" + Date.now());
  if (!r.ok) throw new Error(path + " " + r.status);
  return r.json();
}
async function loadModelsAndForecast() {
  const [models, forecast] = await Promise.all([
    loadJSON("data/models.json"),
    loadJSON("data/forecast.json").catch(e => ({ _missing: String(e) })),
  ]);
  return { models, forecast };
}
/* "YYYY-MM-DDTHH:MM" written in LA local time -> ms epoch. datetime-local
   inputs produce the same string, so one parser serves both. */
function parseLocal(s) {
  if (!s) return null;
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(s);
  if (!m) return null;
  const guess = Date.UTC(+m[1], m[2] - 1, +m[3], +m[4], +m[5]);
  // offset of LA at that instant (handles DST), two passes for the edge hour
  const off = t => {
    const p = new Intl.DateTimeFormat("en-US", { timeZone: TZ, hour12: false, year: "numeric",
      month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })
      .formatToParts(new Date(t)).reduce((a, x) => (a[x.type] = x.value, a), {});
    const h = p.hour === "24" ? 0 : +p.hour;
    return Date.UTC(+p.year, p.month - 1, +p.day, h, +p.minute) - t;
  };
  let t = guess - off(guess);
  t = guess - off(t);
  return t;
}
function toLocalInput(ms) {
  if (ms == null) return "";
  const p = new Intl.DateTimeFormat("en-US", { timeZone: TZ, hour12: false, year: "numeric",
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })
    .formatToParts(new Date(ms)).reduce((a, x) => (a[x.type] = x.value, a), {});
  const h = p.hour === "24" ? "00" : p.hour;
  return `${p.year}-${p.month}-${p.day}T${h}:${p.minute}`;
}

/* ---- models ----------------------------------------------------------- */
function lin(fit, ...x) {
  const b = fit.beta;
  const k = b.length - x.length;          // 1 with intercept, 0 through origin
  let y = k ? b[0] : 0;
  x.forEach((v, i) => { y += b[k + i] * v; });
  return y;
}

/* Bridge Street crest (models.json -> crest, nine winters of county and station
   data), in two steps. Step 1 (crest.level): the creek level when the storm's
   heaviest 2 hours begin, from the level at the start of the plan and the rain
   before the burst. Step 2: storm total, wetness index at onset, the heaviest 6
   hours scaled by saturation, and the heaviest 2 hours scaled by saturation and
   by that level, because a burst on a creek that is already high counts for more.
   Saturation is the rain since Oct 1 plus this storm's rain before its heaviest
   6 hours, over sat_cap_in, capped at 1.
   `shape` carries what the hourly forecast knows ({peak_6h_in, lead_rain_in,
   peak_2h_in, lead2_in, last3_in, level0_ft, season_in}, from planShape); what it
   lacks is estimated from the total and the peak hour. peak_1h_ref is the peak
   hour that shape was read with: a peak moved by hand moves the heaviest 2 hours
   with it. Returns point, band, and the rain needed to reach each town line. */
function crestShape(M, total, peak1h, shape) {
  const x = shape || {}, S = M.crest.shape || {}, L = M.crest.level || {};
  const est = peak1h != null ? lin(M.r6h_from_storm, total, peak1h) : 0.56 * total;   // 0.56: median share, storms of 1.5 in or more
  let r6 = x.peak_6h_in != null ? x.peak_6h_in : Math.max(0, Math.min(total, est));
  const lead = x.lead_rain_in != null ? x.lead_rain_in : Math.max(0, total - r6) / 2;  // about half the rest falls first
  let pk2 = x.peak_2h_in != null
    ? x.peak_2h_in + (peak1h != null && x.peak_1h_ref != null ? (S.pk2_per_pk1 || 0) * (peak1h - x.peak_1h_ref) : 0)
    : peak1h != null ? (S.pk2_per_pk1 || 0) * peak1h + (S.pk2_per_pk6 || 0) * r6 : (S.pk2_share_of_pk6 || 0.5) * r6;
  pk2 = Math.max(pk2, 0);
  if (x.peak_2h_in == null) pk2 = Math.min(Math.max(pk2, peak1h || 0), r6);   // an estimate stays inside the 6 hours
  else r6 = Math.max(r6, pk2);                                                 // a peak raised by hand lifts the 6 hours too
  const lead2 = x.lead2_in != null ? x.lead2_in : lead + (r6 - pk2) / 2;       // the burst sits mid-way through the 6 hours
  const last3 = x.last3_in != null ? x.last3_in : Math.min(lead2, (r6 - pk2) / 2);
  return { r6, lead, pk2, lead2, last3, season: x.season_in || 0,
           level0: x.level0_ft != null ? x.level0_ft : (L.quiet_level_ft ?? 2) };
}
function crestSat(M, c) { return Math.min((c.season + c.lead) / M.crest.sat_cap_in, 1); }
/* Step 1: the creek level when the heaviest 2 hours begin. */
function levelAtBurst(M, c) {
  const L = M.crest.level, sat = crestSat(M, c);
  if (!L) return null;
  return Math.max(0, L.beta[0] + L.beta[1] * c.level0 + L.beta[2] * c.lead2 * sat + L.beta[3] * c.last3 * sat);
}
function crestAt(M, total, api, c) {
  const b = M.crest.beta, sat = crestSat(M, c);
  let pt = b[0] + b[1] * total + b[2] * api + b[3] * c.r6 * sat;
  if (b.length > 4 && M.crest.level) pt += b[4] * c.pk2 * sat * levelAtBurst(M, c);
  return pt;
}
/* The creek level a plan starts from: the last gauge reading, carried forward to
   the onset. Between storms the creek falls back toward a base level
   (crest.level.recession, fitted on dry spells); a creek below the base stays put.
   Rain between now and the onset is not counted, so a plan that starts after an
   earlier storm in the forecast begins too low: type the level in the box. */
function startLevel(F, M, onset) {
  const L = (M.crest || {}).level || {}, R = L.recession || {}, quiet = L.quiet_level_ft ?? 2;
  const cn = (F && F.creek_now) || {}, now = cn.bridge_stage_ft;
  if (now == null) return { level0_ft: quiet, gauge_ft: null, source: "typical" };
  const read = Date.parse(cn.bridge_observed || (F && F.generated_utc) || "") || Date.now();
  const hrs = onset ? Math.max(0, (parseLocal(onset) - read) / 3600e3) : 24;
  const base = R.base_ft ?? quiet;
  const fell = now > base ? base + (now - base) * Math.exp(-hrs / (R.tau_h || 24)) : now;
  return { level0_ft: fell, gauge_ft: now, gauge_at: read, hours_to_onset: hrs, base_ft: base,
           source: now - fell < 0.05 ? "gauge" : "receded" };
}
function predictBridge(M, total, api, peak1h, shape) {
  const f = M.crest, c = crestShape(M, total, peak1h, shape);
  const pt = crestAt(M, total, api, c);
  const half = Math.max(f.band_min_ft, f.band_frac * pt);
  // rain for a line: this storm scaled up with its shape kept (same share in the heaviest 6 h)
  const k = total > 0 ? { r6: c.r6 / total, lead: c.lead / total, pk2: c.pk2 / total, lead2: c.lead2 / total, last3: c.last3 / total }
    : { r6: 0.56, lead: 0.22, pk2: 0.33, lead2: 0.335, last3: 0.115 };
  const at = t => crestAt(M, t, api, { r6: k.r6 * t, lead: k.lead * t, pk2: k.pk2 * t, lead2: k.lead2 * t, last3: k.last3 * t,
                                       season: c.season, level0: c.level0 });
  const needed = line => {
    if (pt >= line) return total;
    let lo = total, hi = Math.max(1, total * 2);
    while (at(hi) < line && hi < 80) hi *= 2;
    for (let i = 0; i < 40; i++) { const mid = (lo + hi) / 2; if (at(mid) < line) lo = mid; else hi = mid; }
    return hi;
  };
  const m = f.fitted_max;
  return {
    pt, lo: Math.max(0, pt - half), hi: pt + half, band: half,
    r6h: c.r6, r2h: c.pk2, saturation: crestSat(M, c), level0: c.level0, level_at_burst: levelAtBurst(M, c),
    rain_to_notify: needed(6.5), rain_to_flood: needed(13.0),
    extrapolated: pt > m.crest_ft || total > m.total_rain_in || c.r6 > m.peak_6h_in,
  };
}
/* Layer 3A cross-check: rising-limb stage from the heaviest 6 h, which is
   itself estimated from the total and the peak hourly rate. */
function crossCheck(M, total, peak1h, api, r6h) {
  const r6 = r6h != null ? r6h : Math.max(0, Math.min(total, lin(M.r6h_from_storm, total, peak1h)));
  const cp = M.creek_predictor;
  return { r6h: r6, pt: cp.intercept + cp.coef_r6h_in * r6 + cp.coef_api * api, band: cp.band_95_ft };
}
function rossEquivalent(M, bridge) {
  const r = M.ross_to_bridge;
  const ross = (bridge - r.intercept) / r.slope;
  return { ross, inRange: ross <= r.fitted_ross_range_ft[1] };
}
/* Sump at the peak rate.
   Event level: peak 15-min inflow from the heaviest 10 minutes and wetness, then
   the pit identity run_s = V/(Qp-Qin), cycle = run + refill (V/Qin).
   Run level: the typical single run at that rate (sump_stress_run, 10 min of
   rain ending 5 min after the run starts) and a worst-run estimate at the 95 %
   edge of the residual spread on stressed runs. */
function sumpAt(M, peak1h, api, season) {
  const r10 = lin(M.r10_from_r1h, peak1h);
  const Qp = M.pump.rated_gpm, V = M.pump.drawdown_gal, tmin = M.pump.min_run_s;
  const fromStress = st => {
    const stress = clamp(st, 0, 0.98);
    const run = tmin / (1 - stress);
    const q = stress * Qp;
    const refill = q > 0.5 ? V / q * 60 : Infinity;
    return { gpm: q, stress, run_s: run, runs_per_hr: isFinite(refill) ? 3600 / (run + refill) : 0, capacity: stress >= 0.98 };
  };
  const inflow = Math.max(0, lin(M.sump_inflow, r10, api));
  const out = { r10, mean: fromStress(inflow / Qp), extrapolated: peak1h > M.observed_maxima.peak_1h_in };
  const R = M.sump_stress_run;
  if (R && R.beta) {
    const typ = R.beta[0] + R.beta[1] * r10 + R.beta[2] * api + (R.beta[3] || 0) * (season || 0);
    out.typical = fromStress(typ);
    // worst single run: the typical run plus the 95 % residual spread seen on
    // stressed runs. Last winter's 134 s outlier sat beyond even this.
    const band = 1.96 * (R.residual_sd_stressed || 0.08);
    out.worst = fromStress(typ + band);
  }
  return out;
}

/* Tier for a planned storm, on the config ladder. The ladder was written for
   live readings; here each rule is fed the planner's equivalent. */
function planTier(M, inp, out) {
  const T = M.tiers, P = M.planner;
  const reasons = []; let level = 0;
  const up = (n, why) => { level = Math.max(level, n); reasons.push(why); };
  if (inp.ar_category != null && inp.ar_category >= T.watch.cw3e_ar_category_min)
    up(1, `CW3E AR scale ${inp.ar_category} forecast for the coast`);
  if (inp.flood_watch) up(1, "NWS Flood Watch in effect");
  if (inp.total >= T.watch.qpf_72h_corrected_in) up(1, `${fmt(inp.total)}" storm total`);
  const peak24 = inp.total * (P.peak_24h_fraction_of_48h || 0.8);
  if (peak24 >= T.prepare.qpf_24h_corrected_in)
    up(2, `~${fmt(peak24, 1)}" in the heaviest 24 h`);
  if (out.bridge.pt >= T.prepare.bridge_ft_with_rain.bridge_ft && inp.total >= T.prepare.bridge_ft_with_rain.qpf_24h_corrected_in)
    up(2, `Bridge St expected ${fmt(out.bridge.pt, 1)} ft`);
  const runS = out.sump.typical ? out.sump.typical.run_s : out.sump.mean.run_s;   // single-run rules want the run-level model
  const rate10 = out.sump.r10 * 6;   // the storm's heaviest 10 min, in/hr: the observed thresholds
  if (T.emergency.sump_rate_10min_inhr && rate10 >= T.emergency.sump_rate_10min_inhr)
    up(4, `${fmt(rate10, 1)} in/hr over 10 min: pump expected to run without stopping`);
  else if (T.act.sump_rate_10min_inhr && rate10 >= T.act.sump_rate_10min_inhr)
    up(3, `${fmt(rate10, 1)} in/hr over 10 min: long sump runs start`);
  else if (T.prepare.sump_rate_10min_inhr && rate10 >= T.prepare.sump_rate_10min_inhr)
    up(2, `${fmt(rate10, 1)} in/hr over 10 min: pump runs lengthen`);
  if (runS >= T.emergency.primary_run_no_stop_s || (out.sump.typical && out.sump.typical.capacity)) up(4, "primary pump at capacity");
  else if (runS >= T.act.sump_run_s) up(3, `sump runs ~${fmt(runS, 0)} s`);
  else if (runS >= T.prepare.sump_run_s) up(2, `sump runs ~${fmt(runS, 0)} s`);
  if (out.bridge.pt >= T.act.predicted_bridge_ft) up(3, `Bridge St expected ${fmt(out.bridge.pt, 1)} ft, past the 6.5 ft notify line`);
  if (out.ross.ross >= T.act.ross_ft) up(3, `Ross equivalent ${fmt(out.ross.ross, 1)} ft`);
  if (out.bridge.pt >= 13) up(4, "Bridge St expected at the 13 ft flood-horn line");
  if (out.ross.ross >= T.emergency.ross_ft) up(4, `Ross equivalent ${fmt(out.ross.ross, 1)} ft, above NWS action stage`);
  return { tier: TIER_ORDER[level], level, reasons };
}

/* Checklist with clock-time deadlines from the storm timing. */
function checklist(M, tierLevel, onsetMs, crestMs) {
  return (M.planner.checklist || []).map(c => {
    const base = c.when === "crest" ? crestMs : onsetMs;
    const due = base != null ? base + c.offset_h * 3600e3 : null;
    const need = TIER_ORDER.indexOf(c.min_tier);
    return { ...c, due, active: tierLevel >= need, needLabel: TIER_LABEL[c.min_tier] };
  }).sort((a, b) => (a.due ?? Infinity) - (b.due ?? Infinity));
}

/* Creek water at the back of the house (planner.street_water in config.json: two
   events, a rule of thumb). "likely" when the predicted crest reaches the level
   it took, "possible" when only the top of the range does. The clock runs from
   the crest: the water left the creek when it stopped rising and took about
   half an hour overland. */
function streetWater(M, bridge, crestMs) {
  const S = (M.planner || {}).street_water;
  if (!S) return null;
  const level = bridge.pt >= S.likely_ft ? "likely" : bridge.hi >= S.likely_ft ? "possible" : "no";
  const at = m => crestMs != null ? crestMs + m * 60e3 : null;
  return { level, from: at(S.min_after_crest[0]), to: at(S.min_after_crest[1]), horn: at(-S.horn_to_crest_min), rule: S };
}

/* One call that does everything the planner needs for a set of inputs. */
function evaluatePlan(M, inp) {
  const bridge = predictBridge(M, inp.total, inp.api, inp.peak1h, inp.shape || { season_in: inp.season || 0 });
  const cross = crossCheck(M, inp.total, inp.peak1h, inp.api, bridge.r6h);
  const ross = rossEquivalent(M, bridge.pt);
  const sump = sumpAt(M, inp.peak1h, inp.api, inp.season);
  const out = { bridge, cross, ross, sump };
  out.tier = planTier(M, inp, out);
  const lag = (M.timing && M.timing.lag_peak_rain_to_crest_h) || M.planner.lag_peak_rain_to_crest_h || 1;
  out.lagH = Math.max(1, Math.round(lag * 2) / 2);   // never less than an hour, half-hour steps
  out.crestMs = inp.peakAt != null ? inp.peakAt + out.lagH * 3600e3 : null;
  out.street = streetWater(M, bridge, out.crestMs);
  out.checklist = checklist(M, out.tier.level, inp.onset, out.crestMs);
  return out;
}

/* ---- planning for a chosen start date ----
   forecast.py pre-fills the planner from the wettest 48 h inside the next 72 h.
   planWindow runs the same search (storm_window) over the 72 h that start on a
   local date the user picks, from forecast.json's hourly table, so a storm later
   in the week can be planned before it is inside the default window.

   Rain is Open-Meteo times the lead-time bias factor, with the 3-day factor
   held past 72 h (forecast.py lead_factor; an extrapolation, the factor was
   measured at 1 and 3 days). It is worked out here from the raw hours, so the
   page does not depend on which version of the job wrote the file. Wetness is
   today's index carried to the onset: decayed per day, plus the corrected rain
   forecast to fall before the storm starts (forecast.py api_at_lead). */
function biasFactor(F, M, lead) {
  const b = (F.qpf && F.qpf.bias) || M.qpf_bias || {}, a = b.lead_24h || 1, c = b.lead_72h || 1;
  return lead <= 24 ? a : lead <= 72 ? a + (c - a) * (lead - 24) / 48 : c;
}
function correctedRain(F, M, h) {
  return h.om_in != null ? h.om_in * biasFactor(F, M, h.lead_h) : h.omc_in;   // null when Open-Meteo is down
}
/* What the crest model needs beyond the total, from hourly rain inside a storm
   window: its heaviest 6 hours and the storm rain that falls before them, and
   its heaviest 2 hours with the rain before those (all of it, and the last 3 h). */
function burstOf(vals) {
  const sum = a => a.reduce((x, y) => x + y, 0);
  const heaviest = n => {
    let best = -1, at = 0;
    for (let k = 0; k < Math.max(1, vals.length - n + 1); k++) {
      const s = sum(vals.slice(k, k + n));
      if (s > best + 1e-9) { best = s; at = k; }
    }
    return { best: Math.max(0, best), at };
  };
  const six = heaviest(6), two = heaviest(2);
  return { peak_6h_in: six.best, lead_rain_in: sum(vals.slice(0, six.at)),
           peak_2h_in: two.best, lead2_in: sum(vals.slice(0, two.at)), last3_in: sum(vals.slice(Math.max(0, two.at - 3), two.at)),
           burst_h: two.at };
}
/* The same for a plan. planWindow results carry it already; the job's prefill
   does not, so it is read from the hourly table over the prefill's own window
   (from its onset, inside the prefill horizon). season_in is the season's rain
   by the onset: today's plus what is forecast before it. */
function planShape(F, M, w) {
  if (w && w.peak_6h_in != null) return w;
  const hourly = (F && F.hourly) || [];
  const season0 = (F && F.wetness && F.wetness.season_rain_in) ?? (F && F.prefill && F.prefill.season_rain_in) ?? 0;
  const i = w && w.onset ? hourly.findIndex(h => h.t >= w.onset.slice(0, 16)) : -1;
  const start = startLevel(F, M, w && w.onset);
  const lvl = { level0_ft: start.level0_ft, start, peak_1h_ref: w ? w.peak_1h_inhr : null };
  if (i < 0) return { season_in: season0, ...lvl };
  const nws = w.source === "nws_grid";
  const rain = h => nws ? (h.nws_in || 0) : (correctedRain(F, M, h) ?? h.nws_in ?? 0);
  const stop = Math.min(i + ((M.planner || {}).storm_window_h || 48), F.prefill_horizon_h || 72);
  return { ...burstOf(hourly.slice(i, Math.max(stop, i + 1)).map(rain)), ...lvl,
           season_in: season0 + hourly.slice(0, i).reduce((a, h) => a + rain(h), 0) };
}
const PLAN_AHEAD_DAYS = 5;   // a 7-day forecast holds a full 48 h storm only for starts up to T+5
function planDays(F, M) {
  const hourly = (F && F.hourly) || [];
  const win = (M.planner || {}).storm_window_h || 48;
  const has = h => h.omc_in != null || h.om_in != null || h.nws_in != null;
  const out = [];
  hourly.forEach((h, i) => {
    const d = h.t.slice(0, 10);
    if (out.length > PLAN_AHEAD_DAYS || (out.length && out[out.length - 1].date === d)) return;
    const day = hourly.filter(x => x.t.slice(0, 10) === d && has(x));
    if (hourly.slice(i).filter(has).length < win) return;
    out.push({ date: d, rain_in: day.reduce((a, x) => a + (correctedRain(F, M, x) ?? x.nws_in ?? 0), 0) });
  });
  return out.slice(0, PLAN_AHEAD_DAYS + 1);
}
function planWindow(F, M, fromDate) {
  const hourly = (F && F.hourly) || [];
  const P = M.planner || {}, win = P.storm_window_h || 48, span = F.prefill_horizon_h || 72;
  const i0 = hourly.findIndex(h => h.t >= fromDate + "T00:00");
  if (i0 < 0) return null;
  const rows = hourly.slice(i0, i0 + span);
  const useOM = rows.some(h => correctedRain(F, M, h) != null);
  if (!useOM && !rows.some(h => h.nws_in != null)) return null;
  const rain = useOM ? h => correctedRain(F, M, h) || 0 : h => h.nws_in || 0;
  const ratio = P.nws_peak_1h_over_6h_mean || 2.5;
  const thr = (P.rain_threshold_in ?? 0.02) / (useOM ? 1 : ratio);   // NWS hours are 6-h means
  const vals = rows.map(rain);
  const w = Math.min(win, vals.length);
  let bestI = 0, bestS = -1;
  for (let i = 0; i + w <= vals.length; i++) {
    let sum = 0;
    for (let k = i; k < i + w; k++) sum += vals[k];
    if (sum > bestS + 1e-9) { bestS = sum; bestI = i; }
  }
  const sumOf = (arr, f) => arr.reduce((a, h) => a + (f(h) || 0), 0);
  const nwsPeak = seg => {   // heaviest 6 h / 6 x last winter's peak-hour ratio, as forecast.py nws_peak
    let best = 0;
    for (let i = 0; i < Math.max(1, seg.length - 5); i++) best = Math.max(best, sumOf(seg.slice(i, i + 6), h => h.nws_in));
    return best / 6 * ratio;
  };
  const decay = (M.wetness && M.wetness.decay_per_day) || 0.9;
  const pre = F.prefill || {};
  const apiToday = (F.wetness && F.wetness.api_in != null) ? F.wetness.api_in : (pre.api_today_in ?? pre.api_in ?? 0);
  const apiAt = lead => apiToday * Math.pow(decay, lead / 24)
    + hourly.filter(h => h.lead_h < lead).reduce((a, h) => a + rain(h) * Math.pow(decay, (lead - h.lead_h) / 24), 0);
  const r2 = v => +v.toFixed(2);
  const base = { from: fromDate, source: useOM ? "open_meteo_corrected" : "nws_grid", hours: rows.length,
                 api_today: apiToday, far_factor: biasFactor(F, M, 999) };

  const seg0 = vals.slice(bestI, bestI + w);
  const wet = seg0.map((v, i) => v >= thr ? i : -1).filter(i => i >= 0);
  if (!wet.length) {
    return { ...base, dry: true, total_48h_in: r2(Math.max(0, bestS)), peak_1h_inhr: 0, onset: null, peak_at: null, end: null,
             api_in: r2(apiAt(rows[0].lead_h)), beyond_h: 0, alt: {}, peak_alt: {},
             level0_ft: startLevel(F, M, rows[0].t).level0_ft, start: startLevel(F, M, rows[0].t) };
  }
  const onset = bestI + wet[0];
  let pk = bestI, end = bestI + wet[wet.length - 1];
  seg0.forEach((v, i) => { if (v > vals[pk]) pk = bestI + i; });
  for (let j = bestI + w; j < vals.length && vals[j] >= thr; j++) end = j;   // rain running past the window
  const seg = rows.slice(onset, onset + win);
  const probs = seg.filter(h => h.prob != null && rain(h) >= thr).map(h => h.prob);
  const max = f => seg.reduce((a, h) => Math.max(a, f(h) || 0), 0);
  const nwsPk = nwsPeak(seg);
  const corr = h => correctedRain(F, M, h);
  return {
    ...base, dry: false,
    total_48h_in: r2(sumOf(seg, rain)),
    peak_1h_inhr: r2(useOM ? vals[pk] : nwsPk),
    onset: rows[onset].t, peak_at: rows[pk].t, end: rows[end].t,
    api_in: r2(apiAt(rows[onset].lead_h)),
    ...burstOf(seg.map(rain)), level0_ft: startLevel(F, M, rows[onset].t).level0_ft, start: startLevel(F, M, rows[onset].t),
    peak_1h_ref: r2(useOM ? vals[pk] : nwsPk),
    season_in: ((F.wetness && F.wetness.season_rain_in) ?? pre.season_rain_in ?? 0)
      + hourly.filter(h => h.lead_h < rows[onset].lead_h).reduce((a, h) => a + rain(h), 0),
    pop_mean_pct: probs.length ? Math.round(probs.reduce((a, b) => a + b, 0) / probs.length) : null,
    hours_in_window: seg.length,
    beyond_h: seg.filter(h => h.lead_h > 72).length,      // hours on the extrapolated factor
    alt: { corrected: useOM ? r2(sumOf(seg, corr)) : null, raw: useOM ? r2(sumOf(seg, h => h.om_in)) : null, nws: r2(sumOf(seg, h => h.nws_in)) },
    peak_alt: { corrected: useOM ? r2(max(corr)) : null, raw: useOM ? r2(max(h => h.om_in)) : null, nws: r2(nwsPk), nws_even: r2(max(h => h.nws_in)) },
  };
}

/* Tier the forecast itself implies (for the header chip on pages without sliders). */
function tierFromForecast(M, F) {
  const p = (F && F.prefill) || {};
  if (!M || !F || F._missing) return "quiet";
  return evaluatePlan(M, { total: p.total_48h_in || 0, peak1h: p.peak_1h_inhr || 0, api: p.api_in || 0,
    shape: planShape(F, M, p),
    onset: null, peakAt: null, end: null, ar_category: p.ar_category, flood_watch: p.flood_watch }).tier.tier;
}

/* ---- saved plans (this browser only) ---- */
const PLANS_KEY = "planner.plans";
function loadPlans() { try { return JSON.parse(localStorage.getItem(PLANS_KEY) || "[]"); } catch { return []; } }
function savePlans(p) { try { localStorage.setItem(PLANS_KEY, JSON.stringify(p)); } catch {} }

/* ---- small SVG helpers for the wetness page ---- */
function svgEl(tag, attrs, text) {
  const e = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (text != null) e.textContent = text;
  return e;
}
