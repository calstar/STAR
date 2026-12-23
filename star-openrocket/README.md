# STAR OpenRocket

Renders an Onshape assembly in the browser and computes its centre of mass,
recomputing live as parts are toggled, re-materialled, or given a mass by hand.

Built for checking a rocket's CM against what the CAD claims, without opening
Onshape and without trusting a number nobody can see the derivation of.

## Overview

The app is two halves joined by a pair of files on disk.

A **build** is a batch job. It walks an Onshape assembly, flattens its
subassemblies into a list of part occurrences, fetches per-part mass and
material, tessellates every part studio it touches, and writes two artifacts
into `cache/<documentId>_<workspaceId>_<elementId>/`:

| File | What it is |
|---|---|
| `model.glb` | Indexed triangle meshes, one node per occurrence, each carrying `extras.key` |
| `manifest.json` | Per-part mass, volume, material, world centroid — keyed by the same `key` |

That shared `key` is the only join between geometry and physics, and it is what
lets the viewer answer "what is the CM of just these parts" without any
geometry traversal or a single network request.

The **viewer** loads those two files and does the rest client-side: orbit,
select, hide, override a material or a mass, and watch the CM marker move.

Everything the build learned from Onshape is written to `cache/<model>/raw/`
before it is parsed, so rebuilding the same microversion costs **zero** API
calls.

**Which state of the model gets built.** A workspace link (`/w/`) builds the
model *as it stands now*: the build asks Onshape for the workspace's current
microversion (never from the cache) and pins to it. Paste a `/v/` link to build a
named version, or an `/m/` link to rebuild an exact earlier state offline.

**Mass typed into Onshape counts.** A part whose mass is overridden in its
Onshape properties (the motor, parachutes, shock cords and other space claims)
gets that mass, and the viewer says so; Onshape's per-part mass call ignores
these overrides, so without this the build fails to reconcile against the
assembly total.

### API quota

Onshape bills per request against a finite quota, which shapes several
decisions here and is worth knowing before you use the app:

| Action | API calls |
|---|---|
| Loading a model in the viewer | **0** — served entirely from `cache/` |
| Toggling parts, overriding a mass, recomputing the CM | **0** — all client-side |
| Filtering documents in the picker | **0** — local match over `cache/browse.json` |
| Pressing "search Onshape" in the picker | **1** |
| Expanding a document for the first time | **1** (free on every later visit) |
| Building a model, cold | **7 + 3 × (unique part studios)** |
| Rebuilding the same microversion (`/m/` link) | **0** |
| Rebuilding a `/w/` link nobody has edited since | **1** (asks for the current microversion) |

Measured cold builds: 16 calls for a 3-part assembly, 22 for the 26-part
reference rocket, 39 for a 29-part payload assembly. Every build writes its own
count to `manifest.json` under `build.apiCalls`.

The test suite makes **no** API calls, and cannot: `tests/conftest.py` blocks
`socket.connect` for every test. CI has no credentials at all, and asserts both
facts on every run.

## Architecture

```
  Onshape REST v12
        │  (build only; cached to cache/<model>/raw/)
        ▼
  backend/onshape/
    urls.py ──── parse + resolve to an immutable microversion
    assembly.py ─ flatten subassemblies → occurrence list
    mass.py ───── per-part mass + material (massAsGroup=false)
    tessellate.py facets per part studio
    glb.py ────── weld + index → GLB with per-node extras
    build.py ──── orchestrates the above, writes the manifest
        │
        ▼
  cache/<did>_<wid>_<eid>/{model.glb, manifest.json, raw/}
        │
        │  backend/main.py — FastAPI, serves artifacts + brokers the picker
        ▼
  frontend/  React + three.js — render, select, recompute CM
```

`backend/main.py` also proxies the picker's Onshape lookups and runs builds as
polled background jobs. That means the process holds API credentials and anyone
who can reach port 8002 can spend them, so it binds localhost and **must not be
exposed to a network without authentication in front of it**.

## Directory structure

```
star-openrocket/
├── backend/
│   ├── main.py                  # FastAPI: artifacts, picker, build jobs
│   └── onshape/
│       ├── browse.py            # picker's document/assembly cache
│       ├── build.py             # orchestrator + CLI entrypoint
│       ├── client.py            # auth, rate limit, retry, disk cache
│       ├── urls.py              # URL parse + wvm resolution
│       ├── assembly.py          # assembly walk → occurrences
│       ├── mass.py              # per-part mass + materials
│       ├── tessellate.py        # tessellatedfaces → facets
│       ├── geometry.py          # weld / index helpers
│       └── glb.py               # GLB writer
├── frontend/
│   └── src/
│       ├── App.tsx
│       ├── api/client.ts
│       ├── lib/cm.ts            # weighted-sum centre of mass
│       └── components/viewer/   # Scene, PartList, ModelPicker, ...
├── tests/                       # offline; fixtures are captured live responses
├── cache/                       # gitignored build artifacts
├── setup.sh                     # per-project install (also installs lib/stardesign)
└── dev.sh                       # run both halves
```

## Quick start

```bash
# From the repo root
./setup.sh --star-openrocket      # or: bash star-openrocket/setup.sh
```

Then put an Onshape key pair (https://dev-portal.onshape.com) into the
gitignored `star-openrocket/.env`:

```
ONSHAPE_ACCESS_KEY=...
ONSHAPE_SECRET_KEY=...
```

```bash
cd star-openrocket
./dev.sh                         # backend :8002, frontend :5175
```

Open http://localhost:5175 and pick a model from the header. With an empty
cache, type a name and press **search Onshape** to look it up.

To build from the CLI instead:

```bash
.venv/bin/python -m backend.onshape.build <onshape-assembly-url>
```

Credentials come from `ONSHAPE_ACCESS_KEY` / `ONSHAPE_SECRET_KEY` in the
environment with no defaults — a build with neither set fails immediately
rather than silently producing nothing. They never reach the browser.

## Importing an OpenRocket .ork

**Import OpenRocket .ork** in the model picker turns an .ork into a model like any
Onshape build -- the same `model.glb`, geometry sidecar and `manifest.json` in
`cache/ork_<hash of the file>/` -- so every tab (stability, flight dynamics, full
flight, .ork export) runs on it unchanged. It costs no Onshape quota.

- **Placement and mass follow OpenRocket** (`backend/ork/document.py`): the
  airframe stacks nose to tail; everything else is placed by its axial method
  (top / middle / bottom / after / absolute); bare `auto` radii are resolved the
  way OpenRocket does. Mass overrides, subtree overrides and CG overrides apply as
  in OpenRocket's mass calculator; anything not overridden is weighed from its
  geometry and material. Nose and transition shapes are OpenRocket's formulas
  (`backend/ork/shapes.py`).
- **The motor comes with it.** Each motor configuration is matched to the
  catalogue by the thrust-data digest the .ork stores (by maker and designation
  when the data file is not cached), and the rocket opens with its default motor
  placed where the .ork puts it.
- **Only the airframe and fins are aerodynamic**, as in OpenRocket: internal
  parts are drawn and weighed but never offered as the outer surface.
- **What is not modelled is said, not dropped**: pods and boosters, fin cant,
  motor clusters and the like come back as warnings in the manifest and in the
  picker.

**Compare…** (stability panel) puts the open model beside another -- a CAD build
beside the .ork it should match -- and flags every row that differs: length,
diameters, nose profile, boattail, fins, mass, CG, CP and margins, all measured by
the same code on both sides (`backend/ork/compare.py`, `POST /api/compare`).

`tests/test_ork_openrocket.py::test_imported_ork_matches_openrocket` holds an
imported rocket's mass, CG and CP to OpenRocket's own, in CI's `openrocket-check`
job.

**A stored OpenRocket result may not be this design's.** The importer keeps each
simulation's `status`; OpenRocket writes `uptodate` only when the stored numbers
belong to the design in the file. LE4 SD's said `notsimulated`, and its stored
apogee time (15.7 s) is one no drag level can give that rocket -- re-run it in
OpenRocket before using it as a reference.

**An .ork's custom "damping ratio" expression reads high.** A common one is
`Cdm/(2*sqrt(Il*Ccm))`, with `Cdm` from OpenRocket's *example* `DampingMoment`
extension. That extension measures each component's arm from the nose tip
(`(axialOffset - |CP|)^2`) instead of from the CG, and takes jet damping with the
motor's mass *decrease* (negative) at the motor's CG rather than its nozzle. On
LE4 SD that reads 0.31-0.33 coasting where the pitch-damping ratio is ~0.08. The
formula itself is right; use the Flight Dynamics tab's damping, or C2 with the
arms from the CG.

## Stability at angle of attack

The static margin and the pitch-damping ratio are both slopes at zero angle of
attack, where Barrowman gives a straight tube no lift. At an angle the tube sits in a
crossflow and is pushed sideways like a cylinder in a wind: a force growing as
sin²α, centred on the body's side area, which on a long rocket is well ahead of the
CG. Fin lift only grows as α. Past the **critical angle of attack** the body wins and
the CP crosses the CG; a rocket leaving the rail slowly in a crosswind past that
angle goes sideways at once, whatever its zero-angle margin says. Balancing the two
moments about the CG,

    sin(α_crit) ≈ CNα · SM · d / [1.1 · (A_side / A_ref) · (x_cg − x_side)]

-- fins' restoring power over the body's sail power; dynamic pressure cancels, so
speed only sets the angle a crosswind gives, atan(wind / V).

`backend/onshape/aero/high_aoa.py` computes it with OpenRocket 24.12's own terms
(Galejs body lift, `BODY_LIFT_K = 1.1`, at the planform centre; fins held at their
20° stall). The stability panel shows the critical angle, the margin at 5/10/15°, and
the largest crosswind at a few rail-exit speeds; the Flight Dynamics tab checks the
flown rail exit (its CG and Mach) against it and plots margin against angle. The
6-DOF itself flies linear lift and cannot show this departure: read the rail-exit
check. Excalibur (L/D 19, one-caliber fins) reads 6.9°, so a 3 m/s crosswind at a
25 m/s rail exit tips it past.

## Drag

The 6-DOF flies a named drag model (`backend/onshape/aero/drag.py`), chosen per
design on the Flight Dynamics tab and recorded in the result:

| model | what it is |
|---|---|
| `buildup` (default) | OpenRocket's component buildup with its long-rocket shortcuts replaced by handbook correlations (`drag_buildup.py`) |
| `openrocket-24.12` | OpenRocket's own drag, formula for formula (`drag_openrocket.py`), to compare with what OpenRocket shows |
| `stub` | the fixed Cd(Mach) curve the 6-DOF flew before, to reproduce an old result exactly |

Both real models read the airframe the stability panel uses
(`drag_geometry.from_core`): the body split into nose / tube / boattail with wetted
areas off the profile, the fins' planform and section off the mesh, and anything
standing proud of the tube (lugs, buttons, shrouds) off the CAD skin. A CAD model
records no surface finish, so the design names one (OpenRocket's finish table,
default smooth paint); an imported .ork uses its own per piece, its nose shape, fin
sections and extra fin sets (`manifest["ork"]["drag"]`).

What the buildup changes against OpenRocket, each a cited correlation (see the
module docstring):

- skin friction at each part's own Reynolds number (fins at their mean chord, not
  the rocket's length);
- roughness by Nikuradse's sand-grain regime (smooth below k+ = 5, fully rough above
  70), not "fully rough whenever it is larger";
- Hoerner's body and fin form factors;
- Hoerner's subsonic base drag, which falls with the forebody's boundary layer --
  on a long rocket about a quarter of OpenRocket's;
- base drag only on the annulus outside the nozzle while the motor burns.

On LE4 SD at max speed (Mach 0.47) the buildup gives Cd ~0.33, OpenRocket's model
~0.40, the old stub 0.47. RocketPy evaluates drag as a function of Mach *and*
Reynolds number, so each model is tabulated over both. `POST
/api/models/{id}/drag` returns every model's Cd(Mach) and term breakdown side by
side. Drag moves apogee and max-q; the stability outputs do not depend on it.
`tests/test_drag.py` holds each term to hand calculation, and CI's
`openrocket-check` job holds `openrocket-24.12` to OpenRocket's own
`BarrowmanCalculator`, term by term.

## The OpenRocket tab and ORK vs CAD

The tab after **CAD & Stability** is **OpenRocket**: [`openrocket-web`](../openrocket-web/README.md)'s
workbench -- OpenRocket 24.12's design view (component tree, edit dialogs, side view
with CG/CP, Motors & Configuration, `.ork` open/save) on a pure-Python port of its
physics, held to OpenRocket's own output by that project's tests. It keeps
OpenRocket's light look inside this app's dark shell on purpose.

| | |
|---|---|
| API | openrocket-web's router (`orweb.api`), mounted at **`/api/ork`** by `backend/main.py` -- `/api/ork/health`, `/api/ork/analyze`, `/api/ork/ork/import`, ... (openrocket-web's `docs/SCHEMA.md`, with `/api` read as `/api/ork`) |
| package | `orweb`, installed from `../openrocket-web` (`pip install -e "../openrocket-web[api]"`; setup.sh, dev.sh, CI and `Dockerfile.api` do it) |
| UI | `<OpenRocketWorkbench/>`, compiled from source through the `@openrocket-web` Vite alias (`../../openrocket-web/frontend/src`), like `@stardesign-ui` |
| state | part of the design: the open rocket is the design's `openrocket` field, saved and versioned with it and swapped when the design is. Like every other tab it is **read-only without the checkout** -- the controls are disabled and the workbench refuses edits (`readOnly`), and its own per-browser autosave is off. Audited by `openrocket-web/frontend/src/workbench/{gating,readOnly}.test.*` and `frontend/src/lib/gating.test.ts` |

The tab stays mounted once opened, so its document and undo history survive tab
switches; its shortcuts (Ctrl+Z, Ctrl+S, ...) act only while it is the visible tab.
If `/api/ork` does not answer it says so -- there is no in-browser fallback here.

**ORK vs CAD**, the tab after it, puts the two side by side: the CAD tab's last
stability Compute against the OpenRocket tab's design analysed at the same Mach 0.3
and AoA 0 -- length, diameters, mass, CG, CP, CNα, static margin and the fin
planform, with Δ = ORK − CAD and Δ % highlighted past 2 % / 5 % (0.1 / 0.25 cal for
the margin). Empty is compared with empty and with-motor with with-motor only. **Load
CAD into OpenRocket tab** sends the CAD's own `.ork` export (the Export .ork file)
through `/api/ork/ork/import` into the workbench, so a comparison can start from the
CAD and show what was changed. It replaces the design's OpenRocket document, so it
needs the checkout. The row logic is `frontend/src/lib/orkCompare.ts`.

**Licence.** The OpenRocket tab is GPLv3 code: `orweb` and the workbench are a
derivative of OpenRocket (see [`openrocket-web/LICENSE`](../openrocket-web/LICENSE)).
Hosting the app for the team, as we do, is not distribution and is fine; anyone who
*distributes* the app (the images, or a build of the frontend) does so under the
GPLv3's terms, which then cover the combined work.

## Designs, sharing and checkouts

A **design** is the whole unified config -- the CAD/stability/ascent slice and
the recovery slice together -- saved server-side under your identity, with an
autosaved working copy, throttled microversions, and immutable named releases.
The design bar at the bottom of the header drives all of it.

None of that machinery is this app's own. The server half is
[`lib/stardesign`](../lib/stardesign/README.md) and the client half is
[`lib/stardesign-ui`](../lib/stardesign-ui/README.md), both shared with
EngineDesign, pid-designer and the recovery calculator; what lives here is only
the payload shape (`{"config": <OrkConfig>}`), the route prefix, and where the
live design state sits in React.

| Method & path | Purpose |
|---|---|
| `GET  /api/documents` | list your designs, plus those shared with you |
| `POST /api/documents` | create one `{name, config}` |
| `PATCH /api/documents/{id}` | rename `{name}` (id and storage keys stay fixed) |
| `GET  /api/documents/browse` | everyone else's designs, grouped by owner (the view-only tree) |
| `POST /api/documents/copy` | `{owner, id}` -> your own copy, fresh history, no share list |
| `PUT  /api/documents/{id}/share` | replace the editor list `{sharedWith: [email]}` (whole list, not a delta) |
| `DELETE /api/documents/{id}/share/me` | remove yourself from a design shared with you |
| `GET  /api/users` | who a design can be shared with (see backend/directory.py) |
| `POST /api/documents/{id}/checkout` | take the write token (423 if someone else holds it) |
| `DELETE /api/documents/{id}/checkout` | give it back |
| `GET  /api/documents/{id}/checkout` | who holds it right now |
| `POST /api/documents/{id}/checkout/release` | give it back from the on-close beacon (a beacon cannot send DELETE) |
| `GET  /api/documents/{id}/load` | working copy (freshest); falls back to the latest microversion |
| `POST /api/documents/{id}/autosave` | write the working copy; snapshot once per `OPENROCKET_MICRO_INTERVAL` |
| `POST /api/documents/{id}/flush` | force an immediate microversion (the on-close beacon) |
| `GET  /api/documents/{id}/history` | list microversions |
| `GET  /api/documents/{id}/version/{versionId}` | fetch one microversion |
| `POST /api/documents/{id}/release` | publish an immutable release `{label}` (409 if it exists) |
| `GET  /api/documents/{id}/releases` | list releases |
| `GET  /api/documents/{id}/release/{label}` | fetch one release |

A design is editable only by whoever holds its **checkout**. Opening one never
takes it -- viewing must not block a colleague -- so every tab below the header
is read only until you press Take in the design bar. The checkout returns on its
own after 15 minutes without a save, and on tab close -- but not merely because
you switched tabs or shut the lid. See
[`lib/stardesign`](../lib/stardesign/README.md#checkouts).

The Units tab is deliberately outside that gate: unit preferences are a per-user
display setting stored per user on the server, not part of any design.

There is deliberately **no delete**. Designs are shared and editable by more than
one person, so a delete button is one misclick away from destroying someone
else's work with only a server-admin restore behind it. Cleanup is an admin
operation on the `userdata` volume.

Version history goes to S3 when `OPENROCKET_S3_BUCKET` is set, and to files on
the `USERDATA_DIR` volume otherwise (dev, and prod with no bucket).

## Tests

```bash
cd star-openrocket
.venv/bin/python -m pytest tests/ --timeout=120 --timeout-method=thread -q
```

Fully offline. The fixtures under `tests/fixtures/` are real Onshape responses
captured once and trimmed; regenerate them with `python tests/make_fixtures.py`
after a build. `conftest.py` blocks outbound sockets, so a test that tries to
reach the network fails at the call site instead of spending quota.

## CI

[`.github/workflows/star-openrocket-ci.yml`](../.github/workflows/star-openrocket-ci.yml)
runs on changes under `star-openrocket/` (and `lib/stardesign*`, and `openrocket-web/`, which the OpenRocket tab is built from):

| Job | What it checks |
|---|---|
| Python tests | The pytest gate, offline |
| Offline guarantee | That credentials are absent and required, and the socket block still bites |
| Backend smoke | `backend.main` imports with no credentials |
| Frontend | `tsc -b && vite build`, then `vitest` (design audits, the ORK vs CAD rows) |

No Onshape credentials are configured for this workflow, deliberately.
