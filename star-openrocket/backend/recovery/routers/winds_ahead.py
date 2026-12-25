"""Winds for a launch that has not happened yet.

POST /api/winds/forecast  -- the GEFS ensemble for a launch within its range
                             (~16 days; physics/winds/gefs.py). A job: 31
                             members of byte-ranged GRIB take a minute or two.
POST /api/winds/outlook   -- the month's real past days (physics/winds/
                             outlook.py), for a launch further out. Local
                             data, answered at once.

Both return what /api/winds/historical's job returns -- sources, an error
size, a `tried` list -- plus `members: "sample"`: each source is a whole
possible atmosphere and the dispersion flies one per sample.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend import jobs
from physics.dispersion.spec import WindUncertainty
from physics.site import FAR_ELEV_M

router = APIRouter(prefix="/api/winds", tags=["dispersion"])

#: Drawn around each GEFS member. GEFS is under-dispersive at short lead and
#: its 0.5 deg node sits 24 km from FAR on smoothed terrain (gefs.py), so the
#: members' own spread is a floor, not the whole error. Not measured.
GEFS_FLOOR = dict(
    mode="speed_dir", sigma_speed=1.0, sigma_dir_deg=10.0, corr_length_m=1500.0,
    source="default placeholder -- around each GEFS member: 1 m/s, 10 deg for what the "
           "ensemble under-spreads and the 24 km grid node; not measured")


class Ahead(BaseModel):
    model_config = ConfigDict(extra="forbid")
    top_agl: float = Field(default=5000.0, gt=0.0, le=14000.0,
                           description="Highest height the winds must cover, m AGL "
                           "(apogee plus margin)")


class ForecastRequest(Ahead):
    launch_time_utc: datetime


class OutlookRequest(Ahead):
    month: int = Field(ge=1, le=12)
    job: bool = Field(default=False, description="Answer as a job (like /forecast and "
                      "/historical), so a client that fills a dispersion from a winds job id "
                      "can use the outlook the same way.")


def _answer(sources, unc, tried, meta):
    return {"sources": [s.model_dump(mode="json") for s in sources],
            "uncertainty": unc.model_dump(mode="json"), "members": "sample",
            "tried": tried, "meta": meta}


@router.post("/outlook")
def outlook(req: OutlookRequest):
    from physics.winds.outlook import month_members
    try:
        src, unc, meta = month_members(req.month, req.top_agl + FAR_ELEV_M)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if req.job:
        done = _outlook_answer(req, src, unc, meta)
        return {"jobId": jobs.submit("winds", lambda progress: done), "status": "queued"}
    return _outlook_answer(req, src, unc, meta)


def _outlook_answer(req, src, unc, meta):
    tried = ["outlook: %d past days of month %d (%s), Edwards + China Lake daytime soundings "
             "(14-00Z) that reach %.0f m MSL; %d too shallow left out"
             % (meta["members"], req.month, "%s-%s" % (meta["years"][0], meta["years"][-1]),
                meta["top_msl"], meta["too_shallow"])]
    return _answer(src, unc, tried, meta)


@router.post("/forecast")
def forecast(req: ForecastRequest):
    when = req.launch_time_utc
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    if when < datetime.now(timezone.utc):
        raise HTTPException(status_code=422, detail="that launch time has passed: use "
                            "historical winds")

    def work(progress):
        from physics.winds.gefs import fetch_gefs
        progress("fetching the GEFS ensemble", 0, 1)
        src, meta = fetch_gefs(when, top_msl=req.top_agl + FAR_ELEV_M)
        progress("fetching the GEFS ensemble", 1, 1)
        tried = ["GEFS %s cycle, f%s: %d members%s; grid node %.2f, %.2f (%.0f km from the pad)"
                 % (meta["cycle"], "-".join("%03d" % h for h in meta["fhours"]),
                    len(meta["members_ok"]),
                    ", %d failed" % len(meta["members_failed"]) if meta["members_failed"] else "",
                    meta["grid_point"]["lat"], meta["grid_point"]["lon"],
                    meta["grid_point"]["distance_km"])]
        return _answer(src, WindUncertainty(**GEFS_FLOOR), tried,
                       {k: (str(v) if isinstance(v, datetime) else v) for k, v in meta.items()})

    return {"jobId": jobs.submit("winds", work), "status": "queued"}
