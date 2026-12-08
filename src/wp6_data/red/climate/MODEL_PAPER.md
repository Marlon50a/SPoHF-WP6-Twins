# Red climate model: weather → greenhouse level → per-height wire

**Version 1**, trained 2026-09-16 on 2025-10-08 → 2026-09-16.

## Abstract

A three-link chain predicting per-height greenhouse climate — temperature,
humidity, CO₂ and PAR at each growth section on each multi-height wire — from
publicly available weather and the greenhouse's own recent state. The chain is
split where the data is, not where the physics is tidiest: the wires have nine
usable summer weeks, the greenhouse-level sensors have eleven months, so only
the smallest link is asked to learn from the wires.

Every score is out-of-fold and reported against the baselines it has to beat.
That is the substance of the work. Fitting a ridge to a slowly-moving indoor
series is easy; producing a number that means something is not.

## 1. Why three links

```
OpenMeteo hourly
      │  Link 1 — calibrate the API to this site
      ▼
   s1000 (local outdoor station, 2025-10-08 →)
      │  Link 2 — greenhouse response; + indoor lags, hour, season
      ▼
greenhouse level (s2103 temp/hum/co2, s2100-02 par)
      │  Link 3 — per-height deviation; the only link needing wire data
      ▼
wire frame (device, height, measurement, time, value)
```

The wires came online late and partly broken
(`docs/red/wire-data-coverage.md`). A direct weather → per-height model would
put the whole weather relationship on nine summer weeks of wire data. Splitting
it means the wires only have to answer a much smaller question: how does this
height differ from the greenhouse-level sensor, right now?

## 2. Design choices

### 2.1 Deviation, not value (link 3)

Link 3 fits `height − reference`, not `height`. The profile shape becomes the
thing being learnt, errors from links 1-2 do not distort it, and a handful of
parameters per height suffice — which is the point, given how little wire data
exists.

The deviation is taken in whatever form is physically additive:

| Measurement | Form | Why |
|---|---|---|
| `temp`, `co2` | difference | Additive quantities. |
| `par` | **ratio** | Canopy attenuation is multiplicative — the same reasoning as the DLI model's constant `attenuation_factor`. |
| `hum` | difference in **absolute** humidity | See below. |

### 2.2 Humidity goes through absolute humidity

Relative humidity is not comparable between two heights at different
temperatures. Air at 20 °C and 80 % RH, warmed to 30 °C, reads **45.6 % RH** —
same air, same moisture, a 34-point "deviation" that is entirely a temperature
artefact. So the deviation is fitted on absolute humidity and converted back to
RH using the *predicted temperature at that height*, which also keeps any later
VPD consistent with the temperature and humidity it comes from. Saturation
vapour pressure is reused from `risk/metrics.py` rather than reimplemented.

Temperature is therefore predicted before humidity at any height.

### 2.3 Direct multi-horizon, not recursive

One model per `(target, horizon)`, fitted directly on that horizon, following
`blue/soil_forecaster.py`. Rolling a one-step model forward would compound its
own error; a direct fit does not.

### 2.4 Hourly

Hourly matches OpenMeteo's native resolution and resolves the diurnal cycle,
which is the thing daily aggregation throws away. Sensors resample cleanly from
their ~5-minute cadence, and resampling also absorbs the relay's burst writes —
`received_at` is insert time and is not unique per device.

### 2.5 Reference chosen by evidence, coverage first

Both declared greenhouse-level candidates are trained and compared. **Coverage
wins over a marginally better score**: `s2101` edges `s2103` on mean skill
(+0.271 vs +0.250) but has no CO₂ sensor, and its larger swing is most of why it
scores better — more variance left to explain. Choosing it would have produced a
model with no CO₂ in it while reporting a slightly better number.

## 3. What the scores are measured against

Three baselines, all reported per target and per horizon:

- **persistence** — carry the value at `t` forward. The hard one at short
  horizons, because indoor temperature barely moves in an hour.
- **climatology** — mean for that hour-of-day and month, built from the training
  rows only.
- **reference-as-is** (link 3) — assume the height equals the greenhouse-level
  sensor. If modelling the gradient does not beat ignoring it, link 3 has earned
  nothing.
- **constant offset** (link 3) — one fixed offset (or ratio) per height, fitted
  on the same day-block folds as the model, so it is out of fold like the model
  it is compared with. It is also a model link 3 may choose (§5.7).

Plus a **gradient score**: the H1→H5 profile shape, measured as error on
`value[h] − value[H1]` and the share of comparisons where the gradient points
the same way. A model can be right about every height's average and still draw
the profile upside down.

## 4. Results (v1)

### Link 1 — OpenMeteo → s1000, 8,012 hourly rows

| Sensor | R² (out-of-fold) | RMSE | Fed to link 2 |
|---|---|---|---|
| temp | 0.980 | 1.11 °C | yes |
| hum | 0.849 | 6.00 % | yes |
| lux | 0.840 | 10,725 lx | yes |
| wind_sp | **−0.538** | 70.1 | **dropped** |

Local wind is not predictable from OpenMeteo's 10 m wind at this site. A stage
that cannot beat its own mean is noise, and noise handed to link 2 is a feature
that can only cost it — so it is reported and then excluded.

### Link 2 — greenhouse level (`s2103`), refitted 2026-12-08 (v3)

Until v3, the "46 excluded" this heading carried was true of link 3 only: link 2
trained on the excluded span (§7.7, issue 084). The table is the v3 refit,
2025-10-08 → 2026-12-08 with the span dropped. Against the v1 table it replaces,
it moves for two reasons, a longer record and the fix; §7.7 separates the fix on
the same rows.

| Target | Horizon | RMSE | R² | vs persistence | vs climatology |
|---|---|---|---|---|---|
| temp | +1 h | 1.25 °C | 0.942 | +0.29 | +0.52 |
| temp | +3 h | 2.26 | 0.809 | +0.47 | +0.13 |
| temp | +6 h | 2.60 | 0.748 | +0.62 | −0.01 |
| temp | +12 h | 2.07 | 0.840 | +0.76 | +0.20 |
| temp | +24 h | 2.03 | 0.846 | +0.21 | +0.21 |
| temp | +48 h | 2.25 | 0.810 | +0.25 | +0.13 |
| hum | +1 h | 3.65 % | 0.938 | +0.20 | +0.61 |
| hum | +12 h | 6.99 | 0.776 | +0.68 | +0.25 |
| hum | +48 h | 7.14 | 0.764 | +0.32 | +0.23 |
| co2 | +1 h | 59.6 ppm | 0.639 | +0.05 | +0.18 |
| co2 | +6 h | 102 | −0.050 | +0.22 | −0.39 |
| co2 | +12 h | 77.7 | 0.387 | +0.42 | −0.06 |

Read the skill columns, not R². **CO₂ is weak and says so** — it is driven by
venting, dosing and photosynthesis far more than by weather, and at +3 to +6 h
it is beaten outright by the hour-of-day-and-month mean. That is a finding about
how the house is run, not a defect.

Note the shape of the temp column: skill against persistence *rises* to a peak
at +12 h and then collapses at +24 h. Twelve hours out, the model knows
something persistence cannot (the day is turning); twenty-four hours out, "same
time yesterday" is already a strong guess.

Three-hourly horizons through the 12-48 h range (the v1 fit) resolve that into something
sharper than a dip (temperature, skill vs persistence):

| +12 | +15 | +18 | +21 | **+24** | +27 | +30 | +33 | +36 | +42 | **+48** |
|---|---|---|---|---|---|---|---|---|---|---|
| 0.63 | 0.60 | 0.56 | 0.34 | **−0.09** | 0.27 | 0.44 | 0.54 | 0.59 | 0.51 | **−0.01** |

**Persistence is only competitive at near-exact 24-hour alignment.** Three hours
either side of it — +21 h and +27 h — the model is comfortably ahead again, and
+36 h reaches a second peak of 0.59 because it is anti-phase. This is a property
of the *baseline*, not a weakness of the model: a diurnal quantity repeats, so
yesterday's value at this hour is a strong guess and at no other hour is.

Seventeen horizons cost ~57 s to train against ~40 s for six. Each is a
separately fitted and separately scored model, so the denser grid is measurement
rather than interpolation.

### Link 3 — per height, 65 days of wire data, summer only

Averaged over all fitted heights:

| Measurement | Fits | RMSE | vs reference | vs constant offset |
|---|---|---|---|---|
| temp | 10 | 0.91 °C | +0.55 | **+0.44** |
| hum | 10 | 1.86 % | +0.74 | +0.09 |
| co2 | 10 | 29.3 ppm | +0.24 | +0.09 |
| par | 10 | 113 µmol/m²/s | +0.70 | −0.02 |

**All 40 height fits beat reference-as-is.** The vertical gradient is real and
worth modelling.

But the last column is the more interesting one. Only **temperature** clearly
beats a single constant offset per height (+0.44) — its gradient genuinely
varies through the day. Humidity, CO₂ and PAR are close to a fixed offset or
ratio; for PAR the hour-varying model is marginally *worse* (−0.02). A constant
per-height factor would do nearly as well for three of the four.

**Resolved 2026-12-08 (issue 051, item 2):** that last column was scored against
an in-sample offset, which flattered the offset. Out of fold, no measurement as a
whole is served as well by a constant offset. A few single heights are, and link
3 now serves those as one (§5.7).

Gradient scores (profile shape):

| Wire | Measurement | Profile RMSE | Sign agreement |
|---|---|---|---|
| WS_01_02 | temp | 1.10 °C | 84.9 % |
| WS_01_02 | hum | 1.69 % | 93.3 % |
| WS_01_02 | co2 | 17.4 ppm | 99.9 % |
| WS_01_02 | par | 173 | 84.6 % |
| WS_01_03 | par | 148 | 92.0 % |

## 5. Rejected and learned

*Kept live during implementation. A failure recorded the day it happens costs a
paragraph; reconstructed later it costs a re-run.*

### 5.1 Measuring link 3's coverage from the joined frame (bug, fixed)

Link 3's span was taken from the reference-plus-heights frame, which carries the
reference's full year. It reported **343 days** of wire coverage instead of 65,
and on that basis suggested enabling a seasonal term — exactly the false
confidence the rest of the design guards against. Now measured from the wire's
own non-null rows. Regression test:
`test_span_reflects_wire_coverage_not_the_references_history`.

### 5.2 Choosing a reference on skill alone (bug, fixed)

Ranking candidate references by mean skill picked `s2101`, which has no CO₂
sensor — silently dropping a target while reporting a better number. Coverage is
now the primary key. Regression test:
`test_wider_coverage_wins_over_a_marginally_better_score`.

### 5.3 Feeding every link-1 stage onward (fixed)

Wind was fitted at R² = −0.54 and still handed to link 2 as a feature. Stages
that cannot beat their own mean are now reported but not used.

### 5.4 A configured seasonality switch (rejected — measured instead)

Link 3 first shipped with `climate_model.link3_seasonal: false`, on the
reasoning that with one summer of wire data a day-of-year coefficient would fit
the trend *within* that season — confounded with canopy development — and
extrapolate it into months it had never seen.

That reasoning was half right and the default was wrong. Challenged on it, the
comparison was actually run:

| Measurement | RMSE without | with | Heights improved |
|---|---|---|---|
| temp | 0.995 °C | 0.927 | 5/10 |
| hum | 1.862 % | 1.933 | 3/10 |
| co2 | 29.85 ppm | 29.76 | 6/10 |
| **par** | **136.1** | **113.2** | **10/10** |

PAR improved at *every* height, by 17 %: sun angle shifts markedly between July
and September, and that genuinely changes how light reaches each level. Humidity
was the only measurement it hurt.

So neither setting of a global switch was right, and the honest resolution was
neither: **each (wire, measurement, height) is now fitted both ways and the
better out-of-fold score wins.** Per-height selection beats both fixed options
on every measurement (temp 0.907, hum 1.855, co2 29.27, par 113.2), and the
choice re-decides itself on every retrain — so a term that only starts helping
once the wires have seen a winter switches on without anyone remembering a flag.
Since issue 051 a third option, a constant offset, is tried as well, and a tie
goes to the simpler one (§5.7).

What survives of the original caution: the folds are contiguous blocks, so a
chosen seasonal term has demonstrably generalised *forward in time* within the
observed range. That is the operative question for a 24-48 h forecast under
regular retraining. It is still not evidence that the term extrapolates to an
unobserved season, and it is not used that way.

### 5.5 Random cross-validation (avoided)

`dli/model.py` uses `RidgeCV(cv=5)` with random folds — tolerable on daily
aggregates, a serious leak on hourly lagged data where adjacent rows are near
duplicates. All folds here are contiguous blocks of whole calendar days.

### 5.6 Combined R² as a product of stages (avoided)

`dli/model.py` reports `stage1.r2 × stage2.r2`. That is an estimate of compounded
error, not a measurement of one, and it hides the train/serve mismatch where a
stage learns on measured inputs and is served predicted ones. Link 2 here trains
on **link 1's predictions**, and no product appears anywhere.

### 5.7 A constant offset may be enough (measured, 2026-12-08)

§4 found humidity, CO₂ and PAR "close to a fixed offset" (issue 051, item 2).
The plan was to drop the time-of-day terms wherever a constant offset wins or
ties out of fold. Measuring that turned up a flaw in the baseline first.

**The constant-offset baseline was in-sample.** It was the mean deviation of the
rows not held out, falling back to every row when there were none. Day-block
folds hold out every row once, so it was always the mean over every row,
including the held-out block's own offset. Below, the same link-3 fits (refit
2026-12-08) are scored against that offset and against one fitted out of fold,
on the same folds as the model:

| Measurement | Fits | Median skill, in-sample offset | Out-of-fold offset | Losing, in-sample | Out of fold |
|---|---|---|---|---|---|
| temp | 15 | +0.42 | +0.42 | 1 | 0 |
| hum | 15 | +0.06 | +0.07 | 2 | 0 |
| co2 | 15 | +0.19 | +0.19 | 0 | 0 |
| par | 15 | +0.07 | +0.10 | 5 | 1 |

The leak was worth 1-6 % of the offset's error, most for PAR, whose offset drifts
through the summer and is easiest to "predict" from rows that include it.

**No measurement as a whole does as well with an offset,** so a per-measurement
switch was rejected: the hour terms earn their place at most heights of all
four. At a few single heights the offset ties or wins: `WS_01_01` humidity
H2-H4 (within 1 %), and `WS_01_03` PAR H4, where it is 7 % *better*. So the offset
became a third feature set next to time-of-day and seasonal (§5.4). It is chosen
per height by the same out-of-fold comparison, and the out-of-fold offset is the
baseline.

**What "tie" means had to be decided, and it was measured too:**

- *Lowest error wins*, as §5.4 did: rejected. On a synthetic gradient that is a
  constant plus noise, the seasonal set wins by 0.3 %. That is chance, and the
  richest set gets the most chances.
- *One-standard-error rule* (Hastie, Tibshirani & Friedman, *The Elements of
  Statistical Learning*, 2nd ed., §7.10: the simplest model within one standard
  error of the best), with the SE of the held-out error across folds: rejected.
  It moved 26 of 60 heights to an offset, at up to 20 % more RMSE. The five
  contiguous day blocks differ far more in difficulty (a sunny fortnight, a dull
  one) than the fits differ from each other, and that shared spread was counted
  as doubt.
- *Paired one-standard-error rule*, using the SE of the fold-by-fold **gap**
  between the two fits: kept. On pure noise it serves an offset in 26 of 30
  draws, about the 84 % a one-SE rule should give.

Result (refit 2026-12-08): six heights are served as an offset (`WS_01_01`
humidity H2-H4, `WS_01_03` PAR H4-H5, `WS_01_03` temperature H1), and three
seasonal fits became time-of-day ones. Mean RMSE per measurement moved by at most
0.6 % (humidity), and no fit loses to the offset any more. Code:
`downscale.FEATURE_SETS`, `fitting.held_out_difference_spread`.

This was measured on top of the link-2 fix (§7.7), as planned, but link 3's
figures did not move with it. Link 3 trains on the *measured* greenhouse-level
reference, not on link 2's forecast of it. Link 2's error reaches a wire forecast
only when it is served.

## 6. Limitations

1. **Link 3 is summer-calibrated.** 65 days, June–September 2026. It must be
   revalidated once the wires have seen a winter — including the day-of-year
   terms it currently selects, which have only ever been tested inside summer.
2. **Only one wire is complete.** `WS_01_02` alone reports all four measurements
   at all five heights; `WS_01_03` has lost temp/hum/CO₂, `WS_01_01` has lost PAR
   above H5. The per-wire intercept has very little to vary over.
   *Corrected 2026-10-07:* `WS_01_01` was never installed. Its data was
   `WS_01_03`'s, misfiled upstream, so the fits in this paper treated one wire as
   two. Wires and heights are now derived from upstream's map and the data
   (`docs/red/wire-data-coverage.md`), and the numbers here predate that.
3. **CO₂ is weakly predictable** at every horizon, and beaten by climatology in
   the middle of the range.
4. **A 46-day exclusion sits inside the training span** (2026-05-28 → 2026-07-12)
   whose cause is measured but unconfirmed — see
   `docs/red/wire-data-coverage.md`.
5. **Nothing here is validated against risk thresholds**, by design — see
   `red/docs/adr/0003-model-quality-scored-in-physical-units.md`.
6. **The chain cannot reach back before 2025-10-08.** Autoregressive features
   need a seeded indoor state, so the pre-sensor period stays unreachable until a
   weather-only variant exists.

## 7. The forecast view

`/climate/forecast` carries one chart and the table that backs it. It is listed
in the **Multi Height** hub alongside the other per-growth-section views, and
the measured Crop Climate page links across to it carrying the selected wire —
the measured day and the forecast are the same subject at different times.

**Every section against the horizon, over the crop's envelope.**
Five lines, one per growth section, drawn over a neutral wash spanning the
coolest to the warmest — so the width of the shading is the vertical gradient at
a glance, while each section stays individually readable.

Three things are deliberate:

- **Sections take a single-hue ramp; outdoor takes neutral ink.** Light at the
  head, dark at the root: the sections are ordinal and the ramp says so, and
  with outdoor in grey the whole chart is one hue plus neutral.

  This is a deliberate tradeoff rather than a clean pass. Adjacent steps of a
  five-step one-hue ramp sit at **~9.7 ΔE**, under the 15 floor for telling two
  series apart *by colour alone*, and the lightness range is boxed in at both
  ends so widening does not help. Identity rests on the other channels instead,
  all of which are present: every line is direct-labelled at its end, the lines
  are stacked in the same order as the ramp, and the same numbers appear in the
  table beneath.

  Two alternatives were built and measured before settling here:

  - *Five categorical hues* (blue, aqua, violet, green, magenta) cleared the
    floor comfortably — ΔE 24.0 light / 20.9 dark — but read as a set rather
    than an order, which is the wrong thing to say about a crop profile.
  - *A red → blue gradient*, overlaid, collapses under red-green colour
    blindness: adjacent steps measure **CVD ΔE 1.9-3.0**, because a protanope
    cannot see the red component separating violet from blue. Structural, not
    tuning — it is why perceptual ramps such as viridis run blue → yellow.
    Viridis was tried too: its light end is built for heatmap fills and sits at
    1.85:1 on a white page, too faint for a 2 px line. Faceting into one panel
    per section would make the gradient work, and was built and then reverted —
    five stacked panels cost far more vertical space than the comparison was
    worth.

  Searching every five-step subset of the ramp confirmed the ceiling: ~9.8 ΔE
  between neighbours while keeping a light end still visible against the page,
  against 14.4 only if the top line falls to 1.29:1, which is too faint to
  trace. A surface-coloured halo under each line was tried as a way to separate
  them by an edge instead of by hue; it was reverted, because cutting five gaps
  through the envelope band looked worse than the problem it solved.

  Ramp step is keyed by **height, not by position among the sections present**,
  so a wire that has lost H4 does not repaint H5 with H4's step.

  The lightest step sits under 3:1 against the page, so the relief rule applies
  — and that made a latent bug load-bearing. Assigning the whole annotation list
  clobbered whichever label shared an index with the annotation `add_vline`
  attaches to the forecast divider, and **H1 silently lost its label**. Labels
  are appended one at a time now, and the dark-mode recolour matches them by
  text rather than by index.

- **One real time axis, −48 h to +48 h.** The measured half is drawn at the
  sensors' own cadence (resampled to 10 minutes, because the relay writes in
  bursts and raw points draw a ragged line); the forecast half shows only the
  horizons the chain was fitted and scored at. So the left of the chart is a
  dense record and the right is a handful of predicted points fanning out from
  it, parted by a marked "now".

  An earlier version spaced the horizons *evenly* on an ordinal axis, which
  needed the caveat that slope was not a rate of change. On a real time axis
  that caveat is gone — but the dashes between forecast markers are still drawn
  rather than predicted, and the page says so.

  The model still trains on hourly data; only the drawing is finer. Ten-minute
  *forecast* steps would mean fitting ~288 horizons per target instead of six,
  for interpolation between things the data barely distinguishes.

- **Uncertainty is stated once per horizon, not drawn five times.** Combined
  error is `√(link2² + link3²)` and link 2 dominates, so at a given horizon every
  section carries almost the same spread — measured at ±3.49 to ±3.53 across all
  five sections at +6 h. It is therefore a property of the *horizon*. Five
  nearly identical error ranges would bury the gradient the chart exists to
  show; a line of text under the axis does not. Per-section figures stay in the
  hover and the table.

An earlier version tracked one selectable section with error bars and drew the
rest only as an envelope. It was rejected as clumsy: with five sections, a
control to see one at a time costs more than it saves.

**Rejected: a second chart showing the profile at each horizon.** The page
originally carried one below the band chart, extending the `wire_profile_chart`
idiom (value against height, H1 at the top, H5 at the root) with error bars from
`√(link2_rmse² + link3_rmse²)`. It was removed once the band chart was working.

Five near-parallel lines with overlapping error bars is hard to read in any
position on the page, and by then the band chart showed the same two things
better: the vertical gradient is the *width of the envelope* at every instant
rather than the spacing of five lines at one of them, and the spread is stated
once per horizon in text because link 2 dominates it and all five sections carry
almost the same figure anyway. What the profile chart uniquely offered — the
shape of the crop at a single chosen moment — nobody asked to read that way.

Two things it carried had to be re-homed rather than dropped:

- **"No better than now."** A horizon where link 2 loses to persistence was
  drawn dotted there. The band chart has no free channel for it — dashes already
  mean "forecast" — so those horizons are now named in text under the chart.
  This is the honest version: it was never really legible as a dash pattern.
- **The numbers table.** It backed the profile chart as the colour-free relief,
  and now backs the band chart. It still samples four horizons across the range
  rather than listing all seventeen, and the card says so rather than claiming
  to be "the same numbers".

**Error bars were a measured spread, not a confidence interval**, and the page
said so — `√(link2² + link3²)` assumes the two links' errors are independent.
Link 3 is scored against a *measured* reference so its error genuinely excludes
link 2's, but nothing guarantees they are uncorrelated. That caveat still
applies to the ± figures now stated in text.

### 7.1 What the forecast reveals that the score table did not

- **The vertical gradient survives the chain.** At every horizon the predicted
  profile keeps its shape — head warmest, substrate coolest; humidity inverse.
  That is links 2 and 3 composing correctly end to end.
- **PAR is not usefully forecastable at plant level.** Predicted values around
  17-40 µmol/m²/s carry a combined spread of **±190-270**. The number is not
  wrong, it is uninformative, and the page shows it that way. Light at a height
  is the product of two weak links: CO₂-like weather dependence at link 2 and
  the constant-ratio-is-nearly-as-good result at link 3 (§4). Anyone wanting
  canopy light should read the DLI model, which predicts the *daily integral*
  and is a far better-posed question than the instantaneous value 48 h out.
- **A linear model predicts negative light.** Clamped where the number becomes a
  physical reading, not inside the fit, so residuals stay untouched.
- **The greenhouse's lift over outside is not a constant.** Visible only once
  the outdoor line was drawn: on one run the house ran **~2 °C above outside at
  05:00 and ~9 °C above at Tuesday midday**, with ~6 °C overnight. Whatever a
  model of the house is doing, it is not adding a fixed offset to the weather —
  which is why link 2 carries the time-of-day terms and the recent indoor state
  rather than a single transmission coefficient.
- **The crop is far more uniform at night**, and the measured history confirms
  it rather than the model asserting it. On one run the spread across sections
  was **5.8 °C at Tuesday midday and 0.9 °C at Wednesday 05:00** — measured, not
  predicted — with the forecast band narrowing the same way overnight. With no
  solar gradient to stratify it the greenhouse evens out, which also means a
  per-height model earns most of its keep during the day. The score table cannot
  show this — it averages over every hour — and nor could the profile chart,
  which plotted a single moment. It is the clearest thing the band chart bought.

### 7.2 The model page

Performance is shown as matrices rather than tables, because the question is
"where does this work" and a grid answers that in one look:

- **Skill against each baseline**, target × horizon, on the **diverging** scale
  with grey at zero — blue beat the baseline, red lost to it. Two matrices, one
  per baseline: a model can beat "the value now" and still lose to "the average
  for this hour and month", and those are different failures. The range is
  symmetric about zero and floored at ±0.3, so a run where everything scored
  ±0.03 looks weak instead of painting itself in strong colour.
- **Link 3's skill against the no-gradient baseline**, height × (wire,
  measurement), same scale.
- **Held-out RMSE by hour of day**, horizon × hour, on the **sequential** scale.

Values are printed in every cell as well as encoded as colour, so each matrix is
also its own table, and the full numeric tables remain below.

### 7.3 What the hour-of-day matrix revealed

This diagnostic was specified in the plan, built as a helper, and then left
unwired until the page was redesigned — which is exactly how a diagnostic nobody
looks at gets skipped. Wiring it up changed the reading of the headline numbers.

Temperature at +6 h reports an overall RMSE of ~3.4 °C. By hour of day:

| hour | 04 | 06 | 09 | 12 | 15 | 18 | 22 |
|---|---|---|---|---|---|---|---|
| RMSE (°C) | 2.22 | **2.11** | 3.57 | **5.08** | 4.30 | 3.45 | 2.67 |

**The error is 2.4× larger at midday than before dawn.** The single figure is an
average over two quite different regimes: overnight, when the house is flat and
the model does well, and the middle of the day, when the solar swing is exactly
what it struggles with. That is also when persistence is easiest to beat and
when a grower most needs the forecast, so the honest summary is that the model
is weakest where it matters most.

It points somewhere specific too: the hours that fail are the hours the
greenhouse is being actively vented, which is the one input the chain does not
have (`air vent %` exists for nine dates in a spreadsheet — see the follow-ups).

**Revisited 2026-12-08:** both readings were tested. Vent position does not
reduce the temperature error (§7.6). About half of the midday swing came from
link 2 training on the excluded span (§7.7).

### 7.4 Is the PAR/temperature difference seasonal?

Asked directly, and worth recording because the answer was not the obvious one.

**PAR is the *least* seasonal target, in relative terms.** Monthly-mean spread
as a fraction of overall spread: temp 0.339, hum 0.474, co2 0.405, **par 0.302**.
PAR's variance is dominated by the day/night cycle, which swamps the seasonal
component; indoor temperature is actively controlled, so its diurnal swing is
small and the seasonal drift is proportionally larger.

**Blocked folds do not single PAR out.** Blocked against random 5-fold CV, the
penalty is 13-30 % for temp, 20-32 % for par, 4-20 % for co2, 13-24 % for hum —
a broadly uniform honesty tax, which is the point of keeping blocked folds. A
random split would have hidden 13-32 % of the error for every target.

**But PAR's absolute error does swing with the season, because its magnitude
does.** Held-out RMSE at +1 h by month:

| | Jan | Mar | May | Jul | Sep | Nov |
|---|---|---|---|---|---|---|
| PAR (µmol/m²/s) | 62.7 | 130.1 | 207.3 | **240.8** | 161.3 | **63.6** |
| Temp (°C) | 1.1 | 1.3 | 1.5 | 1.4 | 1.2 | 0.9 |

**4.0× across the year for PAR against 1.6× for temperature.** PAR's headline
RMSE of ~164 is an average over that range — it overstates winter error and
understates summer error, and it is partly a property of the month rather than
of the model.

The first explanation offered for the winter figure — *"there is little light in
December, so there is little to get wrong"* — was **wrong**, and §7.5 records
why. There is plenty of light at the canopy in December; most of it is
artificial.

Two consequences, both now on the page:

- A **by-month matrix** beside the by-hour one. Like the hour diagnostic, it was
  specified in the plan and left unbuilt until someone asked the question it
  answers.
- Comparing RMSE *between* targets was never meaningful (different units), but
  this shows it is not reliably meaningful *within* PAR either. A relative error
  measure would be the honest way to state PAR's accuracy — filed as a
  follow-up rather than swapped in silently, because every recorded figure in
  this paper is absolute.

**Resolved 2026-12-08 (issue 051, item 12): skill is the headline, absolute
RMSE stays as the detail.** No new measure was invented — skill against
persistence and climatology is already relative, already computed, and already
on the page. What changed is the order:

- In both model-page tables, skill now comes first and RMSE after it; link 2's
  column says "all months", because for PAR a year average misstates every
  single month.
- The by-month matrix remains where absolute PAR error is read.
- The forecast page keeps its ± band in µmol/m²/s (a band has to be in the
  measurement's unit), but for PAR it now says the figure is a year average,
  smaller in winter and larger in summer, and points at the DLI forecast for
  light at the crop (item 9).

This paper's recorded figures stay absolute, as before. They will move once link 2
stops training on the configured exclusion span (issue 084), so none of them are
restated here.

### 7.5 The PAR reference was lamp-contaminated (fixed)

**The defect.** `climate_model.par_reference` was **`s2100-02-par`**, the
under-lamp sensor — which `CONTEXT.md` defines as natural **+ lamp**. Link 2
predicted it from weather. Lamp hours are an operator's decision that weather
cannot explain.

Measured, per month, using hours where the above-lamp sensor reads zero natural
light and the canopy sensor still reads above 10 µmol/m²/s:

| month | lamp-only hours | lamp level | lamp share of canopy PAR |
|---|---|---|---|
| Oct 2025 | 6.3 % | 158 | 13.7 % |
| Nov 2025 | 26.4 % | 164 | 27.8 % |
| **Dec 2025** | **38.1 %** | 168 | **39.7 %** |
| Jan 2026 | 33.9 % | 157 | 34.3 % |
| Feb 2026 | 26.8 % | 154 | 24.4 % |
| Mar-Sep 2026 | ~0 % | — | ~0 % |

Lamps run November to February and are off from March. **Those shares are a
floor**: the method only counts hours with *no* natural light, so lamps
supplementing during daylight are invisible to it.

Two consequences:

1. **The winter PAR accuracy is flattered.** December's RMSE of 59.7 is low
   partly because ~40 % of the target is a near-constant lamp level that a
   day-of-year term can absorb. It is not evidence the model understands winter
   light, and it would degrade the moment the grower changed the lamp schedule.
2. **This is a documented failure being repeated.** `dli/MODEL_PAPER.md` §5.1
   records training on `s2100-02-par` directly as *failed* (r ≈ 0.523): "the
   model could not separate natural light from lamp light in the training
   signal". The DLI model therefore trains on `s2100-01-par` and applies
   attenuation afterwards. The climate model did not inherit that lesson.

The reference remained defensible for **link 3**, where it is like-for-like:
the wire PAR sensors hang under the lamps too. The defect was specifically link
2 predicting a partly-artificial quantity from weather.

**The fix — light is assembled, not predicted whole.** Config now names two PAR
references, and the chain splits at the lamp:

    canopy PAR = natural above lamp × attenuation + lamp contribution

- Link 2 predicts `s2100-01-par`, the **natural** part, which is what weather
  explains — the same target `dli/model.py` settled on for the same reason.
- **Attenuation** reuses `red/lamp.py`'s `compute_attenuation`, promoted out of
  `TwoStageLightModel` so both models share one number instead of computing
  their own. Measured 0.629 over 280 days, against the DLI paper's 0.622 and a later independent 0.625 over 268 days once daytime lamps were removed.
- **The lamp contribution is observed, not modelled**: `red/lamp.py` reads
  the level and the hours off the two sensors over a trailing fortnight, and the
  forecast assumes that schedule continues. Verified in both directions —
  December 2025 detects 190.7 µmol/m²/s over 23:00-06:00, April 2026 detects
  nothing. **That 23:00-06:00 was half the truth**: red runs the lamps through
  the short winter day too, which dark-hour detection cannot see. Sunlit hours
  are now judged on the above-lamp/canopy gap against half the measured lamp
  level, recovering 23:00-15:00 and 12.21 rather than 5.43 mol/m²/day of lamp
  DLI (`issues/054`).
- Link 3's reference is unchanged.

Hours are held as a **set of hours-of-day**, not a start/end pair: the winter
schedule runs across midnight, and a pair needs a wrap special-case that a set
does not.

**The detection bar had to be raised to 50 µmol/m²/s.** At the subtraction
threshold's 10.0 —
which is tuned for subtracting a lamp already known to be on — the detector
fired on 20.4 µmol/m²/s of pre-dawn September twilight, and a single spurious
hour becomes a lamp contribution added to every future forecast.

**The honest cost of the fix: PAR's reported numbers got worse.** At +1 h,
RMSE moved from 164 to 207 and the seasonal range widened from 4.0× to 5.1×.
Nothing regressed — the old figures were flattered by a near-constant lamp
floor that a day-of-year term could absorb. The chain now predicts a quantity
weather can actually explain, and says separately what the lamps are assumed to
add. A change to the lamp plan is not something weather can predict, so the
forecast page states the level, the hours, and where they came from.

### 7.6 Vent position as an input (measured, 2026-12-08 — rejected for temperature)

§7.3 pointed at venting as the missing input. LetsGrow logs it: `lg_vent_lee` and
`lg_vent_wind` (%), every 5 minutes since 2023-02 (issue 083), so it was tried
rather than argued. Script: `scripts/red_climate/vent_backtest.py` (`score`).

Three variants of link 2 on the `s2103` reference, out of fold on day-blocked
folds, all scored on **the same rows** (≈8,000 hours, 2025-10-08 → 2026-11-22,
excluded span dropped, see §7.7), so no variant can look better by losing the
hours where vent data is missing:

- **base** — link 2 as it is;
- **vent lag** — vent position at *t* and its lags. Servable: LetsGrow is live,
  so the current vent state is known when the forecast is made;
- **vent ahead** — vent position at *t + horizon*. Not servable: an oracle, the
  upper bound of what a perfect vent forecast could add.

RMSE (midday = target hour 09–14 UTC, as in §7.3):

| target | h | base | vent lag | vent ahead | base, midday | lag, midday |
|---|---|---|---|---|---|---|
| temp | +3 | 2.22 | 2.30 | 2.38 | 2.37 | 2.35 |
| temp | +6 | **2.54** | 2.75 | 2.83 | **2.68** | 2.77 |
| temp | +12 | 2.06 | 2.19 | 2.13 | 2.45 | 2.55 |
| temp | +24 | 2.04 | 2.24 | 2.12 | 2.44 | 2.55 |
| hum | +6 | 8.30 | 8.09 | 7.61 | 7.64 | 7.44 |
| co2 | +3 | 92.2 | **86.5** | 83.9 | 90.7 | 92.8 |
| co2 | +6 | 103.8 | **94.8** | 91.2 | 95.7 | 98.3 |
| par | +12 | 187.2 | 182.8 | 171.5 | 326.7 | 313.5 |

**Temperature: vent does not help — it makes every horizon from +3 h worse,
the oracle included.** The hypothesis of §7.3 is rejected. Consistent with vent
being the controller's *response* to temperature against its setpoint: the lags
already carry that information, and vent adds a collinear input whose relation
to temperature changes with the season (and the crop), which contiguous held-out
blocks expose.

**CO₂ is the one servable gain**: vent lag cuts +3 h by 6 % and +6 h by 9 %, almost
all of it at night (+6 h night 106 → 94 ppm); midday gets slightly worse. Open
vents flush dosed CO₂, so the state of the vents now says something about the
next hours. **Humidity** gains a little (lag −2.5 % at +6 h). The oracle's PAR and
humidity gains are not a vent effect to chase: the vents open when the sun comes
out, so future vent position leaks future sunshine.

The `s2101` reference tells the same story with smaller numbers (temp lag within
about ±2 % of base; hum +6 h −6 %).

**Not built.** Vent as a link-2 input would buy a CO₂-only gain of 6-9 % at
+3/+6 h, against a new serving dependency on live LetsGrow (which had a nine-day
outage in Oct-Nov 2026). Decide that on its own merits; the temperature problem
it was meant to solve is not there to fix.

### 7.7 Link 2 trains on the excluded span (measured, 2026-12-08)

`climate_model.exclusions` is documented as "dated spans no fit may see", but only
link 3 (`downscale.py`) drops them. Link 2 trains on the 46 days when `s2101` and
`s2103` read 0.2-1.5 °C of daily range out of the greenhouse. Script:
`vent_backtest.py exclusions` — two fits, one on everything, one with the span
dropped, **both scored on the same real-greenhouse rows** (no excluded day at *t*
or at *t + h*), so the difference is the training data alone:

| target | h | trained with span | span dropped | midday, with | midday, dropped |
|---|---|---|---|---|---|
| temp | +3 | 2.45 | **2.26** | 2.76 | **2.39** |
| temp | +6 | 2.92 | **2.60** | 3.23 | **2.69** |
| temp | +12 | 2.29 | **2.07** | 2.80 | **2.45** |
| hum | +12 | 7.15 | 6.99 | 8.13 | 7.09 |
| par | +6 | 264.6 | **196.7** | 428.1 | **334.1** |
| co2 | +6 | **96.4** | 101.8 | 97.1 | 95.8 |

Dropping the span improves temperature by 7-11 % (midday 12-17 %) and PAR by up to
26 %. CO₂ is the one target that gets slightly worse at +3/+6 h (5-6 %): the flat
regime still looked like CO₂ to the model. **This also re-reads §7.3:** a large
part of the midday error there came from teaching link 2 on sensors that were not
in the greenhouse. With the span dropped, temperature +6 h by UTC hour runs 1.68
at 06 and 2.93 at 12 (1.7×), against 2.12 and 4.12 when it is trained on and
scored on as today's page does. The midday weak point
is real but about half the size reported, and vent position does not explain what
remains (§7.6).

**Fixed 2026-12-08 (issue 084, v3).** Link 2 now drops the exclusions in
`IndoorClimateModel.train`, once, so its fit and its out-of-fold scores see the
same rows. CO₂ is dropped too, although on the rows above that costs it 1-6 % at
+1 to +6 h. Inside the span, `s2103`'s CO₂ does not follow LetsGrow's greenhouse
CO₂ (hourly r = −0.09, against +0.80 outside it, 2026-04 → 2026-08), and its mean
daily range falls from 261 to 96 ppm. A sensor that does not see the house's CO₂
is the excluded regime, not a CO₂ signal; what keeping it "gains" is a fit to that
regime. `MODEL_VERSION` 3 forces the refit, because the config, and so the
fingerprint, did not change. On the v3 refit, temperature +6 h error by hour runs
from 1.68 °C (07 UTC) to 3.57 (16 UTC), against 2.11 to 5.08 in §7.3's v1 table.

## 8. Retraining

A full refit every time, from `climate_model.training_start` to now. The fits are
cheap (~30 s for the whole chain) and the record grows, so each run widens what
the model has seen. Two things make that improvement visible rather than
implicit: the span and row counts on the status page, and `TrainedChain.suggestions`
— config that has become improvable, such as a wire now reporting heights the
config does not declare. Whether link 3 uses a day-of-year term is not among
them: that is re-measured per fit on every run (§5.4).

Models live on ephemeral storage and are retrained on boot, so a restart costs a
background fit, never a stale artifact.
