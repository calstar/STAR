"""Landing dispersion: POST /api/dispersion and /api/winds/historical.

Both are background jobs (backend/jobs.py) -- a dispersion is minutes of
work and a historical-wind fetch is a hundred megabytes of GRIB -- so a POST
returns a job id at once and the client polls GET /api/jobs/{id}.

docs/MONTE-CARLO-DISPERSION-PLAN.md, Phase 2.
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from backend import jobs
from physics.dispersion import DispersionSpec, run_dispersion
from physics.dispersion import export as X
from physics.dispersion.run import default_workers
from physics.site import FAR_ELEV_M

router = APIRouter(prefix="/api", tags=["dispersion"])

#: Points served in a result; the cloud past this adds bytes, not information.
MAX_POINTS = 4000


@router.post("/dispersion")
def start_dispersion(spec: DispersionSpec):
    """Validate the spec (a bad one is a 422 naming the field) and start it."""
    def work(progress):
        return run_dispersion(spec, workers=default_workers(), on_progress=progress,
                              mp_context="spawn")
    job_id = jobs.submit("dispersion", work, {"name": spec.name, "n": spec.n})
    return {"jobId": job_id, "status": "queued"}


@router.get("/jobs/{job_id}")
def job_status(job_id: str, points: int = Query(MAX_POINTS, ge=0, le=20000)):
    """Progress; once done, the result (a dispersion's JSON, or the winds)."""
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="unknown job")
    out = jobs.public(job)
    if job["status"] == "done":
        res = job["_result"]
        out["result"] = X.to_json(res, max_points=points) if job["kind"] == "dispersion" else res
    return out


def _done_dispersion(job_id):
    job = jobs.get(job_id)
    if job is None or job["kind"] != "dispersion":
        raise HTTPException(status_code=404, detail="unknown dispersion job")
    if job["status"] != "done":
        raise HTTPException(status_code=409, detail="job is %s" % job["status"])
    return job["_result"]


def _file(text, media, name):
    return Response(content=text, media_type=media,
                    headers={"Content-Disposition": 'attachment; filename="%s"' % name})


@router.get("/dispersion/{job_id}/dispersion.kml")
def export_kml(job_id: str):
    return _file(X.kml(_done_dispersion(job_id)), "application/vnd.google-earth.kml+xml",
                 "dispersion.kml")


@router.get("/dispersion/{job_id}/landing_points.csv")
def export_points(job_id: str):
    return _file(X.samples_csv(_done_dispersion(job_id)), "text/csv", "landing_points.csv")


@router.get("/dispersion/{job_id}/search_grid.csv")
def export_grid(job_id: str):
    return _file(X.grid_csv(_done_dispersion(job_id)), "text/csv", "search_grid.csv")


@router.get("/dispersion/{job_id}/report.md", response_class=PlainTextResponse)
def export_report(job_id: str):
    return X.report(_done_dispersion(job_id))


# -- Google My Maps and the printable map ----------------------------------------
#
# My Maps imports at most 2,000 features per layer; dispersion.kml carries every
# sample and grid cell, so these are the small version (search areas, most likely
# spot, pad). physics/dispersion/export.py builds them from the result JSON.

@router.get("/dispersion/{job_id}/google-my-maps.kml")
def export_mymaps_kml(job_id: str):
    return _file(X.mymaps_kml(_done_dispersion(job_id)),
                 "application/vnd.google-earth.kml+xml", "google-my-maps.kml")


@router.get("/dispersion/{job_id}/google-my-maps.kmz")
def export_mymaps_kmz(job_id: str):
    return _file(X.mymaps_kmz(_done_dispersion(job_id)), "application/vnd.google-earth.kmz",
                 "google-my-maps.kmz")


@router.get("/dispersion/{job_id}/google-my-maps-areas.csv")
def export_mymaps_csv(job_id: str):
    return _file(X.mymaps_areas_csv(_done_dispersion(job_id)), "text/csv",
                 "google-my-maps-areas.csv")


@router.get("/dispersion/{job_id}/map.png")
def export_map_png(job_id: str):
    """The landings over the bundled FAR imagery (physics/dispersion/mapfig.py).
    matplotlib comes with rocketpy on the server image; without it, a 501."""
    res = _done_dispersion(job_id)
    try:
        import matplotlib  # noqa: F401
        from PIL import Image  # noqa: F401
    except ImportError:
        raise HTTPException(status_code=501, detail="map.png needs matplotlib and Pillow on "
                            "the server (pip install -r requirements-flight.txt)")
    from physics.dispersion.mapfig import render
    return Response(content=render(res), media_type="image/png",
                    headers={"Content-Disposition": 'attachment; filename="dispersion-map.png"'})


class HistoricalWindRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    launch_time_utc: Optional[datetime] = None
    top_agl: float = Field(default=5000.0, gt=0.0, le=30000.0,
                           description="Highest height the profile must cover, m AGL")
    sources: List[str] = Field(default_factory=lambda: ["auto"])
    surface_station: Optional[str] = "MHV"
    igra_window_h: float = Field(default=6.0, ge=0.0, le=48.0)


@router.post("/winds/historical")
def historical_winds(req: HistoricalWindRequest):
    """Resolve a launch time to wind sources + an error size (a job)."""
    from physics.winds.resolve import KNOWN, resolve
    bad = [s for s in req.sources if s not in KNOWN]
    if bad:
        raise HTTPException(status_code=422, detail="unknown sources %s" % bad)
    if req.launch_time_utc is None and any(s != "climatology" for s in req.sources):
        raise HTTPException(status_code=422, detail="a launch time is needed for "
                            "anything but climatology")

    def work(progress):
        progress("fetching winds", 0, 1)
        srcs, unc, tried = resolve(req.launch_time_utc, req.top_agl + FAR_ELEV_M,
                                   req.sources, req.surface_station, req.igra_window_h)
        progress("fetching winds", 1, 1)
        return {"sources": [s.model_dump(mode="json") for s in srcs],
                "uncertainty": unc.model_dump(mode="json"), "tried": tried}

    return {"jobId": jobs.submit("winds", work), "status": "queued"}
