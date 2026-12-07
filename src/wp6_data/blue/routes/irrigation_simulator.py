"""GET /irrigation/simulator: what-ifs on the 7-day soil-moisture outlook, now or back then.

"What if the next rain didn't come? What if I watered less, or tomorrow?" Each
what-if runs the shipped model (ADR 0009) on an outlook with changed drivers,
and is shown against the no-watering forecast.

The outlook can start from **any past day** (the "last known day"). The days
after it really happened, so their weather is the "forecast", and the measured
soil moisture and logged watering show what actually followed. The what-if can
then be held against reality.

The controls are a plain GET form, so every scenario has a shareable URL.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Annotated

import pandas as pd
import plotly.graph_objects as go
import structlog
from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse
from plotly.subplots import make_subplots

from wp6_data.blue.irrigation.advice import (
    EVENING,
    MORNING,
    Advice,
    Levels,
    Outlook,
    advise,
    levels,
    outlook,
    scenario,
    trajectory,
)
from wp6_data.blue.irrigation.config import load_config
from wp6_data.blue.irrigation.events import EVENT_COLUMNS
from wp6_data.blue.irrigation.model import load_model
from wp6_data.blue.routes.irrigation import (
    FORECAST_COLOUR,
    band_polygons,
    fused_moisture,
    irrigation_events,
    irrigation_weather,
    local_days_to_utc,
    outlook_frame,
    stems,
    watering_runs,
)
from wp6_data.shared import render_card, render_page, render_table
from wp6_data.shared.auth import verify_session_user

log = structlog.get_logger()

router = APIRouter(dependencies=[Depends(verify_session_user)])

PAGE_TITLE = "SPoHF Blue - Irrigation simulator"
#: Days of measured soil moisture shown before the last known day, for context.
HISTORY_DAYS = 14
BASELINE_COLOUR = "#94a3b8"
MEASURED_COLOUR = "#2563eb"
ACTUAL_COLOUR = "#0f172a"

SIMULATOR_CSS = """
    .sim-controls { display: grid; gap: 0.75rem 1rem;
        grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); align-items: end; }
    .sim-controls label { font-size: 0.85rem; margin: 0; }
    .sim-controls input, .sim-controls select { margin: 0; padding: 0.35rem 0.5rem; }
    .sim-actions { display: flex; gap: 0.5rem; flex-wrap: wrap; margin-top: 0.75rem;
        align-items: center; }
    .sim-actions button, .sim-actions [role="button"] { width: auto; margin: 0; }
"""


def _summary(levels_by_day: pd.Series, lv: Levels) -> list[str]:
    below = levels_by_day.index[levels_by_day < lv.trigger]
    return [
        f"{levels_by_day.min():.2f}",
        str(len(below)),
        f"{below[0]:%a %d %b}" if len(below) else "—",
        f"{levels_by_day.iloc[-1]:.2f}",
    ]


def _chart(
    measured: pd.Series,
    start: pd.Timestamp,
    live: bool,
    baseline: pd.DataFrame,
    what_if: pd.DataFrame,
    lv: Levels,
    rain: tuple[pd.Series, pd.Series],
    dose: tuple[pd.Timestamp, str, float] | None,
    logged: pd.DataFrame,
) -> str:
    fig = make_subplots(rows=3, cols=1, shared_xaxes=True, row_heights=[0.62, 0.23, 0.15],
                        vertical_spacing=0.05)
    # Live, everything measured is the past; back then, what followed is reality.
    before, after = (measured, measured.iloc[:0]) if live else (
        measured.loc[:start], measured.loc[start:])
    fig.add_trace(go.Scatter(
        x=before.index, y=before, mode="lines", line={"color": MEASURED_COLOUR, "width": 2},
        name="Measured (forecast probe)", hovertemplate="%{y:.2f}<extra></extra>",
    ), row=1, col=1)
    if not after.empty:
        fig.add_trace(go.Scatter(
            x=after.index, y=after, mode="lines", line={"color": ACTUAL_COLOUR, "width": 1.5},
            name="What actually happened", hovertemplate="%{y:.2f} (measured)<extra></extra>",
        ), row=1, col=1)
    fig.add_vline(x=start, line={"color": "#475569", "width": 1}, row=1, col=1)
    fig.add_annotation(x=start, y=1, yref="y domain", text="last known day",
                       showarrow=False, xanchor="right", yanchor="bottom", row=1, col=1)
    at = baseline.index + pd.Timedelta(hours=12)
    fig.add_trace(go.Scatter(
        x=at, y=baseline["mean"], mode="lines+markers",
        line={"color": BASELINE_COLOUR, "dash": "dot", "width": 2}, marker={"size": 4},
        name="Forecast, no watering", hovertemplate="%{y:.2f}<extra></extra>",
    ), row=1, col=1)
    band_x, band_y = band_polygons(
        pd.Series(what_if["low"].to_numpy(), index=at),
        pd.Series(what_if["high"].to_numpy(), index=at),
    )
    fig.add_trace(go.Scatter(
        x=band_x, y=band_y, mode="lines", line={"width": 0}, fill="toself",
        fillcolor="rgba(124, 58, 237, 0.15)", name="What-if band (80 %)", hoverinfo="skip",
    ), row=1, col=1)
    fig.add_trace(go.Scatter(
        x=at, y=what_if["mean"], mode="lines+markers",
        line={"color": FORECAST_COLOUR, "dash": "dash", "width": 2}, marker={"size": 5},
        name="What-if", hovertemplate="%{y:.2f}<extra></extra>",
    ), row=1, col=1)
    for level, label in ((lv.trigger, "trigger"), (lv.target, "target")):
        fig.add_hline(
            y=level, line={"color": "#dc2626" if label == "trigger" else "#16a34a",
                           "dash": "dot", "width": 1},
            annotation_text=f"{label} {level:.2f}", annotation_position="top left",
            row=1, col=1,
        )
    forecast_rain, scenario_rain = rain
    fig.add_trace(go.Bar(
        x=forecast_rain.index + pd.Timedelta(hours=12), y=forecast_rain,
        name="Rain (forecast, or what fell)", marker_color="#cbd5e1",
        hovertemplate="%{y:.1f} mm<extra></extra>",
    ), row=2, col=1)
    fig.add_trace(go.Bar(
        x=scenario_rain.index + pd.Timedelta(hours=12), y=scenario_rain,
        name="Rain, what-if", marker_color="#0ea5e9",
        hovertemplate="%{y:.1f} mm<extra></extra>",
    ), row=2, col=1)
    fig.update_yaxes(title_text="relative (0 dry – 1 wet)", row=1, col=1)
    fig.update_yaxes(title_text="mm / day", rangemode="tozero", row=2, col=1)
    watering_runs(fig, logged, row=3)
    if dose is not None:
        at, when, litres = dose
        stems(fig, pd.DatetimeIndex([at]), pd.Series([litres]), 3, name="Watering, what-if",
              colour=FORECAST_COLOUR, hover=[f"What-if {litres:g} L/plant ({when})"],
              legendgroup="watering-what-if")
    fig.update_layout(
        height=680, margin={"l": 60, "r": 20, "t": 20, "b": 40}, barmode="group",
        legend={"orientation": "h", "y": -0.12}, hovermode="x unified",
    )
    return fig.to_html(include_plotlyjs="cdn", full_html=False)


def _advice_line(advice: Advice, live: bool) -> str:
    when = "" if live else "On that day, the advice would have been: "
    if not advice.activity.active:
        return f"<p>{when}<strong>no watering</strong>: {advice.activity.reason}.</p>"
    if not advice.needed:
        return f"<p>{when}<strong>no watering needed</strong> in the next 7 days.</p>"
    return (
        f"<p>{when}<strong>water on {advice.water_on:%a %d %b}</strong>, about "
        f"{advice.dose_mm:.0f} mm ≈ {advice.dose_l_per_plant:.0f} L per plant.</p>"
    )


def _day_form(as_of: str, first_day: date | None, today: date) -> str:
    """Just the last-known-day picker, for a day without an outlook."""
    low = f' min="{first_day}"' if first_day is not None else ""
    return f"""
        <form method="get" action="/irrigation/simulator">
          <div class="sim-controls">
            <label>Last known day
              <input type="date" name="as_of" value="{as_of}"{low} max="{today}"></label>
          </div>
          <div class="sim-actions"><button type="submit">Simulate</button></div>
        </form>"""


def _controls(
    o: Outlook, as_of: str, first_day: date, today: date, rain_pct: int, rain_delay: int,
    dose: float, dose_day: str, dose_time: str, advice: Advice,
) -> str:
    days = [o.origin.date() + timedelta(days=i) for i in range(len(o.days) + 1)]
    day_options = '<option value="">no watering</option>' + "".join(
        f'<option value="{d}"{" selected" if str(d) == dose_day else ""}>{d:%a %d %b}</option>'
        for d in days
    )
    time_options = "".join(
        f'<option value="{t}"{" selected" if t == dose_time else ""}>{t}</option>'
        for t in (MORNING, EVENING)
    )
    keep = f"&as_of={as_of}" if as_of else ""
    advised = ""
    if advice.activity.active and advice.needed and advice.water_on is not None:
        advised = (
            f'<a role="button" class="outline" href="/irrigation/simulator?dose_day='
            f'{advice.water_on}&dose={advice.dose_l_per_plant:.0f}&dose_time={MORNING}{keep}">'
            f"Try the advice ({advice.dose_l_per_plant:.0f} L on {advice.water_on:%a %d %b})</a>"
        )
    return f"""
        <form method="get" action="/irrigation/simulator">
          <div class="sim-controls">
            <label>Last known day (empty = now)
              <input type="date" name="as_of" value="{as_of}" min="{first_day}"
                     max="{today}"></label>
            <label>Rain, % of forecast
              <input type="number" name="rain_pct" min="0" max="300" step="10"
                     value="{rain_pct}"></label>
            <label>Rain arrives later by (days)
              <input type="number" name="rain_delay" min="0" max="6" value="{rain_delay}"></label>
            <label>Water on
              <select name="dose_day">{day_options}</select></label>
            <label>Dose (L per plant)
              <input type="number" name="dose" min="0" max="200" step="0.1"
                     value="{dose:g}"></label>
            <label>Time of day
              <select name="dose_time">{time_options}</select></label>
          </div>
          <div class="sim-actions">
            <button type="submit">Simulate</button>
            <a role="button" class="secondary outline" href="/irrigation/simulator">Reset</a>
            {advised}
          </div>
        </form>"""


@router.get("/irrigation/simulator", response_class=HTMLResponse)
async def irrigation_simulator(
    as_of: Annotated[str, Query(description="Last known day, YYYY-MM-DD; empty = now")] = "",
    rain_pct: Annotated[int, Query(ge=0, le=300)] = 100,
    rain_delay: Annotated[int, Query(ge=0, le=6)] = 0,
    dose: Annotated[float, Query(ge=0, le=200)] = 0.0,
    dose_day: Annotated[str, Query()] = "",
    dose_time: Annotated[str, Query(pattern=f"^({MORNING}|{EVENING})$")] = MORNING,
) -> str:
    back = {"show_back_link": True, "back_url": "/irrigation", "show_source_indicator": False}
    try:
        result = await fused_moisture()
        weather = await irrigation_weather()
        events = await irrigation_events()
    except Exception:
        log.exception("irrigation_simulator_load_failed")
        return render_page(PAGE_TITLE, "<h1>Simulator</h1><p>Data could not be loaded.</p>",
                           **back)

    model, config = load_model(), load_config()
    today = datetime.now(UTC).date()
    try:
        picked = date.fromisoformat(as_of) if as_of else None
    except ValueError:
        picked = None
    live = picked is None or picked >= today
    frame = outlook_frame(result, weather, events)
    if frame is None:
        return render_page(PAGE_TITLE, "<h1>Simulator</h1><p>No weather, so no outlook.</p>",
                           **back)
    wanted = today if live else picked
    window = config.advice.soil_temp_window_days
    base = outlook(frame, model, wanted, window)
    notice = ""
    if base is None:
        # No soil reading recent enough (a sensor or sync outage): start from the
        # last day that has one, rather than a page with no way forward.
        last = frame["s"].loc[:pd.Timestamp(wanted)].last_valid_index()
        base = outlook(frame, model, last.date(), window) if last is not None else None
        if base is not None:
            live, picked = False, last.date()
            as_of = str(picked)
            notice = (
                f"<p><mark>No soil reading in the week before {wanted:%a %d %b %Y}. The "
                f"last one is from {picked:%a %d %b %Y}, so the simulator starts there."
                f"</mark></p>"
            )
    if base is None:
        first = frame["s"].first_valid_index()
        return render_page(
            PAGE_TITLE,
            "<h1>Simulator</h1><p>No outlook for that day: it needs a soil reading in the "
            "week before and weather for the week after. Pick another day.</p>"
            + _day_form(as_of, first.date() if first is not None else None, today),
            extra_css=SIMULATOR_CSS, **back,
        )

    lv = levels(model, config)
    advice = advise(base, model, config)
    try:
        water_on = date.fromisoformat(dose_day) if dose_day else None
    except ValueError:
        water_on = None
    what_if_outlook = scenario(
        base, rain_factor=rain_pct / 100, rain_delay_days=rain_delay,
        dose_l=dose, dose_day=water_on, dose_time=dose_time,
    )
    # Local calendar days for the table; the chart's UTC axis gets them shifted.
    baseline_days = trajectory(base, model, config)
    what_if_days = trajectory(what_if_outlook, model, config)
    baseline = local_days_to_utc(baseline_days)
    what_if = local_days_to_utc(what_if_days)

    def rain_series(o: Outlook) -> pd.Series:
        return local_days_to_utc(pd.DataFrame({"r": o.inputs.rain[1:, 0]}, index=o.days))["r"]

    tz = config.watering.timezone
    start = (pd.Timestamp(base.origin).tz_localize(tz) + pd.Timedelta(days=1)).tz_convert(UTC)
    window_end = start + pd.Timedelta(days=len(base.days))
    # The probe the model forecasts, so the forecast continues the line it starts from.
    measured = (result.scaled[config.model.probe]
                .loc[start - pd.Timedelta(days=HISTORY_DAYS):window_end].dropna())
    logged = (events.loc[start - pd.Timedelta(days=HISTORY_DAYS):window_end]
              if events is not None
              else pd.DataFrame(columns=EVENT_COLUMNS, index=pd.DatetimeIndex([], tz=UTC)))
    dose_mark = None
    if water_on is not None and dose > 0:
        hour = 6 if dose_time == MORNING else 19
        at = (pd.Timestamp(datetime.combine(water_on, datetime.min.time()))
              .tz_localize(tz) + pd.Timedelta(hours=hour)).tz_convert(UTC)
        dose_mark = (at, dose_time, dose)

    rows = [
        ["No watering (forecast)", *_summary(baseline_days["mean"], lv), "0"],
        ["What-if", *_summary(what_if_days["mean"], lv), f"{dose:g}" if water_on else "0"],
    ]
    actual = frame["s"].reindex(base.days).dropna()
    if not live and not actual.empty:
        watered = frame["irrigation_l"].reindex(base.days)
        # Before the irrigation log starts the watering is unknown, not zero.
        water = "not logged" if watered.isna().any() else f"{watered.sum():.1f}"
        rows.append(["What actually happened", *_summary(actual, lv), water])
    table = render_table(
        ["", "Lowest", "Days below trigger", "First day below", "Last day", "Water (L/plant)"],
        rows, sortable=False,
    )

    first_day = frame["s"].first_valid_index().date()
    period = (
        f"from <strong>{base.origin:%a %d %b %Y}</strong>, the last full day of readings"
        if live else
        f"as if it were <strong>{base.origin + timedelta(days=1):%a %d %b %Y}</strong>: "
        f"the forecast is the weather that actually followed, and the dark line is what "
        f"the soil actually did"
    )
    explainer = (
        f"<p>Change the forecast or plan a watering, and compare the what-if (purple) with "
        f"doing nothing (grey). The outlook starts {period}. Pick an earlier "
        f"<em>last known day</em> to play the what-ifs on the past.</p>"
        f"<p><small>Keep the soil above the trigger ({lv.trigger:.2f}, the red line). The "
        f"target ({lv.target:.2f}) sits just below field capacity, and water above it mostly "
        f"drains. One litre per plant counts as 1 mm of rain over "
        f"{model.area_per_plant_m2:g} m², because the probes don't see drip (ADR 0009). The "
        f"model works per day, so the time of day only decides which day a dose counts: "
        f"morning on that day, evening on the next. All assumptions: "
        '<a href="/irrigation/model">model &amp; assumptions</a>.</small></p>'
    )
    body = (
        "<h1>Irrigation simulator</h1>"
        + notice
        + explainer
        + render_card(
            "What if…",
            _advice_line(advice, live)
            + _controls(base, as_of if not live else "", first_day, today, rain_pct,
                        rain_delay, dose, dose_day, dose_time, advice),
        )
        + render_card("Outlook", _chart(
            measured, start, live, baseline, what_if, lv,
            (rain_series(base), rain_series(what_if_outlook)),
            dose_mark, logged,
        ))
        + render_card("Comparison", table)
    )
    return render_page(PAGE_TITLE, body, extra_css=SIMULATOR_CSS, **back)
