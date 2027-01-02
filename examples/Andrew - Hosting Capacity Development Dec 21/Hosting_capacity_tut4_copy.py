# Tutorial 4 (Monte Carlo PV hosting capacity on any network), built with dss_toolkit
# (src/dss_toolkit). Combines Team Nando Tutorial 4 (MV-LV network, build once, many randomized
# runs, all assets checked) with the Tutorial 3 study (four PV modes with IEEE 1547 inverter
# control, week-case pass share, hosting capacity), simulated as one continuous week.
#
# The hosting capacity check covers exactly four things: steady-state voltage, line current limits,
# transformer/regulator loading and phase balance (voltage unbalance factor, VUF). PV curtailment and
# PV active/reactive power are not part of the check and are not reported.
#
# Line current, transformer and regulator loading are judged on a one-time basis: any single step
# above the rating flags that asset as overloaded (asset_summary() already works this way -- a day
# or week-long peak, not an average, is what a thermal/current limit cares about). Steady-state
# voltage and phase balance (VUF) are different: both are judged on a rolling average over
# STEADY_STATE_AVERAGE_MINUTES (section 5; the BC Hydro ES55 / ANSI C84.1 "steady state" convention),
# not the instantaneous per-step reading -- a no-op while the data's own step length (STEP_MINUTES)
# is already that long or longer, as it is today (30-minute profiles).
#
# Any network: change DATA_FOLDER and MASTER_FILE_NAME (section 1). Run tut_4a_network_plot.py first
# on new network data to check it compiles and looks right.
#
# What the script does:
#   1. Compiles the network once and reads it: source, head (substation) transformer, every other
#      transformer, MV and LV lines with a rating, loads and their phases, loads with a fixed shape
#      (e.g. commercial loads, kept as they are), and where each single-phase customer's phase is set.
#   2. Finds the day with the highest daily PV peak (worst case) and simulates its whole calendar
#      week (WEEK_LENGTH_DAYS, section 5) as one continuous window -- not individual ranked days.
#   3. Runs that week in 1-4 PV modes: no PV, PV, PV + volt-watt, PV + volt-var.
#   4. Repeats every penetration over N_RUNS_PER_PENETRATION randomized runs, redrawing the random
#      items chosen in section 3 for every run. PV is added constructively: within a run, a customer
#      with PV at 20 % keeps it (and its rating) at 40 %.
#   5. Counts every run of every penetration and PV mode as one week-case. A week-case's violation
#      score = non-compliant customers + TRANSFORMER_OVERLOAD_WEIGHT per overloaded transformer (head
#      and regulators included) + LINE_OVERLOAD_WEIGHT per overloaded line + PHASE_BALANCE_WEIGHT per
#      three-phase bus over its VUF limit (VUF_LIMIT_PCT, or VUF_LIMIT_FAR_PCT beyond
#      VUF_FAR_DISTANCE_KM from the source). It passes when the score is within VIOLATION_THRESHOLD.
#      With a sweep, the hosting capacity of each PV mode is the highest penetration (and every lower
#      one) where at least PASS_SHARE_THRESHOLD_PCT % of week-cases pass.
#
# Every random choice has its own named seed; with all seeds fixed, a study is repeated exactly.
# Settings are grouped in the order a user would choose them (see the Tut 4 decision tree).
# Figures are only saved to the results folders, never shown.
#
# Avry Krywolt, November 11, 2026

import shutil
import sys
from dataclasses import asdict
from pathlib import Path

SCRIPT_FOLDER = Path(__file__).resolve().parent
for folder in SCRIPT_FOLDER.parents:
    if (folder / "src" / "dss_toolkit").is_dir():
        sys.path.insert(0, str(folder / "src"))
        break

from dss_toolkit import (basecircuit, engine as eng, hosting, interactive, network as net, paths, plots, reports,
                         results as res, scenario as sc, timeseries as ts, topology as topo)

# =============================================================================================
# Settings, in selection order
# =============================================================================================
# ---- 1. Network: a folder and a master file (.dss or .txt), nothing else ----------------------
DATA_FOLDER = "tut_3_data"                                   # folder name, path from the repo root, or full path
MASTER_FILE_NAME = "LVcircuit-master.txt"
VOLTAGE_BASES_KV = (22.0, 0.4)                               # line-to-line; None = set by the data (SetkVBase lines)
BUS_COORDINATES_FILE_NAME = None      # 'bus, x, y' list or SetBusXY file; None = generated
PROFILE_FOLDER = None                                        # folder of the .npy profiles (None = DATA_FOLDER)
LOAD_PROFILE_FILE_NAME = "Residential load data 30-min resolution.npy"   # (profiles, 365 days, 48 steps) in kW
PV_PROFILE_FILE_NAME = "Residential PV data 30-min resolution.npy"       # (365 days, 48 steps), normalised 0-1
VOLTAGE_LIMITS_PU = (0.94, 1.10)                             # steady-state (averaged) customer voltage band
FIXED_LOAD_SHAPES = {}                                       # {load: shape} to fix by hand; {load: None} = random
RATING_OVERRIDES_KVA = {}                                    # {transformer: kVA} replaces a nameplate rating
# CRE21 (Team Nando Tutorial 4, put its tut_4_data folder in examples/Tut 4/):
#   DATA_FOLDER = "tut_4_data"; MASTER_FILE_NAME = "Master.txt"; VOLTAGE_BASES_KV = (66.0, 22.0, 0.4)
#   BUS_COORDINATES_FILE_NAME = None
#   LOAD_PROFILE_FILE_NAME = "Data House - 30 mins resolution.npy"
#   PV_PROFILE_FILE_NAME = "Data PV - 30 mins resolution.npy"
#   PV_RATINGS_KVA = (2.5, 3.5, 5.5, 8.0); PV_RATING_WEIGHTS = (0.08, 0.24, 0.52, 0.16)   (AusNet sizes)
ANONYMISE_REPORT = False                                     # True: codes instead of names in the network checks

# ---- 2. PV build: "random" (PV on a % of customers) or "sites" (the PV_SITES list) ----------
PV_BUILD = "random"
PV_RATINGS_KVA = (5.0, 6.6, 10.0)                            # ratings a random PV system can get (kVA = Pmpp)
PV_RATING_WEIGHTS = (1, 1, 2)                                # chance of each rating (None = equal chances)
PV_RATING_SEED = 1                                           # which rating each customer gets
PV_PLACEMENT_SEED = 1                                        # the order in which customers get PV
PV_SITES = [                                                 # sites build: load name and rating of each PV
    {"customer": "Load_MG1_1", "kva": 5.0},
    {"customer": "Load_MG1_8", "kva": 10.0},
]

# ---- 3. Penetration run (random build) and randomized runs -----------------------------------
PENETRATION_RUN = "sweep"                                    # "single" or "sweep"
SINGLE_PENETRATION_PCT = 100                                 # "single": compare the PV modes at this %
SWEEP_PENETRATIONS_PCT = (0, 20, 40, 60, 80, 100)            # "sweep": every % -> hosting capacity per mode
N_RUNS_PER_PENETRATION = 10                                  # randomized runs per penetration (1 to 1000)
REDRAW_PV_PLACEMENT = True                                   # draw again for every run? (False = same for all runs)
REDRAW_PV_RATING = True
REDRAW_LOAD_PROFILE = True
REDRAW_POWER_FACTOR = True
REDRAW_PHASE_CONNECTION = True                               # only used with RANDOMIZE_PHASE_CONNECTION (section 7)
INTRA_PENETRATION_SEED = 1                                   # seeds of the redrawn items for runs 1, 2 ... (run 0 = own seeds)

# ---- 4. PV operation: any 1 to 4 of "no_pv", "pv", "pv_volt_watt", "pv_volt_var" -------------
PV_MODES = ("no_pv", "pv", "pv_volt_watt", "pv_volt_var")
# Inverter control curves: EDIT HERE to test other settings. Voltage in pu of the inverter's rated
# voltage. Defaults: IEEE Std 1547-2018, Category B (Table 10 volt-watt, Table 8 volt-var).
# The first and last points only extend the curve flat to 0.5 and 1.5 pu.
VOLT_WATT_CURVE = sc.InverterControl(
    mode="volt_watt",
    voltage_pu=(0.50, 1.06, 1.10, 1.50),                     # V1 = 1.06, V2 = 1.10
    output_pu=(1.00, 1.00, 0.20, 0.20),                      # P1 = 1.0, P2 = 0.2 (pu of Pmpp)
    source="IEEE 1547-2018 Table 10, Category B default")
VOLT_VAR_CURVE = sc.InverterControl(
    mode="volt_var",
    voltage_pu=(0.50, 0.92, 0.98, 1.02, 1.08, 1.50),         # V1-V4 = VRef -0.08, -0.02, +0.02, +0.08 (VRef = 1.0)
    output_pu=(0.44, 0.44, 0.00, 0.00, -0.44, -0.44),        # Q1 = +44 % (inject), Q4 = -44 % (absorb), pu of kVA
    source="IEEE 1547-2018 Table 8, Category B default")

# ---- 5. Simulation window: one continuous week, the week of the worst (highest-peak) PV day ---
STEP_MINUTES = 30                                            # must match the profile data's own resolution (30 min
                                                              # today); point this and the two profile files at finer
                                                              # data (e.g. 10-minute profiles) when it is available --
                                                              # nothing else below needs to change
WEEK_LENGTH_DAYS = 7                                         # one continuous simulation window, this many days
STEADY_STATE_AVERAGE_MINUTES = 10                            # steady-state voltage and phase balance (VUF) are judged
                                                              # on a rolling average over this many minutes; no effect
                                                              # while STEP_MINUTES is already this long or longer

# ---- 6. Customers (loads without a fixed shape) ----------------------------------------------
LOAD_PROFILE_SEED = 1                                        # which profile each customer gets
POWER_FACTOR_SEED = 1                                        # power factor per customer and step -> kvar
POWER_FACTOR_RANGE = (0.90, 0.98)
RANDOMIZE_PHASE_CONNECTION = False                           # True: single-phase customers get a random phase
PHASE_CONNECTION_SEED = 1                                    # (PV follows its customer's phase)

# ---- 7. Pass / fail (VUF_LIMIT_* are still used, section 1; the rest are read by the commented-out
#         sweep in section 4 below only -- kept so settings.json still has them if that code returns) --
VIOLATION_THRESHOLD = 10                                     # largest violation score a day-case may have and pass
VIOLATION_THRESHOLD_UNIT = "pct_of_customers"                # "customers" or "pct_of_customers"
TRANSFORMER_OVERLOAD_WEIGHT = 5                              # each overloaded transformer counts as this many violations
LINE_OVERLOAD_WEIGHT = 5                                     # each overloaded line counts as this many violations
PHASE_BALANCE_WEIGHT = 5                                     # each three-phase bus over its VUF limit counts this many
VUF_LIMIT_PCT = 2.0                                          # voltage unbalance factor limit [%] at every three-phase bus
VUF_LIMIT_FAR_PCT = 3.0                                      # ... relaxed to this beyond VUF_FAR_DISTANCE_KM from the source
VUF_FAR_DISTANCE_KM = 20.0
PASS_SHARE_THRESHOLD_PCT = 90                                # % of day-cases that must pass at the hosting capacity

# ---- 8. Outputs: any of the groups below (tables and settings.json are always saved) ----------
OUTPUTS = ("study_figures", "penetration_figures", "box_plots", "network_map_html")
RESULTS_FOLDER = "results/tut4"                              # from the repo root; then <network>/<run type>/

# ---- 9. NEW: one site's hosting capacity by binary search -------------------------------------
SITE_CUSTOMER = "Load_MG1_1"                                 # the one customer/house to test (must be a random
                                                              # customer of this network -- see fixed_loads.csv /
                                                              # the printed customer count for what is available)
BACKGROUND_PV_PENETRATIONS_PCT = (0, 25, 50, 75, 100)        # one "made up" PV scenario elsewhere per search,
                                                              # not a sweep of many random runs (section 3 random build)
BACKGROUND_PV_BUILD_RUN_INDEX = 0                            # which run's seeds build that one-off background fleet
BINARY_SEARCH_MODES = ("pv", "pv_volt_watt", "pv_volt_var")  # modes to search (no_pv has no capacity to find)
LINE_OVERLOAD_PCT = 80                                       # instantaneous: any step over this % of a line's rating
TRANSFORMER_OVERLOAD_PCT = 100                               # instantaneous: any step over this % of nameplate
BINARY_SEARCH_START_KVA = 10.0                               # first site size tried above 0 kVA
BINARY_SEARCH_MAX_KVA = 500.0                                # giving-up size if nothing ever fails
BINARY_SEARCH_TOLERANCE_KVA = 1.0                            # stop bisecting once the bracket is this narrow

# =============================================================================================
# 1. Network: compile once, read it, give every bus coordinates
# =============================================================================================
project_root = paths.find_project_root(SCRIPT_FOLDER)
master_file = paths.locate_file(MASTER_FILE_NAME, DATA_FOLDER, start=SCRIPT_FOLDER, verbose=False)
data_folder = master_file.parent
profile_folder = (paths.locate_file(LOAD_PROFILE_FILE_NAME, PROFILE_FOLDER, start=SCRIPT_FOLDER, verbose=False).parent
                  if PROFILE_FOLDER else data_folder)
coordinates_file = data_folder / BUS_COORDINATES_FILE_NAME if BUS_COORDINATES_FILE_NAME else None
anon = reports.Anonymiser(ANONYMISE_REPORT)
engine = eng.start_engine()
plots.apply_style()

eng.build_circuit(engine, str(master_file), VOLTAGE_BASES_KV, bus_coordinates=coordinates_file)
info = topo.read_network(engine, RATING_OVERRIDES_KVA, FIXED_LOAD_SHAPES)
coords_share = len(info.coordinates) / max(len(info.buses), 1)
reports.print_network_checks(info, coords_share, anon)
coords = topo.generate_layout(info)                         # data coordinates, completed or generated
generated = {bus: xy for bus, xy in coords.items() if bus not in info.coordinates}
phase_buses = hosting.phase_balance_buses(engine, net.three_phase_buses(engine))  # drops a bus whose
# model declares 3 nodes but one carries almost no voltage (e.g. a split-phase service modelled with
# a non-physical third node) -- that near-zero phase would otherwise read as a near-100% voltage
# unbalance that is not a real phase balance problem
phase_limits = hosting.phase_balance_limits(phase_buses, info.tree_depth_km, VUF_LIMIT_PCT, VUF_LIMIT_FAR_PCT,
                                            VUF_FAR_DISTANCE_KM)
if not phase_limits:
    print("NOTE: no three-phase bus in this network: the phase balance check is not applicable")
setup = hosting.StudySetup(circuit_source=str(master_file), voltage_bases_kv=VOLTAGE_BASES_KV, limits=VOLTAGE_LIMITS_PU,
                           bus_coordinates=[coordinates_file, generated],   # the data file keeps any SetkVBase lines
                           customer_phases=info.load_phases, phase_unbalance_limits_pct=phase_limits)
customers = info.random_customers                            # random profiles and PV; fixed-shape loads keep theirs
load_profiles_kw = ts.read_profile_file(profile_folder / LOAD_PROFILE_FILE_NAME)
pv_profiles_pu = ts.read_profile_file(profile_folder / PV_PROFILE_FILE_NAME)
network_name = info.circuit_name.lower()

# One continuous week: the calendar week (aligned to day 0 of the profile data) containing the
# worst (highest-peak) PV day, clamped so it never runs past the data.
steps_per_day = 24 * 60 // STEP_MINUTES
n_profile_days = pv_profiles_pu.shape[0]
worst_day = sc.rank_pv_days(pv_profiles_pu)[0]
week_start = min(worst_day // WEEK_LENGTH_DAYS, n_profile_days // WEEK_LENGTH_DAYS - 1) * WEEK_LENGTH_DAYS
window = sc.TimeWindow.days(week_start, WEEK_LENGTH_DAYS, steps_per_day=steps_per_day, step_minutes=STEP_MINUTES)
pv_profile = ts.profiles_in_window(pv_profiles_pu, window)   # the week's PV shape, shared by every scenario

# =============================================================================================
# 2. Study plan (every selection above) and results folders
# =============================================================================================
plan = sc.StudyPlan(
    circuit_name=network_name,
    pv_build=PV_BUILD, pv_ratings_kva=PV_RATINGS_KVA, pv_rating_weights=PV_RATING_WEIGHTS,
    pv_rating_seed=PV_RATING_SEED, pv_placement_seed=PV_PLACEMENT_SEED, pv_sites=PV_SITES,
    penetration_run=PENETRATION_RUN,
    penetrations_pct=SWEEP_PENETRATIONS_PCT if PENETRATION_RUN == "sweep" else (SINGLE_PENETRATION_PCT,),
    n_runs_per_penetration=N_RUNS_PER_PENETRATION,
    redraw_pv_placement=REDRAW_PV_PLACEMENT, redraw_pv_rating=REDRAW_PV_RATING,
    redraw_load_profile=REDRAW_LOAD_PROFILE, redraw_power_factor=REDRAW_POWER_FACTOR,
    redraw_phase_connection=REDRAW_PHASE_CONNECTION, intra_penetration_seed=INTRA_PENETRATION_SEED,
    pv_modes=PV_MODES, inverter_controls={"volt_watt": VOLT_WATT_CURVE, "volt_var": VOLT_VAR_CURVE},
    # rank_interval / include_best_day / use_matched_load_day / load_day_seed are not used: this
    # script simulates one continuous week (section 5), not individually ranked/sampled days
    load_profile_seed=LOAD_PROFILE_SEED, power_factor_seed=POWER_FACTOR_SEED, power_factor_range=POWER_FACTOR_RANGE,
    randomize_phase_connection=RANDOMIZE_PHASE_CONNECTION, phase_connection_seed=PHASE_CONNECTION_SEED)
for note in plan.notes():
    print(f"NOTE: {note}")
if RANDOMIZE_PHASE_CONNECTION and not info.tap_points:
    print("NOTE: no single-phase customer's phase can be changed in this network: phases are kept as in the data")

run_folder = project_root / RESULTS_FOLDER / network_name / ("penetration_sweep" if plan.is_sweep else "single_penetration")
shutil.rmtree(run_folder, ignore_errors=True)                # fresh results for this run type
box_folder = run_folder / "box_plots"


def penetration_folder(penetration_pct):
    """One subfolder per penetration (no PV = pen_000); 'pv_sites' for a site list."""
    return run_folder / ("pv_sites" if penetration_pct is None else f"pen_{int(penetration_pct):03d}")


max_violations = hosting.violation_limit(VIOLATION_THRESHOLD, VIOLATION_THRESHOLD_UNIT, len(info.loads))
res.save_settings({**asdict(plan), "data_folder": DATA_FOLDER, "master_file": MASTER_FILE_NAME,
                   "voltage_bases_kv": VOLTAGE_BASES_KV, "voltage_limits_pu": VOLTAGE_LIMITS_PU,
                   "fixed_load_shapes": FIXED_LOAD_SHAPES, "rating_overrides_kva": RATING_OVERRIDES_KVA,
                   "violation_threshold": VIOLATION_THRESHOLD, "violation_threshold_unit": VIOLATION_THRESHOLD_UNIT,
                   "max_violation_score": max_violations, "transformer_overload_weight": TRANSFORMER_OVERLOAD_WEIGHT,
                   "line_overload_weight": LINE_OVERLOAD_WEIGHT, "phase_balance_weight": PHASE_BALANCE_WEIGHT,
                   "vuf_limit_pct": VUF_LIMIT_PCT, "vuf_limit_far_pct": VUF_LIMIT_FAR_PCT,
                   "vuf_far_distance_km": VUF_FAR_DISTANCE_KM, "n_phase_balance_buses": len(phase_limits),
                   "pass_share_threshold_pct": PASS_SHARE_THRESHOLD_PCT, "step_minutes": STEP_MINUTES,
                   "week_length_days": WEEK_LENGTH_DAYS, "steady_state_average_minutes": STEADY_STATE_AVERAGE_MINUTES,
                   "week_start_day": week_start, "window": window.label,
                   "outputs": OUTPUTS}, run_folder / "settings.json")
fixed_table = topo.fixed_loads_table(info)
res.to_table(fixed_table).reindex(columns=["load", "shape", "found_by", "phase", "bus"]).to_csv(
    run_folder / "fixed_loads.csv", index=False)
print(f"{len(customers)} customers get random profiles{' and may get PV' if PV_BUILD == 'random' else ''}; "
      f"{len(info.fixed_loads)} loads keep a fixed shape (fixed_loads.csv)")

# One pseudo-day-rank, so the figure code below (built for several ranked days) still runs unchanged
# on this single simulated week -- it naturally collapses to the "one name" case in each place.
sampled_days = [(0, week_start)]
day_names = {0: "week"}
big_network = len(info.buses) > 300                          # no bus labels on the PNG maps

# =============================================================================================
# 3. Build the study circuit once (every PV system and inverter control in place, switched off)
# =============================================================================================
pv_candidates = list(customers) + [s["customer"] for s in PV_SITES if PV_BUILD == "sites"]
pv_candidates = list(dict.fromkeys(next((l for l in info.loads if l.lower() == c.lower()), c) for c in pv_candidates))
base = basecircuit.BaseCircuit(engine, setup, info, pv_candidates, plan.inverter_controls,
                               n_steps=window.n_steps, step_minutes=STEP_MINUTES)


def week_scenarios():
    """Every scenario of the plan on the one continuous week: run x PV mode x penetration. No day
    ranking or sampling -- every run simulates the same WINDOW (demand and PV profiles sliced from
    the same week, so they stay time-aligned)."""
    for run_index in range(plan.n_runs_per_penetration):
        seeds = plan.run_seeds(run_index)
        connections, run_phases = None, info.load_phases
        if plan.randomize_phase_connection:
            connections, run_phases = sc.assign_phase_connections(info.tap_points, info.load_phases,
                                                                   seeds["phase_connection"])
        profile_index = sc.assign_load_profiles(customers, load_profiles_kw.shape[0], seeds["load_profile"])
        demand = sc.build_demand(profile_index, load_profiles_kw, window, seeds["power_factor"], plan.power_factor_range)
        for pv_mode in plan.pv_modes:
            for penetration_pct in plan.penetrations_for(pv_mode):
                fleet = [] if pv_mode == "no_pv" else sc.plan_pv_fleet(plan, customers, pv_profile, penetration_pct, run_index)
                tags = {"circuit": plan.circuit_name, "pv_build": plan.pv_build, "pv_mode": pv_mode,
                        "penetration_pct": penetration_pct, "random_run": run_index, "n_pv_systems": len(fleet),
                        "pv_total_kva": sum(d.kva for d in fleet), "pv_rank": 0, "pv_day": week_start,
                        "pv_peak_pu": float(pv_profile.max()), "load_day": week_start, "window": window.label}
                if run_phases is not None:
                    kva = {ph: sum(d.kva for d in fleet if run_phases.get(d.customer) == ph) for ph in "ABC"}
                    tags.update({f"pv_kva_phase_{ph.lower()}": kva[ph] for ph in "ABC"})
                    tags["pv_kva_phase_spread"] = max(kva.values()) - min(kva.values())
                tags.update({
                    "pv_placement_seed": seeds["pv_placement"] if plan.pv_build == "random" else None,
                    "pv_rating_seed": seeds["pv_rating"] if plan.pv_build == "random" else None,
                    "load_profile_seed": seeds["load_profile"], "power_factor_seed": seeds["power_factor"],
                    "phase_connection_seed": seeds["phase_connection"] if plan.randomize_phase_connection else None})
                scenario = sc.Scenario(window, demand, fleet, tags, connections=connections,
                                       customer_phases=run_phases if plan.randomize_phase_connection else None)
                yield scenario.with_pv_mode(pv_mode, plan.inverter_controls)


per_run = sum(len(plan.penetrations_for(m)) for m in PV_MODES)
n_runs = plan.n_runs_per_penetration * per_run
expected = hosting.estimate_runtime(engine, setup, week_scenarios(), n_runs, n_sample=min(8, per_run),
                                    base_circuit=base, pool=per_run)
print(f"{anon(network_name, 'circuit')}: {N_RUNS_PER_PENETRATION} runs x 1 week ({window.label}) x {len(PV_MODES)} PV modes"
      f"{f' x {len(plan.penetrations_to_run)} penetrations' if plan.is_sweep else ''} = {n_runs} week-long power flows, "
      f"about {hosting.format_duration(expected)} (timed on this week, so probably less)")

# =============================================================================================
# COMMENTED OUT (Dec 29, 2026): the original Monte-Carlo sweep hosting-capacity check (sections
# 4-8 below -- run, score, pass-share, hosting capacity, and every figure built on it). Kept for
# reference only; not executed. A fresh binary-search hosting-capacity method goes below it.
# =============================================================================================
# # =============================================================================================
# # 4. Run: every randomized run x PV mode x penetration, all on the one simulated week
# # =============================================================================================
# time_series = res.TimeSeriesAverage()                        # the week's time series, averaged over runs


# def keep_time_series(sim, row):
#     if row["pv_rank"] in day_names:
#         time_series.add((row["penetration_pct"], row["pv_mode"], row["pv_rank"]), sim)


# table, _ = hosting.run_study(
#     engine, setup, week_scenarios(), base_circuit=base,
#     results_file=lambda row: penetration_folder(row["penetration_pct"]) / "runs.csv",
#     on_simulation=keep_time_series, n_scenarios=n_runs, progress_every=max(1, n_runs // 10),
#     steady_state_average_minutes=STEADY_STATE_AVERAGE_MINUTES)
# if not table["converged"].all():
#     print(f"WARNING: {(~table['converged']).sum()} runs did not converge at every step (see 'converged' in runs.csv)")

# # =============================================================================================
# # 5. Pass share, averages over runs, hosting capacity
# # =============================================================================================
# mode_labels, mode_colours = sc.PV_MODES, plots.PV_MODE_COLOURS
# scored = hosting.score_day_cases(table, max_violations, TRANSFORMER_OVERLOAD_WEIGHT, LINE_OVERLOAD_WEIGHT,
#                                  PHASE_BALANCE_WEIGHT)
# scored["noncompliant_customer_pct"] = 100 * scored["n_noncompliant_customers"] / len(info.loads)
# pass_shares = hosting.pass_share_table(scored)
# averaged = hosting.average_runs(scored, ("pv_mode", "penetration_pct", "pv_rank"))
# scored.to_csv(run_folder / "day_cases.csv", index=False)
# pass_shares.to_csv(run_folder / "pass_share_by_penetration.csv", index=False)
# averaged.to_csv(run_folder / "runs_averaged_by_day.csv", index=False)
# reports.print_summary_table(pass_shares, [
#     ("PV mode", "pv_mode", "s"), ("PV %", "penetration_pct", "d"), ("Day-cases", "n_day_cases", "d"),
#     ("Passed", "n_passed", "d"), ("Pass share (%)", "pass_share_pct", ".1f"),
#     ("V violations", "n_voltage_violation_cases", "d"), ("Transf. overload", "n_transformer_overload_cases", "d"),
#     ("Line overload", "n_line_overload_cases", "d"), ("Phase unbalance", "n_phase_violation_cases", "d"),
#     ("Mean score", "mean_violation_score", ".2f"), ("Worst score", "max_violation_score", "d")],
#     f"Day-cases passing (score <= {max_violations:g}; each overloaded transformer = {TRANSFORMER_OVERLOAD_WEIGHT}, "
#     f"each overloaded line = {LINE_OVERLOAD_WEIGHT}, each bus over its VUF limit = {PHASE_BALANCE_WEIGHT})")
# if plan.is_sweep:
#     pv_pass_shares = pass_shares[pass_shares["pv_mode"] != "no_pv"]
#     capacity = hosting.hosting_capacity_from_pass_share(pv_pass_shares, PASS_SHARE_THRESHOLD_PCT)
#     capacity.to_csv(run_folder / "hosting_capacity.csv", index=False)
#     reports.print_summary_table(capacity, [
#         ("PV mode", "pv_mode", "s"), ("Hosting capacity (%)", "hosting_capacity_pct", "d"),
#         ("Day-cases", "n_day_cases", "d"), ("Passed", "n_passed", "d"), ("Pass share (%)", "pass_share_pct", ".1f")],
#         f"Hosting capacity: at least {PASS_SHARE_THRESHOLD_PCT} % of day-cases pass at it and every lower penetration")

# # Metrics shown against PV day rank / penetration: only those this network has. The hosting capacity
# # check covers steady-state voltage, line current limits, transformer/regulator loading and phase
# # balance (VUF) only; PV curtailment and PV power are not part of the check and are not shown here.
# ALL_METRICS = {"n_noncompliant_customers": "Non-compliant customers", "v_max_pu": "Highest customer voltage (pu)",
#                "max_head_transformer_utilisation_pct": "Head transformer, peak loading (%)",
#                "max_transformer_utilisation_pct": "Distribution transformers, highest loading (%)",
#                "max_mv_line_utilisation_pct": "MV lines, highest loading (%)",
#                "max_lv_line_utilisation_pct": "LV lines, highest loading (%)",
#                "max_vuf_pct": "Highest phase voltage unbalance, VUF (%)"}
# METRICS = {c: label for c, label in ALL_METRICS.items() if c in averaged and averaged[c].notna().any()}
# HLINES = {"v_max_pu": VOLTAGE_LIMITS_PU[1], **{c: 100 for c in METRICS if c.endswith("utilisation_pct")}}


# def rows_at(frame, penetration_pct):
#     """Rows of one penetration plus the no-PV baseline (no PV is simulated once, at 0 %)."""
#     at = frame["penetration_pct"].isna() if penetration_pct is None else frame["penetration_pct"].eq(penetration_pct)
#     return frame[at | frame["pv_mode"].eq("no_pv")]


# def penetration_text(penetration_pct):
#     return "PV sites" if penetration_pct is None else f"{penetration_pct} % PV penetration"


# def runs_text():
#     return f"{N_RUNS_PER_PENETRATION} runs x 1 week ({window.label})"


# # =============================================================================================
# # 6. Study figures (fig01, fig03-06, in the run folder)
# # =============================================================================================
# if "network_map_html" in OUTPUTS:
#     interactive.save_network_html(interactive.network_figure(info, coords, title=f"{network_name} network"),
#                                   run_folder / "network_map.html")
# if "study_figures" in OUTPUTS:
#     plots.save_figure(plots.plot_network_map(engine, title=f"{network_name} network",
#                                              labels=False if big_network else "short"), run_folder / "fig01_network_map.png")
#     print("fig02 skipped (PV day ranking): not applicable -- one continuous week is simulated, not ranked days")
#     if plan.is_sweep:
#         for number, (rank, day_name) in zip((3, 4), day_names.items()):
#             plots.save_figure(plots.plot_metrics_vs_x(
#                 averaged[averaged["pv_rank"].eq(rank) & averaged["pv_mode"].ne("no_pv")], "penetration_pct", METRICS,
#                 "pv_mode", f"PV modes by penetration, {day_name.replace('_', ' ')} (rank {rank}), "
#                            f"mean of {N_RUNS_PER_PENETRATION} runs", mode_labels,
#                 xlabel="PV penetration (% of customers)", hlines=HLINES, group_colours=mode_colours),
#                 run_folder / f"fig{number:02d}_modes_by_penetration_{day_name}.png")
#         notes = [f"{int(r['n_passed'])} of {int(r['n_day_cases'])} day-cases passed ({r['pass_share_pct']:.1f} %)"
#                  if r["hosting_capacity_pct"] == r["hosting_capacity_pct"] else "lowest penetration failed"
#                  for r in capacity.to_dict("records")]
#         plots.save_figure(plots.plot_bars(
#             [mode_labels[m] for m in capacity["pv_mode"]], list(capacity["hosting_capacity_pct"]),
#             "Hosting capacity (% of customers)", "PV hosting capacity per PV mode", missing_text="fails at lowest %",
#             colours=[mode_colours[m] for m in capacity["pv_mode"]], notes=notes,
#             footnote=f"Day-case passes: violation score <= {max_violations:g} (each overloaded transformer = "
#                      f"{TRANSFORMER_OVERLOAD_WEIGHT}, line = {LINE_OVERLOAD_WEIGHT}, unbalanced bus = "
#                      f"{PHASE_BALANCE_WEIGHT}); hosting capacity needs >= "
#                      f"{PASS_SHARE_THRESHOLD_PCT} % of day-cases passing ({runs_text()} per penetration)."),
#             run_folder / "fig05_hosting_capacity.png")
#         plots.save_figure(plots.plot_metrics_vs_x(
#             pv_pass_shares, "penetration_pct",
#             {"pass_share_pct": "Day-cases passing (%)", "voltage_violation_case_pct": "Day-cases with voltage violations (%)",
#              "transformer_overload_case_pct": "Day-cases with a transformer overload (%)",
#              "line_overload_case_pct": "Day-cases with a line overload (%)"}, "pv_mode",
#             f"Day-cases by penetration ({runs_text()} each)", mode_labels, xlabel="PV penetration (% of customers)",
#             hlines={"pass_share_pct": PASS_SHARE_THRESHOLD_PCT}, group_colours=mode_colours),
#             run_folder / "fig06_pass_share_by_penetration.png")

# # =============================================================================================
# # 7. Figures for each penetration (fig07, fig09, in pen_xxx folders)
# # =============================================================================================
# if "penetration_figures" in OUTPUTS:
#     best_runs = hosting.best_placement_runs(scored)
#     for penetration_pct in plan.penetrations_to_run:
#         folder, label = penetration_folder(penetration_pct), penetration_text(penetration_pct)
#         best = best_runs[best_runs["penetration_pct"].isna() if penetration_pct is None
#                          else best_runs["penetration_pct"].eq(penetration_pct)]
#         if len(best) and (penetration_pct is None or penetration_pct > 0):
#             best = best.iloc[0]
#             run = int(best["random_run"])
#             fleet = sc.plan_pv_fleet(plan, customers, pv_profile, penetration_pct, run)
#             phases = info.load_phases
#             if RANDOMIZE_PHASE_CONNECTION and info.tap_points:
#                 phases = sc.assign_phase_connections(info.tap_points, info.load_phases,
#                                                      plan.run_seeds(run)["phase_connection"])[1]
#             title = (f"PV placement, {label}: best of {N_RUNS_PER_PENETRATION} runs (run {run}, "
#                      f"{mode_labels[best['pv_mode']]}, violation score {best['violation_score']:g} over the week)")
#             plots.save_figure(plots.plot_der_map(engine, sc.Scenario(window, {}, fleet), customer_phases=phases, title=title,
#                                                  labels=False if big_network else "short"),
#                               folder / "fig07_pv_placement_best_run.png")
#             if "network_map_html" in OUTPUTS:
#                 interactive.save_network_html(interactive.network_figure(info, coords, title, der=fleet, customer_phases=phases),
#                                               folder / "pv_placement_best_run.html")
#         if penetration_pct == plan.penetrations_to_run[0]:
#             print("fig08 skipped (PV modes by PV day rank): not applicable -- a single simulated week has one rank")
#         for offset, (rank, day_name) in enumerate(day_names.items()):
#             keys = [k for k in time_series.keys() if k[2] == rank and (k[0] == penetration_pct or k[1] == "no_pv")]
#             series = {k[1]: time_series.get(k) for k in sorted(keys, key=lambda k: list(PV_MODES).index(k[1]))}
#             title = f"{window.label}, {label}, mean of {N_RUNS_PER_PENETRATION} runs"
#             plots.save_figure(plots.plot_voltage_bands({mode_labels[m]: (s["V_mean"], s["V_min"], s["V_max"])
#                                                         for m, s in series.items()},
#                                                        VOLTAGE_LIMITS_PU, title=f"Customer voltages, {title}"),
#                               folder / f"fig{9 + offset:02d}_voltages_{day_name}.png")

# # =============================================================================================
# # 8. Box plots (fig15-21, in box_plots/): the spread over every day-case (runs x days)
# # =============================================================================================
# if "box_plots" in OUTPUTS:
#     BOX_PLOTS = [  # (file name, column, axis label, reference line)
#         ("fig15_noncompliant_customers", "noncompliant_customer_pct", "Non-compliant customers (% of customers)",
#          VIOLATION_THRESHOLD if VIOLATION_THRESHOLD_UNIT == "pct_of_customers" else None),
#         ("fig16_highest_voltage", "v_max_pu", "Highest customer voltage (pu)", VOLTAGE_LIMITS_PU[1]),
#         ("fig17_head_transformer_loading", "max_head_transformer_utilisation_pct", "Head transformer, peak loading (%)", 100),
#         ("fig18_distribution_transformer_loading", "max_transformer_utilisation_pct",
#          "Distribution transformers, highest loading (%)", 100),
#         ("fig19_mv_line_loading", "max_mv_line_utilisation_pct", "MV lines, highest loading (%)", 100),
#         ("fig20_lv_line_loading", "max_lv_line_utilisation_pct", "LV lines, highest loading (%)", 100),
#         ("fig21_phase_unbalance", "max_vuf_pct", "Highest phase voltage unbalance, VUF (%)", VUF_LIMIT_PCT)]
#     box_rows = scored.assign(penetration_pct=scored["penetration_pct"].fillna(0))
#     for file_name, column, ylabel, hline in BOX_PLOTS:
#         if column not in box_rows or box_rows[column].isna().all():
#             print(f"{file_name[:5]} skipped ({ylabel.split(',')[0]}): not applicable to this network")
#             continue
#         plots.save_figure(plots.plot_box_by_group(
#             box_rows, column, ylabel, f"{ylabel} - every day-case ({runs_text()} per box)", group_labels=mode_labels,
#             group_colours=mode_colours, hline=hline), box_folder / f"{file_name}.png")

# print(f"\nResults ({len(table)} runs, {window.label}) and figures saved to "
#       f"{run_folder.relative_to(project_root).as_posix() if not ANONYMISE_REPORT else 'results/tut4/<network>/'}")

# =============================================================================================
# 9. NEW: one site's hosting capacity by binary search, against a one-off background PV scenario
# =============================================================================================
# For each BACKGROUND_PV_PENETRATIONS_PCT and each BINARY_SEARCH_MODES: one fixed ("made up") PV
# fleet is built on every customer except SITE_CUSTOMER, at that background penetration (the usual
# random PV build, one run's seeds -- not repeated over many randomized runs). SITE_CUSTOMER then
# gets its own PV, whose size [kVA] is bisected (hosting.bisect_hosting_capacity) between 0 kVA and
# a size that fails. A try fails on Stage 1 (any single step with a line over LINE_OVERLOAD_PCT % of
# its rating or a transformer over TRANSFORMER_OVERLOAD_PCT % of nameplate, anywhere in the network)
# or Stage 2 (the week-averaged customer voltage outside VOLTAGE_LIMITS_PU, or phase voltage
# unbalance (VUF) over its limit, both averaged over STEADY_STATE_AVERAGE_MINUTES, anywhere in the
# network) -- hosting.compliance() checks both stages in one call.
site_customer_matches = [c for c in customers if c.lower() == SITE_CUSTOMER.lower()]
if not site_customer_matches:
    raise ValueError(f"SITE_CUSTOMER {SITE_CUSTOMER!r} is not one of this network's {len(customers)} random "
                     f"customers -- check the spelling against fixed_loads.csv or the network's load names")
SITE_CUSTOMER = site_customer_matches[0]      # the network's own spelling (customer/load names fold to lower case)
background_customers = [c for c in customers if c != SITE_CUSTOMER]
site_seeds = plan.run_seeds(BACKGROUND_PV_BUILD_RUN_INDEX)
site_profile_index = sc.assign_load_profiles(customers, load_profiles_kw.shape[0], site_seeds["load_profile"])
site_demand = sc.build_demand(site_profile_index, load_profiles_kw, window, site_seeds["power_factor"],
                              plan.power_factor_range)

site_rows = []
for background_pct in BACKGROUND_PV_PENETRATIONS_PCT:
    background_fleet = ([] if background_pct == 0 else
                        sc.plan_pv_fleet(plan, background_customers, pv_profile, background_pct,
                                         BACKGROUND_PV_BUILD_RUN_INDEX))
    for pv_mode in BINARY_SEARCH_MODES:
        def try_kva(kva, background_fleet=background_fleet, pv_mode=pv_mode, background_pct=background_pct):
            site_der = [] if kva <= 0 else [sc.DER("pv", SITE_CUSTOMER, kva, pv_profile)]
            tags = {"circuit": plan.circuit_name, "site_customer": SITE_CUSTOMER, "background_pv_pct": background_pct,
                    "pv_mode": pv_mode, "site_kva": kva, "window": window.label}
            scenario = sc.Scenario(window, site_demand, background_fleet + site_der, tags=tags).with_pv_mode(
                pv_mode, plan.inverter_controls)
            sim = base.simulate(scenario)
            return hosting.compliance(sim, VOLTAGE_LIMITS_PU, STEADY_STATE_AVERAGE_MINUTES,
                                      LINE_OVERLOAD_PCT, TRANSFORMER_OVERLOAD_PCT, phase_limits)["compliant"]

        capacity_kva, trials = hosting.bisect_hosting_capacity(
            try_kva, BINARY_SEARCH_START_KVA, BINARY_SEARCH_MAX_KVA, BINARY_SEARCH_TOLERANCE_KVA)
        print(f"{anon(network_name, 'circuit')}: {SITE_CUSTOMER} / {sc.PV_MODES[pv_mode]}, "
              f"{background_pct} % background PV -> hosting capacity {capacity_kva:.1f} kVA ({len(trials)} tries)")
        site_rows.append({"site_customer": SITE_CUSTOMER, "background_pv_pct": background_pct, "pv_mode": pv_mode,
                          "hosting_capacity_kva": round(capacity_kva, 2), "n_tries": len(trials),
                          "tried_kva": ", ".join(f"{k:.1f}" for k, _ in trials),
                          "tried_passed": ", ".join("P" if p else "F" for _, p in trials)})

site_table = res.to_table(site_rows)
site_table.to_csv(run_folder / "site_hosting_capacity.csv", index=False)
reports.print_summary_table(site_table, [
    ("Site", "site_customer", "s"), ("Background PV (%)", "background_pv_pct", "d"), ("PV mode", "pv_mode", "s"),
    ("Hosting capacity (kVA)", "hosting_capacity_kva", ".1f"), ("Tries", "n_tries", "d")],
    f"{SITE_CUSTOMER}: hosting capacity by binary search (line > {LINE_OVERLOAD_PCT:g} % of rating, transformer > "
    f"{TRANSFORMER_OVERLOAD_PCT:g} % of nameplate -- instantaneous; voltage outside {VOLTAGE_LIMITS_PU} pu or VUF "
    f"over its limit -- {STEADY_STATE_AVERAGE_MINUTES}-minute average; bisected to {BINARY_SEARCH_TOLERANCE_KVA:g} kVA)")
print(f"\nSite hosting capacity saved to "
     f"{(run_folder / 'site_hosting_capacity.csv').relative_to(project_root).as_posix() if not ANONYMISE_REPORT else 'results/tut4/<network>/site_hosting_capacity.csv'}")

if "study_figures" in OUTPUTS:
    plots.save_figure(plots.plot_metrics_vs_x(
        site_table.assign(background_pv_pct=site_table["background_pv_pct"].astype(float)),
        "background_pv_pct", {"hosting_capacity_kva": f"{SITE_CUSTOMER} hosting capacity (kVA)"}, "pv_mode",
        f"{SITE_CUSTOMER}: hosting capacity vs. background PV penetration elsewhere", sc.PV_MODES,
        xlabel="background PV penetration elsewhere (% of other customers)", group_colours=plots.PV_MODE_COLOURS),
        run_folder / "fig22_site_hosting_capacity.png")
