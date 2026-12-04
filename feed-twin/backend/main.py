"""The feed-twin API.

Import a drawing. Import an engine. Assemble them into a model. Run it.

Those are four verbs and four groups of routes, and the shape is deliberate: an
imported artifact is addressed by the hash of its own bytes, an assembly is
reproducible from those hashes, and a run says which assembly produced it. A
result a year old can still name exactly what it was run on.

Run with::

    cd feed-twin
    uvicorn backend.main:app --reload --port 8003
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import logging
import math
import os
import re
import json
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator, Mapping, Sequence, cast

from fastapi import Body, Depends, FastAPI, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse

import feedtwin
from feedtwin.pid import INLINE_TYPES, INSTRUMENT_TYPES, SOURCE_TYPES
from feedtwin.pid.document import Diagram, PidNode, read_diagram
from feedtwin.pid.network import SINK_TYPES, propellant_side

from backend.assembly import (
    AssemblyError,
    Model,
    assemble,
    card_summary,
    card_version,
    diagram_summary,
    engine_from_bytes,
    engine_summary,
    load_diagram_artifact,
)
from feedtwin.engine import EngineDesign
from feedtwin.engine.balance import MixtureBalance, SideBalance
from feedtwin.engine.chamber import ChamberResult
from feedtwin.engine.importer import EngineImportError

from backend import bundle as stand_bundle
from backend import designtools
from backend.designtools import DesignTool, DesignToolError, tools
from backend.library import Artifact, Library, LibraryError
from backend.overrides import (
    OVERRIDE_SOURCES,
    Applied,
    SUPERSEDED_BY_SEGMENTS,
    OverrideError,
    OverrideStore,
    apply_overrides,
    fingerprint,
    unreadable,
)
from feedtwin.model.pressure import PressureReferenceError, drawn_unit
from feedtwin.model.param import Param
from feedtwin.model.units import UnknownUnit, dimension_of, registered_units
from backend.models import (
    BundleExportBody,
    BundleImportOut,
    DrawingElement,
    DrawingOut,
    DrawingParam,
    OverrideOut,
    ParamValue,
    Actuator,
    ArtifactOut,
    AssumptionOut,
    BalanceOut,
    Channel,
    EngineState,
    BurnOut,
    BurnsOut,
    BoardOut,
    ChannelOut,
    HookupBody,
    HookupOut,
    HookupRegulatorOut,
    HookupSymbolOut,
    HookupValveOut,
    KnobOut,
    LiveKnobOut,
    SolverOut,
    StateEvent,
    BurnTankOut,
    FreshnessOut,
    ImportResult,
    LegOut,
    ModelView,
    ReportOut,
    RunOut,
    SessionOut,
    StudyCaseOut,
    StudyOut,
    SourceDocument,
    StateMachineOut,
    SourceOut,
    TankOut,
)
from backend.live import Stand
from feedtwin.session.gauge import ATMOSPHERE, PSI, from_psig, psig, say
from backend.session import MAX_STEP, Sample as SessionSample, Session, Setup
from feedtwin.session.core import COLD_FLOW_S, DRY_MASS
from feedtwin.session.burn import (
    BurnPlan,
    find_probes,
    jump_to_t0,
    regulator_lockup,
    run_burn,
)
from stardesign import admins
from stardesign.userdata import slug_user
from feedtwin.pid.roles import ground_ids, vent_branches
from feedtwin.session.hookup import (
    CHARGE,
    DOME,
    Hookup,
    binding as hookup_binding,
    knob_starts,
    lost_connectors as hookup_lost,
    on_vehicle as hookup_on_vehicle,
    regulators as hookup_regulators,
    suggest as suggest_hookup,
    valves as hookup_valves,
)
from feedtwin.session.report import (
    FULL_FLOW_FRACTION,
    BurnReport,
    burns as find_burns,
    finite,
)
from backend.version import VALIDATION, code_version
from backend.tunables import TUNABLES, Tunable
from backend.tunables import SetupError, describe as describe_tunables, parse_setup
from backend.tunables import wire_setup
from backend.study import StudyCase, StudyRequest, StudyRunner
from backend.statemachine import available as sm_available, load_machine
from backend import daqbox
from feedtwin.session.statemachine import StateMachine, machine_from_dict
from feedtwin.session.core import builtin_rows
from backend import errors
from backend import runs as run_records
from backend import userdata
from backend.routers import stands, users


@contextlib.asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Seed the sample stand into a library with no drawing (a first run, or
    one emptied by hand), then warm the default stand off the request path
    (:func:`_warm`). A library emptied by hand keeps what was removed out
    (``Library.forget``); the first-run panel offers the sample instead."""
    if _FIRST_RUN or not library.list("diagram"):
        try:
            _seed_sample()
        except (OSError, LibraryError, ValueError):
            logging.getLogger("feed-twin.library").warning(
                "could not seed the sample stand", exc_info=True
            )
    threading.Thread(target=_warm, name="warm-stand", daemon=True).start()
    yield


def _own_session(request: Request) -> None:
    """A session is its opener's: any ``/api/session/{session_id}/...`` route
    refuses another caller. One with no record stays as it was (the route's 404)."""
    opened = _OPENED.get(request.path_params.get("session_id", ""))
    if opened is not None and opened.user != _who(request):
        raise HTTPException(status_code=403, detail="That stand is another user's.")


app = FastAPI(
    title="feed-twin API",
    version=feedtwin.__version__,
    lifespan=_lifespan,
    dependencies=[Depends(_own_session)],
)
# Every refusal is {"detail": "<one plain sentence>"}, validation lists and
# unexpected errors included (backend.errors).
errors.install(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5177",
        "http://127.0.0.1:5177",
        "https://feed-twin.starberkeley.org",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Stands: shared, checked-out, versioned documents in the store pid-designer
# keeps its diagrams in (lib/stardesign).
app.include_router(stands.router)
app.include_router(users.router)

library = Library()

#: Operator overrides and console visibility, beside the library so a deployment
#: that mounts the library keeps them too. See backend.overrides.
overrides = OverrideStore(library.root / "overrides.json")


def _override_keys(diagram_id: str) -> tuple[str, str]:
    """Where a drawing's overrides are read from, and where a change goes.

    Its lineage (:func:`_lineage`, or a pull of the same drawing's), as its
    hookup is, so a re-import -- a pull of the working copy, a release named
    "LE4 (3) (0.4)" -- keeps them and an unrelated drawing that shares the
    name does not get them. They were kept under the artifact's name (R006):
    a name's entry is read until the lineage has one, and a change starts
    the lineage's as a copy of it (:meth:`OverrideStore.adopt`). Raises
    LibraryError for an unknown id."""
    artifact = library.get(diagram_id)
    lineages = _lineages(artifact)
    held = next((k for k in lineages if overrides.has(k)), None)
    if held is not None:
        return held, held
    if overrides.has(artifact.name):
        return artifact.name, lineages[0]
    return lineages[0], lineages[0]


def _drawing_key(diagram_id: str) -> str:
    """What this drawing's overrides are read from (:func:`_override_keys`)."""
    return _override_keys(diagram_id)[0]


def _change_key(diagram_id: str) -> str:
    """What a change to this drawing's overrides is written under: its
    lineage, started from the name's entry if that is what it read."""
    read, write = _override_keys(diagram_id)
    if read != write:
        overrides.adopt(write, read)
    return write


def _overrides_for(diagram_id: str) -> dict[str, Any]:
    return overrides.entry(_drawing_key(diagram_id))


def _cart(diagram: Diagram) -> frozenset[str]:
    """The cart, as the console starts it hidden: the drawing's ground support
    (feedtwin.pid.roles) less its vent lines, which are plugged into the
    rocket until launch and watched with it (the team, 2026-10-10) -- their
    valves, not a hand valve on one, which a person turns at the cart."""
    types = {n.id: n.type for n in diagram.nodes}
    vents = {i for i in vent_branches(diagram) if types.get(i) != "MAN"}
    return frozenset(ground_ids(diagram)) - frozenset(vents)


@functools.lru_cache(maxsize=64)
def _ground_of(diagram_id: str) -> frozenset[str]:
    """:func:`_cart` of a drawing in the library. Artifacts are
    content-addressed, so an id's answer never changes."""
    try:
        return _cart(load_diagram_artifact(library, diagram_id))
    except (LibraryError, AssemblyError, ValueError):
        return frozenset()


def _console_hidden(diagram_id: str) -> set[str]:
    """What the console leaves off for everyone: what the team hid, and the
    ground support it has not chosen to show."""
    try:
        entry = _overrides_for(diagram_id)
    except (LibraryError, OverrideError):
        return set()
    ground = _ground_of(diagram_id)
    return (set(entry["console_hidden"]) | ground) - set(entry["console_shown"])


def _console_order(diagram_id: str) -> dict[str, list[str]]:
    try:
        order = _overrides_for(diagram_id)["console_order"]
    except (LibraryError, OverrideError):
        return {}
    return {k: list(v) for k, v in order.items()}


def _who(request: Request) -> str:
    """Who is asking, the way every other route here names them."""
    return str(userdata.store.current_user(request))


#: Where a CEA table is looked for in a checkout: EngineDesign's committed
#: cache. Absent, the simplified engine has no combustion table, and the
#: report says so (backend.assembly.NO_CEA_TABLE).
CEA_SEARCH = [
    Path(__file__).resolve().parents[2] / "EngineDesign" / "output" / "cache",
]

#: Directories searched first (``os.pathsep``-separated). The image sets it
#: to the tables it carries (Dockerfile.api, /app/cea): there the checkout's
#: path resolves to /EngineDesign/output/cache, which nothing puts there, and
#: every engine without a card made 0 N, reported as a cold flow (R048).
CEA_DIR_ENV = "FEEDTWIN_CEA_DIR"


def _cea_dirs() -> list[Path]:
    """Where :func:`_cea_for` looks, in order."""
    configured = os.environ.get(CEA_DIR_ENV, "")
    return [*(Path(d) for d in configured.split(os.pathsep) if d), *CEA_SEARCH]


#: The stands shipped with the app, seeded into the library on first start so
#: there is something real on screen before anybody imports anything.
SEEDS = Path(__file__).parent / "diagrams"

FLUID_SETS: dict[str, dict[str, tuple[str, float]]] = {
    "hotfire": {},
    "cold-flow": {"oxygen": ("nitrogen", 80.0), "ethanol": ("water", 288.15)},
    "water-flow": {"oxygen": ("water", 288.15), "ethanol": ("water", 288.15)},
}


def _seed(revive: bool = False) -> None:
    """Put the shipped drawings in the library, once.

    Content-addressed, so this is idempotent -- restarting does not multiply
    them, and a shipped drawing that never changes keeps the same id forever.
    One somebody removed stays removed (``Library.forget``): every restart
    used to put them back with a new import time (D-78). ``revive`` puts them
    back anyway.
    """
    if not SEEDS.is_dir():
        return
    removed = set() if revive else library.forgotten()
    for path in sorted(SEEDS.glob("*.json")):
        data = path.read_bytes()
        try:
            payload = json.loads(data)
        except json.JSONDecodeError:
            continue
        source = f"shipped:{path.name}"
        if source in removed or f"sha256:{drawing_digest(payload)}" in removed:
            continue
        if revive:
            library.unforget(source, f"sha256:{drawing_digest(payload)}")
        current, _ = library.add(
            data,
            kind="diagram",
            name=path.stem.replace("_", " ").title(),
            source=source,
            suffix=".json",
            summary=diagram_summary(payload),
        )
        # A shipped drawing that changed on disk has a new id, and every
        # revision before it is still in the library under the same source.
        # Nothing wants those: a picker offering seven "Ethalox Stand"s, six
        # of them without the wall metal the current one carries, is how a
        # run ends up on a drawing nobody meant. Retire them.
        for stale in library.list("diagram"):
            if stale.source == current.source and stale.id != current.id:
                library.remove(stale.id)


# ------------------------------------------------------------------ sample
#
# The stand a first run opens on: the LE4 stand drawing, the team's ethalox
# engine and its EngineDesign card, bundled in backend/sample/ with a manifest
# that says where each came from. Seeded at startup into a library with no
# drawing, put back on request (POST /api/library/sample), and *featured*:
# whatever library holds the same drawing or engine -- under any name, as an
# upload or a pull -- offers it as the stand a new viewer opens on (D-08).

SAMPLE = Path(__file__).parent / "sample"


#: React Flow's view state on a node: what the canvas works out, or flips,
#: while somebody looks at a drawing, not what was drawn. pid-designer's
#: ``toStored`` (frontend/src/api/diagrams.ts) drops ``selected``, ``dragging``
#: and ``measured`` on every save and its Export JSON keeps them, so the one
#: drawing exported and pulled was two artifacts, and a save that changed no
#: symbol made a pulled stand "changed since pulled" (R004). ``hidden`` is
#: which page was on screen (pid-designer pages.ts), ``resizing`` is a drag
#: in progress, ``positionAbsolute`` React Flow 11's computed position, and
#: ``width``/``height`` a region box's size: none is anything the twin builds.
VIEW_STATE_NODE = frozenset(
    {
        "selected",
        "dragging",
        "measured",
        "resizing",
        "width",
        "height",
        "hidden",
        "positionAbsolute",
    }
)
#: The same on a line: ``toStored`` drops ``selected`` and ``reconnectable``.
VIEW_STATE_EDGE = frozenset({"selected", "reconnectable", "hidden"})


def _drawn(items: Any, view: frozenset[str]) -> list[Any]:
    """Nodes or edges without their view state."""
    if not isinstance(items, list):
        return []
    return [
        (
            {k: v for k, v in item.items() if k not in view}
            if isinstance(item, Mapping)
            else item
        )
        for item in items
    ]


def drawing_digest(payload: Mapping[str, Any]) -> str:
    """A drawing's identity, whatever its formatting: the sha256 of its nodes
    and edges (all a stand is built from) with sorted keys and no whitespace,
    less the canvas's view state (:data:`VIEW_STATE_NODE`). A pull
    re-serialises the drawing (``designtools._diagram_bytes``), so the same
    drawing pulled and uploaded used to be two artifacts (D-52)."""
    canonical = json.dumps(
        {
            "nodes": _drawn(payload.get("nodes"), VIEW_STATE_NODE),
            "edges": _drawn(payload.get("edges"), VIEW_STATE_EDGE),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@functools.lru_cache(maxsize=256)
def _digest_of(artifact_id: str, sha256: str) -> str:
    """:func:`drawing_digest` of a diagram in the library, or its sha256 for
    anything that is not a readable drawing. Keyed by the bytes' hash, so a
    cached answer never goes stale."""
    try:
        payload = json.loads(library.read(artifact_id).decode("utf-8"))
    except (LibraryError, UnicodeDecodeError, json.JSONDecodeError):
        return sha256
    return drawing_digest(payload) if isinstance(payload, Mapping) else sha256


def _fingerprint(card: bytes | None) -> str:
    """EngineDesign's fingerprint of the config a stored card was built
    from (``config_sha256``: the sha256 of the validated config, defaults
    filled in); "" without one."""
    if not card:
        return ""
    try:
        stored = json.loads(card.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return ""
    found = stored.get("config_sha256") if isinstance(stored, Mapping) else None
    return str(found) if isinstance(found, str) else ""


def _identity(artifact: Artifact) -> str:
    """What two artifacts must share to be the same thing: a drawing's
    :func:`drawing_digest`; an engine's config as EngineDesign fingerprints
    it, where it has a card, else its bytes.

    EngineDesign stores a design as its validated config, defaults written
    out, so the bundled YAML and the same engine pulled from EngineDesign
    are different bytes -- two "Ethalox 7200N Doublet"s, freshness and the
    featured mark on one -- although the cards built from them carry the
    same ``config_sha256`` (R008)."""
    if artifact.kind == "diagram":
        return _digest_of(artifact.id, artifact.sha256)
    try:
        card = library.attachment(artifact.id, "card")
    except LibraryError:
        card = None
    return _fingerprint(card) or artifact.sha256


def _same_engine(fingerprint: str) -> Artifact | None:
    """The engine already in the library that EngineDesign fingerprints as
    ``fingerprint`` (:func:`_identity`), if any."""
    if not fingerprint:
        return None
    return next(
        (a for a in library.list("engine") if _identity(a) == fingerprint), None
    )


def _same_drawing(payload: Mapping[str, Any]) -> Artifact | None:
    """The drawing already in the library that ``payload`` is, if any."""
    digest = drawing_digest(payload)
    return next((a for a in library.list("diagram") if _identity(a) == digest), None)


@functools.lru_cache(maxsize=1)
def _sample_entries() -> tuple[dict[str, Any], ...]:
    """The bundled sample's manifest entries, each with its bytes and identity."""
    try:
        manifest = json.loads((SAMPLE / "sample.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ()
    out = []
    for entry in manifest.get("artifacts", []):
        try:
            data = (SAMPLE / entry["file"]).read_bytes()
        except (OSError, KeyError):
            continue
        if entry.get("kind") == "diagram":
            identity = drawing_digest(json.loads(data))
        else:
            # As :func:`_identity` names an engine: its card's fingerprint.
            try:
                card = (
                    (SAMPLE / entry["card"]).read_bytes() if entry.get("card") else None
                )
            except OSError:
                card = None
            identity = _fingerprint(card) or hashlib.sha256(data).hexdigest()
        out.append({**entry, "data": data, "identity": identity})
    return tuple(out)


def _featured(artifact: Artifact) -> bool:
    """Whether this is the sample's drawing or engine, under whatever name."""
    return any(
        e["kind"] == artifact.kind and e["identity"] == _identity(artifact)
        for e in _sample_entries()
    )


def _seed_sample(revive: bool = False) -> list[Artifact]:
    """Put the sample stand in the library; the artifacts it is, in order.

    Idempotent. A drawing the library already holds under another name is
    left as it is (it is featured all the same); an engine without a card
    gets the sample's. One somebody removed is left out unless ``revive``."""
    removed = set() if revive else library.forgotten()
    out: list[Artifact] = []
    for entry in _sample_entries():
        kind, data = entry["kind"], entry["data"]
        source = f"sample:{entry['file']}"
        marks = (source, f"sha256:{entry['identity']}")
        if removed & set(marks):
            continue
        if revive:
            library.unforget(*marks)
        if kind == "diagram":
            payload = json.loads(data)
            artifact = (
                _same_drawing(payload)
                or library.add(
                    data,
                    kind="diagram",
                    name=entry["name"],
                    source=source,
                    suffix=".json",
                    summary=diagram_summary(payload),
                    notes=entry.get("provenance", ""),
                )[0]
            )
        else:
            try:
                summary = engine_summary(engine_from_bytes(data, name=entry["file"]))
            except (AssemblyError, EngineImportError):
                logging.getLogger("feed-twin.library").warning(
                    "the sample engine %s does not import", entry["file"]
                )
                continue
            # The same engine pulled from EngineDesign is the sample's, as a
            # drawing is (R008): left as it is, and featured all the same.
            same = _same_engine(entry["identity"])
            artifact = (
                same
                if same is not None and same.sha256 != hashlib.sha256(data).hexdigest()
                else library.add(
                    data,
                    kind="engine",
                    name=entry["name"],
                    source=source,
                    suffix=".yaml",
                    summary=summary,
                    notes=entry.get("provenance", ""),
                )[0]
            )
            card = entry.get("card")
            if card and library.attachment(artifact.id, "card") is None:
                library.attach(artifact.id, "card", (SAMPLE / card).read_bytes())
        out.append(artifact)
    return out


#: Whether the library held no drawing before anything was seeded into it:
#: a first run, which gets the sample stand at startup (:func:`_lifespan`).
_FIRST_RUN = not library.list("diagram")
_seed()


def _warm() -> None:
    """Build the stand a fresh browser opens first, so its first open is not
    the one that pays for the property tables, the engine and the assembly.

    The cockpit's own pick (frontend lib/standPick.ts): the featured drawing,
    else the first whose name says "stand", else the first; the featured
    engine, else the first. A first open in a new browser took 33 s once the
    API had restarted under it (D-79). Off the request path, and a failure
    here is only a cold first open."""
    started = time.monotonic()
    try:
        diagrams = library.list("diagram")
        engines = library.list("engine")
        diagram = (
            next((a for a in diagrams if _featured(a)), None)
            or next((a for a in diagrams if re.search("stand", a.name, re.I)), None)
            or (diagrams[0] if diagrams else None)
        )
        engine = next((a for a in engines if _featured(a)), None) or (
            engines[0] if engines else None
        )
        if diagram is None:
            return
        stand = _stand(diagram.id, engine.id if engine else "", "hotfire", "diablo")
        Session(stand.model, stand.machine, stand.binding, hookup=stand.hookup).step(
            1e-3
        )
        _log.info("warmed %s in %.1f s", diagram.name, time.monotonic() - started)
    except Exception:  # noqa: BLE001 - a cold first open, nothing worse
        _log.warning("could not warm the default stand", exc_info=True)


def _out(artifact: Artifact) -> ArtifactOut:
    computed = ("card", "featured", "problem", "aliases")
    fields = {
        k: getattr(artifact, k) for k in ArtifactOut.model_fields if k not in computed
    }
    return ArtifactOut(
        **fields,
        card=_card_info(artifact),
        featured=_featured(artifact),
        problem=_UNBUILDABLE.get(artifact.id, ""),
        aliases=_aliases(artifact.id),
    )


#: Why a drawing could not be built into a stand, by artifact id, from the
#: last time somebody tried: the Library badges it rather than letting the
#: next person find out the same way (D-47). Content-addressed, so the
#: reason holds for the artifact until the code changes (a restart).
_UNBUILDABLE: dict[str, str] = {}

#: The record kind an artifact's other names are kept under: the pulls that
#: turned out to be a drawing already in the library (D-52).
ALIASES = "aliases"


def _aliases(artifact_id: str) -> list[str]:
    """Where else this artifact came from: pulls of the same drawing."""
    found = library.record(ALIASES, artifact_id)
    sources = found.get("sources") if found else None
    return [str(s) for s in sources] if isinstance(sources, list) else []


def _compared(artifact: Artifact) -> tuple[str, str, str, str] | None:
    """The pull freshness compares this artifact with, and refresh pulls
    again (:func:`designtools.parse_source`); None if it was never pulled.

    The newest working-copy pull: its own source is its *first* pull, and
    the aliases are the later ones, newest first. Asked in the other order,
    a drawing first pulled as a release said "a release never changes"
    forever, after the working copy it was later pulled as had moved on
    (R011). Only when every pull was a release is the newest release it."""
    found = _compared_source(artifact)
    return found[1] if found is not None else None


def _compared_source(
    artifact: Artifact,
) -> tuple[str, tuple[str, str, str, str]] | None:
    """:func:`_compared`, with the provenance it was parsed from."""
    pulls = [
        (source, found)
        for source in [*_aliases(artifact.id), artifact.source]
        if (found := designtools.parse_source(source)) is not None
    ]
    return next((p for p in pulls if not p[1][3]), pulls[0] if pulls else None)


def _alias(artifact: Artifact, provenance: str, pulled: str = "") -> None:
    """Remember that ``provenance`` was this artifact too, and the sha256 of
    the bytes it gave (``pulled``): an engine EngineDesign pulled is the same
    engine in other bytes (R008), and freshness compares the next pull with
    those."""
    if provenance == artifact.source:
        return
    found = library.record(ALIASES, artifact.id) or {}
    known = _aliases(artifact.id)
    # The newest first: freshness asks the latest pull.
    sources = [provenance, *(s for s in known if s != provenance)][:20]
    shas = found.get("pulled")
    shas = {
        k: v
        for k, v in (shas if isinstance(shas, Mapping) else {}).items()
        if k in sources
    }
    if pulled:
        shas[provenance] = pulled
    if sources != known or shas != found.get("pulled", {}):
        record: dict[str, object] = {"sources": sources}
        if shas:
            record["pulled"] = shas
        library.put_record(ALIASES, artifact.id, record)


# ------------------------------------------------------------------ access
#
# The library is one store for everyone on this server, and an artifact is
# its bytes. A drawing pulled from a design tool came through that tool's
# access rules (designtools forwards the caller's identity), and then it was
# in every Hotbench user's library -- and Layer X's -- whatever the tool
# would say to them: a private pid-designer drawing Alice pulled was Bob's to
# open in full, though pid-designer answers him 403 (R002). So a pulled
# artifact is shown, served and run only for someone the tool it came from
# lets open it. An upload, a shipped drawing, the sample and an imported
# bundle are everyone's, and so is a pulled artifact somebody also uploaded:
# the same bytes are the same artifact.

#: Record kind: who pulled an artifact, and whether it was published.
ACCESS = "access"

#: How long a design tool's answer for one person and one design is kept.
ACCESS_TTL_S = 60.0

#: ... and an answer of "could not be asked", so a tool that is down is not
#: asked again for every artifact on every listing.
ACCESS_DOWN_TTL_S = 10.0

_ACCESS_SEEN: dict[tuple[str, str, str, str], tuple[float, bool | None]] = {}


def _access(artifact_id: str) -> dict[str, Any]:
    return dict(library.record(ACCESS, artifact_id) or {})


def _pulled_by(artifact: Artifact, viewer: str) -> None:
    """Remember that ``viewer`` pulled ``artifact``: the tool let them then,
    and asks again when it can be asked (:func:`_may_read`)."""
    if designtools.parse_source(artifact.source) is None:
        return
    record = _access(artifact.id)
    pullers = [str(p) for p in record.get("pulled_by") or []]
    if viewer not in pullers:
        record["pulled_by"] = [*pullers, viewer]
        record.pop("key", None)
        library.put_record(ACCESS, artifact.id, record)


def _added(artifact: Artifact, existed: bool, by: str) -> None:
    """Remember who put a new artifact in the library: only they may delete it.
    Not a read gate: :func:`_gates` and :func:`_may_read` never look at it."""
    if existed:
        return
    record = _access(artifact.id)
    record.pop("key", None)
    library.put_record(ACCESS, artifact.id, {**record, "added_by": by})


def _publish(artifact: Artifact, by: str) -> None:
    """``artifact`` reached this library by an upload or a bundle as well:
    the bytes were the uploader's to give, so it is everyone's now."""
    if designtools.parse_source(artifact.source) is None:
        return
    record = _access(artifact.id)
    if not record.get("published"):
        record.pop("key", None)
        library.put_record(ACCESS, artifact.id, {**record, "published": by})


def _gates(artifact: Artifact) -> list[tuple[str, str, str]]:
    """The design-tool documents a reader of ``artifact`` must be let open,
    any one of them: ``(tool, owner, doc id)`` of each pull of it. Empty for
    anything everyone may read. A pull that named no owner was the puller's
    own document."""
    if designtools.parse_source(artifact.source) is None:
        return []
    record = _access(artifact.id)
    if record.get("published"):
        return []
    pullers = [str(p) for p in record.get("pulled_by") or []] or ["local"]
    out: list[tuple[str, str, str]] = []
    for source in [artifact.source, *_aliases(artifact.id)]:
        parsed = designtools.parse_source(source)
        if parsed is None:
            continue
        key, owner, doc_id, _ = parsed
        out.extend((key, who, doc_id) for who in ([owner] if owner else pullers))
    return list(dict.fromkeys(out))


async def _opens(request: Request, key: str, owner: str, doc_id: str) -> bool | None:
    """Whether the design tool lets this caller open a document (cached)."""
    viewer = _who(request)
    seen = _ACCESS_SEEN.get((viewer, key, owner, doc_id))
    now = time.monotonic()
    if seen is not None:
        at, answer = seen
        if now - at < (ACCESS_TTL_S if answer is not None else ACCESS_DOWN_TTL_S):
            return answer
    answer = await designtools.can_open(tools()[key], doc_id, owner, request.headers)
    _ACCESS_SEEN[(viewer, key, owner, doc_id)] = (now, answer)
    return answer


async def _may_read(request: Request, artifact: Artifact) -> str:
    """ "" if the caller may read ``artifact``, else why not.

    Its design tool decides: anyone it lets open the document (any one, if
    the same drawing was pulled from several) may. When it cannot be asked,
    the people who pulled it may, and nobody else."""
    gates = _gates(artifact)
    if not gates:
        return ""
    answers = [await _opens(request, *gate) for gate in gates]
    if any(answers):
        return ""
    key, owner, doc_id = gates[0]
    label = tools()[key].label
    if None in answers:
        if _who(request) in (_access(artifact.id).get("pulled_by") or []):
            return ""
        return (
            f"{artifact.name} was pulled from {label} ({owner}/{doc_id}), which "
            "could not be asked whether you may open it, so it is not shown."
        )
    return (
        f"{artifact.name} was pulled from {label} ({owner}/{doc_id}), which "
        "does not share it with you."
    )


async def _readable(request: Request) -> None:
    """Refuse a request that names an artifact the caller may not read: a
    ``diagram``, ``engine`` or ``artifact_id`` in its path, query or JSON
    body (a stand bundle's ``stand`` included). A dependency of every route
    that serves, runs or changes an artifact (:data:`READABLE`); one that
    names nothing in the library is the route's own 404."""
    named: list[Any] = [
        request.query_params.get("diagram"),
        request.query_params.get("engine"),
        request.path_params.get("artifact_id"),
    ]
    if "json" in request.headers.get("content-type", ""):
        try:
            body = await request.json()
        except ValueError:
            body = None
        for scope in (body, body.get("stand") if isinstance(body, Mapping) else None):
            if isinstance(scope, Mapping):
                named += [scope.get("diagram"), scope.get("engine")]
    for artifact_id in dict.fromkeys(str(n) for n in named if n):
        try:
            artifact = library.get(artifact_id)
        except LibraryError:
            continue
        why = await _may_read(request, artifact)
        if why:
            raise HTTPException(status_code=403, detail=why)


#: Every route that serves, runs or changes an artifact depends on this.
READABLE = [Depends(_readable)]


async def _visible(request: Request, artifacts: Sequence[Artifact]) -> list[Artifact]:
    """``artifacts`` less the ones the caller may not read, in order."""
    refused = await asyncio.gather(*(_may_read(request, a) for a in artifacts))
    return [a for a, why in zip(artifacts, refused) if not why]


def _pulled_sha(artifact_id: str, provenance: str) -> str:
    """The sha256 of the bytes ``provenance`` gave when it was aliased onto
    this artifact (:func:`_alias`); "" if not recorded."""
    shas = (library.record(ALIASES, artifact_id) or {}).get("pulled")
    found = shas.get(provenance) if isinstance(shas, Mapping) else None
    return str(found) if isinstance(found, str) else ""


def _card_info(artifact: Artifact) -> dict[str, object]:
    """An engine's stored card, as it describes itself; empty without one."""
    if artifact.kind != "engine":
        return {}
    try:
        raw = library.attachment(artifact.id, "card")
        return card_summary(json.loads(raw.decode("utf-8"))) if raw else {}
    except (LibraryError, ValueError):
        return {}


async def _build_card(artifact_id: str, data: bytes, headers: Mapping[str, str]) -> str:
    """Ask EngineDesign for this engine's card and store it with the engine.

    Returns why not, or "" when it worked. An engine without a card still
    imports -- it fires feedtwin's simplified engine, and the report says so.
    """
    try:
        answer = await designtools.engine_card(data, headers)
    except DesignToolError as exc:
        return str(exc)
    _keep_card(artifact_id, json.dumps(answer).encode("utf-8"))
    return ""


async def _engine_here(
    data: bytes, headers: Mapping[str, str]
) -> tuple[Artifact | None, bytes | None, str]:
    """For a pulled engine whose bytes are new here: the engine already in
    the library that it is (EngineDesign fingerprints both configs the same,
    :func:`_identity`), the card built for it, and why no card, or "".

    The card is what says which engine this is, and a new engine needs one
    anyway, so it is built first: an engine already here is aliased rather
    than stored again (R008). Bytes already here are left to
    ``Library.add``, as before."""
    try:
        library.get(hashlib.sha256(data).hexdigest()[:12])
        return None, None, ""
    except LibraryError:
        pass
    try:
        answer = await designtools.engine_card(data, headers)
    except DesignToolError as exc:
        return None, None, str(exc)
    card = json.dumps(answer).encode("utf-8")
    return _same_engine(_fingerprint(card)), card, ""


async def _card_for(
    artifact: Artifact,
    data: bytes,
    card: bytes | None,
    problem: str,
    headers: Mapping[str, str],
) -> str:
    """Give a just-stored engine its card: the one built already
    (:func:`_engine_here`), else one built now if it has none and nothing
    has failed yet. Returns why it has none, or ""."""
    if card is not None and not _card_info(artifact):
        _keep_card(artifact.id, card)
        return ""
    if problem or _card_info(artifact):
        return problem
    return await _build_card(artifact.id, data, headers)


def _card_built(raw: bytes) -> str:
    """When a stored card says it was built, for a note; "unknown" if it
    does not say or cannot be read."""
    try:
        built = card_summary(json.loads(raw.decode("utf-8"))).get("card_built")
    except (UnicodeDecodeError, ValueError, AttributeError):
        built = None
    if isinstance(built, (int, float)) and not isinstance(built, bool) and built > 0:
        # EngineDesign stamps a card with the epoch seconds it was built at.
        stamp = datetime.fromtimestamp(float(built), tz=timezone.utc)
        return stamp.isoformat(timespec="minutes")
    return str(built) if built else "unknown"


def _keep_card(artifact_id: str, data: bytes) -> None:
    """Store ``data`` as the engine's card, keeping the one it replaces.

    A card is rebuilt in place, under the same engine id, so the runs that
    fired the old one name it by hash (``inputs.card``) and replay on the
    copy kept here (``backend.assembly.card_version``)."""
    old = library.attachment(artifact_id, "card")
    if old is not None and old != data:
        library.attach(artifact_id, card_version(hashlib.sha256(old).hexdigest()), old)
    library.attach(artifact_id, "card", data)


def _cea_for(engine: EngineDesign) -> str:
    """The combustion table for what this engine burns, if one is on disk."""
    ox, fuel = engine.oxidiser.propellant, engine.fuel.propellant
    wanted = {"oxygen": "LOX", "ethanol": "Ethanol", "methane": "CH4"}
    key = f"{wanted.get(ox, ox)}_{wanted.get(fuel, fuel)}"
    for directory in _cea_dirs():
        if not directory.is_dir():
            continue
        for candidate in sorted(directory.glob("cea_cache_*.npz")):
            if key.lower() in candidate.stem.lower():
                return str(candidate)
    return ""


def _assemble(
    diagram_id: str,
    engine_id: str,
    fluid_set: str,
    multiphase: bool = False,
    swap: Mapping[str, tuple[str, float]] | None = None,
    vehicle_only: bool = False,
    gas: Mapping[str, str] | None = None,
    entry: Mapping[str, Any] | None = None,
    card: str | None = None,
) -> Model:
    """The model, with the drawing's overrides as the store holds them now --
    or ``entry``, a run's own (:func:`_recorded_overrides`) -- and the engine's
    card stored now, or the one whose SHA-256 is ``card`` (a run's own;
    ``""`` for none, ``backend.assembly.assemble``)."""
    if fluid_set not in FLUID_SETS:
        raise HTTPException(
            status_code=404,
            detail=f"No fluid set {fluid_set!r}. Available: "
            f"{', '.join(sorted(FLUID_SETS))}",
        )
    # Deliberately not cached between requests. An assembly is ~20 ms against a
    # solve of several seconds, and a Model is mutable -- run() writes solved
    # pressures back into its nodes -- so a shared one would alias state across
    # requests to save nothing worth having.
    try:
        return assemble(
            library,
            diagram_id,
            engine_id=engine_id,
            fluid_swap={**FLUID_SETS[fluid_set], **dict(swap or {})},
            gas_swap=gas,
            cea_resolver=_cea_for,
            multiphase=multiphase,
            overrides=_overrides_for(diagram_id) if entry is None else entry,
            vehicle_only=vehicle_only,
            card_sha256=card,
        )
    except (AssemblyError, LibraryError, OverrideError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _report(model: Model) -> ReportOut:
    r = model.report
    return ReportOut(
        diagram=r.diagram,
        engine=r.engine,
        coupled=r.coupled,
        symbols=r.symbols,
        lines=r.lines,
        nodes=r.nodes,
        branches=r.branches,
        instruments=r.instruments,
        actuators=r.actuators,
        unchecked=r.unchecked,
        assumptions=[
            AssumptionOut(
                component=a.component,
                parameter=a.parameter,
                value=a.value,
                unit=a.unit,
                source=a.source,
                reference=a.reference,
            )
            for a in r.assumptions
        ],
        warnings=list(r.warnings),
        overrides=[
            AssumptionOut(
                component=o.element,
                parameter=o.parameter,
                value=o.value,
                unit=o.unit,
                source=o.source,
                reference=f"{o.by}: {o.reference}" if o.by else o.reference,
            )
            for o in _applied(model)
        ],
        overrides_hash=fingerprint(_applied(model)),
    )


def _applied(model: Model) -> tuple[Applied, ...]:
    """The operator overrides that took effect on this assembly."""
    applied = model.meta.get("overrides")
    return applied if isinstance(applied, tuple) else ()


def _leg_out(side: SideBalance, chamber_pressure: float) -> LegOut:
    return LegOut(
        propellant=side.propellant,
        mdot_kg_s=round(side.mdot, 5),
        density=round(side.density, 2),
        area_mm2=round(side.area * 1e6, 3),
        cd=round(side.cd, 4),
        injector_dp_psi=round(side.injector_dp / PSI, 2),
        feed_loss_psi=round(side.feed_loss(chamber_pressure) / PSI, 2),
        stiffness=round(side.stiffness(chamber_pressure), 4),
        band_min=side.band[0],
        band_max=side.band[1],
        velocity_m_s=round(side.velocity, 2),
    )


def _balance(balance: MixtureBalance) -> BalanceOut:
    pc = balance.chamber_pressure
    return BalanceOut(
        mixture_ratio=round(balance.mixture_ratio, 4),
        face_ratio=round(balance.face_ratio, 4),
        feed_term=round(balance.feed_term, 4),
        design_ratio=round(balance.design_ratio, 4),
        design_error=round(balance.design_error, 5),
        residual=balance.residual,
        chamber_psi=round(psig(pc), 2),
        trim_psi=round(balance.trim_pressure() / PSI, 1),
        oxidiser=_leg_out(balance.oxidiser, pc),
        fuel=_leg_out(balance.fuel, pc),
        notes=balance.notes(),
    )


# ------------------------------------------------------------------- health


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "healthy"}


@app.get("/api/version")
async def version() -> dict[str, object]:
    """The code this instance runs (app, library, commit, uncommitted changes)
    and the physics stack under it."""
    return {
        **code_version(),
        "stack": feedtwin.stack_versions(),
        "validation": VALIDATION,
    }


# ------------------------------------------------------------------ library


@app.get("/api/library")
async def list_artifacts(
    request: Request, kind: str | None = None
) -> list[ArtifactOut]:
    """What the caller may read: a pull only for someone its design tool
    lets open it (:func:`_may_read`)."""
    if kind not in (None, "diagram", "engine"):
        raise HTTPException(status_code=400, detail="kind is 'diagram' or 'engine'")
    listed = library.list(kind)  # type: ignore[arg-type]
    return [_out(a) for a in await _visible(request, listed)]


def _require_drawing(payload: Any, name: str) -> None:
    """Refuse JSON that is not a drawing the twin could open."""
    if not isinstance(payload, dict) or "nodes" not in payload:
        raise HTTPException(
            status_code=422,
            detail="that JSON has no 'nodes'. Export the diagram from "
            "pid-designer rather than a browser page save.",
        )
    # Refused here what could never be opened: only 'nodes' was checked, so a
    # file without 'edges', or with nodes that are not symbols, was stored and
    # failed every open from every picker.
    nodes, edges = payload.get("nodes"), payload.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise HTTPException(
            status_code=422,
            detail="that is not a P&ID: expected 'nodes' and 'edges' lists. "
            "Export the diagram from pid-designer.",
        )
    if not all(isinstance(item, dict) for item in (*nodes, *edges)):
        raise HTTPException(
            status_code=422,
            detail="that is not a P&ID: every node and edge is an object.",
        )
    try:
        read_diagram(payload, name=name)
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=422, detail=f"that P&ID cannot be read: {exc}"
        ) from exc


@app.post("/api/library/diagrams")
async def import_diagram(request: Request, file: UploadFile) -> ImportResult:
    """Import a P&ID saved out of pid-designer. An upload is everyone's: one
    that is a drawing pulled here before publishes that one (:func:`_publish`)."""
    data = await file.read()
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=422,
            detail=f"that file is not a P&ID: expected JSON with 'nodes' and "
            f"'edges' ({exc})",
        ) from exc
    _require_drawing(payload, file.filename or "diagram")
    # The same drawing saved with other formatting is the drawing already
    # here, not a second copy under another name (D-52).
    same = _same_drawing(payload)
    if same is not None:
        _publish(same, _who(request))
        return ImportResult(artifact=_out(same), already_present=True)
    artifact, existed = library.add(
        data,
        kind="diagram",
        name=Path(file.filename or "diagram").stem.replace("_", " "),
        source="upload",
        suffix=".json",
        summary=diagram_summary(payload),
    )
    _added(artifact, existed, _who(request))
    return ImportResult(artifact=_out(artifact), already_present=existed)


@app.post("/api/library/engines")
async def import_engine(request: Request, file: UploadFile) -> ImportResult:
    """Import a Layer-1 engine config from EngineDesign."""
    data = await file.read()
    # Parsed before it is stored, not after. Storing first meant a failed import
    # had to be un-stored -- and when the upload was a *re-*upload of something
    # already in the library, that removal deleted the copy somebody was using.
    try:
        design = engine_from_bytes(data, name=Path(file.filename or "engine").name)
    except (AssemblyError, EngineImportError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    artifact, existed = library.add(
        data,
        kind="engine",
        name=Path(file.filename or "engine").stem.replace("_", " "),
        source="upload",
        suffix=".yaml",
        summary=engine_summary(design),
    )
    _added(artifact, existed, _who(request))
    _publish(artifact, _who(request))
    problem = ""
    if not _card_info(artifact):
        problem = await _build_card(artifact.id, data, request.headers)
    return ImportResult(
        artifact=_out(artifact), already_present=existed, card_error=problem
    )


# ------------------------------------------------------------- stand bundles
#
# A stand document names library ids; a bundle carries what they name, so a
# stand can be handed to another server (backend.bundle). The client creates
# the stand document itself, through the stands router, so ownership, sharing
# and checkout stay where they are.


def _carried(artifact: Artifact) -> dict[str, Any]:
    return stand_bundle.blob(
        artifact_id=artifact.id,
        name=artifact.name,
        kind=artifact.kind,
        source=artifact.source,
        suffix=Path(artifact.filename).suffix,
        data=library.read(artifact.id),
    )


async def _carried_source(
    source: str, data: bytes, what: str, headers: Mapping[str, str]
) -> tuple[str, list[str]]:
    """The provenance a bundle's drawing or engine is stored under here, and
    what to say about it.

    A pull's provenance names a document on the *exporting* server's design
    tool -- ``pid-designer:local/le4-3@working copy``, where every dev
    install's user is ``local`` and an id is its name's slug -- and freshness
    and refresh read it on this one's. Taken as it came, a teammate's own
    design of the same name was compared, and "Pull the current design"
    swapped the stand onto it (R012). It is kept only when this server's
    tool holds that document as these bytes; otherwise it is stored as
    ``bundle:<what it said>``, which nothing tracks, and the note says so."""
    parsed = designtools.parse_source(source)
    if parsed is None:
        return source, []
    key, owner, doc_id, release = parsed
    try:
        here, _ = await designtools.fetch(
            _tool(key), doc_id, owner=owner, release=release, headers=headers
        )
    except (DesignToolError, HTTPException):
        here = b""
    if here:
        if what == "drawing":
            try:
                same = drawing_digest(json.loads(here)) == drawing_digest(
                    json.loads(data)
                )
            except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
                same = False
        else:
            same = here == data
        if same:
            return source, []
    return f"bundle:{source}", [
        f"The stand's {what} was pulled from {source} on the server that "
        "exported it; this server's design tool does not hold that document "
        "as these bytes, so it is kept as the bundle's and not compared with "
        "or refreshed from anything here."
    ]


@app.post("/api/twin/bundle/export", dependencies=READABLE)
async def export_stand_bundle(body: BundleExportBody) -> dict[str, Any]:
    """A stand and everything it names, as one ``*.hotbench.json``: the
    drawing, the engine and its card, the state table, the drawing's
    overrides, and the hookup it runs on."""
    stand = {**stands.EMPTY, **body.stand}
    if not stand["diagram"]:
        raise HTTPException(
            status_code=422, detail="This stand has no drawing to export."
        )
    try:
        drawing_art = library.get(str(stand["diagram"]))
        drawing = _carried(drawing_art)
        engine: dict[str, Any] | None = None
        card: str | None = None
        if stand["engine"]:
            engine_art = library.get(str(stand["engine"]))
            engine = _carried(engine_art)
            raw_card = library.attachment(engine_art.id, "card")
            card = raw_card.decode("utf-8") if raw_card else None
    except LibraryError as exc:
        raise HTTPException(
            status_code=404,
            detail=f"This stand names something the library no longer has ({exc}).",
        ) from exc
    except stand_bundle.BundleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # A stand with no hookup of its own runs the drawing's saved one, which is
    # kept beside this library under the drawing's lineage: carried, or the
    # importer would run a different wiring.
    if not stand.get("hookup"):
        record = library.record(HOOKUPS, _wired_lineage(drawing_art)) or {}
        saved = record.get("hookup")
        if isinstance(saved, Mapping):
            stand["hookup"] = dict(saved)
    try:
        machine: dict[str, Any] | None = load_machine(str(stand["machine"])).to_dict()
    except (OSError, ValueError, HTTPException):
        machine = None
    return stand_bundle.pack(
        name=body.name or drawing_art.name,
        stand=stand,
        drawing=drawing,
        engine=engine,
        card=card,
        machine=machine,
        overrides=overrides.entry(_drawing_key(drawing_art.id)),
        code=code_version(),
    )


@app.post("/api/twin/bundle/import")
async def import_stand_bundle(
    request: Request, raw: dict[str, Any] = Body(...)
) -> BundleImportOut:
    """Unpack a bundle into this library: the drawing and engine (same bytes,
    so the same ids), the engine's card, the drawing's overrides, and the
    state table when this server's differs. Returns the stand to create."""
    try:
        stand_bundle.check(raw)
    except stand_bundle.BundleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    notes: list[str] = []
    stand = {**stands.EMPTY, **raw["stand"]}

    carried = raw["drawing"]
    try:
        payload = json.loads(carried["text"])
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"That bundle's drawing is not readable JSON ({exc}).",
        ) from exc
    _require_drawing(payload, str(carried.get("name") or "drawing"))
    same = _same_drawing(payload)
    if same is not None:
        drawing_art = same
        if same.id != carried.get("id"):
            notes.append(f"The drawing matched {same.name}, already in this library.")
    else:
        drawing_source, said = await _carried_source(
            str(carried.get("source") or "upload"),
            carried["text"].encode("utf-8"),
            "drawing",
            request.headers,
        )
        notes.extend(said)
        drawing_art, drawing_existed = library.add(
            carried["text"].encode("utf-8"),
            kind="diagram",
            name=str(carried.get("name") or raw.get("name") or "imported drawing"),
            source=drawing_source,
            suffix=str(carried.get("suffix") or ".json"),
            summary=diagram_summary(payload),
            notes=" ".join(said),
        )
        _added(drawing_art, drawing_existed, _who(request))

    engine_art: Artifact | None = None
    carried_engine = raw.get("engine")
    if carried_engine:
        data = carried_engine["text"].encode("utf-8")
        name = str(carried_engine.get("name") or "imported engine")
        try:
            design = engine_from_bytes(data, name=name)
        except (AssemblyError, EngineImportError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        source, said = await _carried_source(
            str(carried_engine.get("source") or "upload"),
            data,
            "engine",
            request.headers,
        )
        notes.extend(said)
        engine_art, existed = library.add(
            data,
            kind="engine",
            name=name,
            source=source,
            suffix=str(carried_engine.get("suffix") or ".yaml"),
            summary=engine_summary(design),
            notes=" ".join(said),
        )
        _added(engine_art, existed, _who(request))
        if existed and (engine_art.name, engine_art.source) != (name, source):
            # The same bytes are the same artifact, whatever the stand called
            # it: said, or the header names an engine the stand never did.
            notes.append(
                f"The stand's engine, {name!r} ({source}), is {engine_art.name!r} "
                f"({engine_art.source}), already in this library: the same "
                "config, so the same engine under this library's name."
            )
            if designtools.parse_source(source) is not None:
                _alias(engine_art, source)
        card = carried_engine.get("card")
        here = library.attachment(engine_art.id, "card")
        if card:
            theirs = str(card).encode("utf-8")
            if here is not None and here != theirs:
                # The stand's card is the engine it was exported on; this
                # server's rebuilt one would fire another (H005). As with an
                # override, the stand's wins and the import says so; the one
                # it replaces is kept for the runs that fired it.
                notes.append(
                    f"{engine_art.name}: this server's EngineDesign card (built "
                    f"{_card_built(here)}) differs from the stand's (built "
                    f"{_card_built(theirs)}); the stand's is used. The one it "
                    "replaced is kept for the runs that fired it."
                )
            _keep_card(engine_art.id, theirs)
        elif here is None:
            notes.append(
                f"{engine_art.name} came without EngineDesign's card, so it fires "
                "the simplified engine until the card is built (Engine page)."
            )
        else:
            notes.append(
                f"{engine_art.name} came without EngineDesign's card (the stand "
                "fired the simplified engine); it fires this server's card, built "
                f"{_card_built(here)}."
            )

    # The state table: the stand's own travels in its hookup already. A named
    # table this server ships differently, or not at all, travels as the
    # stand's own -- when the stand has a hookup to carry it.
    machine = raw.get("machine") or {}
    table = machine.get("table")
    hookup = dict(stand.get("hookup") or {})
    named = str(machine.get("name") or stand["machine"])
    if isinstance(table, Mapping) and not hookup.get("machine"):
        try:
            local: dict[str, Any] | None = load_machine(named).to_dict()
        except (OSError, ValueError, HTTPException):
            local = None
        if local != dict(table):
            if hookup:
                hookup["machine"] = dict(table)
                stand["hookup"] = hookup
                notes.append(
                    f"This server's {named!r} state table differs from the one "
                    "exported; the stand carries the exported table as its own."
                )
            else:
                notes.append(
                    f"This server's {named!r} state table differs from the one "
                    "exported, and the stand has no hookup to carry it: it runs "
                    "this server's."
                )
    if stand["machine"] not in sm_available():
        fallback = sm_available()[0]
        if not (stand.get("hookup") or {}).get("machine"):
            notes.append(
                f"This server ships no {stand['machine']!r} state table; the stand "
                f"runs {fallback!r}."
            )
        stand["machine"] = fallback

    incoming = raw.get("overrides") or {}
    if any(incoming.values()):
        merged, more = stand_bundle.merge_overrides(
            overrides.entry(_drawing_key(drawing_art.id)), incoming
        )
        overrides.put_entry(_change_key(drawing_art.id), merged)
        notes.extend(more)

    # The bundle's bytes were the importer's to give, as an upload's are.
    for given in (drawing_art, engine_art):
        if given is not None:
            _publish(given, _who(request))
    stand["diagram"] = drawing_art.id
    stand["engine"] = engine_art.id if engine_art is not None else ""
    # The name the client creates the stand under: not one of the caller's
    # own already, or the picker lists two identical rows.
    wanted = str(raw.get("name") or drawing_art.name)
    taken = {
        str(r.get("name") or "")
        for r in stands.store.load_index(userdata.store.current_user(request))
    }
    named, n = wanted, 2
    while named in taken:
        named, n = f"{wanted} ({n})", n + 1
    return BundleImportOut(
        name=named,
        stand=stand,
        drawing=_out(drawing_art),
        engine=_out(engine_art) if engine_art is not None else None,
        notes=notes,
    )


# ------------------------------------------------------------------ sources
#
# The other design tools, imported from directly. See backend.designtools for
# why this beats an export-and-upload loop: identity is carried through, and a
# release is an immutable label on bytes, which is what makes a run's provenance
# mean something a year later.


@app.get("/api/sources")
async def list_sources(request: Request) -> list[SourceOut]:
    """Which design tools this instance can see, and whether they answer."""
    out: list[SourceOut] = []
    for tool in tools().values():
        reachable, detail = True, ""
        try:
            await designtools.list_documents(tool, request.headers)
        except DesignToolError as exc:
            reachable, detail = False, str(exc)
        out.append(
            SourceOut(
                key=tool.key,
                label=tool.label,
                kind=tool.kind,
                base_url=tool.base_url,
                reachable=reachable,
                detail=detail,
            )
        )
    return out


def _tool(key: str) -> DesignTool:
    found = tools().get(key)
    if found is None:
        raise HTTPException(
            status_code=404,
            detail=f"No design tool {key!r}. Known: {', '.join(sorted(tools()))}",
        )
    return found


@app.get("/api/sources/{key}/documents")
async def source_documents(
    request: Request, key: str, with_releases: bool = False
) -> list[SourceDocument]:
    """List what the caller may import from one design tool.

    ``with_releases`` costs one extra call per document, so it is opt-in: the
    picker lists first and asks for releases only for the one being opened.
    """
    tool = _tool(key)
    try:
        found = await designtools.list_documents(tool, request.headers)
    except DesignToolError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    out = [SourceDocument(**d) for d in found]
    if with_releases:
        for doc in out:
            # One document's releases, not the list: a design the store will
            # not show this caller (or one that went away between the two
            # calls) failed the whole panel for everyone (R001). Its working
            # copy is still offered; the pull says why if that fails too.
            try:
                listed = await designtools.releases(
                    tool, doc.id, doc.owner, request.headers
                )
            except DesignToolError:
                continue
            doc.releases = [r["label"] for r in listed]
    return out


@app.post("/api/sources/{key}/import")
async def import_from_source(
    request: Request,
    key: str,
    doc_id: str = Body(..., embed=True),
    owner: str = Body("", embed=True),
    release: str = Body("", embed=True),
    name: str = Body("", embed=True),
) -> ImportResult:
    """Pull one design into the library, as the calling user.

    The result is an ordinary artifact: same store, same content addressing. Two
    people pulling the same release get the same id, and a pull that matches
    something already uploaded resolves to the artifact already there.
    """
    tool = _tool(key)
    try:
        data, provenance = await designtools.fetch(
            tool, doc_id, owner=owner, release=release, headers=request.headers
        )
    except DesignToolError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    summary: dict[str, object] = {}
    if tool.kind == "diagram":
        try:
            payload = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(
                status_code=422, detail=f"{tool.label} returned unreadable JSON ({exc})"
            ) from exc
        # A pull is re-serialised, so the drawing uploaded last week and
        # pulled today were two artifacts with one drawing between them, both
        # in every menu (D-52). Matched by content: the one already here, with
        # this pull remembered as another of its sources.
        same = _same_drawing(payload)
        if same is not None:
            _alias(same, provenance)
            _pulled_by(same, _who(request))
            return ImportResult(artifact=_out(same), already_present=True)
        summary = diagram_summary(payload)
    card: bytes | None = None
    problem = ""
    if tool.kind == "engine":
        try:
            summary = engine_summary(engine_from_bytes(data, name=name or doc_id))
        except (AssemblyError, EngineImportError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        same, card, problem = await _engine_here(data, request.headers)
        if same is not None:
            _alias(same, provenance, hashlib.sha256(data).hexdigest())
            _pulled_by(same, _who(request))
            return ImportResult(artifact=_out(same), already_present=True)

    label = name or doc_id
    artifact, existed = library.add(
        data,
        kind=tool.kind,
        name=f"{label} ({release})" if release else label,
        source=provenance,
        suffix=tool.suffix,
        summary=summary,
    )
    # The same bytes pulled from another document are this artifact too, and
    # whoever may open that document may read it (:func:`_may_read`).
    _added(artifact, existed, _who(request))
    _alias(artifact, provenance)
    _pulled_by(artifact, _who(request))
    if tool.kind == "engine":
        problem = await _card_for(artifact, data, card, problem, request.headers)
    return ImportResult(
        artifact=_out(artifact), already_present=existed, card_error=problem
    )


@app.post("/api/library/{artifact_id}/card", dependencies=READABLE)
async def build_engine_card(request: Request, artifact_id: str) -> ImportResult:
    """(Re)build an engine's EngineDesign card, so the stand fires the engine
    EngineDesign designed rather than feedtwin's simplified one."""
    try:
        artifact = library.get(artifact_id)
    except LibraryError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if artifact.kind != "engine":
        raise HTTPException(status_code=400, detail="only an engine has a card")
    problem = await _build_card(artifact_id, library.read(artifact_id), request.headers)
    if problem:
        raise HTTPException(status_code=502, detail=problem)
    return ImportResult(artifact=_out(artifact), already_present=True)


@app.get("/api/library/{artifact_id}/freshness", dependencies=READABLE)
async def artifact_freshness(request: Request, artifact_id: str) -> FreshnessOut:
    """Is this still what the design tool it was pulled from holds?

    A pulled engine is a copy. EngineDesign moves on -- holes redrilled, a
    throat resized -- and a stand firing last month's copy disagrees with
    Layer X, which fires the live design, for no reason anybody can see.
    """
    try:
        artifact = library.get(artifact_id)
    except LibraryError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    compared = _compared_source(artifact)
    if compared is None:
        return FreshnessOut(
            artifact_id=artifact_id,
            tracked=False,
            detail=(
                "The bundled sample, not pulled from a design tool: nothing to "
                "compare with."
                if artifact.source.startswith("sample:")
                else "Uploaded, not pulled from a design tool: nothing to compare "
                "with."
            ),
        )
    provenance, (key, owner, doc_id, release) = compared
    if release:
        return FreshnessOut(
            artifact_id=artifact_id,
            tracked=True,
            current=True,
            detail=f"Release {release}: a release never changes.",
        )
    try:
        data, _ = await designtools.fetch(
            _tool(key), doc_id, owner=owner, headers=request.headers
        )
    except DesignToolError as exc:
        return FreshnessOut(artifact_id=artifact_id, tracked=True, detail=str(exc))
    if artifact.kind == "diagram":
        # By drawing, not by bytes: an upload matched by a pull has the
        # pull's drawing in other formatting.
        try:
            current = drawing_digest(json.loads(data.decode("utf-8"))) == _identity(
                artifact
            )
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            current = False
    else:
        # An engine pulled onto one already here is the same engine in other
        # bytes (R008): unchanged if the working copy still gives those.
        fetched = hashlib.sha256(data).hexdigest()
        current = fetched in (artifact.sha256, _pulled_sha(artifact_id, provenance))
    where = f"{owner}/{doc_id}" if owner else doc_id
    return FreshnessOut(
        artifact_id=artifact_id,
        tracked=True,
        current=current,
        detail=(
            f"Same as the working copy of {where}."
            if current
            else f"The working copy of {where} has changed since this was pulled."
        ),
    )


@app.post("/api/library/{artifact_id}/refresh", dependencies=READABLE)
async def refresh_artifact(request: Request, artifact_id: str) -> ImportResult:
    """Pull the design tool's working copy again, as a new artifact, and (for
    an engine) build its card. The old artifact stays: runs made on it still
    name what they ran on."""
    try:
        artifact = library.get(artifact_id)
    except LibraryError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    # What freshness compared with: an upload a pull later matched refreshes
    # from that pull's document, as its freshness says it should.
    parsed = _compared(artifact)
    if parsed is None:
        raise HTTPException(
            status_code=400, detail="uploaded, not pulled: nothing to refresh from"
        )
    key, owner, doc_id, release = parsed
    tool = _tool(key)
    try:
        data, provenance = await designtools.fetch(
            tool, doc_id, owner=owner, release=release, headers=request.headers
        )
    except DesignToolError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    card: bytes | None = None
    problem = ""
    if tool.kind == "engine":
        try:
            summary = engine_summary(engine_from_bytes(data, name=artifact.name))
        except (AssemblyError, EngineImportError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        same, card, problem = await _engine_here(data, request.headers)
        if same is not None:
            _alias(same, provenance, hashlib.sha256(data).hexdigest())
            _pulled_by(same, _who(request))
            return ImportResult(artifact=_out(same), already_present=True)
    else:
        payload = json.loads(data.decode("utf-8"))
        same = _same_drawing(payload)
        if same is not None:
            _alias(same, provenance)
            _pulled_by(same, _who(request))
            return ImportResult(artifact=_out(same), already_present=True)
        summary = diagram_summary(payload)
    fresh, existed = library.add(
        data,
        kind=tool.kind,
        name=artifact.name,
        source=provenance,
        suffix=tool.suffix,
        summary=summary,
    )
    _added(fresh, existed, _who(request))
    _alias(fresh, provenance)
    _pulled_by(fresh, _who(request))
    if tool.kind == "engine":
        problem = await _card_for(fresh, data, card, problem, request.headers)
    return ImportResult(
        artifact=_out(fresh), already_present=existed, card_error=problem
    )


def _references(artifact_id: str) -> list[str]:
    """What still names an artifact: an open stand, a saved one (its working
    copy), a run record. Each names it by content, to be opened -- or
    replayed -- on the bytes it named."""
    found: list[str] = []
    if any(artifact_id in (o.diagram, o.engine) for o in list(_OPENED.values())):
        found.append("a stand open now")
    for owner in userdata.store.all_users():
        folder = userdata.store.user_dir(owner, create=False)
        for record in stands.store.load_index(owner):
            try:
                data = json.loads(
                    (folder / str(record.get("id")) / "current.json").read_text("utf-8")
                )
            except (OSError, ValueError):
                continue
            if isinstance(data, Mapping) and artifact_id in (
                data.get("diagram"),
                data.get("engine"),
            ):
                name = record.get("name") or record.get("id")
                found.append(f"stand {name!r} ({owner})")
    runs = sum(
        1
        for row in run_records.store.list(userdata.store.all_users(run_records.APP))
        if artifact_id in (row.get("diagram"), row.get("engine"))
    )
    if runs:
        found.append(f"{runs} run record{'' if runs == 1 else 's'}")
    return found


@app.delete("/api/library/{artifact_id}", dependencies=READABLE)
def remove_artifact(artifact_id: str, request: Request) -> dict[str, str]:
    """Remove an artifact. Removed means removed: a shipped drawing or the
    sample is not put back on the next restart (D-78).

    One a stand or a run still names leaves the lists and keeps its bytes:
    removing those failed the run's replay with "no artifact" and the stand
    would not reopen (H039). Importing the same bytes shows it again. A plain
    ``def``: it reads every stand and run summary off the disk."""
    try:
        artifact = library.get(artifact_id)
        record = _access(artifact_id)
        owners = [*(record.get("pulled_by") or []), record.get("added_by")]
        if any(owners):
            allowed = _who(request) in owners
        else:  # added before owners were recorded, shipped, or sample
            allowed = admins.is_admin(request, userdata.store)
        if not allowed:
            raise HTTPException(
                status_code=403,
                detail=(
                    "Only whoever added this can delete it"
                    if any(owners)
                    else "Only an admin can delete this: nobody is recorded as having added it."
                ),
            )
        identity = _identity(artifact)
        named = _references(artifact_id)
        if named:
            library.hide(artifact_id)
        else:
            library.remove(artifact_id)
    except LibraryError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    marks = [f"sha256:{identity}"]
    if artifact.source.startswith(("shipped:", "sample:")):
        marks.append(artifact.source)
    library.forget(*marks)
    _UNBUILDABLE.pop(artifact_id, None)
    if named:
        return {
            "removed": artifact_id,
            "kept": f"{artifact.name} is out of the library's lists, its bytes "
            f"kept: {', '.join(named)} still name it, and a run replays on what "
            "it ran on.",
        }
    library.drop_record(ALIASES, artifact_id)
    library.drop_record(ACCESS, artifact_id)
    return {"removed": artifact_id}


@app.post("/api/library/sample")
async def load_sample(request: Request) -> list[ArtifactOut]:
    """Put the sample stand in the library -- the LE4 stand drawing, the team's
    ethalox engine and its EngineDesign card -- even if it was removed before.
    Idempotent; answers with the library as it stands afterwards."""
    try:
        _seed_sample(revive=True)
    except (OSError, LibraryError, ValueError) as exc:
        raise HTTPException(
            status_code=500, detail=f"The sample stand could not be loaded: {exc}"
        ) from exc
    return [_out(a) for a in await _visible(request, library.list())]


# -------------------------------------------------------------------- model


@app.get("/api/diagram", dependencies=READABLE)
async def diagram_document(diagram: str) -> dict[str, list[Any]]:
    """The drawing itself, as pid-designer saved it.

    The schematic is pid-designer's own canvas, so it is handed the document
    that canvas draws -- every symbol, rotation, port, tag offset, colour,
    page and routed corner -- not a projection of it. `/api/model` is the
    assembly's view of the same drawing: what it read and what it invented.
    """
    try:
        artifact = library.get(diagram)
        data = library.read(diagram)
    except LibraryError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if artifact.kind != "diagram":
        raise HTTPException(
            status_code=422,
            detail=f"{artifact.label} is an {artifact.kind}, not a drawing",
        )
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=422, detail=f"{artifact.label} is not readable JSON ({exc})"
        ) from exc
    return {"nodes": document.get("nodes") or [], "edges": document.get("edges") or []}


def _pages(nodes: Sequence[PidNode]) -> dict[str, str]:
    """Which sheet each node is on, by id -- and the engine's own channels
    (``engine.pc``) on the sheet its symbol is, since they are its readings
    though not drawn instruments."""
    pages = {n.id: n.page or "Main" for n in nodes}
    engine = next((n for n in nodes if n.type == "ENGINE"), None)
    if engine is not None:
        for channel, *_ in ENGINE_CHANNELS:
            pages[channel] = engine.page or "Main"
    return pages


def _not_operated(model: Model) -> frozenset[str]:
    """Actuators nobody operates: disconnects. A capped QD is in the
    assembly's actuators only so that, rocket only, the state table's vent
    row can vent through it in the cut cart's place (the binding's
    stand-in); it is not a valve on the console or the drawing, and no DAQ
    cable goes to it (``daqbox.NOT_CABLED``)."""
    return frozenset(n.id for n in model.diagram.nodes if n.type in daqbox.NOT_CABLED)


@app.get("/api/model", dependencies=READABLE)
async def model_view(
    diagram: str, engine: str = "", fluid_set: str = "hotfire", ignore_gse: bool = False
) -> ModelView:
    """Assemble and describe, without solving.

    Split from the run so the drawing is on screen the moment a stand is picked,
    and the assembly report -- what was read, what defaulted -- is readable
    before anybody waits on a solve. ``ignore_gse``: the vehicle alone, as a
    session with ``Setup.ignore_gse`` builds it.
    """
    model = _assemble(diagram, engine, fluid_set, vehicle_only=ignore_gse)
    return ModelView(
        diagram_id=diagram,
        engine_id=model.report.engine,
        title=str(model.meta.get("diagram_name", "stand")),
        actuators=[
            Actuator(id=d, tag=s.split(".")[0], signal=s)
            for d, s in model.built.actuators.items()
            if not s.endswith(".dome") and d not in _not_operated(model)
        ],
        report=_report(model),
        pages=_pages(model.diagram.nodes),
        console_hidden=sorted(_console_hidden(diagram)),
        console_order=_console_order(diagram),
        ground_cut=[
            str(c) for c in cast(list[Any], model.meta.get("ground_cut") or [])
        ],
        drawn_knobs={
            k: round(v, 1)
            for k, v in _drawn_knobs(
                diagram,
                engine,
                fluid_set,
                model,
                _hookup_for(diagram, model)[0],
                ignore_gse,
            ).items()
        },
        ground=sorted(ground := _cart(model.diagram)),
        ground_bottles=sorted(
            n.id
            for n in model.diagram.nodes
            if n.id in ground and (n.drawn_as or n.type) in ("KBOTTLE", "DEWAR")
        ),
        engine=(
            {
                **engine_summary(model.engine),
                **{
                    k: v
                    for k, v in model.meta.items()
                    if k == "engine_model" or k == "why" or k.startswith("card_")
                },
            }
            if model.engine
            else {}
        ),
    )


# ------------------------------------------------------------------ drawing
#
# What was pulled from the drawing, what the operator typed over it, and what
# the console shows. The drawing itself is never edited -- see backend.overrides.


def _value(p: Param) -> ParamValue:
    return ParamValue(
        value=p.value, unit=p.unit, source=p.source.value, reference=p.reference
    )


def _role(component_type: str) -> str:
    """What part a symbol plays, as the drawing panel groups it."""
    if component_type == "TANK":
        return "tank"
    if component_type in SOURCE_TYPES:
        return "source"
    if component_type in INLINE_TYPES:
        return "inline"
    if component_type in INSTRUMENT_TYPES:
        return "instrument"
    if component_type in SINK_TYPES:
        return "sink"
    return "component"


def _was(raw: Any) -> ParamValue | None:
    """What a stored override says the drawing had when it was made, or None
    when it says nothing readable. A store written whole (a bundle's import)
    can hold any shape here, and one that did not fit took the Drawing view
    down -- the one place the override could be cleared from."""
    if not isinstance(raw, Mapping):
        return None
    try:
        value = float(raw["value"])
    except (KeyError, TypeError, ValueError):
        return None
    if not math.isfinite(value) or "unit" not in raw:
        return None
    return ParamValue(
        value=value, unit=str(raw["unit"]), source=str(raw.get("source", ""))
    )


def _same_dimension(unit: str) -> list[str]:
    try:
        dim = dimension_of(unit)
    except UnknownUnit:
        return [unit]
    return [u for u in registered_units() if dimension_of(u) == dim]


@app.get("/api/drawing", dependencies=READABLE)
async def drawing_view(
    diagram: str, engine: str = "", fluid_set: str = "hotfire"
) -> DrawingOut:
    """Every symbol and line feed-twin read, parameter by parameter.

    Assembled *without* the overrides, so what the library had to fill in is
    still visible under a number somebody has since typed over it.
    """
    try:
        artifact = library.get(diagram)
        entry = _overrides_for(diagram)
        raw = assemble(
            library,
            diagram,
            engine_id=engine,
            fluid_swap=FLUID_SETS.get(fluid_set),
            cea_resolver=_cea_for,
        )
    except (AssemblyError, LibraryError, OverrideError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    by_label = {n.label: n.id for n in raw.diagram.nodes if n.label}
    assumed: dict[str, dict[str, ParamValue]] = {}
    for a in raw.report.assumptions:
        element = (
            a.component
            if raw.diagram.node(a.component)
            else by_label.get(a.component, a.component)
        )
        assumed.setdefault(element, {})[a.parameter] = ParamValue(
            value=a.value, unit=a.unit, source=a.source, reference=a.reference
        )

    stored = entry["params"]
    hidden = _console_hidden(diagram)
    built = raw.built
    instruments = {i.id for i in built.instruments}
    console = (
        instruments
        | set(built.tanks)
        | {
            d
            for d, sig in built.actuators.items()
            if not sig.endswith(".dome") and d not in _not_operated(raw)
        }
        | {n.id for n in raw.diagram.nodes if n.type in {"KBOTTLE", "DEWAR"}}
    )
    _, applied = apply_overrides(raw.diagram, entry)

    def params_of(
        element: str, declared: Mapping[str, Param], segmented: bool, symbol: str = ""
    ) -> list[DrawingParam]:
        own = stored.get(element)
        own = own if isinstance(own, Mapping) else {}
        filled = assumed.get(element, {})
        out = []
        for name in sorted(set(declared) | set(filled) | set(own)):
            drawn = declared.get(name)
            # A declared estimate also shows up as an assumption; it is the
            # drawing's own number, so it is shown once, as the drawing's.
            fill = filled.get(name) if drawn is None else None
            o = own.get(name)
            # One that cannot be read is not applied: shown with why, and its
            # revert, which is the only way to be rid of it.
            why = unreadable(name, o, symbol) if o is not None else ""
            locked = (
                "superseded by the line's itemised run"
                if segmented and name in SUPERSEDED_BY_SEGMENTS
                else f"Not applied: {why}." if why else ""
            )
            override = None
            stale = False
            if o is not None:
                record = o if isinstance(o, Mapping) else {}
                was = _was(record.get("was"))
                unit = str(record.get("unit", "-"))
                override = OverrideOut(
                    value=0.0 if why else record["value"],
                    # In the unit the model reads it in: a bare 'psi' typed
                    # over an absolute pressure is applied as psig (ADR 0004),
                    # and shown as that, not as the absolute 'psi' it is not.
                    unit=unit if why else drawn_unit(name, unit, symbol),
                    source=str(record.get("source", "")),
                    reference=str(record.get("reference", "")),
                    by=str(record.get("by", "")),
                    at=str(record.get("at", "")),
                    was=was,
                )
                if was is None:
                    stale = drawn is not None
                else:
                    stale = drawn is None or (drawn.value, drawn.unit) != (
                        was.value,
                        was.unit,
                    )
            base = _value(drawn) if drawn is not None else fill
            effective = (
                ParamValue(
                    value=override.value,
                    unit=override.unit,
                    source=override.source,
                    reference=override.reference,
                )
                if override is not None and not locked
                else base
            )
            unit = (override or base or ParamValue(value=0, unit="-", source="")).unit
            out.append(
                DrawingParam(
                    name=name,
                    drawing=_value(drawn) if drawn is not None else None,
                    assumed=fill,
                    override=override,
                    effective=effective,
                    stale=stale,
                    locked=locked,
                    units=_same_dimension(unit),
                )
            )
        return out

    elements: list[DrawingElement] = []
    for n in raw.diagram.nodes:
        if n.is_annotation:
            continue
        elements.append(
            DrawingElement(
                id=n.id,
                kind="symbol",
                tag=n.label or n.id,
                type=n.type,
                role=_role(n.type),
                fluid=n.fluid,
                params=params_of(n.id, n.params, False, n.type),
                options=dict(n.options),
                on_console=n.id in console,
                console_hidden=n.id in hidden,
                hidden_by=(
                    (entry["console_hidden"].get(n.id) or {}).get("by", "")
                    if n.id in hidden
                    else ""
                ),
            )
        )
    labels = {n.id: n.label or n.id for n in raw.diagram.nodes}
    for e in raw.diagram.edges:
        elements.append(
            DrawingElement(
                id=e.id,
                kind="line",
                tag=f"{labels.get(e.source, e.source)} → {labels.get(e.target, e.target)}",
                type=e.line_type,
                params=params_of(e.id, e.params, bool(e.segments)),
                options=dict(e.options),
                segments=len(e.segments),
            )
        )
    known = {el.id for el in elements}
    return DrawingOut(
        diagram_id=diagram,
        key=artifact.name,
        source=artifact.source,
        imported_at=artifact.imported_at,
        elements=elements,
        orphaned=sorted(
            [
                f"{el}.{p}"
                for el, ps in stored.items()
                if el not in known
                for p in (ps if isinstance(ps, Mapping) else ["(unreadable)"])
            ]
            + [f"{el} (console)" for el in hidden if el not in known]
        ),
        overrides_hash=fingerprint(applied),
        override_sources=list(OVERRIDE_SOURCES),
    )


@app.put("/api/drawing/override", dependencies=READABLE)
async def set_override(
    request: Request,
    diagram: str = Body(...),
    element: str = Body(...),
    parameter: str = Body(...),
    value: float = Body(...),
    unit: str = Body(...),
    source: str = Body(...),
    reference: str = Body(...),
) -> dict[str, Any]:
    """Type a number over the drawing's. Takes effect on the next Reset."""
    try:
        drawing = load_diagram_artifact(library, diagram)
        key = _change_key(diagram)
    except (AssemblyError, LibraryError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    node = drawing.node(element)
    edge = next((e for e in drawing.edges if e.id == element), None)
    if node is None and edge is None:
        raise HTTPException(
            status_code=404, detail=f"the drawing has no symbol or line {element!r}"
        )
    if edge is not None and edge.segments and parameter in SUPERSEDED_BY_SEGMENTS:
        raise HTTPException(
            status_code=422,
            detail=f"{parameter} on this line is superseded by its itemised run "
            "and would be ignored. Change the segments in pid-designer.",
        )
    declared = (node.params if node is not None else edge.params).get(parameter)  # type: ignore[union-attr]
    if declared is not None:
        try:
            if dimension_of(unit) != dimension_of(declared.unit):
                raise HTTPException(
                    status_code=422,
                    detail=f"{unit} is not a {dimension_of(declared.unit)}; the "
                    f"drawing gives {parameter} in {declared.unit}.",
                )
        except UnknownUnit as exc:
            raise HTTPException(
                status_code=422, detail=f"unknown unit {unit!r}"
            ) from exc
    # Read as the drawing reads its own (ADR 0004): a gauge or absolute
    # reference on a difference is refused there, so it is here.
    try:
        drawn_unit(parameter, unit, node.type if node is not None else "")
    except PressureReferenceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except UnknownUnit:
        pass  # set_param says so
    try:
        entry = overrides.set_param(
            key,
            element,
            parameter,
            value=value,
            unit=unit,
            source=source,
            reference=reference,
            by=_who(request),
            was=declared,
        )
    except OverrideError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"key": key, "params": entry["params"].get(element, {})}


@app.delete("/api/drawing/override", dependencies=READABLE)
async def clear_override(diagram: str, element: str, parameter: str) -> dict[str, Any]:
    """Back to the drawing's number."""
    try:
        key = _change_key(diagram)
        entry = overrides.clear_param(key, element, parameter)
    except (LibraryError, OverrideError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"key": key, "params": entry["params"].get(element, {})}


@app.get("/api/drawing/console", dependencies=READABLE)
async def console_visibility(diagram: str) -> dict[str, Any]:
    """Which symbols the console hides, and the order it draws its
    transducers and tanks in. Cheap; the console polls it."""
    try:
        _drawing_key(diagram)
    except LibraryError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "hidden": sorted(_console_hidden(diagram)),
        "order": _console_order(diagram),
    }


@app.put("/api/drawing/console", dependencies=READABLE)
async def set_console_visibility(
    request: Request,
    diagram: str = Body(...),
    element: str = Body(...),
    hidden: bool = Body(...),
) -> dict[str, list[str]]:
    """Hide a symbol from the console, or show it again, for everyone. The
    ground support starts hidden, so for it this records a showing."""
    try:
        key = _change_key(diagram)
        if element in _ground_of(diagram):
            overrides.set_console_shown(key, element, not hidden, by=_who(request))
        else:
            overrides.set_console_hidden(key, element, hidden, by=_who(request))
    except (LibraryError, OverrideError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"hidden": sorted(_console_hidden(diagram))}


@app.put("/api/drawing/console/order", dependencies=READABLE)
async def set_console_order(
    diagram: str = Body(...), order: dict[str, list[str]] = Body(...)
) -> dict[str, Any]:
    """The order the console draws transducers and tanks in, for everyone."""
    try:
        overrides.set_console_order(_change_key(diagram), order)
    except (LibraryError, OverrideError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "hidden": sorted(_console_hidden(diagram)),
        "order": _console_order(diagram),
    }


@app.put("/api/drawing/console/view", dependencies=READABLE)
async def set_console_view(
    request: Request,
    diagram: str = Body(...),
    hidden: list[str] = Body(...),
    order: dict[str, list[str]] | None = Body(None),
) -> dict[str, Any]:
    """Make the console what a saved stand had: exactly ``hidden`` off it,
    in ``order``. Opening a stand puts its view back this way."""
    try:
        overrides.set_console_view(
            _change_key(diagram),
            hidden=set(hidden),
            ground=set(_ground_of(diagram)),
            order=order,
            by=_who(request),
        )
    except (LibraryError, OverrideError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "hidden": sorted(_console_hidden(diagram)),
        "order": _console_order(diagram),
    }


def _stand(
    diagram: str,
    engine: str,
    fluid_set: str,
    machine: str,
    multiphase: bool = False,
    swap: Mapping[str, tuple[str, float]] | None = None,
    vehicle_only: bool = False,
    gas: Mapping[str, str] | None = None,
    entry: Mapping[str, Any] | None = None,
    card: str | None = None,
) -> "Stand":
    """A model with the stand's state machine bound to its valves.

    ``vehicle_only`` (``Setup.ignore_gse``) builds the rocket alone: the
    drawing's hookup keeps its vehicle pins, and its knobs are the cut
    drawing's (:func:`feedtwin.session.hookup.on_vehicle`). ``entry`` and
    ``card`` build a run's own overrides and card (:func:`_assemble`)."""
    model = _assemble(
        diagram, engine, fluid_set, multiphase, swap, vehicle_only, gas, entry, card
    )
    shipped = _shipped_machine(machine)
    hookup, _, problem = _hookup_for(diagram, model)
    drawn = _drawn_knobs(diagram, engine, fluid_set, model, hookup, vehicle_only)
    whole = (
        _assemble(
            diagram,
            engine,
            fluid_set,
            multiphase,
            swap,
            gas=gas,
            entry=entry,
            card=card,
        )
        if vehicle_only
        else model
    )
    lost = _lost_note(hookup, whole)
    if vehicle_only:
        hookup = hookup_on_vehicle(hookup, model)
    # The drawing's own state table when somebody edited it, else the DAQ's.
    loaded = hookup.machine or shipped
    return Stand(
        model=model,
        machine=loaded,
        binding=hookup_binding(model, loaded, hookup),
        hookup=hookup,
        drawn=drawn,
        notes=tuple(n for n in (problem, lost) if n),
        whole=whole,
    )


def _lost_note(hookup: Hookup, whole: Model, whose: str = "The DAQ box") -> str:
    """Say which connectors go to symbols the drawing no longer has, by what
    each now does: a valve connector's row is matched by name instead
    (feedtwin.session.hookup.binding); a transducer, RTD or thermocouple is
    read from nothing, so the console does not show it until it is rewired."""
    lost = hookup_lost(hookup, whole)
    if not lost:
        return ""
    valves = [c for c in lost if daqbox.KIND_OF_BOARD.get(c.board) == "valve"]
    sensors = [c for c in lost if c not in valves]
    said = [
        f"{what}: {', '.join(f'{c.name} ({c.symbol})' for c in these)}."
        for what, these in (
            ("Valves, matched by name instead", valves),
            ("Sensors, not shown until rewired", sensors),
        )
        if these
    ]
    return (
        f"{whose} cables connectors to symbols this drawing no longer has. "
        f"{' '.join(said)} Rewire them on the P&ID tab."
    )


def _shipped_machine(machine: str) -> StateMachine:
    """The DAQ's state table this app ships, by name."""
    try:
        loaded: StateMachine = load_machine(machine)
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=404,
            detail=f"No state machine {machine!r}. Shipped: "
            f"{', '.join(sm_available())}. ({exc})",
        ) from exc
    return loaded


#: The record kind a drawing's hookup is kept under (Library.put_record).
HOOKUPS = "hookups"


def _source_lineage(source: str) -> str | None:
    """The lineage a provenance names: the pid-designer document, or the
    shipped file; None for anything else (an upload, named by its artifact)."""
    parsed = designtools.parse_source(source)
    if parsed is not None:
        key, owner, doc_id, _ = parsed
        return f"{key}:{owner}/{doc_id}"
    if source.startswith("shipped:"):
        return source
    return None


def _lineage(artifact: Artifact) -> str:
    """Where a drawing comes from, whatever its bytes: the pid-designer
    document, the shipped file, or the name it was uploaded under. A hookup
    is kept per lineage, so saving the drawing again -- a new artifact by
    content -- keeps what was linked.

    The name as it is: a browser's " (3)" on a re-download used to be
    stripped, which put 'LE4', 'LE4 (1)', 'LE4 (3)' and 'LE4 (6)' -- four
    different drawings in the team's library -- on one hookup, and saving
    one rewired the others (R005). What was saved under the stripped name
    before is still read, where it fits (:func:`_inherited`)."""
    own = _source_lineage(artifact.source)
    if own is not None:
        return own
    return "name:" + artifact.name.strip()


def _legacy_lineage(artifact: Artifact) -> str | None:
    """The lineage an upload's hookup was saved under before R005: its name
    with a trailing " (n)" stripped. None where that is the lineage itself."""
    if _source_lineage(artifact.source) is not None:
        return None
    legacy = "name:" + re.sub(r"\s*\(\d+\)$", "", artifact.name).strip()
    return legacy if legacy != _lineage(artifact) else None


def _lineages(artifact: Artifact) -> list[str]:
    """Every lineage this drawing answers to: its own, then each pull that
    turned out to be this drawing (D-52), newest first. A pull of an existing
    drawing returns that artifact, so a hookup saved under the pull's lineage
    -- when each pull made its own artifact -- is this drawing's too."""
    out = [_lineage(artifact)]
    for source in _aliases(artifact.id):
        lineage = _source_lineage(source)
        if lineage is not None and lineage not in out:
            out.append(lineage)
    return out


def _holds_hookup(lineage: str) -> bool:
    """Whether a hookup is saved under ``lineage`` (not a reset's marker)."""
    return "hookup" in (library.record(HOOKUPS, lineage) or {})


def _hookup_lineage(artifact: Artifact) -> tuple[str, list[str]]:
    """The lineage whose saved hookup this drawing wires -- the first of
    :func:`_lineages` that has one, else its own, where a save goes -- and the
    other lineages that hold a hookup the stand does not wire."""
    held = [lin for lin in _lineages(artifact) if _holds_hookup(lin)]
    used = held[0] if held else _lineage(artifact)
    return used, [lin for lin in held if lin != used]


@functools.lru_cache(maxsize=64)
def _symbols_of(artifact_id: str) -> frozenset[str]:
    """The ids drawn on a drawing in the library (content-addressed, so an
    id's answer never changes); empty if it cannot be read."""
    try:
        payload = json.loads(library.read(artifact_id).decode("utf-8"))
    except (LibraryError, UnicodeDecodeError, json.JSONDecodeError):
        return frozenset()
    items = [
        *(payload.get("nodes") or [] if isinstance(payload, Mapping) else []),
        *(payload.get("edges") or [] if isinstance(payload, Mapping) else []),
    ]
    return frozenset(str(i.get("id")) for i in items if isinstance(i, Mapping))


def _bound_symbols(raw: Mapping[str, Any]) -> set[str]:
    """The drawing ids a stored hookup binds: pinned valves, knob regulators
    and cabled symbols. Not the engine's channels (``engine.pc``), which no
    drawing draws."""
    engine = {channel for channel, *_ in ENGINE_CHANNELS}
    bound: set[str] = set()
    valves = raw.get("valves")
    if isinstance(valves, Mapping):
        bound |= {str(s) for s in valves.values() if s}
    for knob in raw.get("knobs") or ():
        if isinstance(knob, Mapping):
            bound |= {str(r) for r in knob.get("regulators") or ()}
    for channel in raw.get("channels") or ():
        if isinstance(channel, Mapping) and channel.get("symbol"):
            bound.add(str(channel["symbol"]))
    return bound - engine


def _inherited(artifact: Artifact) -> tuple[str | None, str]:
    """The pre-R005 hookup this upload still wires, and why one is not.

    Saved under the name less its " (n)" (:func:`_legacy_lineage`), which
    every upload of that name shared. It is this drawing's when none of its
    own lineages holds a hookup (or was reset) and every symbol the hookup
    binds is on this drawing; one that names symbols this drawing does not
    have is another drawing's, and is said and left alone. Returns the
    lineage it is under (None if none applies) and a note, or ""."""
    legacy = _legacy_lineage(artifact)
    if legacy is None or any(
        library.record(HOOKUPS, lin) is not None for lin in _lineages(artifact)
    ):
        return None, ""
    raw = (library.record(HOOKUPS, legacy) or {}).get("hookup")
    if not isinstance(raw, Mapping):
        return None, ""
    absent = sorted(_bound_symbols(raw) - _symbols_of(artifact.id))
    if absent:
        return None, (
            f'A hookup saved for {legacy} (the name without its " (n)") is '
            f"another drawing's: it wires {', '.join(absent[:6])}"
            f"{', ...' if len(absent) > 6 else ''}, which this drawing does not "
            "have. The suggested hookup is wired; save one on the Hookup tab to "
            "keep it for this drawing."
        )
    return legacy, ""


def _wired_lineage(artifact: Artifact) -> str:
    """The lineage whose saved hookup the stand runs: its own (or a pull's of
    the same drawing), else the one it inherits (:func:`_inherited`), else
    its own, where a save goes."""
    inherited, _ = _inherited(artifact)
    return inherited or _hookup_lineage(artifact)[0]


def _drawn_knobs(
    diagram: str,
    engine: str,
    fluid_set: str,
    model: Model,
    hookup: Hookup,
    vehicle_only: bool,
) -> dict[str, float]:
    """Where each knob starts on this drawing [psig], by knob id: the
    regulators' drawn settings. Rocket only, the cart's settings are still the
    drawing's, though the cart is not simulated: the COPV fill charges to its
    fill regulator's setting."""
    drawn: dict[str, float] = dict(knob_starts(hookup, model))
    if vehicle_only:
        whole = _assemble(diagram, engine, fluid_set)
        drawn = {**knob_starts(_hookup_for(diagram, whole)[0], whole), **drawn}
    return drawn


def _hookup_for(diagram_id: str, model: Model) -> tuple[Hookup, bool, str]:
    """The drawing's saved hookup, or the twin's suggestion; whether saved; and
    why a saved one was not used, or "".

    A saved hookup that cannot be read falls back to the suggestion like one
    never saved, and used to be indistinguishable from it: the stand ran on a
    different wiring and nothing said so."""
    try:
        artifact = library.get(diagram_id)
    except LibraryError:
        suggested = suggest_hookup(model, Setup().dome_psi, Setup().copv_target_psi)
        return suggested, False, ""
    lineage, shadowed = _hookup_lineage(artifact)
    inherited, problem = _inherited(artifact)
    if inherited is not None:
        lineage = inherited
    stored = library.record(HOOKUPS, lineage)
    if stored is not None and "hookup" in stored:
        try:
            raw = stored.get("hookup")
            unused = (
                f"This drawing also has a hookup saved for {', '.join(shadowed)} "
                f"(the same drawing, pulled from there); the one saved for "
                f"{lineage} is wired."
                if shadowed
                else ""
            )
            if not isinstance(raw, Mapping):
                raise ValueError("it is not a table of pins and knobs")
            hookup = Hookup.from_dict(raw)
            return hookup, True, unused
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            problem = (
                f"This drawing's saved hookup could not be read ({exc}); the "
                "suggested hookup is wired instead. Check the Hookup tab and save "
                "it again."
            )
            logging.getLogger("feed-twin.hookup").warning(
                "hookup for %s unreadable: %s", lineage, exc
            )
    suggested = suggest_hookup(model, Setup().dome_psi, Setup().copv_target_psi)
    return suggested, False, problem


#: Instrument types that read a temperature rather than a pressure.
#:
#: A channel used to be `unit="psi"` for every instrument and its values taken
#: from the pressure field, so a thermocouple plotted as a pressure trace in psi.
THERMAL_INSTRUMENTS = frozenset({"TC", "RTD"})


def _channel_unit(instrument_type: str) -> str:
    return "K" if instrument_type in THERMAL_INSTRUMENTS else "psig"


def _engine_state(chamber: ChamberResult | None) -> EngineState | None:
    if chamber is None:
        return None
    return EngineState(
        chamber_psi=round(psig(chamber.pressure), 3),
        mdot_ox=round(chamber.mdot_oxidiser, 5),
        mdot_fuel=round(chamber.mdot_fuel, 5),
        mixture_ratio=round(chamber.mixture_ratio, 4),
        chamber_temperature_K=round(chamber.combustion.temperature, 1),
        cstar=round(chamber.combustion.cstar, 1),
        thrust_N=round(chamber.thrust, 1),
        isp_s=round(chamber.specific_impulse, 2),
        outside_table=chamber.combustion.extrapolated,
    )


# ------------------------------------------------------------------ session
#
# A stand that exists in time. Everything else in this API answers "what would
# happen if"; this one answers "what is happening". See backend.session.

#: A step that fails is said to the operator as a 422; its traceback is here.
_session_log = logging.getLogger("feed-twin.session")

_SESSIONS: dict[str, Session] = {}
#: Stands held open at once. Each is a whole model and its history in memory.
_SESSION_LIMIT = 12
#: When each session was last touched (time.monotonic()), for eviction.
_TOUCHED: dict[str, float] = {}
#: A stand touched this recently is being watched: a console ticks every
#: 200 ms, and a browser throttles a hidden tab's to about once a second
#: (once a minute after five). A full server of these refuses a new stand
#: rather than close one of them [s]: closing a watched one sent its console
#: to reopen, which closed the next, and so round all of them.
_WATCHED_S = 30.0
#: Why a session id is gone, for the console that asks after it: closed to
#: make room, or replaced by a Reset. Bounded; an unknown id is a restart.
_CLOSED: dict[str, str] = {}


@dataclass
class _Opened:
    """What a session was opened on, for the run record its burns leave."""

    diagram: str
    engine: str
    fluid_set: str
    machine: str
    multiphase: bool
    user: str
    stand: dict[str, Any] | None = None
    """``{id, owner, name, modified}`` when opened from a stand document."""
    burning: bool = False
    recorded: set[float] = field(default_factory=set)
    """Burn start times already recorded: every burnout records every finished
    burn still in the history, so one is recorded once however many follow."""
    kept: list[dict[str, Any]] = field(default_factory=list)
    """The recorded burns, ``{run_id, outcome, series}``, newest last: the
    Engine tab keeps showing a burn after it leaves the session's history."""
    notices: list[str] = field(default_factory=list)
    """Said in the console's notes on every frame: what the stand was opened on
    that the operator should know (a hookup that could not be used). The
    session's own ``assumptions`` reach only the run record."""
    unrecorded: str = ""
    """Why the last burn could not be recorded; cleared once a record lands."""
    lit_t: float | None = None
    """Stand time of the last sample the engine made thrust in, until the burn
    it belongs to is recorded."""
    body: dict[str, Any] = field(default_factory=dict)
    """The setup the session was opened with, as sent: a repro reopens on it."""
    events: list[dict[str, Any]] = field(default_factory=list)
    """Every command and T-0, stamped with stand time, for the repro
    (``/api/session/{id}/repro``). Capped at :data:`REPRO_EVENTS`."""
    commands: list[dict[str, Any]] = field(default_factory=list)
    """The latest commands, stamped with stand time, newest last: a run record
    takes the ones between Fire and the end of its burn (its ``sequence``).
    Kept apart from ``events``, which keeps the first ones once full."""
    tripped: bool = False
    """The stand's trip has been seen, and the burn it ended recorded."""


def _notices(session_id: str) -> list[str]:
    """The backend's notes for a session's console, beside the stand's own."""
    opened = _OPENED.get(session_id)
    if opened is None:
        return []
    return [*opened.notices, *([opened.unrecorded] if opened.unrecorded else [])]


_OPENED: dict[str, _Opened] = {}

#: Recorded burns a session keeps for its Engine tab.
KEPT_BURNS = 20


def _setup(
    settings: Mapping[str, Any], base: Setup | None = None, *, strict: bool = False
) -> Setup:
    """The dials, from whatever the client sent. Anything unsent is kept.

    ``strict``: a value that cannot be read is a 422 naming its row, rather
    than skipped (:func:`backend.tunables.parse_setup`)."""
    try:
        return parse_setup(settings, base, strict=strict)
    except SetupError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _command_setup(session: Session, settings: Mapping[str, Any]) -> dict[str, Any]:
    """The Configuration rows a command changes, read before anything is
    done: one that cannot be read is refused, naming its row, and the stand
    is as it was. A row the stand was built from (ignoring the GSE,
    the pressurant) is a different network, so a fresh stand -- stand.tsx
    reopens for it; sent here it was reverted silently, the echo the only
    sign, and is refused instead."""
    raw = settings.get("setup")
    if raw is not None and not isinstance(raw, Mapping):
        raise HTTPException(
            status_code=422,
            detail="setup is an object of Configuration rows, {row: value}.",
        )
    asked = {
        **dict(raw or {}),
        **({"dome": settings["dome"]} if "dome" in settings else {}),
    }
    wanted = _setup(asked, session.setup, strict=True)
    built = {"ignore_gse": session.gse_ignored, "pressurant": session.setup.pressurant}
    for key, was in built.items():
        if key in asked and getattr(wanted, key) != was:
            label = next(t.label for t in TUNABLES if t.key == key)
            raise HTTPException(
                status_code=409,
                detail=f"{label} is what the stand was built from: Reset to open "
                "a fresh stand with it.",
            )
    return asked


def _operated(session: Session, valve: str) -> str:
    """``valve`` checked: a valve on this drawing a person may take by hand
    (the console's and the P&ID's, the model view's actuators). An unknown id
    was a 200 and listed as held, with nothing to release."""
    if valve in _not_operated(session.model):
        raise HTTPException(
            status_code=409,
            detail="A disconnect is not a valve: nobody opens or shuts it.",
        )
    signal = session.model.built.actuators.get(valve)
    if signal is None or signal.endswith(".dome"):
        raise HTTPException(
            status_code=404, detail=f"No valve {valve!r} on this drawing."
        )
    return valve


def _session(session_id: str) -> Session:
    found = _SESSIONS.get(session_id)
    if found is None:
        raise HTTPException(
            status_code=404,
            detail=_CLOSED.get(session_id)
            or f"No session {session_id} on the server: it was restarted, so "
            "start a new stand.",
        )
    _TOUCHED[session_id] = time.monotonic()
    return found


def _close_session(session_id: str, why: str) -> None:
    """Forget a session, remembering why for whoever asks after it.

    A burn still going is recorded first, as cut short: a Reset, a drawing or
    engine switch or an eviction mid-burn took the burn with it, and every
    burn that lit leaves a run record (H034)."""
    session, opened = _SESSIONS.get(session_id), _OPENED.get(session_id)
    if (
        session is not None
        and opened is not None
        and not opened.tripped
        and (opened.burning or opened.lit_t is not None)
    ):
        # A stand replaced is a Reset, or another drawing, engine or setting
        # that takes a new stand (stand.tsx): the server cannot tell which.
        how = (
            "reset or replaced"
            if "replaced" in why
            else "closed to make room" if "make room" in why else "closed"
        )
        _record_safely(session, opened, session.t, closing=how)
    _SESSIONS.pop(session_id, None)
    _OPENED.pop(session_id, None)
    _TOUCHED.pop(session_id, None)
    _CLOSED[session_id] = why
    while len(_CLOSED) > 200:
        _CLOSED.pop(next(iter(_CLOSED)))


def _make_room() -> None:
    """Close the least recently touched stand when the server is full.

    It used to pop the first one opened, whoever was watching it: a console
    T-0'd and mid-load vanished when someone else opened a stand, and came
    back as a fresh Idle stand with nothing said (D-17). A console being
    watched is touched every tick, so it is the last one this reaches; the
    one closed is told why when it next asks (:data:`_CLOSED`). None is
    closed while it is watched (:data:`_WATCHED_S`): the new stand is refused
    instead, 503."""
    if len(_SESSIONS) < _SESSION_LIMIT:
        return
    oldest = min(_SESSIONS, key=lambda k: _TOUCHED.get(k, 0.0))
    if time.monotonic() - _TOUCHED.get(oldest, 0.0) < _WATCHED_S:
        raise HTTPException(
            503,
            f"The server is full: {len(_SESSIONS)} stands are open and every one "
            "is being watched, so none was closed for this one. Close a console "
            "tab, or try again when one goes idle.",
        )
    _close_session(
        oldest,
        f"No session {oldest} on the server: this stand sat idle and was closed "
        "to make room for another, so a fresh one was opened.",
    )


def _live_knobs(session: Session) -> list[LiveKnobOut]:
    if session.hookup is None:
        return []
    labels = {n.id: n.label or n.id for n in session.model.diagram.nodes}
    return [
        LiveKnobOut(
            id=k.id,
            label=k.label,
            psig=(
                session.setup.dome_psi
                if k.id == DOME
                else (
                    session.setup.copv_target_psi
                    if k.id == CHARGE
                    else session.knobs.get(k.id, k.psig)
                )
            ),
            low=k.low,
            high=k.high,
            regulators=[labels.get(r, r) for r in k.regulators],
        )
        for k in session.hookup.knobs
    ]


def _lockup_psig(
    session: Session,
    tank_id: str,
    inlet_psig: float | None = None,
    loaded_dome: bool = False,
) -> float | None:
    """The regulator lockup feeding a vehicle tank [psig], or None: right now,
    or with the bottle at ``inlet_psig`` (and ``loaded_dome``: the dome at its
    knob's setting, though the dome line is shut). A readout: moves nothing."""
    if tank_id in session.ground:
        return None
    inlet = None if inlet_psig is None else from_psig(inlet_psig)
    lockup = regulator_lockup(session, tank_id, inlet, loaded_dome=loaded_dome)
    # At or under atmosphere the regulator is shut, not locked up: an unloaded
    # dome (its line shut on the pad) has no bias to hold against the supply
    # effect, and "-1.4 psia" let the pad guide call 15 psia tanks pressed.
    if lockup is None or lockup <= ATMOSPHERE:
        return None
    if not loaded_dome:
        # Nor is a dome short of its knob loaded: its spring bias alone holds
        # the outlet at tens of psi, which the guide then took as "pressed".
        # A dome as the knob sets it is the lockup the pad presses to.
        knob = regulator_lockup(session, tank_id, inlet, loaded_dome=True)
        if knob is not None and lockup < knob - DOME_UNLOADED_PSI * PSI:
            return None
    return float(round(psig(lockup), 1))


#: How far under the knob's own lockup a regulator's lockup may sit before the
#: console reads its dome as not loaded [psi]. A display rule, not physics.
DOME_UNLOADED_PSI = 10.0


def _lockup_range(session: Session, tank_id: str) -> list[float] | None:
    """Where a vehicle tank locks up with the COPV charged to its fill setting
    and with it empty [psig]: the range the tank sees as the bottle blows down
    (the supply effect, measured from zero inlet). The dome knob's number."""
    # At the dome the knob sets: in Idle a cart's dome line is shut and the
    # dome reads atmosphere, which put this at "-5 -> 50".
    charged = _lockup_psig(
        session, tank_id, float(session.setup.copv_target_psi), loaded_dome=True
    )
    empty = _lockup_psig(session, tank_id, 0.0, loaded_dome=True)
    return None if charged is None or empty is None else [charged, empty]


def _wired(session: Session) -> list[str] | None:
    """What the stand's DAQ box sees, by drawing id: every symbol on a
    connector and every valve a table row drives (rocket only, a vent row
    finds the tank-top disconnect with no connector of its own). ``None``
    when the hookup is not wired: everything is, as it was before the box."""
    hookup = session.hookup
    if hookup is None or hookup.channels is None:
        return None
    return sorted(
        {c.symbol for c in hookup.channels} | set(session.binding.to_symbol.values())
    )


def _session_out(session: Session, sample: SessionSample) -> SessionOut:
    built = session.model.built
    signals_of = {d: s for d, s in built.actuators.items() if not s.endswith(".dome")}
    return SessionOut(
        id=session.id,
        t=sample.t,
        knobs=_live_knobs(session),
        aliases=session.hookup.names() if session.hookup is not None else {},
        wired=_wired(session),
        # The stand's state, not the frame's. While a run is being computed the
        # frame on display is the one from before the command that started it,
        # and offering its transitions would offer the wrong ones.
        state=session.state,
        reachable=session.machine.targets(session.state),
        converged=sample.converged,
        pressure_psi={
            i.id: round(psig(sample.pressures[i.node]), 2)
            for i in built.instruments
            if i.node in sample.pressures
        },
        # Thermocouples and RTDs read the node they are clipped to, the same way
        # a transducer does. Every instrument gets an entry -- a PT's own node
        # has a temperature too, and a stand that wants it plotted should not
        # need a second symbol to get it.
        temperature_K={
            i.id: round(sample.temperatures.get(i.node, 0.0), 2)
            for i in built.instruments
            if i.node in sample.temperatures
        },
        node_psi={
            d: round(psig(sample.pressures[n]), 2)
            for d, n in built.node_of.items()
            if n in sample.pressures
        },
        flow_kg_s={
            d: round(sum(sample.flows.get(b, 0.0) for b in ids), 5)
            for d, ids in built.branches_of.items()
        },
        open={d: sample.signals.get(s, 0.0) > 0.5 for d, s in signals_of.items()},
        held=session.operator_held,
        tripped=session.tripped,
        overrides_hash=fingerprint(_applied(session.model)),
        gas=_drawn_gas(session),
        tanks=[
            TankOut(
                id=sim.id,
                label=sim.label,
                pressure_psi=round(values["pressure_psi"], 2),
                ullage_temperature_K=round(values["ullage_temperature_K"], 1),
                liquid_mass_kg=round(values["liquid_mass_kg"], 3),
                liquid_temperature_K=round(values["liquid_temperature_K"], 1),
                fill_fraction=round(values["fill_fraction"], 4),
                level_m=round(values["level_m"], 4),
                wall_temperature_K=round(values.get("wall_temperature_K", 0.0), 1),
                surface_temperature_K=round(
                    values.get("surface_temperature_K", 0.0), 1
                ),
                volume_L=round(values.get("volume_L", 0.0), 2),
                side=propellant_side(built.network.nodes[sim.outlet_node].fluid),
                chilling=bool(values.get("chilling", 0.0)),
                fill_flow_g_s=round(values.get("fill_flow_g_s", 0.0), 2),
                load_kg=round(sim.load_target_kg, 3),
                fire_load_kg=session.fire_loads().get(sim.id),
                lockup_psi=_lockup_psig(session, sim.id),
                lockup_range_psi=_lockup_range(session, sim.id),
                mawp_psi=round(psig(sim.mawp), 1) if sim.mawp > 0.0 else None,
            )
            for sim in session.tanks.values()
            for values in [sample.tanks[sim.id]]
        ],
        bottles=[
            TankOut(
                id=b.id,
                label=b.label,
                pressure_psi=round(psig(b.pressure), 1),
                ullage_temperature_K=round(b.volume.temperature(b.state), 1),
                liquid_mass_kg=round(b.state.mass, 3),
                liquid_temperature_K=0.0,
                fill_fraction=round(b.fraction, 4),
                level_m=0.0,
                volume_L=round(b.volume.volume * 1e3, 2),
                mawp_psi=round(psig(b.mawp), 1) if b.mawp > 0.0 else None,
            )
            for b in session.bottles.values()
        ],
        setup=wire_setup(session.setup),
        engine=_engine_state(sample.chamber),
        notes=[*sample.notes, *_notices(session.id)],
    )


def _stand_box_notes(own: Hookup, stand: Stand) -> list[str]:
    """What a stand's own DAQ box has that this drawing cannot -- the
    connectors a save or a view would refuse (``daqbox.problems``): a cable on
    the wrong board, to a symbol the DAQ cannot read or drive, on a board the
    box lacks. The stand opens on it all the same, and says so. A cable to a
    symbol the drawing lost is said once, by what it now does
    (:func:`_lost_note`). Checked against the whole drawing: rocket only, a
    cable to the cart is the box's, not a fault."""
    whole = stand.whole or stand.model
    drawn = {n.id for n in whole.diagram.nodes}
    kept = tuple(c for c in own.channels or () if c.symbol in drawn)
    wrong = daqbox.problems(replace(own, channels=kept), whole)
    out = [_lost_note(own, whole, "The stand's DAQ box")]
    if wrong:
        out.append(
            "The stand's DAQ box has connectors this drawing cannot take (a "
            f"save would refuse them): {' '.join(wrong)} Fix them on the P&ID tab."
        )
    return [n for n in out if n]


@app.post("/api/session", dependencies=READABLE)
async def open_session(
    request: Request,
    diagram: str,
    engine: str = "",
    fluid_set: str = "hotfire",
    machine: str = "diablo",
    multiphase: bool = False,
    body: dict[str, Any] | None = Body(None),
) -> SessionOut:
    """Start a stand. Tanks empty, everything at atmosphere.

    ``multiphase`` lets the property layer decide phase from (p, T). Off: a
    declared liquid is solved as a liquid, so a leg cannot come back as a gas at
    a thirtieth of the density. Not ready for flashing work yet.
    """
    settings = dict(body or {})
    # The stand it is opened from, checked before anything is built, seated or
    # closed: a refused open leaves the server as it was.
    stand_ref = _stand_ref(request, settings.get("stand"))
    # The session this one replaces (a Reset, a new drawing): closed now, not
    # left holding a seat until the server is full.
    replaces = str(settings.pop("replaces", "") or "")
    closed = _CLOSED.get(replaces, "")
    if (taken := _OPENED.get(replaces)) is not None and taken.user != _who(request):
        raise HTTPException(status_code=403, detail="That stand is another user's.")
    if replaces in _SESSIONS:
        _close_session(
            replaces,
            f"No session {replaces} on the server: it was replaced by a fresh "
            "stand.",
        )
    setup = _setup(settings)
    try:
        stand = _stand(
            diagram,
            engine,
            fluid_set,
            machine,
            multiphase,
            vehicle_only=setup.ignore_gse,
            gas=_pressurant_swap(setup.pressurant),
        )
    except HTTPException as exc:
        if exc.status_code == 422:
            _note_unbuildable(diagram, engine, str(exc.detail))
        raise
    # The dome and the COPV fill start where the drawing sets them; the
    # client sends them only when the operator has turned them (or a stand
    # carries them). They used to start at 500 and 4,500 whatever was drawn.
    setup = _setup(
        {
            key: stand.drawn[knob]
            for key, knob in (("dome", DOME), ("copv_target", CHARGE))
            if key not in settings and knob in stand.drawn
        },
        setup,
    )
    hookup, binding, table = stand.hookup, stand.binding, stand.machine
    hookup_notes: list[str] = []
    raw = settings.get("hookup")
    if isinstance(raw, Mapping) and raw:
        # A stand document carries its own hookup: used for this session only,
        # never written over the drawing's saved one. A hookup made for another
        # drawing (the stand was saved on one drawing and the cockpit has
        # moved to another) is not this drawing's: the session opens on the
        # drawing's own hookup and says so, rather than refusing to open.
        try:
            candidate = Hookup.from_dict(raw)
            if setup.ignore_gse:
                candidate = hookup_on_vehicle(candidate, stand.model)
            known = {r.id for r in hookup_regulators(stand.model)}
            stray = sorted({r for k in candidate.knobs for r in k.regulators} - known)
            if stray:
                hookup_notes.append(
                    "The stand's hookup was made for another drawing (it names "
                    f"{', '.join(stray)}); using this drawing's own hookup."
                )
            else:
                hookup = candidate
                table = candidate.machine or _shipped_machine(machine)
                binding = hookup_binding(stand.model, table, hookup)
                hookup_notes.extend(_stand_box_notes(Hookup.from_dict(raw), stand))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            hookup_notes.append(
                f"The stand's hookup could not be read ({exc}); using this drawing's own."
            )
    try:
        session = Session(
            stand.model,
            table,
            binding,
            state=str(settings.get("state") or "Idle"),
            setup=setup,
            hookup=hookup,
        )
    except AssemblyError as exc:
        # A drawing that assembles can still fail to *start* -- a COPV drawn
        # as a tank has no liquid to begin from. Said, not a bare 500.
        _note_unbuildable(diagram, engine, str(exc))
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # The drawing's hookup notes, while it is the drawing's hookup that is wired.
    notices = [
        *(
            [
                "The stand you had open sat idle and was closed on the server to "
                "make room for another; this is a fresh one."
            ]
            if "to make room" in closed
            else []
        ),
        *(stand.notes if hookup is stand.hookup else ()),
        *hookup_notes,
        *session.short_loads(),
        *_rests_open_onto_vehicle(session),
    ]
    session.assumptions.extend(notices)
    # The first frame before the session is kept: a stand whose first step
    # fails is not left on the server half built, holding a seat, for a
    # console that was told it failed (D-14).
    first = session.step(1e-3)
    _make_room()
    _SESSIONS[session.id] = session
    _TOUCHED[session.id] = time.monotonic()
    _OPENED[session.id] = _Opened(
        diagram=diagram,
        engine=engine,
        fluid_set=fluid_set,
        machine=machine,
        multiphase=multiphase,
        user=userdata.store.current_user(request),
        stand=stand_ref,
        notices=notices,
        body=json.loads(json.dumps(settings, default=str)),
    )
    _UNBUILDABLE.pop(diagram, None)
    return _session_out(session, first)


#: Symbols a walk along the drawing stops at: something that shuts, holds a
#: pressure, or only lets flow one way.
_WALK_STOPS = frozenset({"PR", "RV", "CV"})


def _rests_open_onto_vehicle(session: Session) -> list[str]:
    """A sentence for each actuated valve that rests open (its drawing's
    ``failState``) with no state-table row to drive it, and opens a vehicle
    tank through nothing that shuts -- across a mated disconnect included.

    Nothing on the stand ever closes one. LE4 (3) with its cart drawn: FD-ROT
    rests open on the fuel fill line, and through the mated fill disconnect
    it drained the fuel tank in 0.9 s of a 3.9 s burn with nothing said.
    Whether the drawing binds it or draws a check valve is the team's (ADR
    0006); the stand says so. Empty when there is none."""
    built = session.model.built
    diagram = session.model.diagram
    types = {n.id: n.type for n in diagram.nodes}
    labels = {n.id: n.label or n.id for n in diagram.nodes}
    adjacent: dict[str, set[str]] = {}
    for a, b in [*((e.source, e.target) for e in diagram.edges), *built.mated]:
        adjacent.setdefault(a, set()).add(b)
        adjacent.setdefault(b, set()).add(a)
    vehicle = set(session.vehicle_tanks)
    shuts = set(built.actuators) | set(built.hand_valves)
    out: list[str] = []
    for valve in session.binding.uncommanded:
        signal = built.actuators.get(valve, "")
        if (
            not signal
            or signal.endswith(".dome")
            or valve in built.hand_valves
            or built.rest.get(valve, 0.0) < 0.5
        ):
            continue
        reached: set[str] = set()
        seen, frontier = {valve}, [valve]
        while frontier:
            for nxt in adjacent.get(frontier.pop(), ()):
                if nxt in seen:
                    continue
                seen.add(nxt)
                if nxt in vehicle:
                    reached.add(nxt)
                elif not (
                    nxt in shuts
                    or nxt in session.tanks
                    or types.get(nxt) in _WALK_STOPS | SOURCE_TYPES
                ):
                    frontier.append(nxt)
        if reached:
            out.append(
                f"{labels.get(valve, valve)} rests open (its drawing's failState) "
                "and no state-table row drives it, so nothing on the stand shuts "
                f"it; it opens {', '.join(sorted(labels[t] for t in reached))} "
                "with nothing between. Shut it by hand, pin it to a row on the "
                "Hookup tab, or draw what closes it."
            )
    return out


def _note_unbuildable(diagram: str, engine: str, reason: str) -> None:
    """Badge the drawing in the Library when it is the drawing that cannot be
    built: asked again without the engine, so an engine's fault is not
    pinned on a good drawing."""
    if engine:
        try:
            alone = _stand(diagram, "", "hotfire", "diablo")
            Session(alone.model, alone.machine, alone.binding, hookup=alone.hookup)
            return
        except (HTTPException, AssemblyError):
            pass
        except Exception:  # noqa: BLE001 - only a badge rides on this
            return
    _UNBUILDABLE[diagram] = reason


#: Events a session keeps for its repro; a stand driven for hours keeps the
#: first ones, which are the ones that set it up.
REPRO_EVENTS = 5000
#: Commands a session keeps for its run records' sequences: the latest ones,
#: however long the stand has been driven.
RECENT_COMMANDS = 200


def _remember(session_id: str, session: Session, event: dict[str, Any]) -> None:
    """Note an operator's action for the repro, at the stand time it lands."""
    opened = _OPENED.get(session_id)
    if opened is None:
        return
    stamped = {"t": round(session.t, 4), **json.loads(json.dumps(event, default=str))}
    if "command" in stamped:
        command = stamped["command"]
        moves = isinstance(command, Mapping) and any(
            key in command for key in ("setup", "dome", "knob")
        )
        # What the settings were before this command changed them: a run
        # whose operator turned a knob mid-burn records them as they stood at
        # Fire, and its sequence turns the knob at its T+ (:func:`_fired_on`).
        opened.commands.append(
            {**stamped, "was": _settings_now(session)} if moves else stamped
        )
        del opened.commands[:-RECENT_COMMANDS]
    if len(opened.events) < REPRO_EVENTS:
        opened.events.append(stamped)


@app.get("/api/session/{session_id}/repro")
async def session_repro(session_id: str) -> dict[str, Any]:
    """Everything needed to run this stand again somewhere else: the drawing
    and engine themselves (not their ids -- the other machine's library will
    not have them), the setup it was opened with, the hookup it ran, and every
    command and T-0 at its stand time. ``scripts/replay_repro.py`` plays it."""
    session = _session(session_id)
    opened = _OPENED.get(session_id)
    if opened is None:
        raise HTTPException(
            status_code=404, detail="No record of how this stand opened."
        )
    try:
        drawing = json.loads(library.read(opened.diagram))
        drawing_name = library.get(opened.diagram).name
    except (LibraryError, OSError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=f"drawing: {exc}") from exc
    engine: dict[str, Any] | None = None
    if opened.engine:
        try:
            artifact = library.get(opened.engine)
            card = library.attachment(opened.engine, "card")
            engine = {
                "name": artifact.name,
                "filename": artifact.filename,
                "text": library.read(opened.engine).decode("utf-8"),
                "card": json.loads(card) if card else None,
            }
        except (LibraryError, OSError, ValueError):
            engine = None
    last = session.solver_log[-1] if session.solver_log else None
    return {
        "kind": "feedtwin-repro",
        "version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "code": code_version(),
        "opened": {
            "diagram": opened.diagram,
            "drawing_name": drawing_name,
            "engine": opened.engine,
            "fluid_set": opened.fluid_set,
            "machine": opened.machine,
            "multiphase": opened.multiphase,
            "body": opened.body,
        },
        "drawing": drawing,
        # The Drawing tab's overrides the stand was built with, as the store
        # keeps them: the other machine's store has none of them.
        "overrides": _override_inputs(session.model, provenance=True),
        "engine": engine,
        "hookup": session.hookup.to_dict() if session.hookup is not None else None,
        "events": list(opened.events),
        "events_capped": len(opened.events) >= REPRO_EVENTS,
        "end": {
            "t": session.t,
            "state": session.state,
            "tripped": session.tripped,
            "setup": asdict(session.setup),
            "tanks": {
                sim.label: {
                    "pressure_psi": round(psig(sim.pressure), 3),
                    "liquid_kg": round(sim.state.liquid_mass, 5),
                }
                for sim in session.tanks.values()
            },
            "mass_error_kg": last.mass_error_kg if last else 0.0,
            "guard_kg": last.guard_kg if last else 0.0,
            "flags": [f.to_dict() for f in session.watcher.flags],
        },
    }


@app.post("/api/session/{session_id}/tick")
async def tick_session(
    session_id: str, body: dict[str, Any] | None = Body(None)
) -> SessionOut:
    """Advance the stand by ``dt`` seconds.

    Driven by the client rather than a background task, so the stand stops when
    nobody is watching it -- which is what you want from a tab left open, and
    keeps a session from burning CPU forever after its browser is gone.
    """
    session = _session(session_id)
    settings = dict(body or {})
    # Time warp: a tick may carry several steps' worth of stand time, run as
    # consecutive full steps of the session's own size -- nothing is coarsened,
    # it only goes faster when the machine can (a 20-minute LOX load watched at
    # x20). The cockpit drops back to x1 at Fire.
    try:
        asked = float(settings.get("dt") or 0.1)
    except (TypeError, ValueError):
        asked = math.nan
    if not math.isfinite(asked):
        raise HTTPException(
            status_code=422,
            detail=f"A tick's dt is the stand time to run, in seconds; got "
            f"{settings.get('dt')!r}",
        )
    dt = min(max(asked, 0.0), MAX_TICK_S)
    left = dt
    try:
        while True:
            chunk = min(left, MAX_STEP)
            sample = session.step(chunk)
            _record_on_burnout(session, sample)
            left -= chunk
            if left <= 1e-9 or session.tripped or session.state == "Fire":
                break
    except Exception as exc:  # noqa: BLE001 - surfaced verbatim to the operator
        # Said to the operator, and kept for whoever debugs it: a physics
        # crash in a live burn left no traceback on the server.
        _session_log.exception("tick failed for session %s", session_id)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _session_out(session, sample)


#: The most stand time one tick may carry [s]: x20 on a 200 ms tick, with
#: room. A backgrounded tab resumes; it does not catch up an hour.
MAX_TICK_S = 6.0


#: Studies by whose and on which stand, ``"user|stand"`` (:func:`_study_key`).
#: One per server let every viewer watch, and cancel, someone else's study,
#: and refused a second person's with a 409 (D-51). Each keeps its last result.
_STUDIES: dict[str, StudyRunner] = {}
#: The study a person last started, by user: what a status asked without a
#: session shows.
_LAST_STUDY: dict[str, str] = {}


def _study_key(request: Request, session_id: str) -> str:
    """Whose study, on which stand: a session's stand document, or its drawing.
    Without a session, the caller's last study."""
    user = userdata.store.current_user(request)
    opened = _OPENED.get(session_id) if session_id else None
    if opened is None:
        return _LAST_STUDY.get(user, f"{user}|")
    stand = (opened.stand or {}).get("id") or opened.diagram
    return f"{user}|{stand}"


def _study_out(key: str = "") -> StudyOut:
    runner = _STUDIES.get(key) or StudyRunner()
    request = runner.request
    cases = runner.result.cases if runner.result is not None else list(runner.partial)
    return StudyOut(
        running=runner.running,
        progress=round(runner.progress, 3),
        stage=runner.stage,
        error=runner.error,
        stand=request.stand if request else "",
        engine_name=request.engine_name if request else "",
        sweep=request.sweep if request else "",
        horizon_s=request.horizon_s if request else 0.0,
        planned=len(request.cases) if request else 0,
        cases=[StudyCaseOut(**asdict(c)) for c in cases],
        notes=list(runner.result.notes) if runner.result is not None else [],
    )


def _study_outcome(session: Session) -> dict[str, Any]:
    """The study case's burn, totalled as the Engine tab and a run total it."""
    history = list(session.history)
    found = _lit_burns(history, find_probes(session).injector_inlet)
    if not found:
        return {}
    longest = max(found, key=lambda b: b.duration_s)
    model_kind = str(session.model.meta.get("engine_model", ""))
    out = _burn_out(session, history, longest, model_kind).model_dump()
    out.pop("series", None)
    return out


@app.get("/api/study")
async def study_status(request: Request, session: str = "") -> StudyOut:
    """Where your study on this session's stand has got to, and the cases it
    has finished. Someone else's study is theirs: not shown, not cancelled."""
    return _study_out(_study_key(request, session))


def _knob_ranges(session: Session) -> dict[str, tuple[float, float]]:
    """Each knob's range [psig] as this stand holds it: the GSE dial's arc,
    and for the dome and the COPV charge also their Configuration rows, which
    clamp them again -- the narrower of the two is what runs."""
    rows = {t.key: (t.low, t.high) for t in TUNABLES}
    out = {DOME: rows["dome"], CHARGE: rows["copv_target"]}
    for knob in session.hookup.knobs if session.hookup is not None else ():
        low, high = out.get(knob.id, (knob.low, knob.high))
        out[knob.id] = (max(low, knob.low), min(high, knob.high))
    return out


def _on_row(row: Tunable, number: float) -> str:
    """A Configuration row's number as a person reads it: a gauge pressure in
    psia (ADR 0007), anything else in the row's own unit."""
    if row.gauge_wire:
        return str(say(from_psig(number), 1))
    return f"{number:g} {row.unit}".rstrip()


#: A study's horizon when none is sent, and the range it is held to [s].
STUDY_HORIZON_S = (20.0, 1.0, 120.0)


def _horizon(raw: Any) -> float:
    """The study's horizon: unsent is the default; a number is held to the
    range, 0 to its floor (``or 20`` read 0 as unsent); anything else is a
    422 -- 'abc' was a 500 and 'nan' ran, echoed null."""
    default, low, high = STUDY_HORIZON_S
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = math.nan
    if not math.isfinite(value):
        raise HTTPException(
            status_code=422,
            detail=f"The horizon is a number of seconds, {low:g} to {high:g}; "
            f"got {raw!r}",
        )
    return min(max(value, low), high)


@app.post("/api/study")
async def start_study(
    http: Request, body: dict[str, Any] | None = Body(None)
) -> StudyOut:
    """Run a study on the stand a cockpit session has open.

    ``{"session": id, "cases": [...], "horizon_s": s, "sweep": "what x is"}``.
    Every case starts from the session's stand as it is now -- drawing,
    engine, settings, hookup, knobs -- with the case's changes on top
    (:class:`backend.study.StudyCase`). Minutes, not seconds; collected by
    polling this endpoint.
    """
    settings = dict(body or {})
    session_id = str(settings.get("session") or "")
    if not session_id:
        raise HTTPException(
            status_code=422, detail="Open a stand in the cockpit first."
        )
    session = _session(session_id)
    opened = _OPENED.get(session_id)
    if opened is None:
        raise HTTPException(
            status_code=409, detail="Reset the stand, then run the study."
        )
    if session.model.engine is None:
        raise HTTPException(
            status_code=422,
            detail="No engine on this stand: pick one in Library and the study fires it.",
        )
    raw_cases = settings.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise HTTPException(status_code=422, detail="Add at least one case.")
    if len(raw_cases) > 40:
        raise HTTPException(status_code=422, detail="40 cases at most in one study.")
    try:
        cases = tuple(StudyCase.parse(c, i) for i, c in enumerate(raw_cases))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    known = set(session.knobs) | {DOME, CHARGE}
    stray = sorted({k for c in cases for k in c.knobs} - known)
    if stray:
        raise HTTPException(
            status_code=422,
            detail=f"No knob {', '.join(stray)} on this stand. Knobs: "
            f"{', '.join(sorted(known)) or 'none'}.",
        )
    # Inside the range the stand would hold it to, or refused: the dome knob's
    # arc is 0-1,000 psig, its Configuration row clamped 8,000 to 6,000, and
    # the case still said "dome 8,014.7 psia".
    ranges = _knob_ranges(session)
    for i, case in enumerate(cases):
        asked = [*case.knobs.items()]
        if case.copv_psi is not None:
            asked.append((CHARGE, case.copv_psi))
        for knob, value in asked:
            low, high = ranges.get(knob, (0.0, math.inf))
            if not low <= value <= high:
                name = "COPV" if knob == CHARGE and knob not in case.knobs else knob
                raise HTTPException(
                    status_code=422,
                    detail=f"case {i + 1}: {name} {say(from_psig(value), 1)} is "
                    f"outside {say(from_psig(low), 1)} to {say(from_psig(high), 1)}, "
                    "where this stand holds it.",
                )
    keys = {t.key for t in TUNABLES}
    unknown = sorted({k for c in cases for k in c.setup} - keys)
    if unknown:
        raise HTTPException(
            status_code=422, detail=f"No Configuration row {', '.join(unknown)}."
        )
    # Read as the console reads an edit (strict): a case's 'nan' dome ran and
    # reported "dome = nan".
    for i, case in enumerate(cases):
        try:
            parse_setup(case.setup, strict=True)
        except SetupError as exc:
            raise HTTPException(status_code=422, detail=f"case {i + 1}: {exc}") from exc
        # And inside its row, as a knob is inside its arc: a row's number
        # outside it was clamped and run there, the case still saying the
        # number asked ("dome = 8,014.7 psia" burned at 6,014.7).
        for row in TUNABLES:
            setting = case.setup.get(row.key)
            if row.kind != "number" or setting is None:
                continue
            if not row.low <= float(setting) <= row.high:
                raise HTTPException(
                    status_code=422,
                    detail=f"case {i + 1}: {row.label} ({row.key}) "
                    f"{_on_row(row, float(setting))} is outside its row's "
                    f"{_on_row(row, row.low)} to {_on_row(row, row.high)}.",
                )
    horizon = _horizon(settings.get("horizon_s"))
    base = {
        "diagram": opened.diagram,
        "engine": opened.engine,
        "fluid_set": opened.fluid_set,
        "machine": opened.machine,
        "multiphase": opened.multiphase,
        # The stand as it burns: a row that applies on Reset at the value it
        # was built with, not a change still waiting for one (H019) -- each
        # case is a fresh stand, which would take it -- and the dome and
        # charge knobs as set, not as opened (H009).
        "setup": _setup_inputs(session, opened),
        **_hookup_inputs(session),
        "knobs": _knob_inputs(session),
    }
    engine_name = opened.engine
    try:
        engine_name = library.get(opened.engine).name
    except LibraryError:
        pass
    stand = (opened.stand or {}).get("name") or ""
    if not stand:
        try:
            stand = library.get(opened.diagram).name
        except LibraryError:
            stand = opened.diagram
    request = StudyRequest(
        base=base,
        cases=cases,
        horizon_s=horizon,
        sweep=str(settings.get("sweep") or ""),
        stand=str(stand),
        engine_name=engine_name,
    )
    key = _study_key(http, session_id)
    runner = _STUDIES.setdefault(key, StudyRunner())
    if not runner.start(request, _session_from_inputs, _study_outcome):
        raise HTTPException(
            status_code=409,
            detail="Your study on this stand is still running; cancel it or "
            "wait for it to finish.",
        )
    _LAST_STUDY[userdata.store.current_user(http)] = key
    return _study_out(key)


@app.post("/api/study/cancel")
async def cancel_study(request: Request, session: str = "") -> StudyOut:
    """Stop your study now, keeping the cases finished: the one burning is cut
    short and left out, and the study's notes say where. Only your own: a
    study is cancelled by whoever started it."""
    key = _study_key(request, session)
    runner = _STUDIES.get(key)
    if runner is not None:
        runner.cancel()
    return _study_out(key)


@app.post("/api/session/{session_id}/command")
async def command_session(
    session_id: str, body: dict[str, Any] | None = Body(None)
) -> SessionOut:
    """Change state, take a valve by hand or release one, turn a knob, change
    the setup, or skip a load's chilldown (``skip_chill``)."""
    session = _session(session_id)
    settings = dict(body or {})
    # Read before anything is done: a command that cannot be read is refused
    # whole, and the stand is as it was.
    asked = (
        _command_setup(session, settings)
        if "setup" in settings or "dome" in settings
        else None
    )
    knob = settings.get("knob")
    turned: tuple[Any, float] | None = None
    if isinstance(knob, Mapping) and session.hookup is not None:
        found = next((k for k in session.hookup.knobs if k.id == knob.get("id")), None)
        if found is None:
            raise HTTPException(status_code=404, detail=f"No knob {knob.get('id')!r}.")
        try:
            value = float(knob.get("value", ""))
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=422, detail="knob value is a number"
            ) from exc
        # NaN passed the clamp (max(nan, low) is nan): the dial read null and
        # T-0 primed off it.
        if not math.isfinite(value):
            raise HTTPException(
                status_code=422, detail=f"knob value is a finite number; got {value}"
            )
        turned = (found, min(max(value, found.low), found.high))
    valve = _operated(session, str(settings["valve"])) if "valve" in settings else None
    release: str | None = None
    if settings.get("release") is not None:
        # No id, or the console's Release all ('*', stand.tsx): every valve a
        # person holds. '*' was read as a valve called '*' and released none.
        wanted = str(settings.get("release") or "")
        release = "" if wanted in ("", "*") else _operated(session, wanted)
    had = session.setup

    hookup = session.hookup
    aliases = settings.get("aliases")
    if isinstance(aliases, Mapping):
        # Names only: the running stand takes them without reopening.
        # (A session with no hookup drives the dome the old way; an empty
        # hookup would stop that, so it has nowhere to keep names.)
        if hookup is None:
            raise HTTPException(
                status_code=409, detail="This stand has no hookup to name things in."
            )
        named = Hookup.from_dict({"aliases": aliases}).aliases
        hookup = replace(hookup, aliases=named)
    names = settings.get("names")
    if isinstance(names, Mapping):
        # The console's names, live: aliases, and the DAQ box when only what
        # its connectors are called changed. A name a table row goes by is
        # wiring -- renaming a valve's connector moves it off its row -- so
        # that needs a fresh stand, and is refused here rather than half done.
        if hookup is None:
            raise HTTPException(
                status_code=409, detail="This stand has no hookup to name things in."
            )
        try:
            fresh = Hookup.from_dict(
                {
                    "aliases": names.get("aliases") or {},
                    "channels": names.get("channels"),
                }
            )
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        # Names without connectors leave the box as it is.
        channels = fresh.channels if "channels" in names else hookup.channels
        if channels is not None and hookup.channels is not None:
            here = {n.id for n in session.model.diagram.nodes}
            channels = tuple(c for c in channels if c.symbol in here)
        renamed = replace(
            hookup,
            aliases=fresh.aliases,
            channels=channels if hookup.channels is not None else None,
        )
        before = {(c.board, c.slot, c.symbol) for c in hookup.channels or ()}
        after = {(c.board, c.slot, c.symbol) for c in renamed.channels or ()}
        rebound = hookup_binding(session.model, session.machine, renamed).to_symbol
        if before != after or dict(rebound) != dict(session.binding.to_symbol):
            raise HTTPException(
                status_code=409,
                detail="That changes what a state-table row drives; save it to "
                "restart the stand wired the new way.",
            )
        hookup = renamed
    skip = settings.get("skip_chill")
    if skip and skip is not True and str(skip) not in session.tanks:
        raise HTTPException(status_code=404, detail=f"no tank {str(skip)!r}")
    if session.tripped and "state" in settings:
        raise HTTPException(status_code=409, detail=session.tripped)
    if "state" in settings:
        try:
            session.command_state(str(settings["state"]))
        except PermissionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        # A burn is integrated live, like every other state. It used to be
        # computed ahead and replayed: the panel froze on "Running sim..." for
        # ten seconds after Fire -- which read as Fire doing nothing -- and
        # then played back a run the operator could not touch. A stand whose
        # regulator-ullage loop is too stiff for real time now simply runs
        # slower than the wall clock, and the panel says by how much; that is
        # honest and it is never a frozen screen.
    # Everything that can refuse has; only now is the command the stand's.
    _remember(session_id, session, {"command": settings})
    session.hookup = hookup
    if turned is not None:
        found, value = turned
        if found.id == DOME:
            session.setup = _setup({"dome": value}, session.setup)
        elif found.id == CHARGE:
            session.setup = _setup({"copv_target": value}, session.setup)
        else:
            session.knobs[found.id] = value
    if valve is not None:
        try:
            session.set_valve(valve, bool(settings.get("open")))
        except PermissionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    if release is not None:
        session.release(release)
    if skip:
        # True: every vehicle tank still chilling; a tank id: that one.
        try:
            session.skip_chilldown("" if skip is True else str(skip))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    if asked is not None:
        # Read already (_command_setup): what the stand was built from --
        # ignoring the GSE, the pressurant -- is as built.
        session.setup = _setup(asked, session.setup)
        # The tanks were built with the old knobs; a physics toggle that only
        # took effect on the next session was a toggle that did not work.
        session.apply_thermal()

    try:
        first = session.step(1e-3)
    except Exception as exc:
        if session.setup == had:
            raise
        # A value every clamp passes can still be one the stand cannot step
        # with; kept, every tick after failed the same way.
        _session_log.exception("command on %s could not be run", session_id)
        session.setup = had
        session.apply_thermal()
        raise HTTPException(
            status_code=422,
            detail=f"The stand could not run with that setting, so it keeps the "
            f"one it had: {exc}",
        ) from exc
    return _session_out(session, first)


@app.get("/api/session/{session_id}/history")
async def session_history(
    session_id: str, seconds: float = 120.0, max_points: int = 0
) -> RunOut:
    """The trace so far, in the shape the plots already read.

    ``max_points`` thins the window to at most that many samples, evenly,
    keeping the newest. The console integrates at 50 Hz and plots a
    five-minute window; a plot wants a couple of thousand points, not fifteen
    thousand, and the wire does not want them every second and a half.
    """
    session = _session(session_id)
    built = session.model.built
    cutoff = session.t - max(seconds, 1.0)
    kept = [s for s in session.history if s.t >= cutoff]
    events = [
        StateEvent(t=round(b.t, 3), label=b.state)
        for a, b in zip(kept, kept[1:])
        if b.state != a.state
    ]
    if max_points > 0 and len(kept) > max_points:
        stride = -(-len(kept) // max_points)
        kept = kept[::-1][::stride][::-1]
    limits = _channel_limits(session)
    return RunOut(
        message=f"live session, {len(kept)} samples",
        times_s=[s.t for s in kept],
        channels=[
            Channel(
                id=i.id,
                tag=i.tag,
                unit=_channel_unit(i.type),
                values=(
                    [round(s.temperatures.get(i.node, 0.0), 2) for s in kept]
                    if i.type in THERMAL_INSTRUMENTS
                    else [round(psig(s.pressures.get(i.node, 0.0)), 2) for s in kept]
                ),
                **limits.get(i.id, {}),
            )
            for i in built.instruments
        ]
        + [
            c.model_copy(update=limits.get(c.id, {}))
            for c in (
                _engine_channels(kept) if session.model.engine is not None else []
            )
        ],
        events=events,
        balance=_session_balance(session),
    )


@app.get("/api/session/{session_id}/history.csv")
async def session_history_csv(
    session_id: str, seconds: float = 3600.0
) -> PlainTextResponse:
    """The trace at full rate as the Plots tab's CSV (backend/history_csv.py): t_s, state,
    then every channel by its stand name, pressures in psia. What the tab's button saves,
    written here so anyone can fetch it."""
    from backend.history_csv import history_csv

    session = _session(session_id)
    full = (
        await session_history(session_id, seconds=seconds, max_points=0)
    ).model_dump()
    aliases = session.hookup.names() if session.hookup is not None else {}
    # Math.round, as the browser named it: a half rounds up, not to even.
    name = f"hotbench-{session_id}-{math.floor(session.t + 0.5)}s.csv"
    return PlainTextResponse(
        history_csv(full, aliases, session.state),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


#: The chamber's bar turns amber this far over the engine's design chamber
#: pressure, and red this far over: a display band, not a limit of the engine
#: (it has no MAWP on the drawing). Over the absolute pressure, as the design
#: chamber pressure is quoted. The DAQ's fixed 414.7 / 514.7 psia made a
#: nominal 7 kN burn read amber from ignition to burnout.
PC_NOP_OVER_DESIGN = 1.10
PC_MEOP_OVER_DESIGN = 1.25


def _channel_limits(session: Session) -> dict[str, dict[str, Any]]:
    """Each pressure channel's amber and red lines [psig], from what it reads.

    A transducer on a vessel: amber above the operating pressure the drawing
    gives the vessel, red above the pressure the stand trips at (its MAWP).
    The chamber: bands over the engine's design chamber pressure. Anything
    else -- a line, a dome -- is left to the console's guess by tag. The
    guesses were all there was, and a COPV transducer tagged HP-1 read red at
    1,814.7 psia against the propellant tanks' 714.7.

    The lines are gauge, like the channel values they mark; ``limits`` is the
    hover a person reads, in psia (ADR 0007).
    """
    out: dict[str, dict[str, Any]] = {}
    params = {n.id: n.params for n in session.model.diagram.nodes}

    def drawn(vessel_id: str) -> float | None:
        """The vessel's drawn pressure, absolute [Pa]."""
        param = params.get(vessel_id, {}).get("pressure")
        return float(param.si) if param is not None else None

    def gauge(pa: float | None) -> float | None:
        return None if pa is None else round(psig(pa), 1)

    for inst in session.model.built.instruments:
        if inst.type in THERMAL_INSTRUMENTS:
            continue
        for sim in session.tanks.values():
            if inst.node in (sim.ullage_node, sim.outlet_node) and sim.mawp > 0.0:
                nop = drawn(sim.id)
                out[inst.id] = {
                    "nop": gauge(nop) if nop is not None and nop < sim.mawp else None,
                    "meop": gauge(sim.mawp),
                    "limits": f"{sim.label}: "
                    + (
                        f"operating {say(nop, 1)} on the drawing · "
                        if nop is not None
                        else ""
                    )
                    + f"trips at {say(sim.mawp, 1)} (MAWP)",
                }
        for bottle in session.bottles.values():
            if inst.node == bottle.node and bottle.mawp > 0.0:
                nop = drawn(bottle.id)
                out[inst.id] = {
                    "nop": (
                        gauge(nop) if nop is not None and nop < bottle.mawp else None
                    ),
                    "meop": gauge(bottle.mawp),
                    "limits": f"{bottle.label}: "
                    + (
                        f"charged to {say(nop, 1)} on the drawing · "
                        if nop is not None
                        else ""
                    )
                    + f"trips at {say(bottle.mawp, 1)} (MAWP)",
                }
    engine = session.model.engine
    design = (
        getattr(engine, "design_chamber_pressure", 0.0) if engine is not None else 0.0
    )
    if design > 0.0:
        out["engine.pc"] = {
            "nop": gauge(design * PC_NOP_OVER_DESIGN),
            "meop": gauge(design * PC_MEOP_OVER_DESIGN),
            "limits": f"design chamber {say(design)} · amber "
            f"{PC_NOP_OVER_DESIGN - 1:.0%} over, red {PC_MEOP_OVER_DESIGN - 1:.0%} over",
        }
    # A missing NOP falls back on the tag's own, which may sit over a drawn
    # MEOP: say nothing rather than draw red under amber.
    return {k: v for k, v in out.items() if v.get("meop") is not None}


#: How far back the Engine page's O/F split looks for a sample that flowed.
BALANCE_LOOKBACK = 400


def _session_balance(session: Session) -> BalanceOut | None:
    """The O/F split at the newest sample in which both legs flowed.

    A cockpit sample carries the pressures, flows and valve signals of its
    solve, which is all the split needs; it used to be built only for the
    one-shot ``/api/fire`` run, so the cockpit's Engine page never had one.
    Read at the newest flowing sample, so it stays on the page after the mains
    shut -- the last thing the stand did is what a person wants to look at.
    """
    from backend.analysis import mixture_balance

    if session.model.engine is None:
        return None
    history = list(session.history)
    for sample in reversed(history[-BALANCE_LOOKBACK:]):
        if sample.chamber is None or sample.chamber.mdot_total <= 0.0:
            continue
        # A panel, never the frame: whatever the split cannot say about a
        # sample (a leg flowing backwards in an abort) leaves it blank rather
        # than failing /history and freezing the plot.
        try:
            found = mixture_balance(session.model, cast(Any, sample), sample.signals)
            if found is not None:
                return _balance(found)
        except (ValueError, ZeroDivisionError, OverflowError):
            continue
    return None


def _hookup_body(hookup: Hookup) -> HookupBody:
    return HookupBody(
        valves=dict(hookup.valves),
        knobs=[KnobOut(**k.to_dict()) for k in hookup.knobs],
        aliases=dict(hookup.aliases),
        channels=(
            None
            if hookup.channels is None
            else [ChannelOut(**c.to_dict()) for c in hookup.channels]
        ),
        rows=dict(hookup.rows),
        machine=None if hookup.machine is None else hookup.machine.to_dict(),
    )


def _hookup_from_body(body: HookupBody) -> Hookup:
    """A hookup as the API sends it, refused (422) when it contradicts itself."""
    try:
        return Hookup.from_dict(
            {
                "valves": body.valves,
                "knobs": [k.model_dump() for k in body.knobs],
                "aliases": body.aliases,
                "channels": (
                    None
                    if body.channels is None
                    else [c.model_dump() for c in body.channels]
                ),
                "rows": body.rows,
                "machine": body.machine,
            }
        )
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _hookup_out(
    diagram: str,
    engine: str,
    fluid_set: str,
    machine: str,
    vehicle_only: bool = False,
    own: Hookup | None = None,
) -> HookupOut:
    """A drawing's hookup as the panels show it: the saved one or the
    suggestion -- or ``own``, a stand's -- always as a DAQ box (a hookup that
    is not wired comes with the box its matching amounts to), with the state
    table it runs and how that binds."""
    model = _assemble(diagram, engine, fluid_set)
    shipped = _shipped_machine(machine)
    if own is None:
        hookup, saved, _ = _hookup_for(diagram, model)
    else:
        hookup, saved = own, True
    table = hookup.machine or shipped
    b = hookup_binding(model, table, hookup)
    # The model the stand runs, for the rows it acts on by name.
    runs = model
    if vehicle_only:
        # Rocket only (Setup.ignore_gse): the wiring the stand runs is the cut
        # drawing's -- a vent bound to the cart's solenoid is bound to the
        # rocket's capped disconnect instead. The hookup itself stays the whole
        # drawing's, so saving a name from here never drops the cart's knobs
        # and connectors (on_vehicle keeps the vehicle's half at session start).
        cut = _assemble(diagram, engine, fluid_set, vehicle_only=True)
        b = hookup_binding(cut, table, hookup_on_vehicle(hookup, cut))
        # The cart's fill went with the cart: the built-in charge is back.
        runs = cut
    suggested = suggest_hookup(model, Setup().dome_psi, Setup().copv_target_psi)
    return HookupOut(
        lineage=_wired_lineage(library.get(diagram)),
        saved=saved,
        hookup=_hookup_body(daqbox.wiring(hookup, model, table)),
        suggested=_hookup_body(daqbox.wiring(suggested, model, shipped)),
        actuators=list(table.actuators),
        valves=[
            HookupValveOut(id=v.id, label=v.label, page=v.page, role=list(v.role))
            for v in hookup_valves(model)
        ],
        regulators=[
            HookupRegulatorOut(
                id=r.id,
                label=r.label,
                kind=r.kind,
                page=r.page,
                drawn_psig=None if r.drawn_psig is None else round(r.drawn_psig, 1),
            )
            for r in hookup_regulators(model)
        ],
        bound=dict(b.to_symbol),
        unmatched=list(b.unmatched),
        uncommanded=list(b.uncommanded),
        by_role=list(b.by_role),
        by_user=list(b.by_user),
        pages=sorted({n.page or "Main" for n in model.diagram.nodes}),
        mated=[list(pair) for pair in model.built.mated],
        vehicle_only=vehicle_only,
        wired=hookup.wired,
        boards=[BoardOut(id=x.id, label=x.label, kind=x.kind) for x in daqbox.BOARDS],
        symbols=[
            HookupSymbolOut(
                id=x.id,
                label=x.label,
                type=x.type,
                page=x.page,
                kind=x.kind,
                board=x.board,
                ground=x.ground,
            )
            for x in daqbox.symbols(model)
        ],
        machine_shipped=shipped.to_dict(),
        machine_warnings=list(table.warnings),
        builtin=builtin_rows(table, runs),
        problems=_impossible(hookup, model),
    )


@app.get("/api/hookup", dependencies=READABLE)
async def get_hookup(
    diagram: str,
    engine: str = "",
    fluid_set: str = "hotfire",
    machine: str = "diablo",
    ignore_gse: bool = False,
) -> HookupOut:
    """The drawing's DAQ box, state table and knobs: saved, or the twin's
    suggestion. ``ignore_gse``: bound as a rocket-only stand runs it."""
    return _hookup_out(diagram, engine, fluid_set, machine, ignore_gse)


@app.post("/api/hookup/view", dependencies=READABLE)
async def view_hookup(
    diagram: str,
    body: HookupBody,
    engine: str = "",
    fluid_set: str = "hotfire",
    machine: str = "diablo",
    ignore_gse: bool = False,
    check: bool = True,
) -> HookupOut:
    """A hookup that is not the drawing's -- a stand's own -- shown as the
    drawing's would be, and bound the way that stand runs it. Writes nothing,
    but refuses (422) what a save would: the panels check a stand's hookup
    here before keeping it with the stand. ``check=false`` only shows it, with
    what is wrong in ``problems`` -- a stand whose drawing lost a symbol
    still opens in the panels, so the cable can be unplugged."""
    hookup = _hookup_from_body(body)
    if check:
        _refuse_impossible(hookup, _assemble(diagram, engine, fluid_set))
    return _hookup_out(diagram, engine, fluid_set, machine, ignore_gse, own=hookup)


def _impossible(hookup: Hookup, model: Model) -> list[str]:
    """What this drawing cannot have in ``hookup``: a knob on a regulator it
    lacks, a cable on the wrong board or to a symbol that is not here."""
    known = {r.id for r in hookup_regulators(model)}
    stray = sorted({r for k in hookup.knobs for r in k.regulators} - known)
    out = [f"Not regulators on this drawing: {', '.join(stray)}."] if stray else []
    return out + daqbox.problems(hookup, model)


def _refuse_impossible(hookup: Hookup, model: Model) -> None:
    """422 for a hookup this drawing cannot have (``_impossible``)."""
    wrong = _impossible(hookup, model)
    if wrong:
        raise HTTPException(status_code=422, detail=" ".join(wrong))


@app.put("/api/hookup", dependencies=READABLE)
async def save_hookup(
    diagram: str,
    body: HookupBody,
    engine: str = "",
    fluid_set: str = "hotfire",
    machine: str = "diablo",
    ignore_gse: bool = False,
) -> HookupOut:
    """Keep a hookup for this drawing's lineage. New stands open with it.

    Under its own lineage, never the one it inherits (:func:`_inherited`):
    that is every same-named upload's, and a save on 'LE4 (1)' rewired
    'LE4 (3)' (R005)."""
    hookup = _hookup_from_body(body)
    _refuse_impossible(hookup, _assemble(diagram, engine, fluid_set))
    library.put_record(
        HOOKUPS,
        _hookup_lineage(library.get(diagram))[0],
        {"hookup": hookup.to_dict(), "diagram": diagram},
    )
    return _hookup_out(diagram, engine, fluid_set, machine, ignore_gse)


@app.delete("/api/hookup", dependencies=READABLE)
async def reset_hookup(
    diagram: str,
    engine: str = "",
    fluid_set: str = "hotfire",
    machine: str = "diablo",
    ignore_gse: bool = False,
) -> HookupOut:
    """Forget this drawing's saved hookup: back to the twin's suggestion."""
    try:
        artifact = library.get(diagram)
    except LibraryError as exc:
        # It escaped as a 500.
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    own = _hookup_lineage(artifact)[0]
    library.drop_record(HOOKUPS, own)
    # One it would inherit is other drawings' too, so it is left where it is
    # and this drawing marked as reset: it runs the suggestion.
    legacy = _legacy_lineage(artifact)
    if legacy is not None and _holds_hookup(legacy):
        library.put_record(HOOKUPS, own, {"reset": True, "diagram": diagram})
    return _hookup_out(diagram, engine, fluid_set, machine, ignore_gse)


@app.post("/api/statemachine/check")
async def check_state_machine(table: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """What is wrong with a state table being edited: the warnings the twin
    would give it once saved, or why it cannot be read at all."""
    try:
        wrong = _table_shape(table)
        if wrong:
            raise ValueError(wrong)
        machine = machine_from_dict(table)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return {"ok": False, "error": str(exc), "warnings": []}
    return {"ok": True, "error": "", "warnings": list(machine.warnings)}


def _table_shape(table: Mapping[str, Any]) -> str:
    """What is the wrong shape in an edited state table, said by its part, or
    ``""``. Read as it was, a string where a list goes came back as Python's
    own complaint ("'str' object has no attribute 'get'")."""
    states = table.get("states")
    if states is not None and not (
        isinstance(states, list) and all(isinstance(s, Mapping) for s in states)
    ):
        return "states is a list of states, each {name: ...}"
    actuators = table.get("actuators")
    if actuators is not None and not (
        isinstance(actuators, list) and all(isinstance(a, str) for a in actuators)
    ):
        return "actuators is a list of row names"
    for part, says in (
        ("open", "the rows it opens"),
        ("allowed", "the states it may go to"),
    ):
        value = table.get(part)
        if value is not None and not (
            isinstance(value, Mapping)
            and all(isinstance(v, list) for v in value.values())
        ):
            return f"{part} is a table of state -> {says}"
    return ""


@app.get("/api/session/{session_id}/burns")
async def session_burns(session_id: str) -> BurnsOut:
    """Every burn still in the stand's history, oldest first: what the engine
    did, totalled the way Layer X totals a burn."""
    session = _session(session_id)
    history = list(session.history)
    model_kind = str(session.model.meta.get("engine_model", ""))
    if session.model.engine is None:
        return BurnsOut(engine_id="", engine_model="", burns=[])
    inlets = find_probes(session).injector_inlet
    live = [
        _burn_out(session, history, burn, model_kind)
        for burn in _lit_burns(history, inlets)
    ]
    # A recorded burn carries its run and its traces, and stays listed after
    # the history has rolled past it.
    opened = _OPENED.get(session_id)
    kept = list(opened.kept if opened else [])

    def recorded(k: Mapping[str, Any]) -> BurnOut:
        return BurnOut(**{**k["outcome"], "run_id": k["run_id"], "series": k["series"]})

    burns: list[BurnOut] = []
    for out in live:
        # The recorded burn this one is part of, if any: by overlap, not by
        # start alone. Once the history's head is inside a recorded burn,
        # the burn found there is timed from the head with part of its
        # impulse -- listed beside the record, and last, as "Last burn" (H008).
        found = next(
            (
                k
                for k in kept
                if out.start_s <= float(k["outcome"]["end_s"]) + 1e-3
                and out.end_s >= float(k["outcome"]["start_s"]) - 1e-3
            ),
            None,
        )
        if found is None:
            # A trip ends the burn the frozen frame still shows burning.
            burns.append(
                out.model_copy(update={"burning": False}) if session.tripped else out
            )
            continue
        kept.remove(found)
        if round(out.start_s, 3) != round(float(found["outcome"]["start_s"]), 3):
            burns.append(recorded(found))
            continue
        # A recorded burn is over -- a trip records one the frozen frame
        # still shows burning.
        burns.append(
            out.model_copy(
                update={
                    "run_id": found["run_id"],
                    "series": found["series"],
                    "burning": False,
                }
            )
        )
    burns.extend(recorded(k) for k in kept)
    return BurnsOut(
        engine_id=session.model.report.engine,
        engine_model=model_kind,
        burns=sorted(burns, key=lambda b: b.start_s),
    )


def _burn_out(
    session: Session,
    history: list[SessionSample],
    burn: BurnReport,
    engine_model: str,
) -> BurnOut:
    inside = [s for s in history if burn.start_s < s.t <= burn.end_s + 1e-9]
    before = next((s for s in reversed(history) if s.t <= burn.start_s + 1e-9), None)
    first = before or (inside[0] if inside else None)
    last = inside[-1] if inside else None
    # The tank's lowest is read at full flow, like every other minimum on the
    # report: in the first step after Fire a press valve is still opening, and
    # an ullage that sagged while the stand sat in Ready reads at its sag.
    flows = [s.chamber.mdot_total for s in inside if s.chamber is not None]
    median = sorted(flows)[len(flows) // 2] if flows else 0.0
    full = [
        s
        for s in inside
        if s.chamber is not None and s.chamber.mdot_total >= FULL_FLOW_FRACTION * median
    ] or inside
    tanks: list[BurnTankOut] = []
    if first is not None and last is not None:
        built = session.model.built
        for sim in session.tanks.values():
            # The vehicle's: a cart's dewar and transfer tank are not burned
            # from, and read as tanks at -0.0 on the Engine tab (D-19).
            if sim.id not in first.tanks or sim.id in session.ground:
                continue
            tanks.append(
                BurnTankOut(
                    id=sim.id,
                    label=sim.label,
                    side=propellant_side(built.network.nodes[sim.outlet_node].fluid),
                    start_psi=round(first.tanks[sim.id]["pressure_psi"], 1),
                    min_psi=round(
                        min(s.tanks[sim.id]["pressure_psi"] for s in full), 1
                    ),
                    start_kg=round(first.tanks[sim.id]["liquid_mass_kg"], 3) + 0.0,
                    end_kg=round(last.tanks[sim.id]["liquid_mass_kg"], 3) + 0.0,
                )
            )
    r = burn
    return BurnOut(
        start_s=round(r.start_s, 3),
        end_s=round(r.end_s, 3),
        duration_s=round(r.duration_s, 3),
        burning=r.burning,
        impulse_Ns=round(r.impulse_Ns, 1),
        thrust_mean_N=round(r.thrust_mean_N, 1),
        thrust_peak_N=round(r.thrust_peak_N, 1),
        thrust_min_N=round(r.thrust_min_N, 1),
        pc_mean_psi=round(psig(r.pc_mean_Pa), 1),
        pc_min_psi=round(psig(r.pc_min_Pa), 1),
        pc_max_psi=round(psig(r.pc_max_Pa), 1),
        of_mean=round(finite(r.of_mean), 3),
        of_min=round(finite(r.of_min), 3),
        of_max=round(finite(r.of_max), 3),
        isp_s=round(finite(r.isp_s), 1),
        cstar_mps=round(finite(r.cstar_mps), 1),
        oxidiser_kg=round(r.oxidiser_kg, 3),
        fuel_kg=round(r.fuel_kg, 3),
        stiffness_oxidiser_min=round(finite(r.stiffness_oxidiser_min), 3),
        stiffness_fuel_min=round(finite(r.stiffness_fuel_min), 3),
        extrapolated_steps=r.extrapolated_steps,
        steps=r.steps,
        tanks=tanks,
        engine_model=engine_model,
    )


#: The engine's channels on the plots, beside the instruments: id, tag, unit,
#: and how each is read off a sample's chamber. Zero while it is not burning,
#: except those in ``IDLE_READS``.
ENGINE_CHANNELS: tuple[tuple[str, str, str, Any], ...] = (
    ("engine.pc", "PC", "psig", lambda c: round(psig(c.pressure), 2)),
    ("engine.thrust", "Thrust", "N", lambda c: round(c.thrust, 1)),
    ("engine.of", "O/F", "O/F", lambda c: round(c.mixture_ratio, 4)),
    ("engine.mdot_ox", "LOX flow", "kg/s", lambda c: round(c.mdot_oxidiser, 5)),
    ("engine.mdot_fuel", "Fuel flow", "kg/s", lambda c: round(c.mdot_fuel, 5)),
)


#: Channels that read the chamber with the engine out too: its pressure is
#: the site's air then, which the Pc tile shows (13.6 psia on a card with site
#: ambient). A literal zero gauge plotted and exported as 14.7 psia beside it.
IDLE_READS = frozenset({"engine.pc"})


def _engine_channels(kept: list[SessionSample]) -> list[Channel]:
    from feedtwin.session.report import is_burning

    def value(key: str, read: Any, s: SessionSample) -> float:
        if is_burning(s) or (key in IDLE_READS and s.chamber is not None):
            return float(read(s.chamber))
        return 0.0

    return [
        Channel(
            id=key,
            tag=tag,
            unit=unit,
            values=[value(key, read, s) for s in kept],
        )
        for key, tag, unit, read in ENGINE_CHANNELS
    ]


@app.get("/api/session/{session_id}/solver")
async def session_solver(
    session_id: str, seconds: float = 300.0, max_points: int = 2000
) -> SolverOut:
    """Residuals, continuity, chamber closure and the mass balance, per tick.

    Thinned to ``max_points`` by keeping, from each stride, the tick with the
    worst residual -- a spike a plot thins away is the one a person needed to
    see.
    """
    session = _session(session_id)
    log = list(session.solver_log)
    cutoff = session.t - max(seconds, 1.0)
    kept = [r for r in log if r.t >= cutoff]
    if max_points > 0 and len(kept) > max_points:
        stride = -(-len(kept) // max_points)
        kept = [
            max(kept[i : i + stride], key=lambda r: r.residual)
            for i in range(0, len(kept), stride)
        ]
    last = log[-1] if log else None
    throughput = last.crossed_in_kg + last.crossed_out_kg if last else 0.0
    scale = max(throughput, last.inventory_kg if last else 0.0, 1e-9)
    summary: dict[str, float] = {
        "ticks": float(len(log)),
        "unconverged": float(sum(1 for r in log if not r.converged)),
        "worst_residual": max((r.residual for r in log), default=0.0),
        "worst_continuity": max((r.continuity for r in log), default=0.0),
        "worst_chamber_psi": max((r.chamber_residual_psi for r in log), default=0.0),
        "mass_error_kg": last.mass_error_kg if last else 0.0,
        "mass_error_ppm": (last.mass_error_kg / scale * 1e6) if last else 0.0,
        "guard_kg": last.guard_kg if last else 0.0,
        "guard_J": last.guard_J if last else 0.0,
        "throughput_kg": throughput,
        # The leak detector: mass no vessel booked and no boundary carried.
        # The mass error alone counts the guards' own (booked) corrections
        # as lost, and read 178,000 ppm "not kept" on a LOX load whose every
        # gram was accounted for.
        "unexplained_kg": (last.mass_error_kg - last.guard_kg) if last else 0.0,
        "unexplained_ppm": (
            (last.mass_error_kg - last.guard_kg) / scale * 1e6 if last else 0.0
        ),
        "guard_ppm": (last.guard_kg / scale * 1e6) if last else 0.0,
    }
    return SolverOut(
        t=[r.t for r in kept],
        couplings=[r.couplings for r in kept],
        iterations=[r.iterations for r in kept],
        iterations_max=[r.iterations_max for r in kept],
        residual=[r.residual for r in kept],
        continuity=[r.continuity for r in kept],
        converged=[r.converged for r in kept],
        chamber_residual_psi=[r.chamber_residual_psi for r in kept],
        inventory_kg=[r.inventory_kg for r in kept],
        mass_error_kg=[r.mass_error_kg for r in kept],
        guard_kg=[r.guard_kg for r in kept],
        guard_J=[r.guard_J for r in kept],
        crossed_kg=[r.crossed_in_kg + r.crossed_out_kg for r in kept],
        summary=summary,
        flags=[f.to_dict() for f in session.watcher.flags],
    )


# ------------------------------------------------------------------------ runs
#
# Every burn the cockpit fires is kept (backend/runs.py): the inputs it ran on,
# the code, the stand version, the outcome and the solver's own summary. A
# record is written at burnout -- the tick whose sample stops burning -- so
# nobody has to remember to save the one that mattered.

_log = logging.getLogger("feed-twin.runs")


def _stand_ref(request: Request, raw: Any) -> dict[str, Any] | None:
    """The stand a session is opened from, checked: the caller may view it.

    Viewing is the stand store's rule (stardesign ``_can_view``): its owner,
    its share list, and anyone at all for the featured stand -- the one a
    fresh browser opens on. Running a stand changes nothing in it; its burns
    file under the owner. This used to ask for owner or share list only, so
    behind Caddy everyone else's first console came up failed."""
    if not isinstance(raw, Mapping) or not raw.get("id"):
        return None
    viewer = userdata.store.current_user(request)
    owner = slug_user(str(raw["owner"])) if raw.get("owner") else viewer
    doc_id = str(raw["id"])
    record = stands.store.find_record(owner, doc_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"No stand {doc_id!r}")
    shared = record.get("sharedWith") or []
    featured = stands.store.read_featured()
    main = featured is not None and (
        slug_user(str(featured["owner"])),
        str(featured["id"]),
    ) == (owner, doc_id)
    if not (
        main
        or stands.store.open_to_all
        or viewer == owner
        or any(slug_user(str(e)) == viewer for e in shared)
    ):
        raise HTTPException(status_code=403, detail="This stand is not shared with you")
    return {
        "id": doc_id,
        "owner": owner,
        "name": str(record.get("name") or doc_id),
        "updatedAt": str(record.get("updatedAt") or ""),
        "release": str(raw.get("release") or ""),
    }


def _t0(session: Session, sample: SessionSample) -> dict[str, Any]:
    """Where the stand was at the last sample before ignition."""
    return {
        "state": sample.state,
        "tanks": {
            sim.id: {
                "label": sim.label,
                "psig": round(sample.tanks[sim.id]["pressure_psi"], 2),
                "liquid_kg": round(sample.tanks[sim.id]["liquid_mass_kg"], 4),
                "liquid_K": round(sample.tanks[sim.id]["liquid_temperature_K"], 2),
                "ullage_K": round(sample.tanks[sim.id]["ullage_temperature_K"], 2),
            }
            for sim in session.tanks.values()
            if sim.id in sample.tanks
        },
        "bottles": {
            b.id: {"label": b.label, "psig": round(psig(sample.pressures[b.node]), 1)}
            for b in session.bottles.values()
            if b.node in sample.pressures
        },
    }


def _hookup_inputs(session: Session) -> dict[str, Any]:
    """The hookup as a run records it. An edited state table goes under its
    own key, ``machine_table``, so a diff names it apart from the box; the
    Explain ladder still swaps the two together (runs.GROUPS), because the
    box's connector names are the table's rows. A run on the shipped table
    records no ``machine_table`` at all, so it diffs clean against a run
    recorded before tables could be edited."""
    if session.hookup is None:
        return {"hookup": {}}
    raw = session.hookup.to_dict()
    table = raw.pop("machine", None)
    return {"hookup": raw, **({"machine_table": table} if table else {})}


def _override_inputs(
    model: Model, *, provenance: bool = False
) -> dict[str, dict[str, dict[str, Any]]]:
    """The Drawing tab's overrides that took effect on this stand, as a run
    records them: what builds it -- value, unit, provenance -- keyed like the
    store, so a replay applies them as recorded (:func:`_recorded_overrides`).
    Who typed each and why go in the record's notes (:func:`_override_notes`):
    the same number re-entered by somebody else builds the same stand
    (``backend.overrides.fingerprint``). Empty when none: a record of a stand
    with none diffs clean against one written before overrides were kept.

    ``provenance`` adds the reference, who and when: the store's own entry,
    for a repro to put in another machine's store."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for a in _applied(model):
        row: dict[str, Any] = {"value": a.value, "unit": a.unit, "source": a.source}
        if provenance:
            row.update(reference=a.reference, by=a.by, at=a.at)
        out.setdefault(a.element, {})[a.parameter] = row
    return out


def _override_notes(model: Model) -> list[str]:
    return [
        f"Override in force: {a.element} {a.parameter} = {a.value:g} {a.unit} "
        f"({a.source}{', by ' + a.by if a.by else ''}"
        f"{', ' + a.at if a.at else ''}: {a.reference})"
        for a in _applied(model)
    ]


def _recorded_overrides(inputs: Mapping[str, Any]) -> dict[str, Any] | None:
    """A run's overrides as an override-store entry, for its replay; ``None``
    for a record written before they were kept (the store's, as then)."""
    if "overrides" not in inputs:
        return None
    return {
        "params": {
            str(element): {
                str(name): {**dict(o), "reference": "as recorded with the run"}
                for name, o in dict(by_param).items()
            }
            for element, by_param in dict(inputs.get("overrides") or {}).items()
        }
    }


def _card_inputs(model: Model) -> dict[str, Any]:
    """The engine card the stand fires, by the SHA-256 of its bytes, and when
    it was built; empty when it fires the simplified engine."""
    meta = model.meta
    if meta.get("engine_model") != "card" or not meta.get("card_sha256"):
        return {}
    return {"sha256": meta["card_sha256"], "built": meta.get("card_built")}


def _recorded_card(inputs: Mapping[str, Any]) -> str | None:
    """Which card a run's replay fires (``backend.assembly.assemble``'s
    ``card``): the run's by hash, ``""`` for the simplified engine it fired,
    ``None`` for a record written before cards were named."""
    if "card" not in inputs:
        return None
    return str(dict(inputs.get("card") or {}).get("sha256") or "")


def _built_setup(opened: _Opened) -> dict[str, Any]:
    """The settings the session's stand was built from, as the client keys
    them: what it was opened with (the Configuration rows that apply on
    Reset are built into the vessels then, and a change to one on the
    running stand waits for the next)."""
    return wire_setup(_setup(opened.body))


def _setup_inputs(
    session: Session, opened: _Opened, fired: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """The settings a burn ran on: every live row as set, every row that
    applies on Reset as the stand was built. Recording the setup as set put
    a change no vessel had taken in the record, and its replay rebuilt a
    stand that never burned -- and tripped it (H019, H033).

    ``fired``: the settings as they stood at Fire (:func:`_fired_on`), when
    the operator changed one mid-burn; else as they stand now."""
    built = _built_setup(opened)
    waits = {t.key for t in TUNABLES if t.applies == "reset"}
    live = dict(fired["setup"]) if fired else wire_setup(session.setup)
    return {k: built[k] if k in waits and k in built else v for k, v in live.items()}


def _pending_setup(session: Session, opened: _Opened) -> dict[str, Any]:
    """Rows that apply on Reset, changed since the stand was built: set, and
    not what it burns on until it is reset."""
    built, ran = _built_setup(opened), _setup_inputs(session, opened)
    live = wire_setup(session.setup)
    return {k: v for k, v in live.items() if k in built and v != ran[k]}


def _knob_inputs(
    session: Session, fired: Mapping[str, Any] | None = None
) -> dict[str, float]:
    """The knobs as set [psig] -- as they stood at Fire, given ``fired``. The
    dome and the COPV charge are settings (``setup.dome``,
    ``setup.copv_target``): a turn of either sets those, and
    ``Session.knobs`` keeps the value it opened with -- a burn at dome 500
    recorded ``knobs.dome = 535`` beside ``setup.dome = 500`` (H009)."""
    setup = dict(fired["setup"]) if fired else wire_setup(session.setup)
    knobs: dict[str, Any] = dict(fired["knobs"]) if fired else dict(session.knobs)
    live: dict[str, Any] = {DOME: setup.get("dome"), CHARGE: setup.get("copv_target")}
    return {
        k: round(float(v if live.get(k) is None else live[k]), 3)
        for k, v in knobs.items()
    }


def _settings_now(session: Session) -> dict[str, Any]:
    """The settings and the knobs as they stand, as a command finds them."""
    return {"setup": wire_setup(session.setup), "knobs": dict(session.knobs)}


def _fired_on(opened: _Opened, fire_t: float) -> dict[str, Any] | None:
    """The settings a burn was fired on, when the operator has changed one
    since its Fire: what the first such command found (``was``,
    :func:`_remember`). ``None`` when nothing changed them -- they are as they
    stand now.

    A record's settings are read when it is written: when the burn ends, or
    -- an engine out with Fire held -- COLD_FLOW_S after. A dome turned
    mid-burn was recorded at its new value, and the replay -- which turns it
    again at its T+ (``sequence``) -- burned the whole burn there: on the LE4
    stand, dome 535 turned to 435 at T+1.0 s replayed at 5,178 N mean thrust
    against 5,469 N recorded, 5.3 % short. A turn after the burn ended but
    before its record was written is not in its sequence, and is not what it
    was fired on either."""
    return next(
        (
            dict(c["was"])
            for c in opened.commands
            if "was" in c and float(c["t"]) > fire_t
        ),
        None,
    )


def _inputs(
    session: Session,
    opened: _Opened,
    before: SessionSample,
    fired: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """What a burn depended on (the run record's ``inputs``); ``fired``, the
    settings as they stood at Fire when they changed mid-burn
    (:func:`_fired_on`)."""
    return {
        "diagram": opened.diagram,
        "overrides": _override_inputs(session.model),
        "engine": opened.engine,
        "card": _card_inputs(session.model),
        "fluid_set": opened.fluid_set,
        "machine": opened.machine,
        "multiphase": opened.multiphase,
        "setup": _setup_inputs(session, opened, fired),
        **_hookup_inputs(session),
        "knobs": _knob_inputs(session, fired),
        "t0": _t0(session, before),
    }


def _burn_solver(session: Session, start: float, end: float) -> dict[str, float]:
    """The solver's summary over one burn's ticks: whether its numbers were
    converged, and the mass the burn's own steps cannot account for."""
    log = list(session.solver_log)
    inside = [r for r in log if start - 1e-9 <= r.t <= end + 1e-9]
    prior = next((r for r in reversed(log) if r.t < start - 1e-9), None)
    if not inside:
        return {"ticks": 0.0}
    last = inside[-1]
    error = last.mass_error_kg - (prior.mass_error_kg if prior else 0.0)
    guard = last.guard_kg - (prior.guard_kg if prior else 0.0)
    moved = last.throughput_kg - (prior.throughput_kg if prior else 0.0)
    return {
        "guard_kg": guard,
        "unexplained_kg": error - guard,
        "unexplained_ppm": (error - guard) / max(moved, 1e-9) * 1e6,
        "ticks": float(len(inside)),
        "unconverged": float(sum(1 for r in inside if not r.converged)),
        "worst_residual": max(r.residual for r in inside),
        "worst_continuity": max(r.continuity for r in inside),
        "worst_chamber_psi": max(r.chamber_residual_psi for r in inside),
        "mass_error_kg": error,
        "throughput_kg": moved,
        "mass_error_ppm": error / max(moved, 1e-9) * 1e6,
    }


def _burn_series(
    session: Session, history: list[SessionSample], start: float, end: float
) -> dict[str, Any]:
    from feedtwin.session.report import is_burning

    window = [s for s in history if start - 1.0 <= s.t <= end + 1.0]
    keep = run_records.stride_indices(len(window))
    picked = [window[i] for i in keep]

    def engine(read: Any, idle: bool = False) -> list[float]:
        return [
            (
                round(read(s.chamber), 4)
                if s.chamber is not None and (idle or is_burning(s))
                else 0.0
            )
            for s in picked
        ]

    return {
        "t": [round(s.t - start, 4) for s in picked],
        "thrust_N": engine(lambda c: c.thrust),
        # The chamber with the engine out too, as the live channel reads it
        # (IDLE_READS): the site's air, not a literal 0 psig (H013).
        "pc_psig": engine(lambda c: psig(c.pressure), idle=True),
        "of": engine(lambda c: c.mixture_ratio),
        "tanks": {
            sim.id: [round(s.tanks[sim.id]["pressure_psi"], 2) for s in picked]
            for sim in session.tanks.values()
            if sim.id not in session.ground and all(sim.id in s.tanks for s in picked)
        },
        "labels": {
            sim.id: sim.label
            for sim in session.tanks.values()
            if sim.id not in session.ground
        },
    }


def _lit_burns(history: list[SessionSample], inlets: Mapping[str, str]) -> list[Any]:
    """The burns in ``history`` that lit: both propellants in the chamber *and*
    thrust. Both flowing is what totals a burn (feedtwin.session.report); it
    is not what makes one. An Engine Abort's trickle through open mains and a
    Fire off unpressed tanks both put the two propellants in the chamber at a
    few psi and no thrust, and every such run was recorded as a 0 N burn --
    nineteen of them in thirty seconds of an abort (D-01, D-10)."""
    out = []
    for burn in find_burns(history, inlets):
        if burn.thrust_peak_N <= 0.0:
            continue
        out.extend(_lit_parts(history, inlets, burn))
    return out


def _lit_parts(
    history: list[SessionSample], inlets: Mapping[str, str], burn: Any
) -> list[Any]:
    """``burn`` as the engine lit it: one burn per stretch of thrust, split
    where the engine was out for longer than COLD_FLOW_S though both
    propellants kept flowing.

    The engine went out but the propellant did not stop: an abort row with a
    main open trickles on unlit for as long as the stand sits there, so a burn
    ends with its thrust, not with that trickle; a tail-off shorter than
    COLD_FLOW_S is left exactly as totalled. And a burn that lights again in
    the same flow -- Fire after such an abort, or a card's zero-thrust floor
    crossed mid-flow -- is a burn of its own: one start for the whole flow
    was recorded once, cut at the first flame-out, and the re-lit part never
    reached a run record while /burns showed it."""
    lit = [
        s.t
        for s in history
        if burn.start_s < s.t <= burn.end_s + 1e-9
        and s.chamber is not None
        and s.chamber.thrust > 0.0
    ]
    if not lit:
        return [burn]
    stretches: list[list[float]] = [[lit[0], lit[0]]]
    for t in lit[1:]:
        if t - stretches[-1][1] > COLD_FLOW_S:
            stretches.append([t, t])
        else:
            stretches[-1][1] = t
    if len(stretches) == 1 and burn.end_s - lit[-1] <= COLD_FLOW_S:
        return [burn]
    parts = []
    for i, (first, last) in enumerate(stretches):
        final = i == len(stretches) - 1
        # The last stretch runs to the burn's end unless the engine went out
        # for good before it; every other ends at its last thrust.
        end = burn.end_s if final and burn.end_s - last <= COLD_FLOW_S else last
        # The first is the burn's own start; a re-light starts at its flame,
        # timed from the step before (feedtwin.session.report.burns).
        cut = [
            s for s in history if s.t <= end + 1e-9 and (i == 0 or s.t >= first - 1e-9)
        ]
        found = find_burns(cut, inlets)
        part = (
            next((b for b in found if b.start_s == burn.start_s), None)
            if i == 0
            else (found[0] if found else None)
        )
        if part is None:
            continue
        parts.append(
            replace(part, burning=burn.burning if end == burn.end_s else False)
        )
    return parts


def _after_abort(session: Session, history: list[SessionSample], burn: Any) -> str:
    """A note when a burn ran on past an abort, or "": the stand's table can
    leave the mains open in one, and the engine burns on until they shut."""
    for sample in history:
        if burn.start_s < sample.t <= burn.end_s and session.machine.is_abort(
            sample.state
        ):
            return (
                f"The engine burned on {burn.end_s - sample.t:.2f} s after "
                f"{sample.state}: the state table's {sample.state} row leaves a "
                "main open. Fix it on the State machine tab."
            )
    return ""


def _assumed_droop(session: Session) -> str:
    """A note when a vehicle regulator's flow droop is not on the drawing, or
    "". The build's fallback (20 psi at 0.05 kg/s, feedtwin.pid.network
    FALLBACKS) then sets how far the tanks sag under flow, and with it most of
    the He-vs-GN2 difference: a nitrogen burn draws several times the mass
    flow, so it droops several times as far (D-22). Said on every burn it
    shapes, rather than changed: the number is the team's to measure."""
    from feedtwin.comps.regulator import Regulator
    from feedtwin.model.param import Provenance

    labels = {n.id: n.label or n.id for n in session.model.diagram.nodes}
    ground = session.ground
    assumed = []
    for branch_id, branch in session.model.built.network.branches.items():
        component = branch.component
        if not isinstance(component, Regulator) or branch_id in ground:
            continue
        params = getattr(getattr(component, "instance", None), "params", {})
        droop = params.get("flow_droop")
        if droop is not None and droop.source == Provenance.DEFAULT:
            rated = params.get("rated_flow")
            assumed.append(
                f"{labels.get(branch_id, branch_id)} ({droop.value:g} {droop.unit}"
                + (f" at {rated.value:g} {rated.unit}" if rated is not None else "")
                + ")"
            )
    if not assumed:
        return ""
    return (
        f"Regulator droop assumed, not on the drawing: {', '.join(assumed)}. It "
        "sets how far the tanks sag under flow, and most of a helium-vs-nitrogen "
        "difference; measure it and draw it before quoting one."
    )


#: What a run record keeps of a command between Fire and the end of its burn:
#: what moves the stand. Names, chilldown skips and the like do not.
SEQUENCE_KEYS = ("state", "valve", "open", "release", "knob", "setup", "dome")


def _fire_time(opened: _Opened, history: list[SessionSample], burn: Any) -> float:
    """Stand time of the Fire command that lit ``burn``: the last one sent
    before it, else where the history's run of Fire before it began."""
    fired = [
        float(c["t"])
        for c in opened.commands
        if (c.get("command") or {}).get("state") == "Fire"
        and float(c["t"]) <= burn.start_s + 1e-9
    ]
    if fired:
        return fired[-1]
    start = float(burn.start_s)
    for sample in reversed(history):
        if sample.t > burn.start_s + 1e-9:
            continue
        if sample.state != "Fire":
            break
        start = sample.t
    return start


def _burn_sequence(
    opened: _Opened, fire_t: float, end_s: float
) -> list[dict[str, Any]]:
    """What the operator commanded between Fire and the end of a burn, at its
    T+ [s]: a run record's ``sequence``, which its replay repeats."""
    out = []
    for c in opened.commands:
        t = float(c["t"])
        if not fire_t < t <= end_s + 1e-9:
            continue
        moved = {
            k: v for k, v in dict(c.get("command") or {}).items() if k in SEQUENCE_KEYS
        }
        if moved:
            out.append({"t": round(t - fire_t, 3), "command": moved})
    return out


def _end_cause(
    session: Session,
    history: list[SessionSample],
    burn: Any,
    fire_t: float,
    sequence: list[dict[str, Any]],
    closing: str = "",
) -> tuple[str, str]:
    """How ``burn`` ended, as a code and in words: ``trip`` (a vessel over its
    MAWP), ``abort`` or ``operator`` (a state commanded mid-burn), ``burnout``
    (a tank ran dry), ``closed`` (the stand was reset or closed while it
    burned), ``out`` (the engine went out with Fire held)."""
    trip = session.trip
    if trip is not None and burn.start_s < trip.t <= burn.end_s + 1e-6:
        return "trip", str(session.tripped or trip.label)
    # The burn's samples and the one that ended it: the step a tank runs dry
    # on is the first past the burn's last thrust, and Vent with it.
    after = next((s for s in history if s.t > burn.end_s + 1e-9), None)
    inside = [s for s in history if burn.start_s < s.t <= burn.end_s + 1e-9] + (
        [after] if after is not None else []
    )
    left = next((s for s in inside if s.state != "Fire"), None)
    commanded = {
        str(step["command"]["state"]) for step in sequence if "state" in step["command"]
    }
    dry = [
        sim.label
        for sim in session.tanks.values()
        if sim.id not in session.ground
        and any(
            sim.id in s.tanks and s.tanks[sim.id]["liquid_mass_kg"] <= DRY_MASS * 1.01
            for s in inside
        )
    ]
    if left is not None and (
        session.machine.is_abort(left.state) or left.state in commanded or not dry
    ):
        # Commanded: an abort, or a state the operator chose. (Burnout's own
        # Vent comes with a tank dry, and nobody sent it.)
        kind = "abort" if session.machine.is_abort(left.state) else "operator"
        when = next(
            (
                float(step["t"])
                for step in sequence
                if step["command"].get("state") == left.state
            ),
            left.t - fire_t,
        )
        return kind, f"{left.state} commanded at T+{when:.2f} s"
    if dry:
        return (
            "burnout",
            f"{', '.join(dry)} ran dry at T+{burn.end_s - fire_t:.2f} s",
        )
    if closing:
        return (
            "closed",
            f"The stand was {closing} at T+{burn.end_s - fire_t:.2f} s with the "
            "engine still burning.",
        )
    return (
        "out",
        f"The engine went out at T+{burn.end_s - fire_t:.2f} s with Fire held.",
    )


def _record_burns(
    session: Session, opened: _Opened, *, closing: str = ""
) -> list[dict[str, Any]]:
    """Record every finished burn in the history not yet recorded.

    A trip, or ``closing`` (the stand reset or closed: how), finishes the burn
    still going: a tripped stand holds its last frame, burning, for good."""
    if session.model.engine is None:
        return []
    history = list(session.history)
    inlets = find_probes(session).injector_inlet
    model_kind = str(session.model.meta.get("engine_model", ""))
    finishing = bool(closing or session.tripped)
    saved: list[dict[str, Any]] = []
    for burn in _lit_burns(history, inlets):
        key = round(burn.start_s, 3)
        if (burn.burning and not finishing) or key in opened.recorded:
            continue
        burn = replace(burn, burning=False)
        before = next(
            (s for s in reversed(history) if s.t <= burn.start_s + 1e-9), None
        )
        if before is None:
            continue
        fire_t = _fire_time(opened, history, burn)
        sequence = _burn_sequence(opened, fire_t, burn.end_s)
        cause, ended = _end_cause(session, history, burn, fire_t, sequence, closing)
        outcome = {
            **_burn_out(session, history, burn, model_kind).model_dump(),
            "end_cause": cause,
            "ended": ended,
        }
        record = {
            "schema": run_records.SCHEMA,
            "id": run_records.new_id(),
            "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "user": opened.user,
            # Kept in the schema; nothing sets one since the record-on-demand
            # route went (2026-10-08).
            "label": "",
            "stand": opened.stand,
            "code": code_version(),
            "validation": VALIDATION["status"],
            # The gas that pressed it, as built: helium, nitrogen. Outside
            # the inputs, so a diff and the ladder never see it twice (the
            # swap that chose it is `setup.pressurant`).
            "pressurant": _pressurant_of(session),
            "inputs": {
                **_inputs(session, opened, before, _fired_on(opened, fire_t)),
                **({"sequence": sequence} if sequence else {}),
            },
            "outcome": outcome,
            "solver": _burn_solver(session, burn.start_s, burn.end_s),
            "series": _burn_series(session, history, burn.start_s, burn.end_s),
            "clock": {"start_s": burn.start_s, "end_s": burn.end_s},
            "notes": [
                *filter(
                    None,
                    [_after_abort(session, history, burn), _assumed_droop(session)],
                ),
                *_override_notes(session.model),
                *(
                    [
                        "Set but waiting for a Reset, so not what this burn ran "
                        "on: "
                        + ", ".join(f"{k} = {v}" for k, v in pending.items())
                        + "."
                    ]
                    if (pending := _pending_setup(session, opened))
                    else []
                ),
                *list(dict.fromkeys(session.assumptions))[-40:],
            ],
        }
        owner = opened.stand["owner"] if opened.stand else opened.user
        saved.append(run_records.store.save(owner, record))
        opened.recorded.add(key)
        opened.kept.append(
            {
                "run_id": record["id"],
                "outcome": record["outcome"],
                "series": record["series"],
            }
        )
        del opened.kept[:-KEPT_BURNS]
    # Every finished burn in the history is recorded now, including any whose
    # record failed before.
    opened.unrecorded = ""
    return saved


def _pressurant_of(session: Session) -> str:
    """The gas in the vehicle's bottle (a cart's first if the vehicle has
    none), by species name; "" on a stand with no bottle."""
    ground = set(session.ground)
    for bottle in sorted(session.bottles.values(), key=lambda b: b.id in ground):
        return str(bottle.volume.fluid.name).lower()
    return ""


def _record_on_burnout(session: Session, sample: SessionSample) -> None:
    from feedtwin.session.report import is_burning

    opened = _OPENED.get(session.id)
    if opened is None:
        return
    if session.tripped:
        # A trip ends the burn. The stand holds the frame it tripped on --
        # still burning -- for good, so burnout never comes (H003).
        if not opened.tripped:
            opened.tripped = True
            opened.burning, opened.lit_t = False, None
            _record_safely(session, opened, sample.t)
        return
    burning = is_burning(sample)
    if burning and sample.chamber is not None and sample.chamber.thrust > 0.0:
        opened.lit_t = sample.t
    ended = opened.burning and not burning
    # Out, though still flowing: the trickle an abort's open main leaves.
    out = opened.lit_t is not None and sample.t - opened.lit_t > COLD_FLOW_S
    opened.burning = burning
    if not (ended or out):
        return
    saved = _record_safely(session, opened, sample.t)
    # ``lit_t`` is the last *tick* that showed thrust, but the history holds
    # the steps inside it: a flame that went out mid-tick is later there, and
    # the burn reads as still going for a tick or two after ``out``. Keep the
    # clock until the record lands, or the burn is never recorded while an
    # abort's open main keeps the propellant flowing.
    if ended or saved or sample.t - (opened.lit_t or sample.t) > 10.0 * COLD_FLOW_S:
        opened.lit_t = None


def _record_safely(
    session: Session, opened: _Opened, t: float, closing: str = ""
) -> int:
    """:func:`_record_burns`, never stopping the stand over a lost record.
    How many runs it recorded."""
    try:
        return len(_record_burns(session, opened, closing=closing))
    except Exception as exc:  # noqa: BLE001 - a lost record must not stop the stand
        _log.exception("run not recorded for session %s", session.id)
        # ...nor go unsaid: a burn with no record has no provenance, and only
        # the server log knew.
        opened.unrecorded = (
            f"The burn that ended at t = {t:.1f} s was not recorded "
            f"({type(exc).__name__}: {exc}); it is not in Runs."
        )
        return 0


_DRAWN_FLUIDS: dict[str, dict[str, str]] = {}


def _drawn_gas(session: Session) -> str:
    """The drawing's own gas in the vehicle's bottle (a cart's first if the
    vehicle has none), before any swap (``Setup.pressurant``): read off the
    drawing itself, since a swap to the gas already drawn changes nothing and
    cannot be undone from the built stand. "" on a stand with no bottle."""
    opened = _OPENED.get(session.id)
    if not session.setup.pressurant or opened is None:
        return _pressurant_of(session)
    fluids = _DRAWN_FLUIDS.get(opened.diagram)
    if fluids is None:
        try:
            payload = json.loads(library.read(opened.diagram).decode("utf-8"))
            fluids = {
                str(n.get("id")): str((n.get("data") or {}).get("fluid") or "").lower()
                for n in payload.get("nodes", [])
                if isinstance(n, dict)
            }
        except (LibraryError, ValueError):
            fluids = {}
        _DRAWN_FLUIDS[opened.diagram] = fluids
    ground = set(session.ground)
    for bottle in sorted(session.bottles.values(), key=lambda b: b.id in ground):
        if fluids.get(bottle.id):
            return fluids[bottle.id]
        break
    return _pressurant_of(session)


def _pressurant_swap(pressurant: str) -> dict[str, str]:
    """``Setup.pressurant`` as a gas swap (``swap_gases``): the drawing's other
    gas for it, wherever it is declared. Empty: the drawing's gas."""
    if not pressurant:
        return {}
    other = {"helium": "nitrogen", "nitrogen": "helium"}[pressurant]
    return {other: pressurant}


def _session_from_inputs(
    inputs: Mapping[str, Any], pressurant: str | None = None
) -> Session:
    """A fresh session on the stand a run record (or a study) describes: its
    drawing, engine, fluids, settings, hookup and knobs, in Idle, the
    automatic vent at burnout off. The drawing's overrides and the engine's
    card are the record's own where it names them (``overrides``, ``card``),
    not whatever the store holds now; a record (or a study) that does not
    name them builds on the store's.

    ``pressurant`` swaps the gas in the bottle and the press lines (helium or
    nitrogen, whichever the drawing has) for the other; without one, the
    run's own (``Setup.pressurant``). A gas swap, not a cold flow: the engine
    still burns on its card.
    """
    # A record from before the stand took its engine's ambient ran at the
    # standard atmosphere, and replays there.
    asked = {"engine_ambient": False, **dict(inputs.get("setup") or {})}
    setup = replace(parse_setup(asked), auto_vent=False)
    if pressurant:
        setup = replace(setup, pressurant=pressurant)
    stand = _stand(
        str(inputs["diagram"]),
        str(inputs.get("engine") or ""),
        str(inputs.get("fluid_set") or "hotfire"),
        str(inputs.get("machine") or "diablo"),
        bool(inputs.get("multiphase")),
        vehicle_only=setup.ignore_gse,
        gas=_pressurant_swap(setup.pressurant),
        entry=_recorded_overrides(inputs),
        card=_recorded_card(inputs),
    )
    raw = inputs.get("hookup")
    if isinstance(raw, Mapping) and raw and inputs.get("machine_table"):
        raw = {**raw, "machine": inputs["machine_table"]}
    drawn, _, _ = _hookup_for(str(inputs["diagram"]), stand.model)
    hookup = Hookup.from_dict(raw) if isinstance(raw, Mapping) and raw else drawn
    if setup.ignore_gse:
        drawn = hookup_on_vehicle(drawn, stand.model)
        hookup = hookup_on_vehicle(hookup, stand.model)
    known = {r.id for r in hookup_regulators(stand.model)}
    if any(r not in known for k in hookup.knobs for r in k.regulators):
        hookup = drawn
    # The table the run was recorded on, not whatever the drawing has now.
    table = hookup.machine or _shipped_machine(str(inputs.get("machine") or "diablo"))
    session = Session(
        stand.model,
        table,
        hookup_binding(stand.model, table, hookup),
        state="Idle",
        setup=setup,
        hookup=hookup,
    )
    for knob, value in dict(inputs.get("knobs") or {}).items():
        if knob in session.knobs:
            session.knobs[knob] = float(value)
    return session


def _replay_command(session: Session, command: Mapping[str, Any]) -> None:
    """One step of a run's ``sequence``, as the console's command route takes
    it (:func:`command_session`): a state, a valve taken or released, a knob,
    a setting. One the stand refused is refused here too."""
    try:
        if "state" in command:
            session.command_state(str(command["state"]))
        knob = command.get("knob")
        if isinstance(knob, Mapping) and session.hookup is not None:
            found = next(
                (k for k in session.hookup.knobs if k.id == knob.get("id")), None
            )
            if found is not None:
                value = min(max(float(knob.get("value", "")), found.low), found.high)
                if found.id == DOME:
                    session.setup = _setup({"dome": value}, session.setup)
                elif found.id == CHARGE:
                    session.setup = _setup({"copv_target": value}, session.setup)
                else:
                    session.knobs[found.id] = value
        # A disconnect is refused by the route (409), but the run's commands
        # are kept as sent, refusals too; a session takes one by hand, and a
        # capped QD on a rocket-only stand is the vent row's stand-in.
        if "valve" in command and str(command["valve"]) not in _not_operated(
            session.model
        ):
            session.set_valve(str(command["valve"]), bool(command.get("open")))
        if command.get("release") is not None:
            session.release(str(command.get("release") or ""))
        if "setup" in command or "dome" in command:
            built = session.setup
            session.setup = _setup(
                {
                    **dict(command.get("setup") or {}),
                    **({"dome": command["dome"]} if "dome" in command else {}),
                },
                built,
            )
            session.apply_thermal()
            session.setup = replace(
                session.setup,
                ignore_gse=built.ignore_gse,
                pressurant=built.pressurant,
                auto_vent=built.auto_vent,
            )
    except (PermissionError, ValueError, KeyError, TypeError):
        pass


def _replay_plan(
    session: Session, inputs: Mapping[str, Any], horizon_s: float
) -> BurnPlan:
    """The T-0 a run's replay burns from: its tanks' loads and mean pressure,
    the vehicle's bottle at its recorded charge, on the cockpit's grid."""
    t0 = dict(inputs.get("t0") or {})
    tanks = {k: v for k, v in dict(t0.get("tanks") or {}).items() if k in session.tanks}
    pressures = [float(v["psig"]) for v in tanks.values()]
    recorded = dict(t0.get("bottles") or {})
    # The vehicle's bottle, whatever the drawing's order: T-0 records every
    # bottle, the cart's too, and a cart K-bottle drawn first charged the
    # COPV to 6,000 psig (H040).
    ground = set(session.ground)
    bottles = [
        float(v["psig"])
        for _, v in sorted(recorded.items(), key=lambda kv: kv[0] in ground)
    ]
    return BurnPlan(
        tank_psi=sum(pressures) / len(pressures) if pressures else 550.0,
        copv_psi=bottles[0] if bottles else 4500.0,
        loads={k: float(v["liquid_kg"]) for k, v in tanks.items()} or None,
        horizon_s=horizon_s,
        end_on_depletion=True,
        # Where the cockpit's burn it replays ended: a tank empty (DRY_MASS),
        # not BurnPlan's 60 g design residual -- a replay that stopped 60 g
        # early read 0.6 % short of the burn it was replaying (D-80).
        dry_kg=DRY_MASS,
        # The cockpit's grid -- the run's own live step, as the Study burns
        # on (CLAUDE.md: the console runs the study's numerics). BurnPlan's
        # 0.05 s split into two 0.025 s steps put grid error into the
        # replayed-vs-recorded gap (H045).
        dt=session.setup.live_step,
    )


def _replay(
    inputs: Mapping[str, Any], cancelled: Any, *, horizon_s: float
) -> tuple[dict[str, float], list[str]]:
    """One run's inputs, burned headless from its T-0: the ladder's rung.

    The record's settings, hookup and knobs, its tanks loaded to their T-0
    mass, primed at their mean T-0 pressure and settled by the regulators, the
    bottle at its T-0 charge, then Fire for ``horizon_s`` or to depletion,
    with whatever the operator commanded mid-burn (``sequence``) at its T+.
    The cockpit's automatic vent at burnout is off: it would act after the
    window being compared.
    """
    session = _session_from_inputs(inputs)
    plan = _replay_plan(session, inputs, horizon_s)
    # What the operator commanded mid-burn, at its T+ from Fire: an abort, a
    # vent, a knob. Applied after the step that reaches it, as the console's
    # next tick would.
    pending = sorted(
        (dict(step) for step in inputs.get("sequence") or ()),
        key=lambda step: float(step.get("t") or 0.0),
    )

    def commanded(clock: float, sample: SessionSample, firing: bool) -> None:
        while firing and pending and clock >= float(pending[0].get("t") or 0.0) - 1e-9:
            _replay_command(session, dict(pending.pop(0).get("command") or {}))

    trace = run_burn(session, plan, cancelled=cancelled, also=commanded)
    history = list(session.history)
    found = _lit_burns(history, find_probes(session).injector_inlet)
    if not found:
        raise RuntimeError("the replay did not burn: " + "; ".join(trace.notes[-3:]))
    longest = max(found, key=lambda b: b.duration_s)
    out = _burn_out(session, history, longest, "").model_dump()
    numbers = {
        key: float(out[key])
        for key, _, _ in run_records.OUTCOME_KEYS
        if isinstance(out.get(key), (int, float))
    }
    # A run whose card is gone replays on today's: said first, on the rung.
    lost = [
        w
        for w in session.model.report.warnings
        if session.model.meta.get("card_missing") and w.startswith("The engine card")
    ]
    return numbers, [*lost, *trace.notes]


#: Explanations by whose: one each, as studies are (D-51). One for the whole
#: server let anyone watch -- and cancel -- someone else's, and refused a
#: second person's with a 409 (H006).
_EXPLAIN: dict[str, run_records.Explainer] = {}
#: Explanations burning at once on this server: each rung is a headless
#: burn, so a few keep the consoles live where one per person might not.
EXPLAIN_LIMIT = 3


def _explainer(request: Request) -> run_records.Explainer:
    return _EXPLAIN.setdefault(
        userdata.store.current_user(request), run_records.Explainer()
    )


def _sees_stand(viewer: str, owner: str, doc_id: str) -> bool:
    """Whether ``viewer`` may look at the stand ``owner``/``doc_id``, as the
    stands router lets them open it: its owner, its share list, or anyone
    when it is the featured stand."""
    if viewer == owner:
        return True
    record = stands.store.find_record(owner, doc_id)
    if record is None:
        return False
    if getattr(stands.store, "open_to_all", False):
        return True
    if any(slug_user(str(e)) == viewer for e in record.get("sharedWith") or []):
        return True
    featured = stands.store.read_featured()
    return featured is not None and (
        slug_user(str(featured["owner"])),
        str(featured["id"]),
    ) == (owner, doc_id)


def _sees_run(viewer: str, owner: str, record: Mapping[str, Any]) -> bool:
    """A run is seen by whoever sees its stand; one not on a stand, by the
    folder's owner alone (runs.py: "everyone the stand is shared with")."""
    if viewer == owner:
        return True
    ref = record.get("stand") or {}
    return bool(ref.get("id")) and _sees_stand(viewer, owner, str(ref["id"]))


def _run_for(request: Request, run_id: str, owner: str | None) -> dict[str, Any]:
    viewer = userdata.store.current_user(request)
    who = slug_user(owner) if owner else viewer
    record = run_records.store.get(who, run_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"No run {run_id!r}")
    if not _sees_run(viewer, who, record):
        raise HTTPException(
            status_code=403, detail="This run is on a stand not shared with you"
        )
    return record


@app.post("/api/session/{session_id}/t0")
async def session_t0(session_id: str) -> SessionOut:
    """Jump to T-0: tanks loaded, bottle charged to the COPV target, every tank
    at the lockup its regulator gives at the knobs as set, in Ready.

    The pad (fills, chilldown, presses) is skipped -- the same initial
    condition the Study and Layer X burn from (`feedtwin.session.burn.
    jump_to_t0`). What it did goes into the session's assumptions, which the
    run record of the next burn carries as its notes.
    """
    session = _session(session_id)
    # A dome turned past a tank's MAWP primed the tanks over it and tripped
    # the stand on the first frame (D-33). Asked first, at the knobs as set
    # and the bottle at its charge, with nothing moved.
    for tank_id in session.vehicle_tanks:
        sim = session.tanks[tank_id]
        lockup = _lockup_psig(
            session, tank_id, float(session.setup.copv_target_psi), loaded_dome=True
        )
        if lockup is not None and sim.mawp > 0.0 and from_psig(lockup) > sim.mawp:
            raise HTTPException(
                status_code=422,
                detail=f"T-0 would prime {sim.label} at {say(from_psig(lockup), 1)}, "
                f"over its {say(sim.mawp, 1)} MAWP: turn the dome down on the GSE "
                "tab first.",
            )
    # The vehicle's bottles too: T-0 charges them to the COPV target, and one
    # charged over its MAWP tripped the stand on the first frame.
    charge = from_psig(float(session.setup.copv_target_psi))
    for bottle in session.bottles.values():
        if bottle.id not in session.ground and 0.0 < bottle.mawp < charge:
            raise HTTPException(
                status_code=422,
                detail=f"T-0 would charge {bottle.label} to {say(charge, 1)}, over "
                f"its {say(bottle.mawp, 1)} MAWP: turn the COPV fill down on the "
                "GSE tab first.",
            )
    _remember(session_id, session, {"t0": True})
    try:
        t0 = jump_to_t0(
            session,
            copv_psi=session.setup.copv_target_psi,
            fill_fraction=session.setup.full_fraction,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    opened = _OPENED.get(session_id)
    if opened is not None:
        opened.burning = False
    lockups = ", ".join(
        f"{session.tanks[k].label} {say(from_psig(v), 1)}"
        for k, v in t0.lockup_psi.items()
    )
    session.assumptions.append(
        f"Jumped to T-0: tanks primed at {say(from_psig(t0.tank_psi), 1)}"
        + (f" (regulator lockup: {lockups})" if lockups else "")
        + f", bottle at {say(from_psig(session.setup.copv_target_psi), 1)}."
    )
    session.assumptions.extend(t0.notes)
    return _session_out(session, session.step(1e-3))


@app.get("/api/twin/runs")
def list_runs(
    request: Request, stand: str | None = None, owner: str | None = None
) -> list[dict[str, Any]]:
    """Run summaries, newest first: a stand's (in its owner's folder, so the
    people it is shared with see the same list), or your own -- and of
    someone else's folder, only the runs on stands you may see.

    A plain ``def``: it reads the disk, so it runs in the threadpool rather
    than on the loop that ticks every console."""
    viewer = userdata.store.current_user(request)
    who = slug_user(owner) if owner else viewer
    listed = run_records.store.list([who], stand=stand)
    if who == viewer:
        return listed
    seen: dict[str, bool] = {}
    out = []
    for row in listed:
        ref = row.get("stand") or {}
        doc_id = str(ref.get("id") or "")
        if doc_id and doc_id not in seen:
            seen[doc_id] = _sees_stand(viewer, who, doc_id)
        if doc_id and seen[doc_id]:
            out.append(row)
    return out


@app.get("/api/twin/runs/diff")
def diff_runs(
    request: Request,
    a: str,
    b: str,
    owner_a: str | None = None,
    owner_b: str | None = None,
) -> dict[str, Any]:
    """What differs between two runs: every changed input, the code, and the
    outcome, with deltas. Not which input caused it -- that is ``explain``."""
    return run_records.diff(
        _run_for(request, a, owner_a), _run_for(request, b, owner_b)
    )


@app.get("/api/twin/runs/explain")
async def explain_status(request: Request) -> dict[str, Any]:
    """Your explanation: running, or the last one's answer."""
    return dict(_explainer(request).state)


@app.post("/api/twin/runs/explain")
async def explain_runs(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    """Re-run both runs from T-0, then the first with one input group at a time
    taken from the second; the answer is each group's share of the change, and
    the interaction the single swaps leave unexplained."""
    if any(
        not isinstance(body.get(k), (str, type(None))) for k in ("owner_a", "owner_b")
    ):
        raise HTTPException(status_code=422, detail="owner_a and owner_b are names")
    first = _run_for(request, str(body.get("a") or ""), body.get("owner_a"))
    second = _run_for(request, str(body.get("b") or ""), body.get("owner_b"))
    longest = max(
        float((first.get("outcome") or {}).get("duration_s") or 0.0),
        float((second.get("outcome") or {}).get("duration_s") or 0.0),
    )
    horizon = min(max(longest + 1.0, 2.0), 60.0)

    def replay(
        inputs: Mapping[str, Any], cancelled: Any
    ) -> tuple[dict[str, float], list[str]]:
        return _replay(inputs, cancelled, horizon_s=horizon)

    mine = _explainer(request)
    if mine.running:
        raise HTTPException(
            status_code=409,
            detail="Your explanation is still running; cancel it or wait for it.",
        )
    if sum(1 for job in _EXPLAIN.values() if job.running) >= EXPLAIN_LIMIT:
        raise HTTPException(
            status_code=409,
            detail=f"{EXPLAIN_LIMIT} explanations are running on this server; "
            "try again when one finishes.",
        )
    if not mine.start(first, second, replay):
        raise HTTPException(
            status_code=409,
            detail="Your explanation is still running; cancel it or wait for it.",
        )
    return dict(mine.state)


@app.post("/api/twin/runs/explain/cancel")
async def explain_cancel(request: Request) -> dict[str, Any]:
    """Cancel your explanation; nobody else's."""
    mine = _explainer(request)
    mine.cancel()
    return dict(mine.state)


@app.get("/api/twin/runs/{run_id}")
def get_run(request: Request, run_id: str, owner: str | None = None) -> dict[str, Any]:
    return _run_for(request, run_id, owner)


@app.delete("/api/twin/runs/{run_id}")
def delete_run(
    request: Request, run_id: str, owner: str | None = None
) -> dict[str, str]:
    """Delete a run record: the folder's owner only -- the stand's owner for
    a run on a stand, the runner for one that was not. Evidence is never
    edited; a practice burn need not be kept for ever."""
    viewer = userdata.store.current_user(request)
    who = slug_user(owner) if owner else viewer
    if who != viewer:
        _run_for(request, run_id, owner)  # 404 or 403 before the refusal
        raise HTTPException(
            status_code=403,
            detail="Only the stand's owner may delete its runs.",
        )
    if not run_records.store.delete(who, run_id):
        raise HTTPException(status_code=404, detail=f"No run {run_id!r}")
    return {"deleted": run_id}


@app.get("/api/tunables")
async def tunables() -> list[dict[str, Any]]:
    """Every number the twin assumes: label, unit, bounds, what it stands for,
    its default, and whether a change applies live or on the next Reset. The
    current values ride on the session's ``setup`` echo."""
    return describe_tunables()


def _machine_out(
    m: StateMachine, b: Any, edited: bool, builtin: dict[str, str]
) -> StateMachineOut:
    return StateMachineOut(
        name=m.name,
        states=list(m.states),
        transitions={s: m.targets(s) for s in m.states},
        actuators=list(m.actuators),
        bound=dict(b.to_symbol),
        unmatched=list(b.unmatched),
        uncommanded=list(b.uncommanded),
        warnings=list(m.warnings),
        positions={
            state: {
                sid: value > 0.5 for sid, value in b.positions_for(m, state).items()
            }
            for state in m.states
        },
        layout={s: [r, c] for s, (r, c) in m.layout.items()},
        aborts=[s for s in m.states if m.is_abort(s)],
        table=m.to_dict(),
        edited=edited,
        builtin=builtin,
    )


@app.get("/api/statemachine", dependencies=READABLE)
async def state_machine(
    diagram: str,
    engine: str = "",
    fluid_set: str = "hotfire",
    machine: str = "diablo",
    ignore_gse: bool = False,
) -> StateMachineOut:
    """The drawing's states and how they bind to its valves (the vehicle's
    alone with ``ignore_gse``): its own table if somebody edited one, else the
    DAQ's."""
    stand = _stand(diagram, engine, fluid_set, machine, vehicle_only=ignore_gse)
    edited = stand.hookup is not None and stand.hookup.machine is not None
    builtin = builtin_rows(stand.machine, stand.model)
    return _machine_out(stand.machine, stand.binding, edited, builtin)


@app.get("/api/session/{session_id}/statemachine")
async def session_state_machine(session_id: str) -> StateMachineOut:
    """The table a running stand commands and how it is bound -- a stand's own
    hookup included, which the drawing's endpoint cannot see."""
    session = _session(session_id)
    edited = session.hookup is not None and session.hookup.machine is not None
    return _machine_out(session.machine, session.binding, edited, session.builtin)
