"""The tools, end to end through /mcp against fake apps."""

from __future__ import annotations

import asyncio
import json

import httpx

from .conftest import ALICE, BOB

LAYERX_CSV = "t [s],chamber.pc [psia],thrust [N]\n" + "".join(
    f"{i * 0.01:.2f},{300 + (2000 if i == 357 else 0)},{1000 + i}\n" for i in range(1000)
)


def _layerx(harness):
    harness.fake.on(
        "engine-design", "GET", "/api/layerx/runs/run1/export/csv", lambda req: httpx.Response(200, text=LAYERX_CSV)
    )


async def test_tool_list_is_read_only(harness):
    r = await harness.rpc("tools/list")
    tools = r.json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"list_designs", "get_design", "layerx_run_table", "table_plot", "daq_series", "job_status"} <= names
    for t in tools:
        assert t.get("annotations", {}).get("readOnlyHint") is True, t["name"]


async def test_layerx_run_becomes_a_table_with_units_and_peaks(harness):
    _layerx(harness)
    table = await harness.call_json("layerx_run_table", {"run_id": "run1"})
    assert table["rows"] == 1000
    sigs = {s[0]: s for s in table["signals"]}
    assert sigs["chamber.pc"][1] == "psia"
    assert sigs["chamber.pc"][3] == 2300.0  # max survives into the table description

    series = await harness.call_json(
        "table_series", {"table_id": table["table_id"], "signals": ["chamber.pc"], "max_points": 50}
    )
    pc = series["series"][0]
    assert len(pc["y"]) <= 50
    assert max(pc["y"]) == 2300.0, "downsampling kept the spike"
    assert pc["max"] == 2300.0


async def test_a_table_is_its_owners_only(harness):
    _layerx(harness)
    table = await harness.call_json("layerx_run_table", {"run_id": "run1"}, token=ALICE)
    other = await harness.call("table_series", {"table_id": table["table_id"], "signals": ["thrust"]}, token=BOB)
    assert other["isError"]
    assert "No table" in other["content"][0]["text"]


async def test_table_plot_returns_a_png(harness):
    _layerx(harness)
    table = await harness.call_json("layerx_run_table", {"run_id": "run1"})
    result = await harness.call("table_plot", {"table_id": table["table_id"], "signals": ["chamber.pc", "thrust"]})
    assert not result["isError"]
    img = next(c for c in result["content"] if c["type"] == "image")
    assert img["mimeType"] == "image/png"
    import base64

    assert base64.b64decode(img["data"])[:4] == b"\x89PNG"


async def test_exports_are_links_that_download_with_range(harness):
    body = b"x" * 5000
    harness.fake.on(
        "engine-design",
        "GET",
        "/api/layerx/runs/run1/export/fea",
        lambda req: httpx.Response(
            200, content=body, headers={"content-disposition": 'attachment; filename="layerx-run1-fea.zip"'}
        ),
    )
    link = await harness.call_json("layerx_export", {"run_id": "run1", "fmt": "fea"})
    assert link["filename"] == "layerx-run1-fea.zip"
    assert link["size"] == 5000
    path = "/" + link["url"].split("/", 3)[3]
    full = await harness.client.get(path)
    assert full.status_code == 200 and full.content == body
    part = await harness.client.get(path, headers={"Range": "bytes=100-199"})
    assert part.status_code == 206 and len(part.content) == 100


async def test_a_slow_export_hands_back_a_job_then_finishes(harness, monkeypatch):
    gate = asyncio.Event()

    async def slow_post(app, path, body, **kw):
        await gate.wait()
        return {"run_id": "r9", "components": [{"name": "pt1", "primary": True}], "n_components": 1}

    harness.app.state.ctx.jobs._inline_wait_s = 0.05
    monkeypatch.setattr(harness.app.state.ctx.apps, "post_json", slow_post)
    started = await harness.call_json("daq_index_run", {"run_id": "r9"})
    assert started["status"] in ("queued", "running")
    other = await harness.call("job_status", {"job_id": started["job_id"], "wait_s": 0}, token=BOB)
    assert other["isError"], "someone else's job is not visible"
    gate.set()
    done = await harness.call_json("job_status", {"job_id": started["job_id"], "wait_s": 5})
    assert done["status"] == "done"
    assert done["result"]["n_components"] == 1


async def test_small_design_inline_large_design_as_link(harness):
    small = {"nodes": [{"id": "a"}], "edges": []}
    big = {"nodes": [{"id": f"n{i}", "label": "x" * 100} for i in range(2000)], "edges": []}
    harness.fake.on("pid-designer", "GET", "/api/pid/diagrams/d1/load", lambda req: httpx.Response(200, json=small))
    harness.fake.on("pid-designer", "GET", "/api/pid/diagrams/d2/load", lambda req: httpx.Response(200, json=big))
    a = await harness.call_json("get_design", {"app": "pid-designer", "design_id": "d1"})
    assert a["design"] == small
    b = await harness.call_json("get_design", {"app": "pid-designer", "design_id": "d2", "owner": "bob"})
    assert "design" not in b
    assert b["shape"]["nodes"] == "list of 2000"
    assert b["file"]["url"].startswith("http://127.0.0.1:8010/files/")
    assert harness.fake.seen[-1].url.params["owner"] == "bob"


async def test_an_app_error_reaches_the_agent_as_a_tool_error(harness):
    harness.fake.on(
        "engine-design",
        "GET",
        "/api/layerx/runs/nope",
        lambda req: httpx.Response(404, json={"detail": "No run 'nope'."}),
    )
    result = await harness.call("layerx_get_run", {"run_id": "nope"})
    assert result["isError"]
    assert "No run 'nope'." in result["content"][0]["text"]


async def test_layerx_run_omits_series(harness):
    run = {
        "id": "r",
        "status": "done",
        "result": {"summary": {"total_impulse_Ns": 1}, "series": {"t": list(range(5000))}},
    }
    harness.fake.on("engine-design", "GET", "/api/layerx/runs/r", lambda req: httpx.Response(200, json=run))
    out = await harness.call_json("layerx_get_run", {"run_id": "r"})
    assert "5000 steps" in out["result"]["series"]["_omitted"]
    assert len(json.dumps(out)) < 2000


async def test_layerx_run_outline_names_big_sections_and_fetches_one(harness):
    stability = {"margin": [0.5] * 30, "note": "x" * 3000}
    big = {"rows": [{"k": i, "v": "y" * 200} for i in range(400)]}
    run = {
        "id": "r",
        "status": "done",
        "settings": {"drawing_id": "d"},
        "result": {
            "summary": {"total_impulse_Ns": 23055.3},
            "diagnostics": {"stability": stability, "ledger": big},
            "series": {"t": [0, 1]},
        },
    }
    harness.fake.on("engine-design", "GET", "/api/layerx/runs/r", lambda req: httpx.Response(200, json=run))
    out = await harness.call_json("layerx_get_run", {"run_id": "r"})
    assert out["result"]["summary"] == {"total_impulse_Ns": 23055.3}, "a small section is inline"
    assert "diagnostics" not in out["result"]
    assert out["sections"]["diagnostics"]["parts"] == ["ledger", "stability"]
    assert len(json.dumps(out)) < 4000
    full = await harness.client.get("/" + out["full_run"]["url"].split("/", 3)[3])
    assert full.json() == run, "the link is the whole run, series and all"

    one = await harness.call_json("layerx_get_run", {"run_id": "r", "section": "diagnostics.stability"})
    assert one["value"] == stability

    whole = await harness.call_json("layerx_get_run", {"run_id": "r", "section": "diagnostics"})
    assert set(whole["parts"]) == {"stability", "ledger"}, "too big inline: a link and its parts"
    linked = await harness.client.get("/" + whole["link"]["url"].split("/", 3)[3])
    assert linked.json() == run["result"]["diagnostics"]

    bad = await harness.call("layerx_get_run", {"run_id": "r", "section": "diagnostics.stabilty"})
    assert bad["isError"] and "diagnostics has ledger, stability" in bad["content"][0]["text"]


async def test_daq_components_group_by_sensor_unless_narrowed(harness):
    comps = [
        {"name": f"PT{i}.CH1.{f}", "entity": f"PT{i}.CH1", "field": f, "family": "PT", "unit": u, "label": f"Tank {i}"}
        for i in range(40)
        for f, u in (("pressure_psi", "psi"), ("raw_adc_counts", ""))
    ]
    comps.append(
        {"name": "ACT2.CH1.state", "entity": "ACT2.CH1", "field": "state", "family": "ACT", "label": "Fuel Upstream"}
    )
    index = {"run_id": "r9", "n_components": len(comps), "components": comps}
    harness.fake.on("daq-viewer", "GET", "/api/runs/r9/components", lambda req: httpx.Response(200, json=index))

    out = await harness.call_json("daq_components", {"run_id": "r9"})
    assert out["matched"] == 81 and "components" not in out
    sensors = {s["entity"]: s for s in out["sensors"]}
    assert sensors["PT7.CH1"]["fields"] == {"pressure_psi": "psi", "raw_adc_counts": ""}
    assert sensors["PT7.CH1"]["label"] == "Tank 7"

    one = await harness.call_json("daq_components", {"run_id": "r9", "match": "fuel upstream"})
    assert [c["name"] for c in one["components"]] == ["ACT2.CH1.state"], "match reads labels too"
    assert one["components"][0]["family"] == "ACT", "narrowed: every field of each component"


async def test_daq_time_is_seconds_from_the_run_start(harness):
    t0 = 1791060364.5
    comps = [{"name": "PT1_Cal.CH5.pressure_psi", "unit": "psi", "label": "LOX Upstream"}]
    harness.fake.on(
        "daq-viewer",
        "GET",
        "/api/runs/r9/components",
        lambda req: httpx.Response(200, json={"t_min": t0, "components": comps}),
    )
    asked = {}

    def series(req):
        asked.update(req.url.params)
        return httpx.Response(
            200,
            json={"series": [{"name": "PT1_Cal.CH5.pressure_psi", "t": [t0 + 60, t0 + 61.5], "v": [1.0, None]}]},
        )

    harness.fake.on("daq-viewer", "GET", "/api/runs/r9/series", series)
    out = await harness.call_json(
        "daq_series", {"run_id": "r9", "components": ["PT1_Cal.CH5.pressure_psi"], "start": 60, "end": 120}
    )
    assert float(asked["start"]) == t0 + 60 and float(asked["end"]) == t0 + 120, "the viewer is asked in epoch"
    s = out["series"][0]
    assert s["t"] == [60.0, 61.5] and out["t0_epoch"] == t0
    assert s["unit"] == "psi" and s["label"] == "LOX Upstream"

    plot = await harness.call("daq_plot", {"run_id": "r9", "components": ["PT1_Cal.CH5.pressure_psi"], "start": 60})
    assert not plot["isError"] and float(asked["start"]) == t0 + 60


async def test_flight_dynamics_summary_and_table(harness):
    samples = [{"t": i * 0.1, "altitude": i * 10.0, "bendingMoment": 50.0 if i == 7 else 1.0} for i in range(100)]
    harness.fake.on(
        "openrocket",
        "POST",
        "/api/models/m1/flight-dynamics",
        lambda req: httpx.Response(
            200,
            json={
                "apogee": 990.0,
                "maxBendingMoment": 50.0,
                "samples": samples,
                "fft": {"frequency": [1] * 500, "amplitude": [1] * 500},
            },
        ),
    )
    out = await harness.call_json(
        "openrocket_flight_dynamics", {"model_id": "m1", "request": {"motor": {"motorId": "x"}}}
    )
    assert out["summary"]["maxBendingMoment"] == 50.0
    assert "fft" not in out["summary"] and "samples" not in out["summary"]
    sigs = {s[0]: s for s in out["table"]["signals"]}
    assert sigs["bendingMoment"][1] == "N·m"
    assert sigs["altitude"][1] == "m AGL"


async def test_run_design_loads_through_the_store_and_runs_the_backends_bodies(harness):
    config = {"cad": {"modelId": "m1"}, "recovery": {}}
    reqs = {
        "modelId": "m1",
        "flightDynamics": {"motor": {"motorId": "x"}, "overrides": {"occ:a": 1.0}},
        "stability": {},
        "ork": {},
        "recovery": {"vehicle": {}},
        "airframeBound": "axial",
    }
    posted = {}

    def flight(req):
        posted["flight"] = json.loads(req.content)
        return httpx.Response(200, json={"apogee": 1234.0, "maxBendingMoment": 9.0, "samples": []})

    def conv(req):
        posted["conv"] = json.loads(req.content)
        return httpx.Response(200, json=reqs)

    harness.fake.on(
        "openrocket", "GET", "/api/documents/d1/load", lambda req: httpx.Response(200, json={"config": config})
    )
    harness.fake.on("openrocket", "POST", "/api/design/requests", conv)
    harness.fake.on("openrocket", "POST", "/api/models/m1/flight-dynamics", flight)

    out = await harness.call_json("openrocket_run_design", {"design_id": "d1", "run": "flight", "owner": "bob"})
    assert out["summary"]["apogee"] == 1234.0
    assert posted["conv"] == {"config": config}, "the saved design goes to the backend unchanged"
    assert posted["flight"] == reqs["flightDynamics"], "and the backend's body is what runs"
    load = next(r for r in harness.fake.seen if r.url.path == "/api/documents/d1/load")
    assert load.url.params["owner"] == "bob"


def _serve_design(harness, reqs, posted):
    def conv(req):
        posted["conv"] = json.loads(req.content)
        return httpx.Response(200, json=reqs)

    def flight(req):
        posted["flight"] = json.loads(req.content)
        return httpx.Response(200, json={"apogee": 1.0, "samples": []})

    harness.fake.on(
        "openrocket", "GET", "/api/documents/d1/load", lambda req: httpx.Response(200, json={"config": {"cad": {}}})
    )
    harness.fake.on("openrocket", "POST", "/api/design/requests", conv)
    harness.fake.on("openrocket", "POST", "/api/models/m1/flight-dynamics", flight)


async def test_run_design_changes_replace_fields_and_leave_the_rest(harness):
    fd = {
        "motor": {"motorId": "old", "simfileId": "s-old", "aftOffset": 0.1, "state": "launch"},
        "railLength": 3.0,
        "overrides": {"occ:a": 1.0, "occ:b": 2.0},
        "site": None,
    }
    reqs = {"modelId": "m1", "flightDynamics": fd, "stability": {}, "ork": {}, "recovery": {}, "airframeBound": "axial"}
    posted: dict = {}
    _serve_design(harness, reqs, posted)
    changes = {"motor": {"motorId": "new", "simfileId": "s-new"}, "railLength": 6.0, "site": {"T_pad": 290}}
    out = await harness.call_json("openrocket_run_design", {"design_id": "d1", "run": "flight", "changes": changes})
    assert posted["flight"] == {
        "motor": {"motorId": "new", "simfileId": "s-new", "aftOffset": 0.1, "state": "launch"},
        "railLength": 6.0,
        "overrides": {"occ:a": 1.0, "occ:b": 2.0},
        "site": {"T_pad": 290},
    }
    assert out["changes"] == changes

    posted.clear()
    bad = await harness.call("openrocket_run_design", {"design_id": "d1", "run": "flight", "changes": {"rail": 6}})
    assert bad["isError"] and "no field 'rail'" in bad["content"][0]["text"]
    assert "flight" not in posted, "a misspelt field must not run the design unchanged"


async def test_design_requests_inline_when_small_link_when_large(harness):
    posted: dict = {}
    small = {
        "modelId": "m1",
        "stability": {"overrides": {"occ:a": 1.5}},
        "flightDynamics": {},
        "airframeBound": "axial",
    }
    _serve_design(harness, small, posted)
    assert await harness.call_json("openrocket_design_requests", {"design_id": "d1"}) == small

    masses = {f"occ:{i:04d}/" + "x" * 80: 0.5 for i in range(700)}
    large = {**small, "stability": {"overrides": masses, "outerFaces": [], "finFaces": [], "motor": None}}
    _serve_design(harness, large, posted)
    out = await harness.call_json("openrocket_design_requests", {"design_id": "d1"})
    assert out["summary"]["parts"] == 700 and out["summary"]["dryMassKg"] == 350.0
    assert len(json.dumps(out)) < 48_000
    full = await harness.client.get("/" + out["requests"]["url"].split("/", 3)[3])
    assert full.status_code == 200 and full.json() == large, "the link holds every body, nothing summarized"


async def test_optimizer_results_link_the_apps_csv_and_yaml(harness):
    results = {"time_array": [0, 1], "lox_pressure": [1, 2], "fuel_pressure": [3, 4], "config_yaml": "a: 1\n"}
    harness.fake.on(
        "engine-design",
        "GET",
        "/api/optimizer/layer2/results",
        lambda req: httpx.Response(200, json={"results": results}),
    )
    harness.fake.on(
        "engine-design",
        "GET",
        "/api/optimizer/layer2/results.csv",
        lambda req: httpx.Response(
            200,
            text="Time (s),LOX Pressure (Pa),Fuel Pressure (Pa)\n0,1,3\n1,2,4\n",
            headers={"content-disposition": 'attachment; filename="pressure_curves.csv"'},
        ),
    )
    out = await harness.call_json("engine_optimizer_results", {"layer": 2})
    assert out["pressure_curves_csv"]["filename"] == "pressure_curves.csv"
    assert out["config_yaml"]["filename"] == "layer2-config.yaml"
    assert "config_yaml" not in out["results"]


async def test_feedtwin_session_csv_is_the_apps_file(harness):
    csv = "t_s,state,LOX tank [psia]\n0.000,Ready,14.696"
    harness.fake.on(
        "feed-twin",
        "GET",
        "/api/session/s1/history.csv",
        lambda req: httpx.Response(
            200, text=csv, headers={"content-disposition": 'attachment; filename="feed-twin-s1-3s.csv"'}
        ),
    )
    link = await harness.call_json("feedtwin_session_csv", {"session_id": "s1"})
    assert link["filename"] == "feed-twin-s1-3s.csv"
    got = await harness.client.get("/" + link["url"].split("/", 3)[3])
    assert got.text == csv


async def test_pid_image_link_checks_access_then_links_the_diagram(harness):
    harness.app.state.ctx.settings = harness.app.state.ctx.settings.__class__(
        **{**harness.app.state.ctx.settings.__dict__, "pid_designer_public_url": "https://pid.example.org"}
    )
    harness.fake.on("pid-designer", "GET", "/api/pid/diagrams/d1/load", lambda req: httpx.Response(200, json={}))
    out = await harness.call_json("pid_image_link", {"design_id": "d1", "owner": "bob@berkeley.edu"})
    assert out["url"] == "https://pid.example.org/?diagram=d1&owner=bob%40berkeley.edu"
    harness.fake.on(
        "pid-designer",
        "GET",
        "/api/pid/diagrams/d2/load",
        lambda req: httpx.Response(403, json={"detail": "not shared"}),
    )
    denied = await harness.call("pid_image_link", {"design_id": "d2"})
    assert denied["isError"], "no link to a diagram you cannot see"


# -- the landing dispersion: star-openrocket's own job, polled through to it ------------

OR_JOB = "0123456789abcdef0123456789abcdef"
WINDS_JOB = "fedcba9876543210fedcba9876543210"
SITE = {"name": "FAR", "lat": 35.35333333333333, "lon": -117.80716666666666, "elev_m": 630.0}


def _dispersion_result() -> dict:
    """export.py to_json's shape, with the bulky parts (contours, polygons, a long grid) present
    so the summary has to leave them out."""
    poly = [[float(i), float(i)] for i in range(72)]
    grid = []
    cum = 0.0
    for rank in range(1, 41):
        p = 0.2 if rank == 1 else 0.8 / 39
        cum += p
        i = rank - 1
        grid.append(
            {"rank": rank, "ix": i, "iy": 2, "x0": i * 100.0, "y0": 200.0, "x1": i * 100.0 + 100.0, "y1": 300.0}
            | {"p": p, "cum": cum}
        )
    return {
        "version": 1,
        "name": "LE4 at FAR",
        "site": SITE,
        "n": 2000,
        "n_ok": 1998,
        "failures": [{"index": 7, "message": "descent did not converge"}],
        "n_failed": 2,
        "warnings": {"apogee truncated": 3},
        "seed": 0,
        "elapsed_s": 312.4,
        "samples": {"x": [], "y": [], "lat": [], "lon": [], "scenario": []},
        "stats": {
            "n": 1998,
            "mean": [50.0, 220.0],
            "median": [300.0, 400.0],
            "median_latlon": [35.356937, -117.803862],
            "distance_from_pad": {"median": 510.0, "p95": 900.0, "max": 1500.0},
            "sigma_major": 125.4,
            "sigma_minor": 66.0,
            "sigma_radial": 141.7,
            "ellipses": [
                {"p": p, "center": [0, 0], "semi_major": 100 * k, "semi_minor": 50 * k, "bearing_major_deg": 80.0}
                | {"area_m2": 1e5 * k, "polygon": poly}
                for k, p in enumerate([0.5, 0.8, 0.95], 1)
            ],
            "hdr": {
                "levels": [
                    {"p": p, "threshold": 1e-6, "area_m2": 9e4 * k, "contours": [poly] * 5}
                    for k, p in enumerate([0.5, 0.8, 0.95], 1)
                ],
                "note": "",
                "bandwidth_m": 30.0,
            },
            "grid": grid,
            "grid_cell_m": 100.0,
            "scenarios": [
                {"name": "nominal", "kind": "nominal", "weight": 0.9, "n": 1800, "mean": [50.4, 218.2]}
                | {"sigma_major": 1, "sigma_minor": 1, "sigma_radial": 140.3, "ellipse": {"polygon": poly}},
                {"name": "ballistic", "kind": "ballistic", "weight": 0.1, "n": 198, "mean": [0.1, 191.2]}
                | {"sigma_radial": 142.4},
            ],
        },
        "sensitivity": [
            {"group": "Weathercocking", "inputs": ["a"], "n": 200, "failed": 0, "sigma_radial": 106.7}
            | {"sigma_major": 1, "sigma_minor": 1, "spearman_major_axis": 0.75, "variance_share": 0.675},
            {"group": "Wind speed", "inputs": [], "n": 200, "failed": 0, "sigma_radial": 36.7}
            | {"spearman_major_axis": None, "variance_share": 0.08},
        ],
        "convergence": [
            {"n": 1000, "ellipse_area_m2": 3.0e5, "hdr_area_m2": 2.5e5},
            {"n": 2000, "ellipse_area_m2": 3.3e5, "hdr_area_m2": None},
        ],
        "wind": {"z_agl": list(range(500)), "u": [5.0] * 500, "v": [0.0] * 500}
        | {"sources": [{"label": "HRRR 18z", "source": "NOAA HRRR", "time_utc": None, "weight": 1.0}]},
        "inputs": [{"key": "apogee", "describe": "914 m, normal sd 10 % (design simulation)", "source": "sim"}],
        "spec": {
            "scenarios": [
                {"name": "nominal", "source": "as designed"},
                {"name": "ballistic", "source": "team judgement"},
            ],
            "wind": {"uncertainty": {"mode": "speed_dir", "sigma_speed": 2.0, "source": "default placeholder"}},
        },
    }


def _or_jobs(harness, state: dict, results: dict) -> None:
    """A fake GET /api/jobs/{id}: each id's state from ``state``, its result once done."""

    def job(req):
        jid = req.url.path.rsplit("/", 1)[1]
        assert req.url.params["points"] == "0", "the sample cloud is never asked for"
        st = state[jid]
        body = {"id": jid, "kind": st["kind"], "status": st["status"], "phase": "flying", "done": 120}
        body |= {"total": 2000, "message": "flying: 120 of 2000", "error": st.get("error")}
        if st["status"] == "done":
            body |= {"elapsed_s": 312.4, "result": results[jid]}
        return httpx.Response(200, json=body)

    for jid in state:
        harness.fake.on("openrocket", "GET", f"/api/jobs/{jid}", job)


def _quick(harness, monkeypatch):
    from dataclasses import replace

    from star_design_mcp.tools import openrocket

    monkeypatch.setattr(openrocket, "DISPERSION_POLL_S", 0.01)
    ctx = harness.app.state.ctx
    ctx.settings = replace(ctx.settings, job_inline_wait_s=0.05)


async def test_dispersion_starts_polls_and_comes_back_small_with_file_links(harness, monkeypatch):
    _quick(harness, monkeypatch)
    spec = {"name": "LE4 at FAR", "vehicle": {"mass": {"dist": "fixed", "value": 5.7}}, "n": 2000, "seed": 0}
    posted = {}

    def start(req):
        posted["spec"] = json.loads(req.content)
        return httpx.Response(200, json={"jobId": OR_JOB, "status": "queued"})

    state = {OR_JOB: {"kind": "dispersion", "status": "running"}}
    _or_jobs(harness, state, {OR_JOB: _dispersion_result()})
    harness.fake.on("openrocket", "POST", "/api/dispersion", start)
    kml = b"<kml>" + b"x" * 3000 + b"</kml>"
    for name, body in [("dispersion.kml", kml), ("search_grid.csv", b"rank,p\n"), ("landing_points.csv", b"i\n")]:
        harness.fake.on(
            "openrocket", "GET", f"/api/dispersion/{OR_JOB}/{name}", lambda req, b=body: httpx.Response(200, content=b)
        )
    harness.fake.on(
        "openrocket", "GET", f"/api/dispersion/{OR_JOB}/report.md", lambda req: httpx.Response(200, text="# r\n")
    )

    started = await harness.call_json("openrocket_dispersion", {"spec": spec})
    assert posted["spec"] == spec, "the spec goes to the app unchanged"
    assert started["openrocket_job_id"] == OR_JOB and started["status"] == "running"
    assert started["progress"] == "120 of 2000" and "openrocket_dispersion_status" in started["next"]

    state[OR_JOB]["status"] = "done"
    done = await harness.call_json("openrocket_dispersion_status", {"openrocket_job_id": OR_JOB, "wait_s": 0})
    assert done["status"] == "done"
    s = done["summary"]
    assert s["median_landing"] == {
        "lat": 35.356937,
        "lon": -117.803862,
        "east_m": 300.0,
        "north_m": 400.0,
        "distance_m": 500.0,
        "bearing_deg": 36.9,
    }
    assert s["distance_from_pad_m"]["p95"] == 900.0
    assert s["sigma_m"] == {"major": 125.4, "minor": 66.0, "radial": 141.7}
    assert [(a["p"], a["hdr_km2"], a["ellipse_km2"]) for a in s["areas"]] == [
        (0.5, 0.09, 0.1),
        (0.8, 0.18, 0.2),
        (0.95, 0.27, 0.3),
    ]
    g = s["search_grid"]
    # 0.2 + k * 0.8/39 reaches 0.5 at rank 16 and 0.9 at rank 36.
    assert (g["cells_for_50pct"], g["cells_for_90pct"], g["cells_listed"]) == (16, 36, 40)
    assert [c["rank"] for c in g["top"]] == list(range(1, 11))
    first = g["top"][0]
    assert (first["center_east_m"], first["center_north_m"]) == (50.0, 250.0)
    # star-openrocket's own to_latlon for (50, 250) from the pad.
    assert (first["center_lat"], first["center_lon"]) == (35.355587, -117.806617)
    assert [(r["name"], r["sigma_radial_m"], r["source"]) for r in s["scenarios"]] == [
        ("nominal", 140.3, "as designed"),
        ("ballistic", 142.4, "team judgement"),
    ]
    assert [(r["group"], r["sigma_radial_m"], r["variance_share"]) for r in s["sensitivity"]] == [
        ("Weathercocking", 106.7, 0.675),
        ("Wind speed", 36.7, 0.08),
    ]
    assert s["convergence"][-1] == {"n": 2000, "ellipse_km2": 0.33, "hdr_km2": None}
    assert s["convergence_last_doubling_pct"] == 10.0
    assert s["warnings"] == {"apogee truncated": 3} and s["samples"]["failed"] == 2
    assert s["inputs"]["scalars"][0]["key"] == "apogee"
    assert s["inputs"]["wind_sources"][0]["source"] == "NOAA HRRR"
    assert s["inputs"]["wind_error"]["source"] == "default placeholder"
    text = json.dumps(done)
    assert "polygon" not in text and "contours" not in text and "z_agl" not in text
    assert len(text) < 12_000, len(text)

    files = done["files"]
    assert set(files) == {"kml", "search_grid_csv", "landing_points_csv", "report_md"}
    got = await harness.client.get("/" + files["kml"]["url"].split("/", 3)[3])
    assert got.status_code == 200 and got.content == kml


async def test_dispersion_status_takes_only_star_openrocket_job_ids(harness):
    mine = await harness.call("openrocket_dispersion_status", {"openrocket_job_id": "job_abc", "wait_s": 0})
    assert mine["isError"] and "job_status" in mine["content"][0]["text"]
    bad = await harness.call("openrocket_dispersion_status", {"openrocket_job_id": "../models", "wait_s": 0})
    assert bad["isError"] and "Not a star-openrocket job id" in bad["content"][0]["text"]
    assert not harness.fake.seen, "a bad id never reaches the app"


async def test_a_failed_dispersion_reports_the_apps_error(harness):
    state = {OR_JOB: {"kind": "dispersion", "status": "error", "error": "ValueError: no wind"}}
    _or_jobs(harness, state, {})
    out = await harness.call_json("openrocket_dispersion_status", {"openrocket_job_id": OR_JOB, "wait_s": 0})
    assert out["status"] == "error" and out["error"] == "ValueError: no wind"
    assert "summary" not in out


async def test_historical_winds_summarize_then_fill_a_dispersion_spec(harness, monkeypatch):
    _quick(harness, monkeypatch)
    profile = {
        "label": "HRRR 2026-06-01T18Z",
        "source": "NOAA HRRR analysis",
        "time_utc": "2026-06-01T18:00:00Z",
        "heights_msl": [700.0 + 10 * i for i in range(500)],
        "u": [3.0] * 500,
        "v": [4.0] * 500,
        "weight": 1.0,
    }
    unc = {"mode": "speed_dir", "sigma_speed": 1.5, "sigma_dir_deg": 10.0, "corr_length_m": 1500.0, "source": "HRRR"}
    winds = {"sources": [profile], "uncertainty": unc, "tried": ["HRRR: used HRRR 2026-06-01T18Z"]}
    posted = {}

    def start_winds(req):
        posted["winds"] = json.loads(req.content)
        return httpx.Response(200, json={"jobId": WINDS_JOB, "status": "queued"})

    def start_disp(req):
        posted["spec"] = json.loads(req.content)
        return httpx.Response(200, json={"jobId": OR_JOB, "status": "queued"})

    _or_jobs(
        harness,
        {WINDS_JOB: {"kind": "winds", "status": "done"}, OR_JOB: {"kind": "dispersion", "status": "queued"}},
        {WINDS_JOB: winds},
    )
    harness.fake.on("openrocket", "POST", "/api/winds/historical", start_winds)
    harness.fake.on("openrocket", "POST", "/api/dispersion", start_disp)

    out = await harness.call_json(
        "openrocket_historical_winds", {"launch_time_utc": "2026-06-01T18:00:00Z", "sources": ["hrrr"]}
    )
    assert posted["winds"]["sources"] == ["hrrr"] and posted["winds"]["top_agl"] == 5000.0
    assert out["status"] == "done"
    src = out["sources"][0]
    assert (src["levels"], src["heights_msl_m"], src["max_speed_mps"]) == (500, [700.0, 5690.0], 5.0)
    assert '"heights_msl":' not in json.dumps(out) and '"u":' not in json.dumps(out), "no profile inline"
    block = await harness.client.get("/" + out["wind_block"]["url"].split("/", 3)[3])
    assert block.json() == {"sources": [profile], "uncertainty": unc}

    spec = {"name": "x", "n": 100}
    await harness.call_json("openrocket_dispersion", {"spec": spec, "winds_job_id": WINDS_JOB})
    assert posted["spec"]["wind"] == {"sources": [profile], "uncertainty": unc}
    assert posted["spec"]["name"] == "x" and posted["spec"]["n"] == 100

    mine = {"mode": "components", "sigma_speed": 4.0}
    await harness.call_json(
        "openrocket_dispersion", {"spec": {**spec, "wind": {"uncertainty": mine}}, "winds_job_id": WINDS_JOB}
    )
    assert posted["spec"]["wind"] == {"sources": [profile], "uncertainty": mine}, "the spec's error size wins"

    both = await harness.call(
        "openrocket_dispersion", {"spec": {**spec, "wind": {"sources": [profile]}}, "winds_job_id": WINDS_JOB}
    )
    assert both["isError"] and "not both" in both["content"][0]["text"]


async def test_forecast_and_outlook_winds_fill_a_sampled_dispersion(harness, monkeypatch):
    _quick(harness, monkeypatch)
    members = [
        {
            "label": f"GEFS gep{k:02d}",
            "source": "NOAA GEFS",
            "heights_msl": [700.0, 9000.0],
            "u": [float(k), float(k)],
            "v": [0.0, 0.0],
            "weight": 1.0,
        }
        for k in range(3)
    ]
    unc = {"mode": "speed_dir", "sigma_speed": 1.0, "sigma_dir_deg": 10.0, "corr_length_m": 1500.0, "source": "floor"}
    winds = {"sources": members, "uncertainty": unc, "members": "sample", "tried": ["GEFS: 3 members"]}
    posted = {}

    def start(name):
        def handler(req):
            posted[name] = json.loads(req.content)
            return httpx.Response(200, json={"jobId": WINDS_JOB, "status": "queued"})

        return handler

    def start_disp(req):
        posted["spec"] = json.loads(req.content)
        return httpx.Response(200, json={"jobId": OR_JOB, "status": "queued"})

    _or_jobs(
        harness,
        {WINDS_JOB: {"kind": "winds", "status": "done"}, OR_JOB: {"kind": "dispersion", "status": "queued"}},
        {WINDS_JOB: winds},
    )
    harness.fake.on("openrocket", "POST", "/api/winds/forecast", start("forecast"))
    harness.fake.on("openrocket", "POST", "/api/winds/outlook", start("outlook"))
    harness.fake.on("openrocket", "POST", "/api/dispersion", start_disp)

    await harness.call_json("openrocket_forecast_winds", {"launch_time_utc": "2026-12-20T19:00:00Z"})
    assert posted["forecast"] == {"launch_time_utc": "2026-12-20T19:00:00Z", "top_agl": 5000.0}
    await harness.call_json("openrocket_outlook_winds", {"month": 5, "top_agl": 7000.0})
    assert posted["outlook"] == {"month": 5, "top_agl": 7000.0, "job": True}

    await harness.call_json("openrocket_dispersion", {"spec": {"name": "x"}, "winds_job_id": WINDS_JOB})
    assert posted["spec"]["wind"] == {"sources": members, "uncertainty": unc, "members": "sample"}
