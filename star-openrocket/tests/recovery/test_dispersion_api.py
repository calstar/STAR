"""The dispersion API: a job that starts at once, finishes, and serves its files.

`fixtures/dispersion_spec_from_ui.json` is written by the frontend's spec
builder (frontend/src/recovery/lib/dispersion.test.ts). Validating and running
it here is what ties the Dispersion tab to the backend: a key the UI sends that
the schema forbids, or a Dist missing its `value`, fails this test.
"""

from __future__ import annotations

import json
import pathlib
import time

import pytest

pytest.importorskip("httpx", reason="fastapi TestClient needs httpx")

from fastapi.testclient import TestClient  # noqa: E402

from backend.main import app  # noqa: E402
from physics.dispersion import DispersionSpec  # noqa: E402

UI_SPEC = pathlib.Path(__file__).parent / "fixtures" / "dispersion_spec_from_ui.json"


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def wait(client, job_id, timeout=120.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = client.get("/api/jobs/%s?points=100" % job_id)
        assert r.status_code == 200
        j = r.json()
        if j["status"] in ("done", "error"):
            return j
        time.sleep(0.2)
    raise AssertionError("job did not finish")


def test_the_ui_spec_is_a_valid_spec():
    spec = DispersionSpec.model_validate(json.loads(UI_SPEC.read_text()))
    assert spec.rail.heading.dist == "fixed"
    assert all(p.CdS is not None for p in spec.parachutes)


def test_ui_spec_runs_and_serves_its_files(client):
    body = json.loads(UI_SPEC.read_text())
    body["n"] = 40
    r = client.post("/api/dispersion", json=body)
    assert r.status_code == 200, r.text
    jid = r.json()["jobId"]
    j = wait(client, jid)
    assert j["status"] == "done", j.get("error")
    res = j["result"]
    assert res["n_ok"] == 40
    assert len(res["samples"]["x"]) <= 100            # thinned to `points`
    assert {lv["p"] for lv in res["stats"]["hdr"]["levels"]} == {0.5, 0.8, 0.95}
    for name, kind in (("dispersion.kml", "kml"), ("landing_points.csv", "csv"),
                       ("search_grid.csv", "csv"), ("report.md", "md")):
        f = client.get("/api/dispersion/%s/%s" % (jid, name))
        assert f.status_code == 200, name
        assert f.text
    assert client.get("/api/dispersion/%s/landing_points.csv" % jid).text.count("\n") == 41


def test_bad_specs_and_unknown_jobs_are_refused(client):
    body = json.loads(UI_SPEC.read_text())
    del body["vehicle"]["mass"]["source"]
    assert client.post("/api/dispersion", json=body).status_code == 422
    body = json.loads(UI_SPEC.read_text())
    body["n"] = 10 ** 6
    assert client.post("/api/dispersion", json=body).status_code == 422
    assert client.get("/api/jobs/nope").status_code == 404
    assert client.get("/api/dispersion/nope/report.md").status_code == 404


def test_historical_winds_climatology_works_offline(client):
    r = client.post("/api/winds/historical", json={
        "launch_time_utc": "2024-03-01T18:30:00Z", "top_agl": 4000, "sources": ["climatology"]})
    assert r.status_code == 200, r.text
    j = wait(client, r.json()["jobId"])
    assert j["status"] == "done", j.get("error")
    assert j["result"]["sources"] and j["result"]["uncertainty"]["mode"] == "components"
    assert client.post("/api/winds/historical", json={"sources": ["hrrr"]}).status_code == 422
