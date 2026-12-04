# feedtwin changelog

The physics library under feed-twin and EngineDesign's Layer X. Versioned in
`feedtwin/__init__.py`; every release here says what moved a number, by how much,
and which test or benchmark holds it. Format: newest first. A change that moves a
result names it under **Changed results**; a reader comparing two runs should
be able to find why they differ.

## Unreleased — 2026-12-02: the stand sits in its engine's air

### Changed results
- **The stand's ambient is the engine's** (`Setup.engine_ambient`, on by default;
  the team, 2026-12-02). An engine states the ambient it was sampled at (a card's
  site, Layer X's elevation). Every vent end, open vessel and the unlit chamber now
  sit there; before, one constant was both the gauge zero and the stand's air, and a
  card at 94.07 kPa idled its chamber at 13.64 psia beside tanks vented to 14.70.
  Moved, on the sample LE4 stand: an empty or vented vessel reads -1.05 psig (13.64
  psia) where it read 0.00. Not moved: a T-0 burn (tanks primed at lockup, the
  chamber already the card's): 3.834 s, 23,591.9 N s, 6152.9 N mean before and after.
  Off, or with an engine that states no ambient (the simplified engine, a card at
  sea level), nothing moves: `test_the_engines_air_changes_nothing_it_has_nothing_to_say_about`.
  `burn_setup` pins it off, so the benchmark study is the scheme it was stated at.
- The gauge zero is not the stand's air: `gauge.ATMOSPHERE`, every drawn and wire
  conversion, burst over the safety factor and a relief set against MAWP stay on the
  standard atmosphere, as the DAQ's zero is (ADR 0004).

### Changed
- `Session.ambient` carries the stand's air to `TankSim`, `BottleSim`, the lockup
  floor (`burn.py`) and the watcher's open-path and air checks; the module constant
  `core.AMBIENT` no longer does physics. A refactor first, bit for bit, then the switch.

## Unreleased — 2026-11-02: component numerics (review round 2)

### Changed results
- **A gas valve is IEC 60534-2-1** (`Valve`, `ValveCd`; R035). Below the choke it
  was the incompressible Cv law (Y = 1) under a separately calibrated ceiling, and the
  two never met: a Cv 4 valve on 500 psia nitrogen passed 1.52x IEC at 140 psia
  downstream and 36 % *less* at 130 -- a vent sped up as its tank fell, and some
  networks had two converged answers. The ceiling also read fluids' Q at 15 degC where
  fluids states 0 degC (5.4 % low); Tier 1.3 agreed to 1e-6 because its reference made
  the same assumption. A gas-priced node now goes through `iec_gas.GasCv`, the relief
  valve's and the seat's adapter: within 0.112 % of `size_control_valve_g` at every
  drop (Cv_to_K against N9), monotone and continuous into the choke. Moved: Tier 2.1
  GN2 t = 1 s 459.11 -> 458.96, t = 4 s 483.08 -> 482.78, COPV 576.9 -> 577.7 psig
  (inside tolerance; helium < 0.1); Tier 2.3 Pc 399.92 -> 399.84 psia; LE4 (3) T-0
  burn impulse 23158.1 -> 23157.5 N s, peak 6236 -> 6233 N, COPV at burnout 1212.7 ->
  1212.1 psia; its post-burnout vent runs faster choked and slower subcritical (LOX
  171.0 -> 165.6 psia at t = 5 s, 30.9 -> 36.5 at t = 8 s). Ox Fill on LE4 (3): chill
  peak 17.5 -> 17.7 psia. Benchmark 1.3 now also checks 30 sub-choke points.
- **The pressurant is gas wherever it is drawn** (`build_network` 4c; R034). Nodes on
  the cart side of a mated vent QD were neither in the pressurant reach nor painted
  with a tank's contents and fell to the temperature rule; GN2 vented off a chilling
  LOX tank was priced as liquid nitrogen (414-730 kg/m^3 against ~2.7) once it passed
  126.2 K. LE4 (3) Ox Fill at 221 s: LOX tank 14.9 -> 15.8 psia, 241 s 14.8 -> 15.7 (the
  vent's back-pressure no longer vanishes). Six such nodes on LE4 (3), sixteen on the
  rocket-and-GSE fixture.
- **Reverse flow is priced at the node it comes from, and chokes** (`_branch_row`,
  `HydraulicComponent.symmetric`; R036). A valve drawn against its flow passed 3-8x
  less (0.47 against 3.81 kg/s at 3000 psia) and never choked. Symmetric components
  (pipe, fitting, bend, hose, orifices, valve, segmented, measured) mirror; check valve,
  regulator, relief and injector keep their drawn direction. Nothing moves on LE4's
  burn or Tier 2.1.
- **Crane f_T multiples are of `ft_Crane(D)`**, and a segment tee is Crane's unsplit
  tee, 20 f_T run / 60 f_T branch (R042). A 30 f_T elbow in 9.5 mm read 0.55-1.09
  against 0.885; the branch tee 0.41 against 1.77. No shipped drawing uses these kinds.
- **The near-critical table guard reaches 2.5 p_c and T_c + 30 K** (R045), from a
  measured table-vs-HEOS map: nitrogen just outside the old band read density 3.7 %,
  cp/cv 14 %, viscosity 15 % off; the worst left outside is now 0.22 % / 0.97 % / 3.9 %.

### Fixed
- **A check valve short of cracking and a regulator inside its lockup rise are shut,
  not rootless** (R038). Both stepped their branch at zero flow and every solve with
  the far side inside the step failed. The check valve gets the regulator's closure
  (ceiling 0 while 0 <= dp < crack); the lockup rise ramps out at the droop's own rate
  and the shut band is taken from lockup. No rise, bit-identical (both study drawings
  declare 0; LE4 none).
- **A measured curve off its ends is continued (dp ~ mdot^2) and flagged, never
  fatal** (`MeasuredElement`; R039); the stub back-fill's zero-flow call is guarded.
- **A steady solve's report describes that solve** (R044): diagnostics carry the
  solve's signals, and `choked_branches` is filled.
- **A bend fitting hands fluids its angle in degrees** (R041; K 0.018 -> 0.229 at 90
  deg), and **lineType `bend` builds** (R047).
- **An injector card read off its hull counts as extrapolated** (R046; the step's
  flag, as the chamber's already was).
- **Out-of-range use is said**: a regulator past its rated flow (R040, a
  `rated_flow` envelope warning naming the multiple and the droop; `check()` flags an
  assumed rated_flow), and an unsized QD priced as an elbow (R043, one build warning
  naming each; LE4 (3) has eight).

### Deferred
- **R037, a liquid valve's false gas ceiling.** A network-priced liquid carries its
  cp/cv, and the plain valve still applies the old "sonic" ceiling to anything not
  priced as a gas (LOX to atmosphere at 0.69x the IEC liquid law). Gating it on
  `is_gas` is a one-line component change, but on a drawing with no engine model the
  session holds the chamber at ambient for the coupling step the mains open
  (`Session._chamber` reads "lit" from the previous step's flows); the false ceiling is
  what keeps that step from emptying the LOX tank (LE4 (6): 8.9 kg gone in 0.5 s at
  18 kg/s, liquid refused, the watcher's "Liquid from nowhere"). Needed first: close
  the no-engine chamber within the step. Two strict xfails in `test_gas_choking.py`.
- **`dewar_fill_cv` against the IEC vent.** The team's 0.019 was calibrated against
  the old vent law; on `test_dewar_load`'s stand it now peaks at 44.75 psig, not ~30
  (0.014: 33.7, 0.012: 28.6). LE4 (3) does not move. A strict xfail holds it until the
  team recalibrates (and feed-twin's tunables text quotes the old peaks).
- **A default coefficient for an unsized QD** (R043): said, not chosen.

## Unreleased — 2026-11-02: the session on LE4 (3) (production pass)

### Fixed
- **Only the vehicle's tanks end a burn or hold a cold-flow chamber**
  (`Session._burnout_check`, `Session._chamber`). Both counted every tank on the
  stand, cart included: a cart transfer tank the loads had left dry sent every Fire
  to Vent at T+0.00 s with both flight tanks full ("Burnout at T+0.00 s: Fuel
  Transfer Tank ran dry"), and on a stand with no engine model a 50 psig dewar kept
  the chamber at atmosphere. `burn()` already counted the vehicle alone.
- **A bottle being charged gives what the network draws** (`BottleSim.advance`).
  The built-in charge returned before the draw was applied, so a press valve opened
  during GN2 High Press filled the LOX ullage from gas the COPV never lost: 290 g of
  nitrogen from nothing on LE4 (3), opened by the watcher as "Mass not accounted
  for". The charge and the draw now land in one step (dm/dt = charge - draw); the
  stand's mass error stays at round-off.
- **T-0 primes the tanks no higher than the bottle and no lower than atmosphere**
  (`burn.reachable_lockup`, used by `prime_at_t0` and `jump_to_t0`). The
  regulator's law, dome + bias - S x inlet, does not stop at the inlet: T-0 primed
  LE4 (3) at 593.8 psia off a 414.7 psia COPV, and at 9.6 psia with the dome knob at
  0. A bottle under the lockup leaves the regulator wide open and the tanks at the
  bottle; a lockup under atmosphere is a shut regulator. A T-0 note says which.
  `T0.lockup_psi` is still each regulator's own lockup; `T0.tank_psi` is where the
  tanks went. `regulator_lockup` is unchanged (the GSE tab's range reads the law).
  With regulators locking up apart, the spread note names where the tanks went too
  (it said the lower lockup while the next note said the bottle).
- **An abort in the LOX-chill window runs at real time** (`_press_path_timescale`).
  With the fuel loaded and the LOX tank empty, Engine Abort drains the fuel by
  gravity through its open main while its press path, the manifold, is vented
  through the empty LOX tank. That "supply" sat at atmosphere with the tank, the
  band was met, and the guard asked for 0.27 ms couplings: 79 per 20 ms step, 10 s
  of CPU per 0.25 s tick, ~35 min of wall clock for the 52 s drain. A supply within
  its band of atmosphere is a vent and asks for nothing (now 1 coupling, 0.15 s CPU
  per tick).
- **`Setup.supply_press_s` has a Configuration row** ("Cart supply press time",
  feed-twin `backend/tunables.py`), so it is dialled on the Configuration tab and
  carried in every run record's inputs (`wire_setup`). It was the one assumed number
  with neither. `feed-twin/tests/test_tunables.py` now holds every Setup field to a
  row, less `tick_budget` (numerics, off) and `ullage_wall_T0_K` (a per-tank map,
  dialled as `cryogen_ullage_wall_T0_K`).
- **A COPV charging is not "down to" anything** (`BottleSim.peak`, `_notes`). The
  note read "COPV is down to 107 psia, 3% of what it was filled to" on every tick of
  the first quarter of a charge from empty. It now says how far a bottle is down
  from the most it has held since its last charge or T-0 prime ("down to 415 psia,
  10% of the 4,018 psia it was filled to"), only once it has fallen under a quarter
  of its target from above it, and nothing while it charges. A bottle primed low, a
  charge stopped short, or a recharge after a dump is not "down to" anything.
- **A bottle dumped at atmosphere stays at atmosphere** (`BottleSim._at_atmosphere`,
  the built-in dump). The dump took a ninth of the gas a second whatever the bottle
  held, and the floor put it back at the wall's density with none of its energy:
  every step the gas cooled, a COPV vented at Emergency or GSE Abort read 14.4
  psia, and the floor booked ~0.55 g/s of clamp mass for as long as the abort
  lasted. The dump now takes only what stands above an atmosphere at the gas's
  temperature, and the floor restates the energy with the mass, as
  `TankSim._settled` does.
- **The critical-point note is about the propellant, not the total pressure**
  (`_notes`). It compared a tank's total pressure with its propellant's critical
  pressure and always added "the model can go no higher. The drawing has no relief
  valve": LE4 (3) with the dome at 735 sat in Ready at 744.6 psia, above oxygen's
  731 psia, with 90 K LOX under nitrogen (an ordinary compressed liquid) and OU-RV
  drawn. It now fires when the propellant's vapour partial pressure, or the
  saturation pressure of its liquid (bulk or surface, whichever is warmer), is
  within 3 % of critical -- a shut LOX tank boiled up on its own oxygen still gets
  it -- and says "no relief valve" only of a tank with none drawn on it
  (`Session._reliefs_on`: the COPV's relief does not lift for a tank).
- **A trip says the vessel is past its rating, and names the reliefs it beat**
  (`_check_limits`, `Session._reliefs_on`). The limit is the drawing's burst over a
  factor of two, and the trip said "The tank would have failed" at half the burst.
  It now reads "Eth-Tank reached 769.7 psia, over its 764.7 psia MAWP: past its
  rating a real tank is at risk, so the stand stops here. RV-F is set at or above
  that limit and cannot lift before it." A relief counts when it is drawn on the
  vessel's gas side (reached without crossing a regulator, another vessel or another
  relief). The trip limit itself is unchanged.
- **A poured load does p dV work on the ullage it displaces** (`TankSim._collect`,
  the built-in fuel load and the dewar load). The liquid rose and the ullage shrank
  with its energy untouched; the vent then took the displaced gas at its enthalpy
  and what stayed lost p v per kilogram vented. By hand, an adiabatic displacement
  at constant pressure leaves the gas where it was (the liquid's work on the gas
  pays the flow work leaving): `Tank.rates` books exactly this as
  `expansion_power` for a draining tank, and `_collect` now books it with the sign
  turned.
- **A vented LOX load keeps its ullage over the liquid** (`TankSim._settled`,
  `TankSim._specific_energy_at`). Each time a venting tank dipped under the air, the
  floor restated the ullage's energy at u(1 atm, T) while its nitrogen held only its
  partial pressure beside the oxygen vapour; nitrogen near its dew line is far from
  ideal, so the gas read back ~1 K colder than it was restated at, and the next dip
  restated it colder still. On LE4 (3) the LOX load ran its ullage to 77.4 K over
  90.2 K liquid and a 92.2 K wall, drew 0.70 kg of "air" in through a vent blowing
  out, and booked -0.60 kg of clamps; the Solver tab failed Clamps, Mass balance and
  Watch after every pad run. The floor now restates at the pressurant's own partial
  density.
- **The tick split is documented as the code does it**: round(tick / live_step)
  equal steps, at least one (the Configuration row and PHYSICS-BENCHMARK 3.10 said a
  ceiling). Rounding is what Layer X's 0.05 s step runs on (two 0.025 s steps); a
  ceiling would make it three and move every Layer X number, so it stays a decision
  for a fresh golden. `feed-twin/tests/test_session.py`:
  `test_a_tick_off_the_grid_is_rounded_to_it`. No number moves.

### Changed results
- A drawn-GSE stand whose cart tank has run dry now fires (LE4 (3), 2 kg left in
  the transfer tank, Fuel Fill, T-0, Fire: 5.4 kN at T+0.25 s, was Vent at
  T+0.00 s). Nothing moves on a stand without a cart or with a cart tank holding
  propellant; the benchmark has neither.
- A COPV charged by the built-in charge while something draws on it now loses what
  is drawn (LE4 (3), LOX press valve opened 2 s into GN2 High Press: COPV 977.9 psia
  at t=5 s, was 1,954.7; mass error 1e-16 kg, was 0.290 kg). The shipped table
  charges with the press valves shut, and T-0 and the benchmark set the bottle
  directly, so no burn moves.
- T-0 with the COPV under the lockup, or the dome under the supply effect: LE4 (3)
  COPV 100 / 400 psig -> tanks 114.7 / 414.7 psia (were 598.2 / 593.8); dome 0 ->
  14.7 psia (was 9.6). The Study's low-charge cases start from the bottle. At the
  stand's 3,750 psig charge and every benchmark case nothing moves
  (`scripts/physics_benchmark.py` passes).
- The abort drain above on its coupling step: the fuel left after 0.22 s of Engine
  Abort differs by 0.3 g of 4.09 kg between 33 couplings per step and 1. No burn
  moves: a burning tank's supply is the regulated manifold.
- A COPV dumped to the air: 14.70 psia at the gas's own ~302 K (was 14.39 psia,
  cooling 0.03 K/s); the bottle's clamp ledger grows 5 ug/s at rest (was 0.55 g/s).
  The blowdown down to atmosphere is unchanged. No burn reaches the floor; the
  benchmark passes.
- LE4 (3) Fuel Fill (the built-in 15 s pour onto a 293 K tank at atmosphere): the
  fuel ullage ends the pour at 293.0 K (was 284.65 K, then warming back and pressing
  the shut tank 0.13 psi). The LOX load takes the same term. T-0, the burns and the
  benchmark do not pour; `scripts/physics_benchmark.py` passes.
- LE4 (3) Ox Fill (chill skipped), first 120 s: coldest ullage 91.3 K (was 77.3),
  LOX clamps 0 (was -242 g), air drawn through the vent 0.6 g (was 282 g), Solver
  guard 103 ppm (was -39,240); 1.466 kg loaded (was 1.482). The built-in chill
  restates at the wall at a whole atmosphere, its own partial density, and is
  unchanged. No burn floors its ullage; the benchmark passes.

### Tests
- `test_rocket_and_gse.py`: `test_an_empty_cart_tank_is_not_a_burnout`,
  `test_a_cold_flow_is_lit_by_the_vehicle_tanks_not_the_cart`,
  `test_a_trip_says_what_it_is_and_which_reliefs_it_beat`; feed-twin
  `test_psia_display.py` follows the trip's new wording.
- `test_ignore_gse.py`: `test_a_bottle_being_charged_gives_what_the_network_draws`,
  `test_a_bottle_charging_is_not_down_to_anything`,
  `test_a_bottle_dumped_at_atmosphere_stays_at_atmosphere`,
  `test_a_poured_load_displaces_the_ullage_without_cooling_it`,
  `test_a_vented_lox_load_keeps_its_ullage_over_the_liquid` (slow).
- `test_jump_to_t0.py`: `test_a_bottle_under_the_lockup_primes_the_tanks_at_the_bottle`,
  `test_a_lockup_under_atmosphere_primes_the_tanks_at_atmosphere`,
  `test_subcooled_lox_over_its_critical_pressure_is_not_critical`.
- `test_press_path_coupling.py`:
  `test_a_tank_draining_onto_a_vented_manifold_asks_for_nothing` (also bounds the
  one-coupling drain's ring under 0.05 psi).
- Review (2026-11-02): `test_ignore_gse.py`: `test_a_bottle_at_the_air_drawn_on_reads_the_air`
  (the floor apart from the dump, which passed on the old floor),
  `test_a_primed_bottle_is_down_from_its_prime`, and a recharge after a dump in
  `test_a_bottle_charging_is_not_down_to_anything`; `test_jump_to_t0.py`:
  `test_regulators_apart_over_a_low_bottle_say_where_the_tanks_went`, and the
  critical-point test now drops the LOX tank's own relief.

## Unreleased — 2026-11-02: the drawing as built (overnight audit, network)

### Fixed
- **An itemised line gets its line wall** (`Session._build_line_walls`,
  `comps.wall.wall_runs`, `SegmentedPipe.wetted_runs`). The wall build read only
  the line-level `p["bore"]`, which the segment list supersedes, so every itemised
  line was bare: on LE4 (3) the default-on fitting heat built no wall at all in
  Hotbench or Layer X. Geometry now comes from the segments (bore, and the run as
  installed with fitting bodies); the metal from the line-level `fitting_count`, as
  on a plain line. A one-segment run builds the darcy line's wall.
- **A check valve or regulator is read by its ports** (`pid/network.py`
  `DIRECTED_TYPES`, `_sides_by_port`). With lines on both sides the line
  direction decided, and pid-designer's line direction is only where the drag
  started: a CV drawn right but with both lines dragged from the far end sat with
  the bottle on its outlet and passed nothing, while one pid-designer flags
  `cv-backwards` flowed. A CV or PR whose every line is on `l`/`r` now takes `l` as
  its inlet, and says so when the lines ran the other way. Symmetric valves read as
  before. No drawing in the repo, nor LE4 (3), builds a different network (36
  builds compared; the only conflict, DR-REG-G, is a dome loader and not plumbed).
- **A dome valve is no vent when the cart is cut** (`_unloaded_dome_valves`).
  Rocket only, the loader of DPR_HP's dome went with the cart, so the dome line was
  not found and DR-CTRL-R -- the rocket's dome isolation solenoid, between the
  dome port and the capped DR-QD-B -- was reported as "venting to atmosphere" with
  its dome-side node (where DR-PT-R reads) pinned there. A dome-loaded regulator's
  dome line is now walked without its loader, as the session walks a cut dome
  line; a walk that reaches a vessel, a boundary or another regulator (a dome
  tapped off plumbing) is left as before. Valve roles and every other vent are
  unchanged on the LE4 fixture and LE4 (3).
- **Paired disconnects a drawn line already joins are not "left unmated"**
  (`_mate_disconnects`). HP-QD-A/HP-QD-B on the LE4 cart are paired and joined by
  their own line; pid-designer reads that as coupled and says nothing, the twin
  warned of a fault that is not there. The pair is now left as drawn.
- **The partial pressures decide evaporation or condensation; the heat only pays
  for it** (`SaturatedVapour.exchange`). The latent share was `q x clip(driving)`,
  so a subsaturated surface losing heat condensed vapour that was not there (LE4
  (3)'s vented ethanol tank made 3.3 mg/s of liquid from a vapour mass of zero),
  a supersaturated one gaining heat condensed, and one losing heat evaporated. Now
  only heat in under a subsaturated ullage evaporates and heat out under a
  supersaturated one condenses; the other two are sensible.
- **A stratified tank counts the wall's heat once** (`Tank.rates`). The exchange
  priced as latent at the surface the wall heat that goes to the bulk, and the layer
  was debited for it again; a wall colder than the liquid warmed the layer above the
  bulk, the gas and the wall. The exchange now sees only what reaches the surface.
  `docs/PHYSICS-BENCHMARK.md` 1.5b.
- **A probe clipped to a line reads the line** (`build_network` step 3b,
  `PidNode.attached_at`, `roles._clip_with`). pid-designer clips an RTD, TC or load
  cell to a line (`attachedTo` = the line's id, `attachedAt` = the fraction from its
  source end); the twin resolved clips against symbols only, so the probe read
  nothing, was reported "not clipped to anything", and with the cart cut was dropped
  from the vehicle without a word. It now reads the end of the line it sits nearer
  to, and stays with whichever side holds both ends. No drawing in the repo nor
  LE4 (3) clips a probe to a line.
- **A drawing holding two rockets is refused, with the pages named**
  (`_separate_vehicles`). pid-designer's Duplicate page ("a hotfire and a launch
  version") keeps every tag and checks tags per page; the twin builds every page
  into one network, so LE4 with its Rocket page copied built two vehicles sharing
  seven signals, no valve bound, and Fire sat at 0 N with no message. A drawing
  whose engines sit on more than one drawn-line piece now raises
  (`AssemblyError("build", ...)`): "... holds 2 separate vehicles, each with its own
  engine: ENG-1 (page Rocket); ENG-1 (page Rocket (copy)) ... Keep one version on this
  drawing and save the other as a drawing of its own." Two valves the table drives
  under one tag (a copied cart page) are said, with their pages. No drawing in the
  repo nor LE4 (3) has either.

### Changed results
- LE4 (3), ignore_gse, GN2: Hotbench T-0 burn mean thrust 6142.9 -> 6175.5 N, COPV
  at t = 4 s 1140.8 -> 1212.7 psia; Layer X (replay off) mean thrust 6148.9 ->
  6175.2 N, burn 3.860 -> 3.843 s, COPV at burnout 1211.6 -> 1284.6 psia, ox/fuel at
  end +4.5/+3.6 psi. Table in `docs/PHYSICS-BENCHMARK.md` 2.4b2. The same four lines
  are itemised in `tests/fixtures/le4_rocket_and_gse.json` and the feed-twin sample
  stand. No benchmark drawing itemises a line: `scripts/physics_benchmark.py` passes
  unchanged, and the Layer X golden (`copv_study_he`) does not move.
- The shipped library's LE4 drawings (`feed-twin/backend/library`: LE4 (1), LE4 (3),
  LE4 e2e) itemise three of those lines -- both press runs, and the fuel run off the
  tank, which states no bore and stays bare -- and move the same way: library LE4
  (3) with the Ethalox 7200N Doublet at the default setup, T-0 burn mean thrust
  7153.6 -> 7194.4 N. On the same three drawings DPR_HP's dome solenoid DP-SOL-F is no
  longer read as a vent, and its dome node (`junc_12`, where DP-PT-R reads) is no
  longer pinned to atmosphere, full build and rocket-only alike.
- Vapour quadrants and the layer's wall heat: the LE4 (3) T-0 burn is bit-identical
  while it fires; after burnout the drained fuel tank's dregs hold 293.0 K (were
  drifting to 291.3 K). On the pad the vented fuel tank's mass holds at 4.40379 kg
  (grew to 4.40393 kg in 65 s) and its surface cools towards the 290 K gas (292.69 K)
  instead of warming above everything. A shut LOX tank at 40 % fill (feed-twin
  `test_an_insulated_shut_lox_tank_climbs_slower_than_a_bare_one`) climbs 37.3 psig
  in three minutes insulated (was 37.8) and 39.6 bare (was 44.8): the wrap is worth
  2.3 psi there, not 7.0, and that test's margin is now 1.5 psi (was 3). The bare
  figure came from bulk-bound wall heat evaporating the surface. Benchmark:
  50/50, figures identical.
- The fourth quadrant (heat in under a supersaturated ullage, which used to
  condense) is hit on the pad, not in the burn: in
  `test_ox_fill_loads_the_flight_lox_tank_from_the_dewar` the LE4 fixture's LOX
  tank fills exactly as before, and sealed in Armed afterwards it holds 117.5 g of
  oxygen vapour at 751.7 psig (was 104.9 g at 751.0 psig).

### Tests
- `tests/test_line_walls.py`: one segment builds the darcy line's wall, the metal is
  worked by hand, a drawn wall thickness adds tube per segment, a run with no bore
  stays bare, and the LE4 press lines get walls. Four fail with the old build.
- `tests/test_pid_drawn_freely.py`: a CV and a PR dragged against the flow flow,
  in flow order read as before, and a CV drawn backwards checks the flow and says
  why. Three fail with the old reading.
- `test_ignore_gse.py::test_the_rockets_dome_valve_is_no_vent_with_the_cart_cut`,
  `test_rocket_and_gse.py::test_a_pair_drawn_joined_is_not_called_unmated`,
  `test_pages_and_mates.py::test_halves_joined_by_their_own_line_are_coupled_and_nothing_is_said`:
  each fails on the old build.
- `test_vapour.py`: the four quadrants and a vented ethanol tank losing heat;
  `test_stratification.py::test_the_wall_heat_that_goes_to_the_bulk_boils_nothing_at_the_surface`.
  Five fail on the old model; the evaporating quadrant passes both ways.
- `tests/test_probes_on_lines.py`: each end of the line, a clip saved without a
  position, and the vehicle cut keeping it. Four fail on the old build; a probe on a
  tank reads as before.
- `tests/test_two_vehicles.py`: LE4 with its Rocket page duplicated is refused, full
  and rocket-only, naming both pages; a copied cart page says its shared tags; LE4
  as drawn builds without either. Three fail on the old build.

## Unreleased — 2026-10-17: the stand's own behaviour (dry-run defects)

### Changed
- **A blank dome loader starts at the dome it loads; a blank COPV fill at the
  bottle's drawn charge** (`hookup.drawn_settings`, `bottle_charge`, D-20). LE4 (6)
  draws DPR_HP's dome at 535 and the COPV at 4000 and leaves DR-REG-G and PR-1
  blank; the knobs started at the session's 500 and 4,500, so the cockpit primed at
  498.6 psia against Layer X's 541 psia on the same drawing. It now primes at 540.9
  psia, bottle at 4,014.7 psia. `regulators()` shows the loader's implied setting.
- **Fire with no thrust is a cold flow, not a burn** (D-10): after `COLD_FLOW_S`
  (0.5 s, a display delay) of Fire with nothing lit the notes say "Not lit: cold
  flow" with the tank pressures; a tank run dry without the engine lighting is
  "Not lit: ... on a cold flow" (or "Flow test, no engine"), never "Burnout".
  `Session.lit_this_state` says whether the engine has made thrust since the state
  began.
- **An abort row that leaves a main open is said** (D-18): "Engine Abort leaves Fuel
  Main and LOX Main open: the stand's state table says so. Fix the row on the State
  machine tab." The table is still run as the DAQ reads it (NEEDS-REPAIR.md).
- **A trip names the vessel furthest over its MAWP** (D-33), not the first looked at.
- `MixtureBalance.feed_term` is 0 when either injector drop is not positive (D-53):
  an abort's trickle with the chamber above one injector inlet raised a math domain
  error out of `/history`.

### Changed results
- LE4 (6) in the cockpit: dome 535, COPV 4000 at T-0 (above). No benchmark figure
  moves: `scripts/physics_benchmark.py` passes 50/50.

### Tests
- `test_rocket_and_gse.py`: `test_blank_loader_and_fill_start_at_what_they_feed`,
  `test_a_trip_names_the_vessel_furthest_over`; `test_balance.py`:
  `test_a_leg_flowing_backwards_does_not_raise`.

## Unreleased — 2026-10-17: people read psia (ADR 0007)

### Added
- **`feedtwin.session.gauge.say(pa, places=0)`**, `psia(pa)` and `ATMOSPHERE_PSI`
  (14.696). `say` is the one place text spells a pressure out: `"514.7 psia"`,
  thousands grouped, never "-0". Defined in `feedtwin.model.pressure` so the drawing
  reader, the engine importer and the vessels can use it without importing the
  session; `gauge` re-exports the same functions.

### Changed
- **Every message a person reads says psia.** The trip ("TK-LOX reached 1,164.7 psia
  against a 1,014.7 psia MAWP", one decimal so a trip just over its limit does not
  read as equal to it), the burst trip-limit assumption, a ground dewar's or transfer
  tank's drawn pressure, the critical-pressure and low-bottle notes ("down to 27 psi"
  had no reference), the T-0 lockup notes, the watcher's held-open flag (psia, and
  the psi off atmosphere), a source drawn with no pressure, the gas-in-a-tank
  warning, the engine importer's chamber-pressure provenance, an engine's one-line
  summary, and the liquid-ullage, negative-pressure and choked-upstream errors (which
  said bar). Differences (bias, droop, feed loss, sag) stay plain psi.
- The regulator's fallback setpoint is spelled `500 psia` (it was `500 psi`, which
  the unit table reads as the same absolute pressure): the assumptions table shows
  the unit, and a bare psi there read as gauge to anyone who knew the drawing rule.
- The wire is untouched: `psig`, `from_psig`, `Knob.psig`, every `*_psi` and the
  `BurnPlan` fields stay gauge (ADR 0007).

### Changed results
- None. No number in the model moves; `scripts/physics_benchmark.py` passes as before.

### Tests
- `tests/test_people_read_psia.py`: the atmosphere by arithmetic, `say` on fixed
  cases, one formatter, the burst limit's words. `test_burn_trip.py` checks the
  trip message carries the trip's own numbers in psia. Each fails with the messages
  put back in gauge.

## Unreleased — 2026-10-11/12: a sealed tank holds its liquid; the watcher; properties near saturation

### Fixed
- **A sealed tank no longer refills itself with air as it drains.** The ullage floor
  (`TankSim._settled`) kept the pressurant at atmosphere's worth in the ullage's
  *present* volume, so liquid leaving a tank with its vent shut was replaced by air
  from nowhere. The operator's case: a full fuel tank, the fill stopped (Armed shuts
  the vent), a line open below the liquid -- the tank emptied at 129 g/s, held at
  0 psig, and the solver tab's clamp energy climbed ~57 J/s. A tank whose ullage has
  no open gas path to the air (`Session._sealed`, walked through the branches the
  solve has not shut; `TankSim.sealed`) now never has gas added by the floor: it pulls
  a vacuum and stops (14.25 psia against the column on LE4 (6), a few grams then
  nothing). A vented tank keeps the floor, which stands in for the air the vent lets
  back in and, on a built-in LOX load, for the boil-off the chill vents off the books.
- **Every branch closes against its own pressure** (`solve.steady._local_scales`,
  `LOCAL_TOLERANCE` 1 %). The convergence test scaled every branch's pressure
  residual by the highest fixed pressure on the stand; with a 6,000 psi K-bottle
  drawn, a branch could sit 0.5 psi off its relation and be called converged, and a
  drain driven by 0.45 psi of head never left the solve's 1 g/s starting guess. Each
  branch must now also close to 1 % of the larger of its end pressures (at least a
  bar). It only tightens, and not on choked rows; 1 % because a choked charge into
  an empty COPV closes to ~0.1 % and stalls there.
- **A dead engine no longer pushes back up the mains.** With no engine model the
  chamber counted any flow touching it as "lit" -- including flow out of it -- so
  after a burn it stayed at its drawn 385 psia and an Engine Abort's open mains drove
  3 kg/s from the dead engine into the tanks: 16 kg the mass balance could not
  account for on LE4 (6). Lit now means propellant arriving, and only while every
  tank still holding liquid is above the drawn chamber pressure; below it the
  chamber is the air (`Session._chamber`). A burn on tanks above it is unchanged.
- **A tank only takes in the liquid a tank sends it.** A tank the cart loads through
  the drawing credited any arrival at its outlet; at Fire on unpressed tanks the
  chamber's push-back filled a full LE4 fuel tank 46 g a second and, on a longer pad,
  overfilled it ("tank is overfull") and stopped the stand. Its intake is now capped
  at what its supply's outlet sends (and a supply's at what its fed tanks send back).
  What any tank refuses at its outlet is booked as a clamp (`TankSim.refused_kg`,
  in `fixed_kg`): unbooked, it read as mass lost.
- **A shut-in tank's outlet is closed implicitly** (`Session._close_outlet`, inside
  `_ullage_storage`). With the vent and press line shut, every gram that leaves
  expands a fixed mass of ullage, so the outlet is as stiff as that ullage; held at
  its start-of-step pressure, a sealed LE4 fuel tank on an open drain swung it
  ~30 g/s each way at rest and leaked 2 g/s. Now it settles at 14.20 psia in two
  Newton iterations, residual ~1e-13. Only for a tank with no live gas branch, so a
  pressed tank in a burn is untouched.
- **A dry tank whose outlet is a tee is a junction, not a cut** (`Session.
  _through_outlets`). LE4 (6)'s unsized tee joins the fill line and the dump into the
  cart transfer tank's outlet node; once that tank ran dry `_dry_branches` cut every
  branch on it, the fuel tank's way out through the tee with them, and the stand
  froze with Eth-Tank at 45 psig and the dump open (no solve at all). A dry tank's
  outlet with two or more lines on it, not being loaded through them, now has no
  pressure of its own and takes nothing from or gives nothing to the tank
  (`_outlet_split`); the fuel tank vents out through the dump to its head's vacuum.
  The dry tank's own ullage gas still cannot leave by its liquid port.

- **Properties near the saturation line come from the equation of state.**
  CoolProp's bicubic tables (first in every chain) interpolate across the saturation
  line wherever a table cell straddles it: nitrogen 10 K above its boiling point at
  1.07 bar read 83 kg/m³ for 4.3, saturated oxygen vapour at 90 K read 0.47 bar for
  0.99. `backends.coolprop._Dome` has the tables decline (p, T), (p, h) and vapour
  (rho, T) within 16 K of the line and near the critical point; HEOS answers. Away
  from it nothing changes (warm pressurant, LOX subcooled at tank pressure), so no
  calibrated result or benchmark moved; LE4 (6)'s cart pad runs ~9 % slower.
  `docs/PHYSICS-BENCHMARK.md` 4.12.
- **Vent gas that expands to its dew point is held as vapour** (`Session.
  _off_the_dew_line`, `_DEW_MARGIN_K` 0.5 K). GN2 vented off a chilled LOX tank landed
  on nitrogen's boiling point (77.87 K at 107.6 kPa); the next solve's (p, T) was on
  the saturation line, where no backend will say liquid or vapour, and every solve
  failed for 7 s of Vent on LE4 (6) with the cart -- the tanks stopped moving. A
  mostly-vapour landing in the two-phase dome is now taken as the vapour it nearly is,
  and the notes say so once; a flashing liquid is left alone.

- **A gas line on its own dew point is priced as vapour** (`comps.elements.
  conditions_from_fluid`, `DEW_POINT_MARGIN_K` 0.05 K). The same refusal reached
  another way: a chilled LOX tank's nitrogen ullage at 2.72 bar and 86.83 K seeded its
  press line exactly on the saturation curve, and every solve of the Ethalox Stand's
  Vent failed for 13 s. When (p, T) is refused at or below the dew point, the line is
  priced just above it.
- **Beyond the c* table's O/F range, only what can burn makes chamber pressure**
  (`engine.chamber.burning`, both `Chamber` and `CardChamber`). Clamped, an Engine Abort
  that vented the fuel tank ran LOX-rich at O/F 20-70 on the c* of O/F ~4, held the
  chamber at the fuel tank's own pressure and pushed the fuel line backwards on every
  other step (Ethalox Stand, COPV studies). Now the scarce propellant burns with as
  much of the other as the table's edge allows and the rest passes through unburned,
  as `unlit` already says a lone propellant does: continuous at the edge, unlit as one
  side goes to zero. Nominal burns are inside the table: benchmark and Layer X parity
  unchanged.

- **A venting tank that dips under the air no longer makes an atmosphere of gas.** A
  LOX tank filling after a skipped chill dipped 0.02 psi below atmosphere for one
  step; the floor switched on and asked for a whole atmosphere of nitrogen at the
  92 K wall, ignoring the 7.9 g of oxygen vapour holding a third of the pressure --
  57 g where the ullage held 17.6, 39.6 g from nowhere in one step, booked as a clamp
  (Ethalox Stand). Three parts:
  - Out of a built-in chill the floor grows the ullage only below atmosphere, and only
    to what puts the tank back at it (`TankSim._atmosphere_floor`: the pressurant's
    share of an atmosphere beside the vapour, at the gas's own temperature); with no
    vapour it also holds the pressurant there. Retention with vapour, the vent split,
    and the whole of a built-in chill (where the old floor stands in for the boil-off
    the chill vents off the books) are as before -- every calibrated chill test holds.
  - What the floor adds out of a chill is air an open vent let in: booked as inflow
    (`TankSim.vent_drawn_kg`, in `added_kg`), not as a clamp.
  - `skip_chill` leaves the ullage where a chill does -- at the chilled wall's
    temperature, at its pressure (`TankSim._chilled_ullage`), the gas that takes booked
    as the load's boil-off -- instead of warm gas over a cold wall.
- **An undrawn tanker hose passes nothing** (`Session._fill_hoses`, isolated from the
  solve). The hose stub is pinned at the tank's pressure, but a fill line with height
  trickled ~0.7 g/s through it into the outlet, a second copy of the commanded load the
  tank refused -- the Ethalox Stand's 1.7 g "mass not accounted for".

### Added
- **The watcher** (`feedtwin.session.watch`, `Session.watcher`): laws a correct
  stand cannot break, checked every tick, one flag per episode -- gas made in a
  sealed tank (`TankSim.floored_kg`), a branch left at the solve's starting flow
  (`solve.steady.INITIAL_FLOW`), pressure held against an open path for 2 s, liquid
  from nowhere, three unconverged ticks, five seconds above half the tolerance, and
  mass not accounted for. Read-only; a check that raises is a flag, never a stopped
  stand. Its first runs found the two faults above.

### Tests
- `tests/test_sealed_tank_drain.py`: a sealed tank draining gains no air and goes
  below atmosphere; a vent still stops at the floor; a 0.45 psi drain beside a
  6,000 psi bottle is solved; LE4 (6) with a drain teed into the fuel tank holds its
  fuel after the fill, and holds it still (no slosh, no flags); a dry transfer tank's
  tee lets the fuel tank vent through the dump (stuck at 34 psia before). Each fails
  on the code before its fix.
- `tests/test_props_near_dome.py` (against CoolProp's HEOS, not feedtwin; 9 of 12 fail
  with the guard off), `tests/test_dew_line.py`, `tests/test_chamber_out_of_table.py`.
- EngineDesign `tests/test_layerx_wire.py::test_a_trip_ends_the_burn_where_it_happened`
  asserted the tripped step was *short*, true only while the crossing fell in its first
  half; correct oxygen-vapour properties moved it 0.3 psi and 25 ms onto the step's end.
  It now asserts the trip is within one step of the last sample.

### Known
- The COPV study drawings run Vent after burnout 10-25x slower than real time: the
  wide-open dome regulator sits just short of choke (146 -> 49.5 psia), where the seat's
  drop is nearly vertical in flow, and Newton creeps (60-120 iterations a solve). Wants
  the near-choked seat solved in its inverse form.

- `tests/test_watch.py`: an LE4 (6) burn and abort raise no flag and keep their mass
  (16 kg lost before); the dead engine sits at atmosphere; a full fuel tank takes
  nothing from the chamber at Fire (46 g/s before); each check fires on its
  condition in a real stand; a flag is an episode.


## Unreleased — 2026-10-10: the DAQ box and the stand's own state table

### Added
- **A hookup can be wired** (`Hookup.channels`, `Channel(board, slot, name, symbol)`,
  hookup schema 2; schema 1 still reads and a hookup without channels is still written
  as schema 1). It is how the real DAQ declares a stand: each valve and transducer on a
  named connector, and the state table opening names. On a wired hookup `binding()`
  binds a row to the valve on the connector of its name (ignoring case) and nothing
  else: a row with no connector, or one on a symbol that is not a valve, drives
  nothing and is listed in `unmatched`. `channels=()` is a box with nothing plugged
  in. Without channels nothing changes: pins, then names and roles, bit for bit.
  `Hookup.names()` is the console's names (a connector's name over an alias).
  `on_vehicle` keeps the rocket's connectors and matches the rows whose cable went to
  the cart as before (`Hookup.auto`, compared ignoring case), and now rebuilds with
  `replace`. Rocket only, a row with no connector still drives the stand-in the cut
  drawing makes of a disconnect whose mate went with the cart (the tank-top GSE
  vent; `Model.meta["capped"]`), which the box cannot take. A connector whose
  symbol the drawing lost is matched by name again, as a pin to a lost valve always
  was (`lost_connectors` lists them for the stand's notes).
- **An edited state table** (`StateMachine.to_dict`, `machine_from_dict`,
  `Hookup.machine`). Read exactly as the CSVs are: Idle held shut, mains outside Fire
  and ignition paths around Ready warned (`_hold_idle`, `_fire_bypasses`, shared with
  `load_machine`). Refused when it contradicts itself (a state or row named twice --
  rows ignoring case --, a cell naming what the table lacks). `StateMachine.table`
  keeps what the table wrote before the Idle hold; `layout` is the DAQ's panel
  row/col; `aborts` the states flagged abort (`None`: by name, as before; a flag is
  read strictly -- "0" is no). `load_machine` reads an optional
  `<name>_states.csv` beside the tables for both. An edited table without a state
  the twin keys on by name (`KEYED_STATES`: Idle, Ready, Fire, Vent, Engine Abort)
  is warned.
- `core.builtin_rows(machine)`: the rows the session reads by name (the built-in
  COPV charge and dump, the transfer tank's press), with what each does.

### Fixed
- `builtin_rows(machine, model, drawn=None)` follows the drawing: the COPV charge and
  dump only while a vehicle bottle's fill is not drawn (not on LE4 (6), whose cart
  charges it; again rocket only), the fill-press row only for a cart transfer tank of
  its side with a drawn pressure (not on the shipped stand). The drawn-fill walk is
  `core.drawn_fills(model)`, which `Session._drawn_fill` now calls; `Session.builtin`
  lists the rows on a stand's own fills.
- An edited table missing a state the twin keys on is warned with that state's reason
  alone (`KEYED_STATES` is name -> reason), and one in which no state loads a side's
  tank is warned for that side (`statemachine.fills`, the rule `Session._fills` now
  calls).
- `lost_connectors`: only a connector named for a table row is matched by name again;
  a transducer's names nothing until it is rewired (docstring).

### Added
- `assemble_model(gas_swap=...)` / `swap_gases`: the pressurant replaced wherever a
  symbol declares it (bottles, press and dome lines; the network spreads it to the
  ullages); tanks and dewars keep their contents. `Setup.pressurant` (`""`, `"nitrogen"`,
  `"helium"`) names it for the caller that assembles, as `ignore_gse` does. Empty, the
  default, is the drawing's gas -- nothing changes.

### Changed results
- `roles.vehicle_only` (`Setup.ignore_gse`, rocket only) keeps the cart's vent lines
  (`roles.vent_branches`: behind a vehicle disconnect, no vessel, regulator or
  further coupling, and a valve the table opens, a relief or an outlet). They are
  plugged into the rocket until launch (the team, 2026-10-10), so rocket only a
  tank vents through the cart's vent valve, not a stand-in on its capped top
  disconnect. A LE4 (6) rocket-only burn is unchanged (thrust within 4e-5 N of
  6,916 N); its fuel tank vents from 519.9 psia to 14.7 psia in 10 s through
  FV-SOL. `roles.unpaired_vents` reports a vent whose halves are drawn unpaired.
- Otherwise none. A hookup without channels and a table without flags bind and run as before
  (`tests/test_daq_hookup.py`, `test_hookup.py`); the shipped table's aborts from its
  new `_states.csv` are the three the name rule found. The fixes above are reporting
  only: an LE4 (6) whole and rocket-only, and shipped-stand, pad walk is bit-identical
  to before (history, notes, drawn fills).

## Unreleased — 2026-10-09

### Changed results
- **Reading a regulator's lockup moves nothing** (`Session.peek_signals`,
  `regulator_lockup(place=)`). It went through the step's `signals()`, which at a zero
  dt snaps every valve to its command; the cockpit read each tank's lockup on every
  tick, so a main valve mid-travel was fully open after the readout. Cockpit burns now
  honour the valves' travel time. T-0 (`jump_to_t0`, `prime_at_t0`) keeps the old
  evaluation (`place=True`): the Study, Layer X and the benchmark are unchanged, and
  the Layer X <-> cockpit parity test holds.
- **A dry tank no longer drains back through its fill line** (`Session._dry_branches`).
  The line a drawn cart loads through was exempt from the dry-tank isolation, and an
  open branch flows both ways: with LE4's FD-ROT-G (uncommanded, rests open) beyond
  it, the dry tank kept "draining" and the vessel floor re-made the mass, ~0.46 kg/s
  booked as guard. It now stays open to a dry tank only in that tank's fill state
  (`Session._loading`): not on the last solve's pressures, which sit within a hair of
  each other across an idle line and flipped it every step -- a circuit that changes
  every step drops its flows, and a topped LOX tank's vent went with them
  (`test_a_topped_lox_tank_on_its_vent_lands_where_the_solve_put_it`). Drawings with
  no cart are untouched; the benchmark is unchanged.
- **A venting ullage is closed on its gas-out slope** (`Session._ullage_storage`,
  `Session._venting`). It was closed on the stiffer of gas in and gas out, and over
  boiling LOX gas in is ~8x stiffer, so a steady vent left the tank above the node its
  vent flowed from by a gap that grew with the coupling step. LE4 (6), LOX tank topped
  in Ox Fill: 7.2 -> 3.1 psig (the node was 3.1 both times; finer coupling on the old
  code tended to 3.4). Tier 2.1 bit-identical; LE4 (6) burn impulse bit-identical
  (docs/PHYSICS-BENCHMARK.md 3.10c).

### Added
- `Session.short_loads()`: each vehicle tank that cannot hold the engine's fire load at
  its full fraction, said. LE4's Eth-Tank holds 6.14 kg against a 7.00 kg fuel fire
  load; a load stops at the full fraction, so the stand has been loaded short.
- `regulator_lockup(inlet=, loaded_dome=)`: the lockup with the bottle at a given
  pressure, and with the dome its knob sets though the dome line is shut.
- `Session.operator_held` (the operator's hands, not the crew's fill valve),
  `TankSim.load_target_kg`, `T0.loads`, and a note naming where a cold vehicle tank's
  propellant goes when it is not the engine.

### Fixed
- Fills ran at a third of real time on a drawn cart. The 10 % mass rule counted gas a
  tank vents to atmosphere, and the regulator-ullage time constant paired every
  regulator with every ullage, joined or not (`Session._regulator_slopes`). LE4 (6) Ox
  Fill holding its load: 9-10 solves per 20 ms step -> 1, 0.34x -> 1.89x in-process;
  Fuel Fill 1.42x -> 3.01x.
- A failed network solve could freeze the stand for good: it holds the vessels, so
  the next step asks the same question and fails the same way. A Fire from unpressed
  tanks sat at 0 psig chamber from ignition (`test_fire_with_unpressed_tanks_is_a_weak_start`,
  tipped into it by the changes above; the same solve converged in 384 iterations).
  A solve that fails with the ullages closed is retried once from the solution with
  them held (`Session._solve`): 9 + 4 iterations there. Steps that converge are
  untouched.
- The burnout note said `T+` on the stand clock ("T+302.7 s" after a 3.5 s burn); it
  times from Fire.

## Unreleased — 2026-10-07

### Changed results
- **The supply-pressure effect is measured from zero inlet**: outlet = dome + bias
  - S x inlet (gauge) (`Regulator.supply_effect`). It was ``S (p_ref - p_in)`` with
  ``p_ref`` a drawn `inlet_reference` or the COPV charge, which zeroed it at a full
  bottle. A full 4,500 psig bottle now holds a 1092-50 at dome 500 to 473.5 psig, not
  550. Benchmark tiers 2.1-2.4 re-baselined (docs/PHYSICS-BENCHMARK.md 4.11); LE4 (6)
  at dome 500 primes at 483.7 psig (was 549.8) and makes 5,677 N at 1 s (was 6,305).
- Lockup always carries the supply effect; `prime_at_t0` primes and settles at the
  regulators' lockup off the vehicle's bottle (`tank_psi` is the fallback with no
  regulator); `regulator_lockup` reads the vehicle's bottle, not a cart bank.

- **T-0 and pad fills load the fire load**: `EngineDesign.fire_load` (the config's
  `lox_tank.mass` / `fuel_tank.mass`), placed on the vehicle tank of that side
  (`Session.fire_loads`). `jump_to_t0` loads it by default and a pad load stops at it
  (`TankSim.load_kg`); a fraction of the drawn tank is only the fallback with no
  engine. LE4 (6) with the 6800N: 6.611 / 4.404 kg, not 8.88 / 6.14 (95 % of 8.19 L),
  a 3.9 s burn at dome 500 instead of 5.3.

### Removed
- `Setup.regulator_supply_datum`, `Setup.regulator_lockup_supply` and their signals
  (`SUPPLY_DATUM_SIGNAL`, `LOCKUP_SUPPLY_SIGNAL`). `inlet_reference` still loads, is
  ignored, and `Regulator.check` warns.

### Changed results (2026-10-08, the team)
- **The regulator seat is compressible by default** (`Setup.regulator_compressible_seat`,
  IEC 60534-2-1's expansion factor and choke) in the cockpit, Layer X and the Study tab;
  `burn_setup` pins it off, so the benchmark Study is unchanged. Only a wide-open
  regulator is affected: the LE4 (6) helium burn and a press from 50 psig to lockup are
  bit-identical, and the COPV study's GN2 drawing burned off a 1,200 psig bottle loses
  0.04 % thrust.
- **`dewar_fill_cv` 0.013 -> 0.019**. On the LE4-like test stand the chill reads the
  stand's ~30 psig again at 30 s (it read ~21 since the 2026-10-06 vent fix), and
  `test_the_fill_cv_is_calibrated_to_the_stands_30_psig_chill` is no longer an xfail.
  LE4 (6) as drawn vents differently: its chill now peaks at 57 psig and takes 5.3 min
  (was 38.5 psig and 6.9 min); the stand shows ~30 psig and ~10 min.

### Added (2026-10-08)
- `Session.skip_chilldown(tank_id="")` / `TankSim.skip_chill()`: a vehicle cryogen
  tank's wall goes where a load's chill leaves it -- saturation at atmosphere plus the
  boiling onset, so the boil-off venting afterwards does not set it chilling again --
  and the load collects from the next step. The propellant the chill would have
  flashed is booked in `chill_boiled`, and the assumptions say the pad was cut short.

### Removed (2026-10-08: nothing called them)
- `Session.precompute` and the replay it served: `computing`, `progress`,
  `replaying`, `Snapshot`, `_snapshot` / `_restore` / `_leave_replay` and the
  session's lock, which existed for the precompute thread. A session is stepped
  from one thread; `step()` integrates live or holds a tripped frame.
- `feedtwin.transient` (`TransientSystem`, `simulate`, `Scenario`, ...) and
  `feedtwin.engine.EngineCoupling`, the Phase 07 integrator and its relaxed
  chamber loop: the session replaced them, and nothing imported them but their
  own tests. The two of those tests that checked components rather than the
  integrator -- a regulator with no droop is flagged, a valve reads its own
  command -- moved to `test_regulator.py` and `test_comps_validation.py`.

### Fixed (2026-10-08, from an outside review of feed-twin)
- **A failed network solve no longer moves the stand.** `Session._advance_once`
  integrated the vessels on `self._last_flows or dict(result.flows)`, and the last
  flows are emptied whenever the circuit changes, so a solve that failed on the step
  a main opened (or a tank was isolated dry) moved propellant on the failed iterate:
  forced at the mains opening, one 20 ms tick took 3 kg out of a 6 kg fuel tank. Its
  pressures also fed the tank's supply clip, the frame and the trapped-leg values. A
  failed solve now holds the last converged flows and pressures (`Session._held`),
  and moves nothing when the circuit has none yet. No change where every solve
  converges: the LE4 (6) burn fails none, and the benchmark asserts none fail.
  `tests/test_failed_solve_holds.py`.
- **A leg behind a shut valve holds what was trapped in it** (docs/PHYSICS-BENCHMARK.md
  3.2, listed there as open). A stub reached across a shut or isolated branch is now
  flagged undefined, so the session shows its last value rather than the live side's
  pressure across the seat; only a check valve behind its crack used to be. Solved
  pressures and flows unchanged; on LE4 (6) no transducer reading changes (its two
  such PTs read the dome line).
- `Tank.step` rebuilds its state with `replace`, so a field `TankState` grows later is
  carried through a step rather than reset (benchmark trap 4.3). Same numbers.
- The session names the GSE actuators it drives an undrawn bottle with
  (`GSE_CHARGE`, `GSE_DUMP`) and its notes say when the state table has neither
  row, instead of the charge and dump silently never happening.

## 0.2.0 — 2026-10-06

### Added
- `session.burn.regulator_lockup` (the lockup of the regulator that presses a
  tank, at the session's knobs and the bottle as it is) and `jump_to_t0` (the
  study's prime, at those lockups, in Ready).
- `session.report`: one way to total a burn. Right-endpoint impulse, O/F as the
  mass ratio burned, delivered Isp, minima at full flow, and a step burns only
  when both propellants flow. Layer X's own summary agrees on impulse, thrust,
  O/F and Isp (EngineDesign `tests/test_layerx_cockpit_parity.py`).
- `EngineCard.install`: the one way an engine card goes onto an engine (cockpit
  and Layer X).
- `session.hookup`: knobs (regulators each GSE dial sets) and valve pins per
  drawing; `bind(..., overrides=)`. With no hookup, or the suggested one, the
  session behaves exactly as before.
- Paired quick-disconnects are mated across pid-designer pages
  (`BuiltNetwork.mated`); a cart drawn on another page fills the vehicle through
  the network, and the built-in fills stand aside for it.
- `session.diagnostics`: the solver tab's per-tick record (Newton residuals,
  continuity, chamber closure, global mass balance, integrator guards).
- `Setup.ullage_wall_by_level` (on; `burn_setup` pins it off).
- A `slow` pytest marker; `scripts/check.sh` runs the fast tier.

### Fixed
- A tank venting its own boil-off vented air the floor put back. The vent split
  its gas by mass share, so a LOX tank chilling down at ~25 psig sent its air
  to the pressurant floor (an atmosphere's worth, kept because the pressurant
  carries the ullage's heat capacity) and the floor re-created it: ~3 g/s of
  air and ~800 W through a whole chilldown on LE4, 0.2 kg booked as a guard
  per load. At the floor the vent now takes vapour (`TankSim.advance`); the
  guard falls ~150x. **Changed result:** the cockpit's chill peak on LE4 drops
  from ~29 to ~21 psig at the calibrated `dewar_fill_cv` 0.013 -- that
  calibration was made against the phantom air; ~0.019 reproduces the
  operator's ~30 psig (chill ~4.8 min). Not re-tuned; the team's call. Study and
  benchmark unaffected (vapour off there).
- One propellant alone no longer burns. A one-sided flow was evaluated at O/F
  zero, which the c* table clamps to its leanest point: the step after the LOX
  tank ran dry read 3,480 N from fuel alone. Both engine models now return the
  unlit chamber (ambient, no thrust) unless both sides deliver more than
  `MIN_CHAMBER_FLOW` (now defined in `feedtwin.engine.chamber`, shared with the
  burn report). Benchmark and Layer X parity unchanged.
- Gas pushed back through a locked-up regulator into a bottle vanished. It now
  returns to the tanks that sent it (pressurant conserved to 1e-9 again).
- `TankSim._one_step` dropped the rest of a step after a halving retry.
- The coupling guard did not see the press path between two ullages on one
  manifold (helium sawtooth); `Session._press_path_timescale`.
- The step a tank ran dry on delivered the whole step's flow to the engine
  while the tank gave only what it held: 17-25 g of propellant no vessel gave
  on the ethalox stand. The coupling step now ends where the tank does
  (`Session._dry_cut`) and the rest is solved with its outlet isolated; under
  that, `TankSim.advance` caps the outflow at what the tank holds and books any
  excess in `fixed_kg` (it used to zero the outflow below a gram, unbooked).
  `test_runs.py::test_a_tank_running_dry_burns_no_phantom_propellant` and
  `tests/test_tank_runs_dry.py`.

### Changed results
- **Drawings read gauge** (`feedtwin.model.pressure`, ADR 0004). A drawing's
  bare `psi` on an absolute pressure (tank, bottle, setpoint, dome,
  inlet_reference, MAWP, burst) is psig; `psia`/`bara` say absolute; a chamber
  pressure on ENGINE/INJECTOR stays absolute; differences (bias, droop, crack,
  relief set) refuse a reference. Units `psig/barg/kPag/MPag/Pag` and
  `psia/bara/kPaa/MPaa` added. The drawn dome loader now agrees with the dome
  knob (was 14.7 psi apart); a delivered bottle starts at its own fill target;
  the trip limit divides the pressure across the wall by the safety factor.
  Tier 2.1: GN2 T-0 550.0 to 550.7, dip -34.9 to -35.4, recovery 3.67 to
  3.79 s; helium dip -12.9 to -12.7, recovery 0.38 to 0.36 s (all inside
  tolerance; PHYSICS-BENCHMARK.md 2.1). LE4 burns unchanged.
- Cockpit (`Setup()` defaults) only: a freshly pressed LOX ullage in Ready falls
  548 to 260 psig in ~15 s at 95 % full (was ~6 s); ~25 s at a 6.6 kg load.
  Burns: LE4 GN2 -2 N, helium 0 N. Study and benchmark unchanged
  (`burn_setup`). See docs/PHYSICS-BENCHMARK.md 3.11.
- LE4 helium as drawn 6,579 to 6,726 N (sawtooth fix).
- Burns that run to depletion (cockpit; the Study and Layer X stop at
  `dry_kg` first and are unchanged). LE4 stand, ethalox_doublet_7000N, 95 %
  fill: 36,182.1 to 36,037.6 N.s, 6.225 to 6.200 s, 18.381 to 18.307 kg in the
  report. The fuel tank ran dry 20.0 ms into a 25 ms tick: ~29 N.s of that is
  the phantom propellant gone; the rest is the report's right endpoint, since
  the dry tick's frame now shows the stand after burnout. LOX residual
  4.378 to 4.438 kg. Mass balance at depletion 5.2 g booked as a guard (14 g
  unbooked at 4 % fill) to 1e-11 g.

### Performance
- Helium Fire 6.85 to 0.61 s per simulated second; GN2 0.23; holds 0.09.

## 0.1.0

The library as lifted out of the feed-twin app (ADR-0001).
