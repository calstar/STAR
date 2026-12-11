"""star-openrocket: CAD models, motors, the 6-DOF ascent, the recovery descent, the .ork.

The simulations run from a **saved design**: ``openrocket_run_design`` loads it
through the document store (so its sharing rules apply) and asks the app's backend
to turn it into the request bodies (``POST /api/design/requests``,
star-openrocket/backend/design_requests.py) -- the same conversion the browser does
before Simulate (frontend/src/lib/designRequests.ts), held to the same test
fixtures. A what-if is ``openrocket_run_design(..., changes=...)``: the saved
design's body with a few fields replaced, so a 680-part model's masses never
travel through the agent. The raw-body tools stay for a body built from scratch.

The Monte Carlo landing dispersion is star-openrocket's own background job
(``POST /api/dispersion``, backend/recovery/routers/dispersion.py; minutes of work
on every core), not one of this server's: ``openrocket_dispersion`` starts it and
``openrocket_dispersion_status`` polls ``GET /api/jobs/{id}`` directly, so no slot
of this server's job gate is held for the minutes it runs, and a restart here
loses nothing. The result comes back as a summary (the per-sample cloud is never
asked for: ``points=0``) and the app's KML / CSV / report as links. The historical
wind fetch (``POST /api/winds/historical``) is the same kind of job, and
``openrocket_dispersion(winds_job_id=...)`` puts its profiles into the spec on this
side, so a thousand-level profile never travels through the agent.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from typing import Any, Literal

from mcp.server.mcpserver.exceptions import ToolError

from .. import identity
from ..data import compact
from ..files import FileStore, safe_filename
from ..tables import from_records
from . import COMPUTE, READ, Ctx
from .documents import INLINE_BYTES

MODEL_ID = re.compile(r"^[A-Za-z0-9_-]{1,120}$")

#: Units of the 6-DOF samples, as documented on FlightDynamicsResult in
#: star-openrocket/backend/onshape/aero/rocketpy_flight.py.
FLIGHT_UNITS = {
    "altitude": "m AGL",
    "speed": "m/s",
    "mach": "-",
    "acceleration": "m/s^2",
    "dynamicPressure": "Pa",
    "windSpeed": "m/s",
    "angleOfAttack": "deg",
    "angleFromVertical": "deg",
    "stabilityMarginRocketpy": "cal",
    "stabilityMarginOurs": "cal",
    "driftX": "m east",
    "driftY": "m north",
    "bendingMoment": "N·m",
    "omegaPitch": "rad/s",
}


#: star-openrocket's job ids (uuid4 hex, backend/jobs.py).
OR_JOB_ID = re.compile(r"^[0-9a-f]{32}$")
#: How often a status call asks star-openrocket while it waits.
DISPERSION_POLL_S = 2.0
#: Search-grid cells listed in a dispersion summary (the grid CSV has them all).
GRID_TOP = 10
#: The dispersion's files: name -> (path under /api/dispersion/{id}, mime).
DISPERSION_FILES: dict[str, tuple[str, str]] = {
    "kml": ("dispersion.kml", "application/vnd.google-earth.kml+xml"),
    "search_grid_csv": ("search_grid.csv", "text/csv"),
    "landing_points_csv": ("landing_points.csv", "text/csv"),
    "report_md": ("report.md", "text/markdown"),
}


def _model(model_id: str) -> str:
    if not MODEL_ID.match(model_id):
        raise ToolError(f"Not a model id: {model_id!r} (from openrocket_list_models).")
    return model_id


def register(server, ctx: Ctx) -> None:
    @server.tool(annotations=READ, structured_output=False)
    async def openrocket_list_models() -> Any:
        """CAD models star-openrocket has built from Onshape (ids for the other openrocket_* tools)."""
        return compact(await ctx.apps.get_json("openrocket", "/api/models"), max_list=200)

    @server.tool(annotations=READ, structured_output=False)
    async def openrocket_model(model_id: str) -> Any:
        """A model's manifest: source document, parts with masses/materials, bounding geometry."""
        return compact(
            await ctx.apps.get_json("openrocket", f"/api/models/{_model(model_id)}/manifest.json"), max_list=60
        )

    @server.tool(annotations=COMPUTE, structured_output=False)
    async def openrocket_model_glb(model_id: str) -> dict[str, Any]:
        """The model's 3D mesh (.glb) as a download link."""
        _model(model_id)
        return await _cached_download(ctx, f"/api/models/{model_id}/model.glb", f"{model_id}.glb", "model/gltf-binary")

    @server.tool(annotations=READ, structured_output=False)
    async def openrocket_motor(motor_id: str) -> Any:
        """A motor from the catalog mirror: designation, impulse, burn time, mass, available sim files."""
        return compact(await ctx.apps.get_json("openrocket", f"/api/motors/{motor_id}"), max_list=60)

    @server.tool(annotations=READ, structured_output=False)
    async def openrocket_search_motors(query: str = "", impulse_class: str = "", limit: int = 20) -> Any:
        """Search the motor catalog mirror (the app's motor picker): free text and/or an impulse
        class letter (e.g. 'M')."""
        rows = await ctx.apps.get_json(
            "openrocket",
            "/api/motors",
            query=query or None,
            impulseClass=impulse_class or None,
            limit=max(1, min(limit, 100)),
        )
        return compact(rows, max_list=100)

    @server.tool(annotations=COMPUTE, structured_output=False)
    async def openrocket_motor_file(motor_id: str, simfile_id: str | None = None) -> dict[str, Any]:
        """A motor's thrust-curve file (.eng/.rse) as a download link."""
        return await _cached_download(
            ctx,
            f"/api/motors/{motor_id}/file",
            f"{motor_id}.eng",
            "text/plain",
            params={"simfileId": simfile_id},
        )

    @server.tool(annotations=COMPUTE, structured_output=False)
    async def openrocket_design_requests(
        design_id: str, owner: str | None = None, version: str | None = None, release: str | None = None
    ) -> dict[str, Any]:
        """A saved openrocket design as the exact request bodies its simulations take -- per-part
        masses, faces, motor, rail, site, wind, devices, the recovery Config -- built by the app's
        backend the same way the browser builds them. Use it to see what openrocket_run_design would
        run, and which fields its `changes` can replace. A large model's bodies (hundreds of per-part
        masses) come back as a JSON link plus a summary."""
        reqs = await _design_requests(ctx, design_id, owner, version, release)
        text = json.dumps(reqs)
        if len(text) <= INLINE_BYTES:
            return reqs
        name = safe_filename(f"openrocket-{design_id}-{version or release or 'working'}-requests.json")
        stored = ctx.files.put_bytes(text.encode(), name, "application/json")
        return {
            "design_id": design_id,
            "summary": _summarize_requests(reqs),
            "requests": ctx.link(stored),
            "note": "The full bodies are in the link. For a what-if, pass the fields to change to "
            "openrocket_run_design(changes=...) instead of sending a body back.",
        }

    @server.tool(annotations=COMPUTE, structured_output=False)
    async def openrocket_run_design(
        design_id: str,
        run: Literal["flight", "stability", "recovery", "ork"],
        owner: str | None = None,
        version: str | None = None,
        release: str | None = None,
        changes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run a saved openrocket design exactly as the app would: `flight` the 6-DOF ascent (apogee,
        max speed/Mach/accel/q, max bending moment, rail exit, margins, drift + a table; the summary's
        peaks are full-resolution, the table is the app's 300-point resample), `stability` (CP, CG,
        margin), `recovery` the descent at the design's airframe bound and the other one (peak loads
        per chute, every failure case), `ork` the .ork file as a link. A design shared with you needs
        `owner` (from list_designs).

        `changes` is a what-if: fields merged into that run's request body before it runs (objects
        merge key by key, anything else replaces), e.g. {"motor": {"motorId": "...", "simfileId":
        "..."}} or {"railLength": 6}. openrocket_design_requests shows the body's fields. The saved
        design is not touched; the result says what was changed."""
        reqs = await _design_requests(ctx, design_id, owner, version, release)
        mid = reqs["modelId"]
        which = {"version": version} if version else {"release": release} if release else {"working_copy": True}
        head: dict[str, Any] = {"design_id": design_id, **which, "model_id": mid}
        if changes:
            head["changes"] = changes
        key = {"flight": "flightDynamics", "stability": "stability", "ork": "ork", "recovery": "recovery"}[run]
        body = _merge(reqs[key], changes or {}, key)
        if run == "flight":
            return {**head, **await _flight(ctx, mid, body)}
        if run == "stability":
            return {**head, "stability": await _stability(ctx, mid, body)}
        if run == "ork":
            return {**head, "ork": await _ork(ctx, mid, body)}
        return {
            **head,
            "airframe_bound": reqs["airframeBound"],
            "recovery": await _recovery(ctx, body, "both"),
        }

    @server.tool(annotations=COMPUTE, structured_output=False)
    async def openrocket_flight_dynamics(model_id: str, request: dict[str, Any]) -> dict[str, Any]:
        """Run the 6-DOF ascent with an explicit FlightDynamicsRequest body (openrocket_design_requests
        shows one; prefer openrocket_run_design for a saved design). Returns the headline numbers plus
        a table_id for the time series. Runs as a job (can exceed a minute)."""
        return await _flight(ctx, _model(model_id), request)

    @server.tool(annotations=COMPUTE, structured_output=False)
    async def openrocket_stability(model_id: str, request: dict[str, Any]) -> Any:
        """Static stability (CP, CG, margin) with an explicit StabilityRequest body."""
        return await _stability(ctx, _model(model_id), request)

    @server.tool(annotations=COMPUTE, structured_output=False)
    async def openrocket_export_ork(model_id: str, request: dict[str, Any]) -> dict[str, Any]:
        """The .ork as a download link, from an explicit OrkExportRequest body."""
        return await _ork(ctx, _model(model_id), request)

    @server.tool(annotations=COMPUTE, structured_output=False)
    async def openrocket_recovery(
        config: dict[str, Any],
        bound: Literal["axial", "broadside", "both"] = "both",
    ) -> Any:
        """The recovery descent from an explicit wire-form Config: every failure case per parachute,
        with peak loads, descent rates and drift. `both` returns the axial and broadside airframe-drag
        bounds side by side (the attitude band moves the design load ~2x)."""
        return await _recovery(ctx, config, bound)

    @server.tool(annotations=COMPUTE, structured_output=False)
    async def openrocket_dispersion(spec: dict[str, Any], winds_job_id: str | None = None) -> dict[str, Any]:
        """Start a Monte Carlo landing dispersion from a DispersionSpec (star-openrocket's
        physics/dispersion/spec.py: vehicle, parachutes, rail, ascent, wind, scenarios, n, seed,
        sensitivity, search_cell_m, containment), passed to the app unchanged; a bad spec is the
        app's 422 naming the field. `winds_job_id` (a finished openrocket_historical_winds,
        _forecast_winds or _outlook_winds) fills spec.wind with its profiles -- sampled one per
        sample for a forecast or outlook -- and its error size unless spec.wind.uncertainty is
        given. Canopies rigged on one line take `line_position_m` (m from the airframe); two or
        more turn on the wake loss of the upper ones.

        A dispersion is minutes of work, so this returns an openrocket_job_id after a short wait;
        poll openrocket_dispersion_status (not job_status). Done, it is a summary: median landing,
        spread, areas per probability, search-grid cells, scenarios, sensitivity, convergence,
        warnings and input sources, plus the KML, grid CSV, landing-points CSV and report as links."""
        body = dict(spec)
        if winds_job_id:
            body["wind"] = await _wind_from_job(ctx, winds_job_id, spec.get("wind"))
        started = await ctx.apps.post_json("openrocket", "/api/dispersion", body)
        job_id = started.get("jobId") if isinstance(started, dict) else None
        if not isinstance(job_id, str) or not OR_JOB_ID.match(job_id):
            raise ToolError(f"star-openrocket did not start a dispersion: {str(started)[:300]}")
        return await _or_job_view(ctx, job_id, ctx.settings.job_inline_wait_s)

    @server.tool(annotations=READ, structured_output=False)
    async def openrocket_dispersion_status(openrocket_job_id: str, wait_s: float = 20.0) -> dict[str, Any]:
        """A star-openrocket job's state (a dispersion, or a historical-wind fetch), waiting up to
        wait_s (max 25) for it to finish: phase and progress while it runs; done, the summary and
        file links (dispersion) or the resolved wind sources (winds). star-openrocket keeps jobs in
        memory: after its restart the id is gone and the run is started again."""
        return await _or_job_view(ctx, _or_job(openrocket_job_id), max(0.0, min(wait_s, 25.0)))

    @server.tool(annotations=COMPUTE, structured_output=False)
    async def openrocket_historical_winds(
        launch_time_utc: str | None = None,
        top_agl: float = 5000.0,
        sources: list[Literal["auto", "hrrr", "era5", "igra", "climatology"]] | None = None,
        surface_station: str | None = "MHV",
        igra_window_h: float = 6.0,
    ) -> dict[str, Any]:
        """Fetch the winds at the launch site for a time (ISO 8601 UTC) from HRRR / ERA5 / IGRA
        soundings / climatology (`auto`: the app's own choice), up to top_agl metres. Returns an
        openrocket_job_id; openrocket_dispersion_status gives each source found (levels, height
        range, peak speed), the error size and why each source was or was not used. Then
        openrocket_dispersion(spec, winds_job_id=...) runs with them."""
        body = {
            "launch_time_utc": launch_time_utc,
            "top_agl": top_agl,
            "sources": list(sources or ["auto"]),
            "surface_station": surface_station,
            "igra_window_h": igra_window_h,
        }
        started = await ctx.apps.post_json("openrocket", "/api/winds/historical", body)
        job_id = started.get("jobId") if isinstance(started, dict) else None
        if not isinstance(job_id, str) or not OR_JOB_ID.match(job_id):
            raise ToolError(f"star-openrocket did not start a wind fetch: {str(started)[:300]}")
        return await _or_job_view(ctx, job_id, ctx.settings.job_inline_wait_s)

    @server.tool(annotations=COMPUTE, structured_output=False)
    async def openrocket_forecast_winds(launch_time_utc: str, top_agl: float = 5000.0) -> dict[str, Any]:
        """The NOAA GEFS forecast ensemble (31 members) at the launch site for an upcoming launch
        (ISO 8601 UTC, within ~16 days), up to top_agl metres. Returns an openrocket_job_id like
        openrocket_historical_winds; openrocket_dispersion(spec, winds_job_id=...) then flies one
        member per sample, so the members' disagreement is the forecast's uncertainty."""
        started = await ctx.apps.post_json(
            "openrocket", "/api/winds/forecast", {"launch_time_utc": launch_time_utc, "top_agl": top_agl}
        )
        job_id = started.get("jobId") if isinstance(started, dict) else None
        if not isinstance(job_id, str) or not OR_JOB_ID.match(job_id):
            raise ToolError(f"star-openrocket did not start a forecast fetch: {str(started)[:300]}")
        return await _or_job_view(ctx, job_id, ctx.settings.job_inline_wait_s)

    @server.tool(annotations=READ, structured_output=False)
    async def openrocket_outlook_winds(month: int, top_agl: float = 5000.0) -> dict[str, Any]:
        """Winds for a launch further out than any forecast: every daytime Edwards / China Lake
        balloon sounding of that calendar month (1-12) in the last ten years, each a whole
        atmosphere. Returns an openrocket_job_id like openrocket_historical_winds;
        openrocket_dispersion(spec, winds_job_id=...) then flies one real past day per sample, so
        the area is where it could land on any day like those -- far wider than with a forecast."""
        started = await ctx.apps.post_json(
            "openrocket", "/api/winds/outlook", {"month": month, "top_agl": top_agl, "job": True}
        )
        job_id = started.get("jobId") if isinstance(started, dict) else None
        if not isinstance(job_id, str) or not OR_JOB_ID.match(job_id):
            raise ToolError(f"star-openrocket did not load the month's winds: {str(started)[:300]}")
        return await _or_job_view(ctx, job_id, ctx.settings.job_inline_wait_s)

    @server.tool(annotations=READ, structured_output=False)
    async def openrocket_recovery_devices(query: str | None = None, limit: int = 50) -> Any:
        """The recovery device catalog (parachutes and their vendors), for building a recovery config.
        `query` matches SKU, model or vendor."""
        return compact(
            await ctx.apps.get_json("openrocket", "/api/devices", q=query, limit=max(1, min(limit, 500))),
            max_list=200,
        )


def _merge(base: Any, changes: Any, path: str) -> Any:
    """``base`` with ``changes`` laid over it: objects merge key by key, anything else replaces.
    A key the body does not have is refused, so a misspelt field cannot run unchanged."""
    if not isinstance(changes, dict):
        return changes
    if not isinstance(base, dict):
        raise ToolError(f"changes: {path} is not an object in the request body, so it cannot take fields.")
    out = dict(base)
    for k, v in changes.items():
        if k not in base:
            raise ToolError(
                f"changes: {path} has no field {k!r} (it has {', '.join(sorted(base))}). "
                "openrocket_design_requests shows the body."
            )
        out[k] = _merge(base[k], v, f"{path}.{k}") if isinstance(v, dict) and base[k] is not None else v
    return out


def _summarize_requests(reqs: dict[str, Any]) -> dict[str, Any]:
    """What a person would want to see of the bodies without the per-part lists."""
    st = reqs.get("stability") or {}
    fd = reqs.get("flightDynamics") or {}
    masses = st.get("overrides") or {}
    summary: dict[str, Any] = {
        "modelId": reqs.get("modelId"),
        "parts": len(masses),
        "dryMassKg": sum(v for v in masses.values() if isinstance(v, (int, float))),
        "outerFaces": len(st.get("outerFaces") or []),
        "finFaces": len(st.get("finFaces") or []),
        "motor": st.get("motor"),
        "flightDynamics": {k: v for k, v in fd.items() if k not in ("overrides", "outerFaces", "finFaces")},
        "airframeBound": reqs.get("airframeBound"),
        "recoverySources": reqs.get("recoverySources"),
    }
    return compact(summary, max_list=40)


async def _design_requests(ctx: Ctx, design_id, owner, version, release) -> dict[str, Any]:
    """Load the design through the document store (its access check), then ask the app's
    backend to turn it into request bodies (POST /api/design/requests)."""
    if version and release:
        raise ToolError("Pass version or release, not both.")
    base = f"/api/documents/{design_id}"
    path = f"{base}/version/{version}" if version else f"{base}/release/{release}" if release else f"{base}/load"
    doc = await ctx.apps.get_json("openrocket", path, owner=owner)
    config = doc.get("config") if isinstance(doc, dict) else None
    if not isinstance(config, dict) or not config:
        raise ToolError(f"Design {design_id!r} has no saved config.")
    return await ctx.apps.post_json("openrocket", "/api/design/requests", {"config": config})


async def _flight(ctx: Ctx, model_id: str, request: dict[str, Any]) -> dict[str, Any]:
    async def work() -> dict[str, Any]:
        body = await ctx.apps.post_json("openrocket", f"/api/models/{model_id}/flight-dynamics", request)
        samples = body.pop("samples", None) or []
        body.pop("fft", None)
        out: dict[str, Any] = {"model_id": model_id, "units": "SI; see table signals", "summary": compact(body)}
        if samples:
            table_id = ctx.tables.table_id("openrocket-flight", model_id, request)
            out["table"] = ctx.tables.save(
                table_id,
                from_records(samples, FLIGHT_UNITS),
                source={
                    "app": "openrocket",
                    "kind": "flight-dynamics",
                    "model_id": model_id,
                    "label": f"6-DOF ascent, {model_id}",
                },
                filename=f"flight-{model_id}.parquet",
            )
        return out

    return await ctx.jobs.run(f"openrocket 6-DOF {model_id}", work)


async def _stability(ctx: Ctx, model_id: str, request: dict[str, Any]) -> Any:
    return compact(await ctx.apps.post_json("openrocket", f"/api/models/{model_id}/stability", request))


async def _ork(ctx: Ctx, model_id: str, request: dict[str, Any]) -> dict[str, Any]:
    key = FileStore.memo_key(identity.current().email, "ork", model_id, request)

    async def work() -> dict[str, Any]:
        hit = ctx.files.memo_get(key)
        if hit:
            return ctx.link(hit)
        r = await ctx.apps.request("openrocket", "POST", f"/api/models/{model_id}/export.ork", json=request)
        stored = ctx.files.put_bytes(r.content, f"{model_id}.ork", "application/octet-stream")
        ctx.files.memo_put(key, stored)
        return ctx.link(stored)

    return await ctx.jobs.run(f"openrocket ork {model_id}", work)


async def _recovery(ctx: Ctx, config: dict[str, Any], bound: str) -> Any:
    if bound == "both":
        body = await ctx.apps.post_json("openrocket", "/api/simulate/both", config)
    else:
        body = await ctx.apps.post_json("openrocket", "/api/simulate", config, which=bound)
    return compact(body, max_list=30)


async def _cached_download(
    ctx: Ctx, path: str, filename: str, mime: str, *, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    key = FileStore.memo_key(identity.current().email, "openrocket", path, params or {})
    hit = ctx.files.memo_get(key)
    if hit:
        return ctx.link(hit)
    f, tmp = ctx.files.new_temp()
    try:
        with f:
            await ctx.apps.stream_to("openrocket", path, f, params=params)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    stored = ctx.files.adopt(tmp, safe_filename(filename), mime)
    ctx.files.memo_put(key, stored)
    return ctx.link(stored)


# -- the landing dispersion ------------------------------------------------------


def _or_job(job_id: str) -> str:
    if job_id.startswith("job_"):
        raise ToolError(f"{job_id!r} is this server's job: poll it with job_status.")
    if not OR_JOB_ID.match(job_id):
        raise ToolError(f"Not a star-openrocket job id: {job_id!r} (from openrocket_dispersion).")
    return job_id


async def _poll(ctx: Ctx, job_id: str, wait_s: float) -> dict[str, Any]:
    """GET /api/jobs/{id} without the sample cloud, until it finishes or ``wait_s`` passes."""
    deadline = time.monotonic() + wait_s
    while True:
        job = await ctx.apps.get_json("openrocket", f"/api/jobs/{job_id}", points=0)
        left = deadline - time.monotonic()
        if not isinstance(job, dict) or job.get("status") in ("done", "error") or left <= 0:
            return job if isinstance(job, dict) else {"status": "error", "error": str(job)[:300]}
        await asyncio.sleep(min(DISPERSION_POLL_S, left))


async def _or_job_view(ctx: Ctx, job_id: str, wait_s: float) -> dict[str, Any]:
    job = await _poll(ctx, job_id, wait_s)
    status = job.get("status")
    out: dict[str, Any] = {"openrocket_job_id": job_id, "kind": job.get("kind"), "status": status}
    for k in ("phase", "message", "elapsed_s"):
        if job.get(k) is not None:
            out[k] = round(job[k], 1) if k == "elapsed_s" and isinstance(job[k], (int, float)) else job[k]
    if job.get("total"):
        out["progress"] = f"{job.get('done', 0)} of {job['total']}"
    if status == "error":
        out["error"] = job.get("error")
        return out
    if status != "done":
        out["next"] = "Call openrocket_dispersion_status with this openrocket_job_id in a little while."
        return out
    result = job.get("result")
    if job.get("kind") == "winds":
        out.update(_summarize_winds(ctx, job_id, result))
    elif job.get("kind") == "dispersion":
        out["summary"] = _summarize_dispersion(result)
        out["files"] = {
            key: await _cached_download(
                ctx, f"/api/dispersion/{job_id}/{name}", f"dispersion-{job_id[:8]}-{name}", mime
            )
            for key, (name, mime) in DISPERSION_FILES.items()
        }
    else:
        out["result"] = compact(result, max_list=30)
    return out


def _r(v: Any, nd: int = 1) -> Any:
    return round(float(v), nd) if isinstance(v, (int, float)) and math.isfinite(v) else None


def _latlon(x: float, y: float, lat0: float, lon0: float) -> tuple[float, float]:
    """Metres east/north of the pad to lat/lon on the local tangent plane, with the WGS84 radii
    of curvature at the pad -- star-openrocket's physics/dispersion/stats.py ``to_latlon``."""
    s = math.sin(math.radians(lat0))
    w = 1.0 - 6.69437999014e-3 * s * s
    m = 6378137.0 * (1.0 - 6.69437999014e-3) / w**1.5
    n = 6378137.0 / math.sqrt(w)
    return lat0 + math.degrees(y / m), lon0 + math.degrees(x / (n * math.cos(math.radians(lat0))))


def _summarize_dispersion(res: Any) -> dict[str, Any]:
    """physics/dispersion/export.py ``to_json`` down to what a search team reads: no samples,
    no polygons or contours, the grid's best cells only. Metres east/north of the pad."""
    if not isinstance(res, dict):
        raise ToolError("star-openrocket returned no dispersion result.")
    st = res.get("stats") or {}
    site = res.get("site") or {}
    spec = res.get("spec") or {}
    out: dict[str, Any] = {
        "name": res.get("name"),
        "site": site,
        "samples": {"n": res.get("n"), "landed": res.get("n_ok"), "failed": res.get("n_failed")},
        "seed": res.get("seed"),
        "run_s": _r(res.get("elapsed_s")),
        "dispersion_version": res.get("version"),
        "units": "m east/north of the pad; areas km^2; bearings deg true",
    }
    if res.get("failures"):
        out["first_failures"] = [f.get("message") for f in res["failures"][:3]]
    if not st.get("median"):
        out["note"] = "No sample landed; nothing to summarize."
        out["warnings"] = res.get("warnings") or {}
        return out

    mx, my = st["median"]
    lat, lon = st.get("median_latlon") or [None, None]
    out["median_landing"] = {
        "lat": _r(lat, 6),
        "lon": _r(lon, 6),
        "east_m": _r(mx),
        "north_m": _r(my),
        "distance_m": _r(math.hypot(mx, my)),
        "bearing_deg": _r(math.degrees(math.atan2(mx, my)) % 360.0),
    }
    out["distance_from_pad_m"] = {k: _r(v) for k, v in (st.get("distance_from_pad") or {}).items()}
    out["sigma_m"] = {k: _r(st.get(f"sigma_{k}")) for k in ("major", "minor", "radial")}

    hdr = st.get("hdr") or {}
    dens = {round(lv["p"], 4): lv for lv in hdr.get("levels", [])}
    areas = []
    for e in st.get("ellipses", []):
        h = dens.get(round(e["p"], 4))
        areas.append(
            {
                "p": e["p"],
                "hdr_km2": _r(h["area_m2"] / 1e6, 4) if h else None,
                "ellipse_km2": _r(e["area_m2"] / 1e6, 4),
                "ellipse_semi_major_m": _r(e.get("semi_major")),
                "ellipse_semi_minor_m": _r(e.get("semi_minor")),
                "ellipse_bearing_major_deg": _r(e.get("bearing_major_deg")),
            }
        )
    out["areas"] = areas
    if hdr.get("note"):
        out["hdr_note"] = hdr["note"]

    grid = st.get("grid") or []
    if grid:
        lat0, lon0 = site.get("lat"), site.get("lon")
        top = []
        for c in grid[:GRID_TOP]:
            cx, cy = 0.5 * (c["x0"] + c["x1"]), 0.5 * (c["y0"] + c["y1"])
            cell = {"rank": c["rank"], "p": _r(c["p"], 4), "cum": _r(c["cum"], 4), "center_east_m": cx}
            cell["center_north_m"] = cy
            if isinstance(lat0, (int, float)) and isinstance(lon0, (int, float)):
                clat, clon = _latlon(cx, cy, lat0, lon0)
                cell.update(center_lat=_r(clat, 6), center_lon=_r(clon, 6))
            top.append(cell)
        out["search_grid"] = {
            "cell_m": st.get("grid_cell_m"),
            "cells_listed": len(grid),
            "cells_for_50pct": next((c["rank"] for c in grid if c["cum"] >= 0.5), len(grid)),
            "cells_for_90pct": next((c["rank"] for c in grid if c["cum"] >= 0.9), len(grid)),
            "top": top,
            "all_cells": "files.search_grid_csv (and the KML)",
        }

    sources = {s.get("name"): s.get("source") for s in spec.get("scenarios") or [] if isinstance(s, dict)}
    out["scenarios"] = [
        {
            "name": s.get("name"),
            "kind": s.get("kind"),
            "weight": s.get("weight"),
            "n": s.get("n"),
            "mean_east_m": _r((s.get("mean") or [None, None])[0]),
            "mean_north_m": _r((s.get("mean") or [None, None])[1]),
            "sigma_radial_m": _r(s.get("sigma_radial")),
            "source": sources.get(s.get("name")),
        }
        for s in st.get("scenarios", [])
    ]
    out["sensitivity"] = [
        {
            "group": row.get("group"),
            "sigma_radial_m": _r(row.get("sigma_radial")),
            "variance_share": _r(row.get("variance_share"), 3),
            "rank_corr_major_axis": _r(row.get("spearman_major_axis"), 2),
        }
        for row in res.get("sensitivity") or []
    ]
    conv = res.get("convergence") or []
    out["convergence"] = [
        {
            "n": c.get("n"),
            "ellipse_km2": _r(c.get("ellipse_area_m2", 0) / 1e6, 4),
            "hdr_km2": None if c.get("hdr_area_m2") is None else _r(c["hdr_area_m2"] / 1e6, 4),
        }
        for c in conv
    ]
    if len(conv) >= 2 and conv[-2].get("ellipse_area_m2"):
        a, b = conv[-2]["ellipse_area_m2"], conv[-1]["ellipse_area_m2"]
        out["convergence_last_doubling_pct"] = _r(100 * abs(b - a) / a)
    out["warnings"] = res.get("warnings") or {}

    wind = res.get("wind") or {}
    unc = (spec.get("wind") or {}).get("uncertainty") or {}
    out["inputs"] = {
        "scalars": [{"key": i.get("key"), "describe": i.get("describe")} for i in res.get("inputs") or []],
        "wind_sources": [
            {k: s.get(k) for k in ("label", "source", "time_utc", "weight")} for s in wind.get("sources") or []
        ],
        "wind_error": {k: unc.get(k) for k in ("mode", "sigma_speed", "sigma_dir_deg", "corr_length_m", "source")},
    }
    return compact(out, max_list=40)


def _summarize_winds(ctx: Ctx, job_id: str, res: Any) -> dict[str, Any]:
    """The resolved wind sources without their profiles; the profiles as a link and, for a
    dispersion, through ``winds_job_id``."""
    if not isinstance(res, dict):
        raise ToolError("star-openrocket returned no wind result.")
    found = []
    for s in res.get("sources") or []:
        z, u, v = s.get("heights_msl") or [], s.get("u") or [], s.get("v") or []
        speeds = [math.hypot(a, b) for a, b in zip(u, v)]
        found.append(
            {
                **{k: s.get(k) for k in ("label", "source", "time_utc", "weight")},
                "levels": len(z),
                "heights_msl_m": [_r(min(z)), _r(max(z))] if z else None,
                "max_speed_mps": _r(max(speeds)) if speeds else None,
            }
        )
    block = {"sources": res.get("sources") or [], "uncertainty": res.get("uncertainty")}
    stored = ctx.files.put_bytes(
        json.dumps(block).encode(), safe_filename(f"winds-{job_id[:8]}.json"), "application/json"
    )
    return {
        "sources": found,
        "uncertainty": compact(res.get("uncertainty"), max_list=12),
        "tried": res.get("tried") or [],
        "wind_block": ctx.link(stored),
        "use": f"openrocket_dispersion(spec, winds_job_id='{job_id}') runs with these as spec.wind.",
    }


async def _wind_from_job(ctx: Ctx, winds_job_id: str, given: Any) -> dict[str, Any]:
    """spec.wind from a finished historical-wind job: its sources, and its uncertainty unless the
    spec gives one."""
    if isinstance(given, dict) and given.get("sources"):
        raise ToolError("Pass spec.wind.sources or winds_job_id, not both.")
    job = await ctx.apps.get_json("openrocket", f"/api/jobs/{_or_job(winds_job_id)}", points=0)
    if job.get("kind") != "winds":
        raise ToolError(
            f"{winds_job_id!r} is a {job.get('kind')} job, not a wind fetch "
            "(openrocket_historical_winds / _forecast_winds / _outlook_winds)."
        )
    if job.get("status") != "done":
        raise ToolError(
            f"The wind fetch {winds_job_id!r} is {job.get('status')}: {job.get('error') or job.get('message')}"
        )
    res = job.get("result") or {}
    if not res.get("sources"):
        raise ToolError(f"The wind fetch {winds_job_id!r} found no wind source: {res.get('tried')}")
    wind: dict[str, Any] = {"sources": res["sources"]}
    if res.get("members") == "sample":
        # Forecast ensemble members / the month's past days: one per sample.
        wind["members"] = "sample"
    mine = given.get("uncertainty") if isinstance(given, dict) else None
    if mine is not None:
        wind["uncertainty"] = mine
    elif res.get("uncertainty") is not None:
        wind["uncertainty"] = res["uncertainty"]
    return wind
