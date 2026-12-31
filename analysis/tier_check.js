#!/usr/bin/env node
/* The tier the planner would show, without a browser.

     node analysis/tier_check.js            # human-readable
     node analysis/tier_check.js --json     # the same as JSON
     node analysis/tier_check.js --forecast old.json   # judge another forecast file

   Loads docs/assets/planner.js (the code the page runs) and evaluates the
   forecast file's default plan and every start date the planner offers, so a
   scheduled check can say "the planner is at Prepare or higher" exactly as the
   page would. It reads docs/data/forecast.json and models.json as committed;
   pull first. Nothing here touches the network or writes a file.

   `spike` marks a plan whose heaviest hour is more than twice any single
   model's: the planner follows a short-range run inside 18 h, and that run has
   overcalled the peak hour before (Nov 2, Nov 17 and Nov 24, 2026). */
const fs = require("fs"), path = require("path"), vm = require("vm");
const ROOT = path.resolve(__dirname, "..");
const read = f => JSON.parse(fs.readFileSync(path.join(ROOT, f), "utf8"));
const ctx = { document: { addEventListener() {}, querySelector() { return null; }, getElementById() { return null; } },
              window: {}, localStorage: { getItem() { return null; }, setItem() {} }, Intl, Date, Math, JSON, console, fetch() {} };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(ROOT, "docs/assets/planner.js"), "utf8")
  + ";this.api={evaluatePlan,planWindow,planDays,planShape,TIER_ORDER};", ctx);
const { evaluatePlan, planWindow, planDays, planShape, TIER_ORDER } = ctx.api;
const fi = process.argv.indexOf("--forecast");      // another forecast file, e.g. an old one from git, for testing
const F = fi > 0 ? JSON.parse(fs.readFileSync(process.argv[fi + 1], "utf8")) : read("docs/data/forecast.json");
const M = read("docs/data/models.json"), p = F.prefill || {};

function otherModelsPeak(onset, end) {     // heaviest single hour any one model has inside the storm
  const mh = F.model_hourly || {};
  if (!mh.t0 || !onset) return null;
  const t0 = Date.parse(mh.t0 + ":00Z"), a = Date.parse(onset + ":00Z") - 6 * 3600e3, b = Date.parse((end || onset) + ":00Z") + 6 * 3600e3;
  let best = null;
  for (const [k, v] of Object.entries(mh.models || {})) {
    if (k === "gfs") continue;             // the planner's own source at short range
    v.forEach((x, i) => { const t = t0 + i * 3600e3; if (x != null && t >= a && t <= b && (best == null || x > best)) best = x; });
  }
  return best;
}
function plan(label, w) {
  const o = evaluatePlan(M, { total: w.total_48h_in || 0, peak1h: w.peak_1h_inhr || 0, api: w.api_in || 0, season: p.season_rain_in || 0,
                              shape: planShape(F, M, w),
                              onset: null, peakAt: null, end: null, ar_category: p.ar_category, flood_watch: p.flood_watch });
  const others = otherModelsPeak(w.onset, w.end);
  return { window: label, onset: w.onset || null, end: w.end || null, total_in: w.total_48h_in || 0, peak_1h_inhr: w.peak_1h_inhr || 0,
           wetness_in: w.api_in, peak_6h_in: +o.bridge.r6h.toFixed(2), peak_2h_in: +o.bridge.r2h.toFixed(2),
           creek_start_ft: +o.bridge.level0.toFixed(2), creek_at_burst_ft: o.bridge.level_at_burst == null ? null : +o.bridge.level_at_burst.toFixed(2), crest_ft: +o.bridge.pt.toFixed(2), crest_band_ft: [+o.bridge.lo.toFixed(1), +o.bridge.hi.toFixed(1)],
           sump_typical_s: Math.round((o.sump.typical || o.sump.mean).run_s), sump_worst_s: o.sump.worst ? Math.round(o.sump.worst.run_s) : null,
           street_water: o.street ? o.street.level : null,
           tier: o.tier.tier, level: o.tier.level, reasons: o.tier.reasons,
           other_models_peak_1h: others, spike: others != null && (w.peak_1h_inhr || 0) > 2 * Math.max(others, 0.1) };
}
const plans = [plan("next 3 days", p)];
for (const d of planDays(F, M).slice(1)) {
  const w = planWindow(F, M, d.date);
  if (w && !w.dry && !plans.some(x => x.onset === w.onset)) plans.push(plan("from " + d.date, w));
}
const top = plans.reduce((a, b) => (b.level > a.level ? b : a));
const out = {
  forecast_generated: F.generated_local, age_h: +((Date.now() - Date.parse(F.generated_utc)) / 3600e3).toFixed(1),
  feeds_down: Object.keys(F.errors || {}), highest_tier: top.tier, alert: top.level >= TIER_ORDER.indexOf("prepare"),
  wetness_today_in: (F.wetness || {}).api_in, creek_now: { ross_ft: (F.creek_now || {}).ross_stage_ft, bridge_ft: (F.creek_now || {}).bridge_stage_ft },
  coastal_or_flood_alerts: (F.alerts || []).map(a => a.event).filter(e => /flood/i.test(e || "")),
  plans,
};
if (process.argv.includes("--json")) console.log(JSON.stringify(out, null, 1));
else {
  console.log(`forecast ${out.forecast_generated} (${out.age_h} h old)${out.feeds_down.length ? " feeds down: " + out.feeds_down.join(", ") : ""}`);
  console.log(`highest tier: ${out.highest_tier.toUpperCase()}   alert (Prepare or higher): ${out.alert ? "YES" : "no"}`);
  for (const x of plans) console.log(`  ${x.window}: ${x.tier}  ${x.total_in} in, peak ${x.peak_1h_inhr} in/hr, onset ${x.onset || "-"}; crest ${x.crest_ft} ft (${x.peak_2h_in} in in 2 h on a creek near ${x.creek_at_burst_ft} ft), `
    + `sump ${x.sump_typical_s}-${x.sump_worst_s} s${x.spike ? "  [peak hour is a short-range spike: other models top out at " + x.other_models_peak_1h + "]" : ""}`
    + (x.reasons.length ? "\n      " + x.reasons.join("; ") : ""));
}
