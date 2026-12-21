# Avry dev 2: first-stage upgrade optimization, built with dss_toolkit (src/dss_toolkit, modules
# catalogue, upgrades, objective and optimize). Standalone: it uses the power flow, time series and
# hosting capacity bricks of the earlier tutorials but does not repeat their studies (no Monte Carlo
# runs, no verification).
#
# What the script does:
#   1. Compiles the network and reads it (sources, transformers, rated lines, loads).
#   2. Builds the evaluation scenario: measured load profiles for every customer and customer PV at
#      PV_PENETRATION_PCT on the PV days chosen in section 3 (highest PV peak by default).
#   3. Runs the network as it is and finds the candidate sites for every enabled catalogue upgrade
#      (upgrade_catalogue.xlsx, read through its CSV export). Each site is one decision variable:
#      0 = no upgrade, 1, 2 ... = the options that fit it.
#   4. Searches for the best plan with the chosen METHOD. Every plan is applied to the network and
#      simulated in every stage year of the config (demand grown by the load growth, only the
#      upgrades built by then; each upgrade picks its build year when choose_build_year is on);
#      a plan that breaks a planning limit in any stage (report section 4.1: 0.94-1.06 pu on
#      10-minute averages, lines below 80 %, transformers below nameplate; set in the config file)
#      is rejected. Only compliant plans are scored, with the objective form of the config file
#      (net present cost by default, or DER energy within a budget).
#   5. Checks the best plans over a whole week in every stage, and sweeps PV penetration with and without the best
#      plan: hosting capacity before and after, and the capacity left at the study penetration.
#   6. Saves the tables, figures and settings.json; prints only what is happening and where the
#      results are.
#
# The objective (form, terms, weights, values, limits) lives in OBJECTIVE_CONFIG_FILE_NAME, so it
# can be changed without editing code: by hand, or with the local page Avry_dev_2_config_ui.py.
# Every random choice has its own named seed; with all seeds fixed, a run is repeated exactly.
# Packages (once): pip install pymoo==0.6.2   (optional second method "tpe": pip install optuna)
#
# Avry Krywolt, December 21, 2026

import shutil
import sys
import time
from dataclasses import replace
from pathlib import Path

SCRIPT_FOLDER = Path(__file__).resolve().parent
for folder in SCRIPT_FOLDER.parents:
    if (folder / "src" / "dss_toolkit").is_dir():
        sys.path.insert(0, str(folder / "src"))
        break

import numpy as np
import pandas as pd

from dss_toolkit import (catalogue as cat, engine as eng, hosting, network as net, objective as obj, optimize as opt,
                         paths, plots, reports, results as res, scenario as sc, timeseries as ts, topology as topo,
                         upgrades as upg)

# =============================================================================================
# Settings, in selection order (see the Avry dev 2 decision tree)
# =============================================================================================
# ---- 1. Network and data: a folder and a master file, and the profiles ----------------------
DATA_FOLDER = "examples/Tut 3/tut_3_data"                    # LV test circuit (31 customers); path from the repo root
MASTER_FILE_NAME = "LVcircuit-master.txt"
VOLTAGE_BASES_KV = (22.0, 0.4)                               # line-to-line; None = set by the data
BUS_COORDINATES_FILE_NAME = None                             # None = coordinates from the data (if any)
PROFILE_FOLDER = None                                        # folder of the .npy profiles (None = DATA_FOLDER)
LOAD_PROFILE_FILE_NAME = "Residential load data 30-min resolution.npy"   # (profiles, 365 days, 48 steps) in kW
PV_PROFILE_FILE_NAME = "Residential PV data 30-min resolution.npy"       # (365 days, 48 steps), normalised 0-1
LOAD_PROFILE_SCALING = "as_recorded"                         # "as_recorded" (kW) or "to_load_rating" (peak = load kW)
RATING_OVERRIDES_KVA = {}                                    # {transformer: kVA} replaces a nameplate rating
ANONYMISE_REPORT = False                                     # True: codes instead of names in messages

# ---- 2. Upgrade catalogue: which upgrades, and where they may go -----------------------------
CATALOGUE_FILE_NAME = "upgrade_catalogue.csv"                # CSV export of upgrade_catalogue.xlsx (sheet 'catalogue')
UPGRADE_TYPES = None                                         # None = every type the catalogue enables; or a tuple of types
MAX_SITES_PER_TYPE = {"reconductor": 3, "utility_pv": 3, "capacitor": 2, "voltage_regulator": 2}   # others: 5
CANDIDATE_MIN_LOADING_PCT = {"reconductor": 0, "transformer_upsize": 60}  # base-case loading a line / transformer needs
SITE_BUSES = {}                                              # {"utility_pv": [bus, ...]}: name the sites; {} = spread
                                                             # along the path from the source to the farthest bus

# ---- 3. Evaluation: what every plan is tested on ---------------------------------------------
PV_PENETRATION_PCT = 60                                      # customer PV at this % of customers
PV_KVA_PER_SYSTEM = 6.0                                      # rating of every customer PV system (kVA = Pmpp)
PV_PLACEMENT_SEED = 1                                        # which customers have PV
LOAD_PROFILE_SEED = 1                                        # which measured profile each customer gets
POWER_FACTOR_SEED = 1                                        # power factor per customer and step -> kvar
POWER_FACTOR_RANGE = (0.90, 0.98)
EVALUATION_PV_DAY_RANKS = (0,)                               # PV days by rank (0 = highest peak = worst case)
EVALUATION_PEAK_DEMAND_DAYS = 1                              # + this many days of highest network demand (where load
                                                             #   growth bites: under-voltage, overloads); 0 = PV days only
SCREEN_CRITICAL_STEPS = True                                 # reject a plan at the hardest steps before the full day
FINAL_CHECK_DAYS = 7                                         # the best plans are checked over this many days
N_FINAL_CHECK_PLANS = 3
HOSTING_SWEEP_PENETRATIONS_PCT = (0, 20, 40, 60, 80, 100)    # hosting capacity with and without the best plan
VOLT_WATT_CURVE = sc.InverterControl(                        # used by the catalogue's inverter_setting options
    mode="volt_watt", voltage_pu=(0.50, 1.06, 1.10, 1.50), output_pu=(1.00, 1.00, 0.20, 0.20),
    source="IEEE 1547-2018 Table 10, Category B default")
VOLT_VAR_CURVE = sc.InverterControl(
    mode="volt_var", voltage_pu=(0.50, 0.92, 0.98, 1.02, 1.08, 1.50), output_pu=(0.44, 0.44, 0.00, 0.00, -0.44, -0.44),
    source="IEEE 1547-2018 Table 8, Category B default")

# ---- 4. Objective: form, terms, weights, values and limits live in this file ----------------
OBJECTIVE_CONFIG_FILE_NAME = "objective_config.json"         # next to this script; edit it or use the config page

# ---- 5. Optimizer --------------------------------------------------------------------------
METHOD = "ga"                                                # "ga", "nsga2", "exhaustive", "random" or "tpe"
EVALUATION_BUDGET = 1000                                     # plans to evaluate (exhaustive: all of them)
POPULATION_SIZE = 20                                         # plans per generation (ga, nsga2)
OPTIMIZER_SEED = 1                                           # the method's random choices
N_RANKED_PLANS = 10

# ---- 6. Outputs ----------------------------------------------------------------------------
RESULTS_FOLDER = "results/avry_dev_2"                        # from the repo root; then <network>/<run type>/

# =============================================================================================
# Helpers
# =============================================================================================
anon = reports.Anonymiser(ANONYMISE_REPORT)


def stop(step, error, data_folder=None):
    """Explain which step failed with the original message (names and paths anonymised if asked)."""
    hidden = [data_folder] if data_folder else []
    print(f"\nFAILED at: {step}\n  {type(error).__name__}: {anon.text(error, hidden)}")
    sys.exit(1)


def shown(path):
    return Path(path).relative_to(project_root).as_posix() if not ANONYMISE_REPORT else f"{RESULTS_FOLDER}/<network>/..."


settings = {k: v for k, v in globals().items() if k.isupper() and k not in ("SCRIPT_FOLDER",)}

# =============================================================================================
# 1. Network
# =============================================================================================
try:
    opt.check_method(METHOD)                                 # a missing package stops here, not after the setup
except Exception as error:
    stop("checking the optimizer method", error)
if not DATA_FOLDER or not MASTER_FILE_NAME:
    stop("finding the network", ValueError("fill in the DATA_FOLDER and MASTER_FILE_NAME settings"))
project_root = paths.find_project_root(SCRIPT_FOLDER)
try:
    master_file = paths.locate_file(MASTER_FILE_NAME, DATA_FOLDER, start=SCRIPT_FOLDER, verbose=False)
    data_folder = master_file.parent
    profile_folder = (paths.locate_file(LOAD_PROFILE_FILE_NAME, PROFILE_FOLDER, start=SCRIPT_FOLDER, verbose=False).parent
                      if PROFILE_FOLDER else data_folder)
except Exception as error:
    stop("finding the master file or the profile folder", error)
coordinates_file = data_folder / BUS_COORDINATES_FILE_NAME if BUS_COORDINATES_FILE_NAME else None
engine = eng.start_engine()
plots.apply_style()
try:
    eng.build_circuit(engine, str(master_file), VOLTAGE_BASES_KV, bus_coordinates=coordinates_file)
    info = topo.read_network(engine, RATING_OVERRIDES_KVA)
except Exception as error:
    stop("compiling and reading the network", error, data_folder)
network_name = info.circuit_name.lower()
setup = hosting.StudySetup(circuit_source=str(master_file), voltage_bases_kv=VOLTAGE_BASES_KV,
                           limits=(0.0, 9.0), bus_coordinates=coordinates_file)   # limits: from the config (compliance)
customers = info.random_customers
inventory = net.load_inventory(engine)
print(f"Network {anon(network_name, 'circuit')}: {len(info.buses)} buses, {len(info.loads)} loads, "
      f"{len(info.assets)} rated lines and transformers")

try:
    config = obj.load_config(SCRIPT_FOLDER / OBJECTIVE_CONFIG_FILE_NAME)
except FileNotFoundError:
    config = obj.default_config()
    obj.save_config(config, SCRIPT_FOLDER / OBJECTIVE_CONFIG_FILE_NAME)
    print(f"NOTE: {OBJECTIVE_CONFIG_FILE_NAME} was missing; it was created with the default objective")
except Exception as error:
    stop("reading the objective config", error)
limits = config["limits"]

# =============================================================================================
# 2. Evaluation scenarios
# =============================================================================================
try:
    load_profiles_kw = ts.read_profile_file(profile_folder / LOAD_PROFILE_FILE_NAME)
    pv_profiles_pu = ts.read_profile_file(profile_folder / PV_PROFILE_FILE_NAME)
except Exception as error:
    stop("reading the load and PV profiles", error)
ranked = sc.rank_pv_days(pv_profiles_pu)
pv_days = [int(ranked[r]) for r in EVALUATION_PV_DAY_RANKS]
demand_ranked = sc.rank_demand_days(load_profiles_kw, sc.assign_load_profiles(customers, load_profiles_kw.shape[0],
                                                                                LOAD_PROFILE_SEED))
demand_days = [int(d) for d in demand_ranked if int(d) not in pv_days][:EVALUATION_PEAK_DEMAND_DAYS]
eval_days = pv_days + demand_days
seeds = dict(pv_placement_seed=PV_PLACEMENT_SEED, load_profile_seed=LOAD_PROFILE_SEED, power_factor_seed=POWER_FACTOR_SEED,
             power_factor_range=POWER_FACTOR_RANGE, pv_kva=PV_KVA_PER_SYSTEM)


def scenario_for(window, penetration_pct):
    s = sc.random_scenario(customers, load_profiles_kw, pv_profiles_pu, window, penetration_pct, **seeds)
    if LOAD_PROFILE_SCALING == "to_load_rating":
        s = sc.Scenario(s.window, sc.scale_demand_to_rating(s.demand, inventory), s.der, s.tags)
    return s


scenarios = [scenario_for(sc.TimeWindow.days(d), PV_PENETRATION_PCT) for d in eval_days]
screen = True if SCREEN_CRITICAL_STEPS else None             # True: the critical steps of each stage's scenario
n_pv = len([d for d in scenarios[0].der if d.kind == "pv"])
evaluated_pv = [ts.profiles_in_window(pv_profiles_pu, s.window) for s in scenarios]
factors = obj.year_factors(len(eval_days), pv_profiles_pu, evaluated_pv)
print(f"Evaluation: PV on {n_pv} of {len(customers)} customers ({PV_PENETRATION_PCT} %), PV day(s) {pv_days} "
      f"(rank {list(EVALUATION_PV_DAY_RANKS)}) and peak-demand day(s) {demand_days}; "
      f"screen at the critical steps: {bool(screen)}")
stages = obj.stage_years(config)
future = config["future"]
print(f"Years: stages {stages} of {config['economics']['study_years']}, load growth "
      f"{future['load_growth_pct_per_year'] or 0:g} %/year (demand x{obj.growth_factor(stages[-1], config):.2f} in year "
      f"{stages[-1]}), build year chosen: {'yes' if future['choose_build_year'] else 'no (all built in year 0)'}")

# =============================================================================================
# 3. The network as it is, and the candidate sites
# =============================================================================================
try:
    table = cat.load(SCRIPT_FOLDER / CATALOGUE_FILE_NAME)
except Exception as error:
    stop("reading the upgrade catalogue (export the 'catalogue' sheet of the Excel file as CSV)", error)
try:
    started = time.perf_counter()
    base_sim = hosting.simulate(engine, setup, scenarios[0], assets=info.assets)
    seconds_per_day = time.perf_counter() - started
    base_check = hosting.compliance(base_sim, tuple(limits["voltage_pu"]), limits["voltage_average_minutes"],
                                    limits["line_loading_max_pct"], limits["transformer_loading_max_pct"])
    hosting.build_study_circuit(engine, setup)
    candidates = cat.candidate_sites(engine, info, table, base_sim, UPGRADE_TYPES, MAX_SITES_PER_TYPE,
                                     CANDIDATE_MIN_LOADING_PCT, SITE_BUSES, n_pv_systems=n_pv)
except NotImplementedError as error:
    stop("finding candidate sites", error)
except Exception as error:
    stop("running the network as it is and finding candidate sites", error, data_folder)
print(f"As it is: {'COMPLIANT' if base_check['compliant'] else 'not compliant'} "
      f"({base_check['n_noncompliant_customers']} customers outside the voltage limits, "
      f"{base_check['n_overloaded_lines']} lines and {base_check['n_overloaded_transformers']} transformers over their limit, "
      f"V {base_check['v_min_pu']:.3f}-{base_check['v_max_pu']:.3f} pu)")
size = opt.search_space_size(candidates, config)
print(f"{len(candidates)} candidate sites ({', '.join(sorted({c.upgrade_type for c in candidates}))}); {size:,} possible plans")
if not candidates:
    stop("finding candidate sites", ValueError("no catalogue option fits this network: check 'enabled' and 'applies_to'"))

run_type = f"{METHOD}_{config['objective_form']}"
run_folder = project_root / RESULTS_FOLDER / network_name / run_type
shutil.rmtree(run_folder, ignore_errors=True)                # fresh results for this run type
run_folder.mkdir(parents=True, exist_ok=True)
res.save_settings({**settings, "objective_config": config, "evaluation_days": eval_days, "screen_steps": screen,
                   "stage_years": stages, "build_years": obj.build_years(config),
                   "year_factors": factors, "n_candidates": len(candidates), "search_space_size": size},
                  run_folder / "settings.json")
cat.candidates_table(candidates).to_csv(run_folder / "candidates.csv", index=False)

# =============================================================================================
# 4. Search
# =============================================================================================
evaluator = opt.PlanEvaluator(engine, setup, info, candidates, scenarios, config,
                              {"volt_var": VOLT_VAR_CURVE, "volt_watt": VOLT_WATT_CURVE}, screen,
                              log_file=run_folder / "eval_log.csv", n_pv_systems=n_pv, year_factors=factors,
                              pv_profiles_pu=pv_profiles_pu)
budget = size if METHOD == "exhaustive" else EVALUATION_BUDGET
expected = min(budget, size) * seconds_per_day * len(scenarios) * len(stages)
print(f"Searching with '{METHOD}' ({obj.FORMS[config['objective_form']]}), up to {budget} plans: at most about "
      f"{hosting.format_duration(expected)} (one full run per plan and stage; the screen, shared stages and repeats make it less) ...")
try:
    history = opt.run(evaluator, METHOD, budget, OPTIMIZER_SEED, POPULATION_SIZE, progress_every=max(1, budget // 10))
except Exception as error:
    stop(f"searching with '{METHOD}'", error, data_folder)
n_ok = sum(r["compliant"] for r in history)
seconds = sum(r["seconds"] for r in history)
print(f"{len(history)} plans evaluated in {hosting.format_duration(seconds)} "
      f"({seconds / max(len(history), 1):.2f} s per plan); {n_ok} compliant, "
      f"{sum(r['stage'] == 'screen' for r in history)} rejected at the screen")
best = opt.best_result(history)
other_form = "budget_energy" if config["objective_form"] == "net_cost" else "net_cost"
best_other = opt.best_for_form(history, config, other_form)
front = opt.pareto_front(history)
ranked_table = opt.ranked_plans(history, candidates, N_RANKED_PLANS)
ranked_table.to_csv(run_folder / "ranked_plans.csv", index=False)
pd.DataFrame([opt.log_row(r, candidates) for r in front]).to_csv(run_folder / "pareto_front.csv", index=False)
best_rows = []
for chosen_by, r in ((config["objective_form"], best), (other_form, best_other)):
    if r is not None:
        for row in evaluator.plan_builds(r["plan"]) or [{"upgrade_type": "none"}]:
            best_rows.append({"chosen_by": chosen_by, "plan": r["label"], **row})
pd.DataFrame(best_rows).to_csv(run_folder / "best_plans.csv", index=False)
if best is None:
    print("No compliant plan was found: see eval_log.csv for how close the plans came (column 'violation')")
else:
    print(f"Best plan ({config['objective_form']}): {best['label']}\n"
          f"  capital {best['capital_cost_cad']:,.0f} CAD (not discounted), DER energy {best['der_energy_kwh_per_year']:,.0f} "
          f"kWh/year (study average), net present cost {best['net_present_cost_cad']:,.0f} CAD")
    obj.cash_flow(best["terms"], config).to_csv(run_folder / "cash_flow_by_year.csv", index=False)
    stage_rows = []
    for year in stages:
        k = stages.index(year)
        grown = evaluator.stage_scenarios[k]
        for label, plan in (("as it is", tuple(0 for _ in candidates)), ("best plan", best["plan"])):
            for s, c in zip(grown, [hosting.compliance(evaluator.simulate(plan, g, year=year), **evaluator.limits) for g in grown]):
                stage_rows.append({"year": year, "demand_factor": round(obj.growth_factor(year, config), 4), "case": label,
                                   "pv_day": s.window.first_day, "built": evaluator.plan_label(plan) if label == "as it is"
                                   else " + ".join(f"{o['option_id']}@{cand.site}" for cand, o in evaluator.actions(plan, year)) or "nothing yet",
                                   **{key: c[key] for key in ("compliant", "n_noncompliant_customers", "n_overvoltage_customers",
                                                              "n_undervoltage_customers", "n_overloaded_lines", "n_overloaded_transformers",
                                                              "v_min_pu", "v_max_pu", "max_line_loading_pct", "max_transformer_loading_pct")}})
    pd.DataFrame(stage_rows).to_csv(run_folder / "stage_compliance.csv", index=False)

# =============================================================================================
# 5. Week check of the best plans; hosting capacity before and after the best plan
# =============================================================================================
hc_rows, check_rows = [], []
if best is not None:
    starts = [min(d, pv_profiles_pu.shape[0] - FINAL_CHECK_DAYS) for d in [pv_days[0]] + demand_days[:1]]
    week = [scenario_for(sc.TimeWindow.days(first, n_days=FINAL_CHECK_DAYS), PV_PENETRATION_PCT) for first in starts]
    top = sorted((r for r in history if r["compliant"]), key=lambda r: r["score"])[:N_FINAL_CHECK_PLANS]
    print(f"Checking the {len(top)} best plans over {FINAL_CHECK_DAYS} days from day(s) {starts}, every stage ...")
    for r in top:
        for year, week_checks in evaluator.check_stages(r["plan"], week).items():
            for first, c in zip(starts, week_checks):
                check_rows.append({"plan": r["label"], "score": r["score"], "year": year, "week_from_day": first,
                                   "compliant_over_week": c["compliant"],
                                   **{k: c[k] for k in ("n_noncompliant_customers", "n_overloaded_lines",
                                                        "n_overloaded_transformers", "v_min_pu", "v_max_pu")}})
    pd.DataFrame(check_rows).to_csv(run_folder / "final_check_week.csv", index=False)
    print(f"Hosting capacity sweep ({len(HOSTING_SWEEP_PENETRATIONS_PCT)} penetrations, year-0 demand, as it is and "
          f"with every upgrade of the best plan built) ...")
    sweep = [scenario_for(sc.TimeWindow.days(d), p) for p in HOSTING_SWEEP_PENETRATIONS_PCT for d in eval_days]
    no_plan = tuple(0 for _ in candidates)
    for label, plan in (("as it is", no_plan), ("best plan", best["plan"])):
        checks = evaluator.check(plan, sweep)
        for k, p in enumerate(HOSTING_SWEEP_PENETRATIONS_PCT):
            day_checks = checks[k * len(eval_days):(k + 1) * len(eval_days)]
            hc_rows.append({"case": label, "penetration_pct": p, "compliant": all(c["compliant"] for c in day_checks),
                            "n_noncompliant_customers": max(c["n_noncompliant_customers"] for c in day_checks),
                            "v_max_pu": max(c["v_max_pu"] for c in day_checks)})
    hc = pd.DataFrame(hc_rows)
    summary = []
    for label in ("as it is", "best plan"):
        capacity = hosting.hosting_capacity(hc[hc["case"] == label], passed_column="compliant")
        left = None if capacity is None else capacity - PV_PENETRATION_PCT
        summary.append({"case": label, "hosting_capacity_pct": capacity, "study_penetration_pct": PV_PENETRATION_PCT,
                        "remaining_capacity_pct": left,
                        "remaining_capacity_kva": None if left is None else left / 100 * len(customers) * PV_KVA_PER_SYSTEM})
    hc.to_csv(run_folder / "hosting_capacity_sweep.csv", index=False)
    pd.DataFrame(summary).to_csv(run_folder / "hosting_capacity.csv", index=False)

# =============================================================================================
# 6. Figures (saved only)
# =============================================================================================
form_label = {"net_cost": "best net present cost", "budget_energy": "most DER energy within budget"}
plots.save_figure(plots.plot_convergence({METHOD: opt.convergence(history)},
                                         f"Best compliant plan so far ({obj.FORMS[config['objective_form']]})",
                                         "Net present cost (CAD)" if config["objective_form"] == "net_cost"
                                         else "- DER energy (kWh per year)"),
                  run_folder / "fig01_convergence.png")
plots.save_figure(plots.plot_cost_energy(history, front, {f"Chosen: {form_label[config['objective_form']]}": best,
                                                          f"Other form: {form_label[other_form]}": best_other},
                                         config["budget_cad"],
                                         f"{len(history)} plans tried on {network_name} ({METHOD})"),
                  run_folder / "fig02_cost_vs_der_energy.png")
if best is not None:
    hosting.build_study_circuit(engine, replace(setup, extra_commands=tuple(upg.network_commands(evaluator.actions(best["plan"])))))
    rows = evaluator.plan_builds(best["plan"])
    if net.has_coordinates(engine):
        plots.save_figure(plots.plot_upgrade_map(engine, rows, f"Best plan: {best['label']}"[:150]),
                          run_folder / "fig03_best_plan_map.png")
    last = stages[-1]
    late = evaluator.stage_scenarios[-1][len(pv_days) if demand_days else 0]   # peak-demand day in the last stage
    late_day = f"{'peak-demand' if demand_days else 'PV'} day {late.window.first_day}"
    no_plan = tuple(0 for _ in candidates)
    bands = {}
    for label, sim in ((f"As it is, year 0, PV day {eval_days[0]}", base_sim),
                       (f"Best plan, year 0, PV day {eval_days[0]}", evaluator.simulate(best["plan"], evaluator.stage_scenarios[0][0], year=0)),
                       (f"As it is, year {last}, {late_day}", evaluator.simulate(no_plan, late, year=last)),
                       (f"Best plan, year {last}, {late_day}", evaluator.simulate(best["plan"], late, year=last))):
        bands[label] = (sim["V"], sim["V"], sim["V_high"])
    plots.save_figure(plots.plot_voltage_bands(bands, tuple(limits["voltage_pu"]), scenarios[0].window.step_minutes,
                                               f"Customer voltages, {PV_PENETRATION_PCT} % PV",
                                               band_label="lowest to highest phase, all customers",
                                               line_label="each customer (lowest phase)"),
                      run_folder / "fig04_customer_voltages.png")
    summary_table = pd.DataFrame(summary)
    plots.save_figure(plots.plot_bars(list(summary_table["case"]), list(summary_table["hosting_capacity_pct"]),
                                      "Hosting capacity (% of customers with PV)",
                                      f"PV hosting capacity as it is and with the best plan ({PV_KVA_PER_SYSTEM:g} kVA systems)",
                                      missing_text="fails at lowest %"),
                      run_folder / "fig05_hosting_capacity.png")
    plots.save_figure(plots.plot_plan_timeline(rows, stages, config["economics"]["study_years"],
                                               f"Best plan ({config['objective_form']}): when each upgrade is built",
                                               future["load_growth_pct_per_year"]),
                      run_folder / "fig06_plan_timeline.png")
print(f"Results: {shown(run_folder)}")
