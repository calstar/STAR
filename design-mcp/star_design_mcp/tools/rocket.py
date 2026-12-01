"""star-openrocket's OpenRocket tab, for an agent: build a rocket out of components,
test it as the tab does, and save it as one of your designs.

The tab is openrocket-web's workbench (OpenRocket 24.12's design view on a Python
port of its physics), served by star-openrocket at ``/api/ork``. A rocket is its
*document*: a component tree named exactly as the ``.ork`` file names things, plus
the motor configurations (openrocket-web/docs/SCHEMA.md). These tools hand the
agent the same starting points a person has (OpenRocket's examples, a component's
defaults, the materials and motors), the same test (the tab's analysis: CG, CP,
stability, drag, per motor configuration, and the side view), and one write:
``openrocket_save_rocket``, which puts the rocket in a star-openrocket design
(``config.openrocket``) so it opens on the OpenRocket tab in your browser.

And a flight: ``openrocket_fly_rocket`` flies the rocket as drawn (RocketPy's 6-DOF
ascent on the tab's own mass, inertia, surfaces and drag; star-openrocket's
``/api/ork-flight``) and brings it down under its parachutes with the recovery
descent the CAD side uses.
"""

from __future__ import annotations

import io
from typing import Any, Literal
from urllib.parse import urlencode

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Polygon  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from mcp.server.mcpserver.utilities.types import Image  # noqa: E402

from ..data import compact  # noqa: E402
from ..files import safe_filename  # noqa: E402
from ..tables import from_records  # noqa: E402
from . import COMPUTE, READ, WRITE, Ctx  # noqa: E402
from .openrocket import FLIGHT_UNITS, _recovery  # noqa: E402

ORK = "/api/ork"
DOCS = "/api/documents"

ComponentType = Literal[
    "stage",
    "parallelstage",
    "podset",
    "nosecone",
    "bodytube",
    "transition",
    "trapezoidfinset",
    "ellipticalfinset",
    "freeformfinset",
    "tubefinset",
    "launchlug",
    "railbutton",
    "innertube",
    "tubecoupler",
    "centeringring",
    "bulkhead",
    "engineblock",
    "masscomponent",
    "shockcord",
    "parachute",
    "streamer",
]

FIGURE_COLOURS = {
    "body": ("#d9d9d9", "#333333"),
    "fin": ("#c8d6e5", "#333333"),
    "internal": ("none", "#888888"),
    "recovery": ("#f6d7a7", "#a0522d"),
    "motor": ("#e8a0a0", "#8b0000"),
}


def is_rocket(document: Any) -> bool:
    """Shaped like openrocket-web's document: a rocket and its motor configurations."""
    return (
        isinstance(document, dict)
        and isinstance(document.get("rocket"), dict)
        and isinstance(document.get("motorConfigs"), list)
    )


def _need_rocket(document: Any) -> dict[str, Any]:
    if not is_rocket(document):
        raise ToolError(
            "Not a rocket document: it needs `rocket` (the component tree) and `motorConfigs` "
            "(start from openrocket_rocket_example or openrocket_get_rocket)."
        )
    return document


def _config_label(cfg: dict[str, Any]) -> str:
    if cfg.get("name"):
        return str(cfg["name"])
    motors = [m.get("designation", "?") for m in (cfg.get("motors") or {}).values() if isinstance(m, dict)]
    return " + ".join(motors) or "no motors"


def summarize(analysis: dict[str, Any]) -> dict[str, Any]:
    """The analysis as the tab's numbers: everything but the figure and the per-param resolutions."""
    out = {
        k: analysis.get(k)
        for k in ("length", "maxDiameter", "cg", "cgEmpty", "cp", "stability", "cd", "reference", "warnings")
        if k in analysis
    }
    comps = analysis.get("components") or []
    out["components"] = [
        {k: c.get(k) for k in ("name", "type", "x", "length", "mass", "cgx", "cpx", "cna", "cd") if k in c}
        for c in comps
    ]
    if analysis.get("motors"):
        out["motors"] = compact(analysis["motors"], max_list=12)
    return out


def side_view(analysis: dict[str, Any], title: str) -> bytes:
    """The side view the tab draws (the analysis' own figure), with CG and CP marked."""
    fig_data = analysis.get("figure") or {}
    shapes = fig_data.get("shapes") or []
    fig, ax = plt.subplots(figsize=(11, 3.2), dpi=100)
    for s in shapes:
        pts = s.get("points") or []
        if len(pts) < 2:
            continue
        face, edge = FIGURE_COLOURS.get(s.get("kind"), ("none", "#333333"))
        ax.add_patch(
            Polygon(
                pts,
                closed=bool(s.get("closed", True)),
                facecolor=face,
                edgecolor=edge,
                linewidth=0.8,
                linestyle="--" if s.get("kind") == "internal" else "-",
            )
        )
    cg = (analysis.get("cg") or {}).get("x")
    cp = (analysis.get("cp") or {}).get("x")
    if cg is not None:
        ax.plot([cg], [0], marker="o", markersize=11, markerfacecolor="white", markeredgecolor="#1f4e9c", mew=2)
        ax.plot([cg], [0], marker="+", markersize=11, color="#1f4e9c", mew=2, label=f"CG {cg:.3f} m")
    if cp is not None:
        ax.plot([cp], [0], marker="o", markersize=9, color="#c0392b", label=f"CP {cp:.3f} m")
    b = fig_data.get("bounds") or {}
    if b:
        pad = 0.04 * max(b.get("xmax", 1) - b.get("xmin", 0), 1e-6)
        ax.set_xlim(b.get("xmin", 0) - pad, b.get("xmax", 1) + pad)
        ax.set_ylim(b.get("ymin", -0.1) - pad, b.get("ymax", 0.1) + pad)
    ax.set_aspect("equal", adjustable="datalim")
    ax.set_xlabel("x from the nose tip [m]")
    stab = analysis.get("stability") or {}
    if stab.get("calibers") is not None:
        title = f"{title}: stability {stab['calibers']:.2f} cal ({stab.get('percent', 0):.1f} %)"
    ax.set_title(title)
    if cg is not None or cp is not None:
        ax.legend(loc="upper right", fontsize=8)
    ax.grid(alpha=0.25)
    buf = io.BytesIO()
    fig.tight_layout()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


async def analyze_all(
    ctx: Ctx, document: dict[str, Any], mach: float, aoa_deg: float
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """The selected configuration's analysis (full), and every configuration's headline numbers."""

    async def one(config_id: str | None) -> dict[str, Any]:
        cond = {"mach": mach, "aoaDeg": aoa_deg, "rollRate": 0.0, "theta": 0.0, "configId": config_id}
        return await ctx.apps.post_json("openrocket", f"{ORK}/analyze", {"document": document, "conditions": cond})

    selected = document.get("selectedConfig")
    main = await one(selected)
    rows = []
    for cfg in document.get("motorConfigs") or []:
        cid = cfg.get("id")
        a = main if cid == selected else await one(cid)
        rows.append(
            {
                "configId": cid,
                "label": _config_label(cfg),
                "selected": cid == selected,
                "stabilityCal": (a.get("stability") or {}).get("calibers"),
                "stabilityPercent": (a.get("stability") or {}).get("percent"),
                "cgX": (a.get("cg") or {}).get("x"),
                "cpX": (a.get("cp") or {}).get("x"),
                "launchMass": (a.get("cg") or {}).get("mass"),
                "warnings": a.get("warnings") or [],
            }
        )
    return main, rows, summarize(main)


async def _design_rocket(ctx: Ctx, design_id: str, owner: str | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """A design's working copy (its whole config) and the rocket in it."""
    data = await ctx.apps.get_json("openrocket", f"{DOCS}/{design_id}/load", owner=owner)
    config = (data or {}).get("config") or {}
    rocket = config.get("openrocket")
    if not is_rocket(rocket):
        raise ToolError(
            f"Design {design_id!r} has no OpenRocket-tab rocket yet. Start one with openrocket_rocket_example "
            "and save it with openrocket_save_rocket(design_id=...)."
        )
    return config, rocket


def open_link(ctx: Ctx, design_id: str, owner: str | None, mine: bool) -> str | None:
    base = ctx.settings.openrocket_public_url
    if not base:
        return None
    q = {"design": design_id, **({} if mine or not owner else {"owner": owner}), "tab": "openrocket"}
    return f"{base}/?{urlencode(q)}"


def register(server, ctx: Ctx) -> None:
    @server.tool(annotations=READ, structured_output=False)
    async def openrocket_rocket_examples() -> Any:
        """OpenRocket's example rockets, by name: starting points for openrocket_rocket_example."""
        rows = await ctx.apps.get_json("openrocket", f"{ORK}/examples")
        return {"examples": [r.get("name") for r in rows if isinstance(r, dict)]}

    @server.tool(annotations=READ, structured_output=False)
    async def openrocket_rocket_example(name: str = "A simple model rocket") -> Any:
        """One of OpenRocket's examples as a rocket document (component tree + motor configurations), to
        change and test. The document's shape is openrocket-web/docs/SCHEMA.md: each component has `type`,
        `name`, `params` (named as in the .ork file, SI units, angles in rad) and `children`."""
        return await ctx.apps.get_json("openrocket", f"{ORK}/examples/{name}")

    @server.tool(annotations=READ, structured_output=False)
    async def openrocket_component_defaults(type: ComponentType) -> Any:
        """A fresh component of this type with OpenRocket's defaults (what the tab's Add buttons insert):
        give it a new unique `id`, change its params, and put it in the tree's `children`."""
        return await ctx.apps.get_json("openrocket", f"{ORK}/components/defaults/{type}")

    @server.tool(annotations=READ, structured_output=False)
    async def openrocket_rocket_materials() -> Any:
        """The materials the tab offers: bulk (kg/m³), surface (kg/m²) and line (kg/m), by name and density.
        A component's `material` param is {"type", "density", "name"}."""
        return await ctx.apps.get_json("openrocket", f"{ORK}/materials")

    @server.tool(annotations=READ, structured_output=False)
    async def openrocket_rocket_motors(query: str = "", diameter_mm: float | None = None) -> Any:
        """Motors the tab can fly (OpenRocket's motor database): designation, manufacturer, digest, diameter
        and length (m), total impulse, burn time. A motor goes in a configuration as
        motorConfigs[].motors[<motor mount component id>] = {"designation", "manufacturer", "digest",
        "delay"} and the mount needs a `motormount` param."""
        rows = await ctx.apps.get_json(
            "openrocket",
            f"{ORK}/motors/search",
            q=query or None,
            diameter=None if diameter_mm is None else diameter_mm / 1000.0,
        )
        return {"motors": compact(rows, max_list=40)}

    @server.tool(annotations=COMPUTE, structured_output=False)
    async def openrocket_analyze_rocket(
        document: dict[str, Any] | None = None,
        design_id: str | None = None,
        owner: str | None = None,
        mach: float = 0.3,
        aoa_deg: float = 0.0,
        picture: bool = True,
    ) -> Any:
        """Test a rocket as the OpenRocket tab does (its own analysis, Mach 0.3 and AoA 0 by default): length,
        diameter, launch and empty CG and mass, CP and CNα, the stability margin in calibers and % of length,
        drag (Cd), each component's numbers, warnings, and every motor configuration's stability, CG, CP and
        launch mass; with `picture`, the side view with CG and CP marked. Pass a `document`, or a saved
        design's `design_id` (and `owner` for one shared with you). OpenRocket's own rule of thumb is 1-2
        calibers stable; below 1 it may go unstable, much above 2 it weathercocks."""
        if document is None:
            if not design_id:
                raise ToolError("Pass a rocket `document`, or the `design_id` of a design that has one.")
            _, document = await _design_rocket(ctx, design_id, owner)
        _need_rocket(document)
        main, configs, summary = await analyze_all(ctx, document, mach, aoa_deg)
        result = {"rocket": document["rocket"].get("name"), "configurations": configs, "selected": summary}
        if not picture:
            return result
        png = side_view(main, str(document["rocket"].get("name") or "Rocket"))
        return [Image(data=png, format="png"), result]

    @server.tool(annotations=COMPUTE, structured_output=False)
    async def openrocket_fly_rocket(
        document: dict[str, Any] | None = None,
        design_id: str | None = None,
        owner: str | None = None,
        config_id: str | None = None,
        rail_length: float = 1.0,
        inclination: float = 85.0,
        heading: float = 0.0,
        wind: dict[str, Any] | None = None,
        recovery: Literal["nominal", "all", "none"] = "nominal",
    ) -> Any:
        """Fly a rocket as drawn, launch to landing: RocketPy's 6-DOF ascent on the tab's own mass, inertia,
        surfaces (nose, transitions, each fin set's real planform) and Barrowman drag, then the descent under
        its parachutes and streamers. Returns apogee, max speed/Mach/acceleration/q, rail exit speed, the
        stability margin through the flight (RocketPy's, and the tab's CP against the moving CG), drift, and
        a table_id for the time series; with `recovery`, the landing: "nominal" (flight time, landing speed,
        peak opening load) or "all" (every failure case at both airframe drag bounds).

        Pass a `document` or a saved `design_id` (+ `owner` for one shared with you); `config_id` picks a
        motor configuration (default: the selected one). Launched from FAR (the team's site), `inclination`
        degrees above horizontal (90 = vertical), `heading` from north; `wind` is the descent's wind input,
        e.g. {"kind": "constant", "speed": 5, "direction": 270} (blowing from the west). The result's `approximations` and
        `descent.notes` say what was assumed. Refused, with the reason: tube fins, pods, staging or an
        air-start, a configuration with no motor. Runs as a job (a few seconds)."""
        if document is None:
            if not design_id:
                raise ToolError("Pass a rocket `document`, or the `design_id` of a design that has one.")
            _, document = await _design_rocket(ctx, design_id, owner)
        _need_rocket(document)
        body = {
            "document": document,
            "configId": config_id,
            "railLength": rail_length,
            "inclination": inclination,
            "heading": heading,
            "wind": wind,
            "descent": recovery != "none",
        }
        name = str(document["rocket"].get("name") or "rocket")

        async def work() -> dict[str, Any]:
            out = await ctx.apps.post_json("openrocket", "/api/ork-flight", body)
            samples = out.pop("samples", None) or []
            out.pop("fft", None)
            rocket = out.get("rocket") or {}
            rocket.pop("drag", None)
            descent = out.pop("descent", None)
            result: dict[str, Any] = {"rocket": name, "units": "SI; see table signals", "ascent": compact(out)}
            if samples:
                key = design_id or name
                result["table"] = ctx.tables.save(
                    ctx.tables.table_id("openrocket-ork-flight", key, body),
                    from_records(samples, FLIGHT_UNITS),
                    source={"app": "openrocket", "kind": "ork-flight", "label": f"6-DOF ascent, {name}"},
                    filename=f"flight-{safe_filename(name)}.parquet",
                )
            if descent is not None:
                result["descent"] = descent
                if recovery == "all" and descent.get("config"):
                    result["descent"]["all_cases"] = await _recovery(ctx, descent["config"], "both")
            return result

        return await ctx.jobs.run(f"openrocket fly {name}", work)

    @server.tool(annotations=COMPUTE, structured_output=False)
    async def openrocket_export_rocket(
        document: dict[str, Any] | None = None, design_id: str | None = None, owner: str | None = None
    ) -> dict[str, Any]:
        """The rocket as an .ork file (a link), for desktop OpenRocket: the tab's File > Save."""
        if document is None:
            if not design_id:
                raise ToolError("Pass a rocket `document`, or the `design_id` of a design that has one.")
            _, document = await _design_rocket(ctx, design_id, owner)
        _need_rocket(document)
        r = await ctx.apps.request("openrocket", "POST", f"{ORK}/ork/export", json=document)
        name = safe_filename(f"{document['rocket'].get('name') or 'rocket'}.ork")
        stored = ctx.files.put_bytes(r.content, name, "application/octet-stream")
        return {"ork": ctx.link(stored), "bytes": len(r.content)}

    @server.tool(annotations=READ, structured_output=False)
    async def openrocket_get_rocket(design_id: str, owner: str | None = None) -> Any:
        """The OpenRocket-tab rocket saved in a star-openrocket design (list_designs(app="openrocket") lists
        them), as a document to change, test and save back."""
        _, rocket = await _design_rocket(ctx, design_id, owner)
        return rocket

    @server.tool(annotations=WRITE, structured_output=False)
    async def openrocket_save_rocket(
        document: dict[str, Any],
        name: str | None = None,
        design_id: str | None = None,
        owner: str | None = None,
    ) -> Any:
        """Save a rocket as a star-openrocket design you can open: it appears in your design list and opens on
        the OpenRocket tab (the result's `open` link goes straight there). Without `design_id` it is a new
        design of yours, named `name`. With `design_id` (and `owner` for one shared with you to edit) the
        rocket replaces that design's OpenRocket-tab rocket; its CAD and recovery settings are kept, and the
        change is a new entry in the design's history.

        The rocket is analysed first and not saved if the analysis fails. An existing design is refused while
        it is checked out: by someone else, or by you in a browser (your open tab would save over the change
        with its own copy). Release it there, or save as a new design. The design is left free, not checked
        out, so you can Take it in the browser."""
        _need_rocket(document)
        if design_id is None and not (name or "").strip():
            raise ToolError("A new design needs a `name`.")
        main, configs, summary = await analyze_all(ctx, document, 0.3, 0.0)

        if design_id is None:
            meta = await ctx.apps.post_json(
                "openrocket", DOCS, {"name": name.strip(), "config": {"version": 1, "openrocket": document}}
            )
            design_id, owner, mine = meta["id"], meta.get("owner"), bool(meta.get("mine", True))
            # Created checked out to the creator; free it, so the browser takes it like any other design.
            await ctx.apps.request("openrocket", "DELETE", f"{DOCS}/{design_id}/checkout")
            created = True
        else:
            lock = await ctx.apps.get_json("openrocket", f"{DOCS}/{design_id}/checkout", owner=owner)
            if lock.get("lockedBy"):
                who = "you, in a browser" if lock.get("lockedByMe") else (lock.get("lockedByName") or lock["lockedBy"])
                raise ToolError(
                    f"Design {design_id!r} is checked out by {who}; nothing was saved. Release it there, or save "
                    "the rocket as a new design (leave out design_id, give a name)."
                )
            config = (await ctx.apps.get_json("openrocket", f"{DOCS}/{design_id}/load", owner=owner) or {}).get(
                "config"
            ) or {}
            await ctx.apps.post_json("openrocket", f"{DOCS}/{design_id}/checkout", {}, owner=owner)
            try:
                body = {"config": {**config, "version": 1, "openrocket": document}}
                await ctx.apps.post_json("openrocket", f"{DOCS}/{design_id}/autosave", body, owner=owner)
                # A microversion now, so the change is in the design's history under its own entry.
                await ctx.apps.post_json("openrocket", f"{DOCS}/{design_id}/flush", body, owner=owner)
            finally:
                await ctx.apps.request("openrocket", "DELETE", f"{DOCS}/{design_id}/checkout", params={"owner": owner})
            mine = owner is None
            created = False

        out: dict[str, Any] = {
            "saved": "new design" if created else "rocket replaced",
            "design_id": design_id,
            "owner": owner,
            "configurations": configs,
            "selected": {k: summary.get(k) for k in ("length", "maxDiameter", "cg", "cp", "stability", "warnings")},
        }
        link = open_link(ctx, design_id, owner, mine)
        if link:
            out["open"] = link
        else:
            out["note"] = (
                "Open star-openrocket, pick this design in the design bar, then the OpenRocket tab "
                "(OPENROCKET_PUBLIC_URL is not set here, so there is no direct link)."
            )
        return out
