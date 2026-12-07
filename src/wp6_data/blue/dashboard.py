"""WP6 Blue Dashboard - TimescaleDB-backed sensor visualization."""

import asyncio

from wp6_data.blue import deps
from wp6_data.blue import manual as blue_manual
from wp6_data.blue.explore import render_fertilization_strategies_tab
from wp6_data.blue.provider import BlueSensorProvider
from wp6_data.blue.routes import charts as blue_charts
from wp6_data.blue.routes import gdd as gdd_route
from wp6_data.blue.routes import irrigation as irrigation_route
from wp6_data.blue.routes import irrigation_model, irrigation_simulator, ops
from wp6_data.blue.routes.monitor import broken_sensors as broken_sensors_monitor
from wp6_data.blue.routes.monitor import harvest as harvest_monitor
from wp6_data.blue.routes.monitor import manual as manual_monitor
from wp6_data.blue.routes.monitor import mixed_views as mixed_views_monitor
from wp6_data.blue.routes.monitor import router as monitor_router
from wp6_data.blue.routes.monitor import soil_forecast
from wp6_data.config import Settings
from wp6_data.shared import render_card
from wp6_data.shared.app_factory import create_app
from wp6_data.shared.declared import DeclaredDevicesOnly
from wp6_data.shared.object_store_health import (
    status_card as object_store_status_card,
)
from wp6_data.shared.scheduling import parse_daily_time, run_daily
from wp6_data.shared.twin import DataSource, ThemeColors, TwinConfig

settings = Settings()


def _gdd_card() -> str:
    return render_card(
        "GDD Tracker",
        '<a href="/gdd" role="button">GDD Dashboard</a>',
        description=(
            "Growing Degree Days — track cumulative heat for harvest "
            "prediction."
        ),
        card_class="card-bg card-bg-growth",
    )


def _irrigation_card() -> str:
    return render_card(
        "Irrigation",
        '<a href="/irrigation" role="button">Irrigation Dashboard</a>'
        ' <a href="/irrigation/simulator" role="button" class="outline">Simulator</a>',
        description=(
            "Soil moisture fused from the soil probes: the basis for when and how "
            "much to water."
        ),
        card_class="card-bg card-bg-growth",
    )


def _monitor_card() -> str:
    return render_card(
        "Monitors",
        (
            '<a href="/sensor-monitor" role="button">Sensor Monitor</a>'
            ' <a href="/manual-monitor" role="button" class="outline">'
            'Manual Dashboards</a>'
            ' <a href="/mixed-views" role="button" class="outline">'
            'Mixed Views</a>'
            ' <a href="/broken-sensors" role="button" class="outline">'
            'Unreliable Sensors</a>'
        ),
        description=(
            "Sensor monitor (soil, light, microclimate) and manual "
            "measurement dashboards for uploaded long_data files."
        ),
    )

# Holds the background boot-training task so it isn't garbage-collected before
# it runs to completion, and the nightly schedule for the same reason —
# `run_daily` never returns, so its task must outlive this module's import.
_bootstrap_task: asyncio.Task | None = None
_retrain_task: asyncio.Task | None = None


async def _startup() -> None:
    await deps.init_db(settings.tsdb_url)
    # Soil-forecast models live on their own volume (see soil_forecast
    # ._MODELS_DIR), so on an ordinary deploy they are already there and this
    # is a no-op; it is a first install, or an artifact the current code will
    # not accept, that triggers a fit. Backgrounded so a slow first fit can't
    # delay readiness; the admin Update button shares the same lock, so a
    # manual retrain won't collide with this one.
    global _bootstrap_task, _retrain_task
    _bootstrap_task = asyncio.create_task(
        soil_forecast.bootstrap_models_if_missing(config.default_provider),
    )

    # Persisting the models means a cold boot no longer refits them, so a
    # schedule is what keeps them current. Unset means no schedule, which is
    # what a dev machine wants.
    at = parse_daily_time(settings.blue_retrain_at)
    if at is not None:
        _retrain_task = asyncio.create_task(
            run_daily(
                lambda: soil_forecast.retrain_models(config.default_provider),
                at=at, name="blue_model_retrain",
            )
        )


async def _shutdown() -> None:
    await deps.close_db()


config = TwinConfig(
    twin_id="blue",
    title="SPoHF Blue Digital Twin",
    # One automated source. The shared layer renders a static "SPoHF Datalake"
    # badge from this label; there is no toggle. The relay also carries devices
    # blue never declared (test rigs, a forecast feed, a raw IMEI; issue 031):
    # only declared devices are shown, and /status names the rest.
    data_sources=[
        DataSource(
            key="spohf-datalake",
            label="SPoHF Datalake",
            provider=DeclaredDevicesOnly(BlueSensorProvider(), deps.metadata),
        ),
    ],
    metadata=deps.metadata,
    export_store=deps.EXPORT_STORE,
    manual_sources=frozenset(deps.MANUAL_SOURCES),
    theme=ThemeColors(
        primary="#2563eb", primary_light="#3b82f6", primary_dark="#1d4ed8",
        accent="#0ea5e9", surface_rgb="37, 99, 235",
    ),
    extra_routers=[
        ops.router,
        blue_charts.router,
        gdd_route.router,
        irrigation_route.router,
        irrigation_simulator.router,
        irrigation_model.router,
        monitor_router,
        manual_monitor.router,
        harvest_monitor.router,
        mixed_views_monitor.router,
        broken_sensors_monitor.router,
        *blue_manual.manual_routers(),
    ],
    explore_extra_tabs={
        "fertilization": (
            "Fertilization Strategies",
            render_fertilization_strategies_tab(),
        ),
    },
    hero_cards=[_gdd_card, _irrigation_card, _monitor_card],
    status_extras=[*blue_manual.manual_cards(), object_store_status_card],
    export_sanitise_names=True,
    # Authenticated twin (TwinConfig.require_auth defaults to True): the app
    # factory mounts SessionMiddleware, the /auth/* OIDC router, OIDC startup
    # and the NotAuthenticated redirect. Required for the admin-gated manual
    # upload UI; deployment must provide the WP6_OIDC_* secrets +
    # WP6_OIDC_REDIRECT_BASE for blue (handled in the Helm step).
    lifespan_startup=_startup,
    lifespan_shutdown=_shutdown,
)

app = create_app(config)

if __name__ == "__main__":
    import uvicorn

    from wp6_data.shared.compat import run_async

    async def _serve() -> None:
        cfg = uvicorn.Config(app, host="0.0.0.0", port=8000)
        await uvicorn.Server(cfg).serve()

    run_async(_serve())
