"""Winds for a launch ahead: /api/winds/outlook and /api/winds/forecast give
sampled members a dispersion spec accepts and flies one per sample."""

from __future__ import annotations

import json
import pathlib
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

pytest.importorskip("httpx", reason="fastapi TestClient needs httpx")

from fastapi.testclient import TestClient  # noqa: E402

from backend.main import app  # noqa: E402
from physics.dispersion import DispersionSpec, run_dispersion  # noqa: E402
from physics.dispersion.spec import WindSource  # noqa: E402

UI_SPEC = pathlib.Path(__file__).parent / "fixtures" / "dispersion_spec_from_ui.json"


def wait(client, job_id, timeout=60.0):
    import time
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = client.get("/api/jobs/%s?points=10" % job_id).json()
        if j["status"] in ("done", "error"):
            return j
        time.sleep(0.1)
    raise AssertionError("job did not finish")


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def fly(wind, n=60):
    s = json.loads(UI_SPEC.read_text())
    s["wind"] = {"sources": wind["sources"], "uncertainty": wind["uncertainty"],
                 "members": wind["members"]}
    s["n"], s["sensitivity"] = n, False
    return run_dispersion(DispersionSpec.model_validate(s))


def test_outlook_members_fly_one_per_sample(client):
    r = client.post("/api/winds/outlook", json={"month": 5, "top_agl": 4000})
    assert r.status_code == 200
    w = r.json()
    assert w["members"] == "sample" and len(w["sources"]) > 50
    res = fly(w)
    assert res.n_ok == 60
    assert len(np.unique(res.inputs["wind.member"])) > 20


def test_outlook_refuses_a_bad_month(client):
    assert client.post("/api/winds/outlook", json={"month": 0}).status_code == 422


def test_forecast_refuses_the_past(client):
    r = client.post("/api/winds/forecast", json={"launch_time_utc": "2020-01-01T00:00:00Z"})
    assert r.status_code == 422


def test_forecast_job_returns_members(client, monkeypatch):
    from physics.winds import gefs
    when = datetime.now(timezone.utc) + timedelta(days=3)

    def fake(valid, top_msl, **kw):
        src = [WindSource(label="GEFS gep%02d" % k, source="test", time_utc=valid,
                          heights_msl=[630.0, 12000.0], u=[k * 0.5, k * 0.5], v=[0.0, 0.0])
               for k in range(5)]
        return src, {"cycle": valid.replace(hour=0), "fhours": [72, 75],
                     "members_ok": [s.label for s in src], "members_failed": {},
                     "grid_point": {"lat": 35.5, "lon": 242.0, "distance_km": 23.9}}

    monkeypatch.setattr(gefs, "fetch_gefs", fake)
    r = client.post("/api/winds/forecast", json={"launch_time_utc": when.isoformat(),
                                                 "top_agl": 4000})
    j = wait(client, r.json()["jobId"])
    assert j["status"] == "done", j
    w = j["result"]
    assert w["members"] == "sample" and len(w["sources"]) == 5
    assert "GEFS" in w["tried"][0] and w["uncertainty"]["source"].startswith("default placeholder")
    assert fly(w, n=20).n_ok == 20


def test_the_pages_rigged_sampled_spec_validates_and_flies():
    # Written by frontend/src/recovery/lib/dispersion.test.ts: two canopies on
    # one line, sampled outlook members, "main alone" as the single case.
    path = pathlib.Path(__file__).parent / "fixtures" / "dispersion_spec_from_ui_rigged.json"
    spec = DispersionSpec.model_validate_json(path.read_text())
    assert spec.wind.members == "sample"
    assert [p.line_position_m for p in spec.parachutes] == [0.0, 12.2]
    assert [s.keep for s in spec.scenarios if s.kind == "single"] == ["main"]
    r = run_dispersion(spec)
    assert r.n_ok == spec.n
    assert "wake.coef" in r.inputs and "wind.member" in r.inputs
