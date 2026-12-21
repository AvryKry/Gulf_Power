"""Build the dss_toolkit cheatsheet (HTML -> PDF) from cheatsheet_content.py and the code itself.
Fails if a public function or class of the toolkit has no entry (or an entry has no function)."""
import dataclasses
import html
import importlib
import inspect
import sys
from pathlib import Path

# usage: python build_cheatsheet.py <repo root> [output .html]
REPO = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(Path(__file__).parent))
from cheatsheet_content import MODULES, RENAMES, RENAMES_DEC21, RENAMES_NOV14, RENAMES_NOV13, RENAMES_NOV11, RENAMES_NOV02, RENAMES_OCT26  # noqa: E402

OUT = Path(sys.argv[2] if len(sys.argv) > 2 else "dss_toolkit_Cheatsheet.html").resolve()
FACTORY_TEXT = {"pv_sites": "[]", "inverter_controls": "{}", "tags": "{}"}


def default_text(name, value):
    if value is dataclasses.MISSING:
        return None
    text = repr(value)
    if "factory" in text:
        return FACTORY_TEXT.get(name, "...")
    return "..." if len(text) > 28 else text


def signature_text(alias, obj, qualname):
    params = []
    if dataclasses.is_dataclass(obj) and inspect.isclass(obj):
        for f in dataclasses.fields(obj):
            d = f.default if f.default is not dataclasses.MISSING else ("<factory>" if f.default_factory is not dataclasses.MISSING else dataclasses.MISSING)
            dt = default_text(f.name, d) if d != "<factory>" else FACTORY_TEXT.get(f.name, "...")
            params.append(f.name if dt is None else f"{f.name}={dt}")
    else:
        for p in inspect.signature(obj).parameters.values():
            if p.name == "self" or p.name == "cls":
                continue
            prefix = "**" if p.kind == p.VAR_KEYWORD else "*" if p.kind == p.VAR_POSITIONAL else ""
            dt = None if p.default is p.empty else default_text(p.name, p.default)
            params.append(f"{prefix}{p.name}" if dt is None else f"{p.name}={dt}")
    return f"{alias}.{qualname}({', '.join(params)})"


def public_names(module):
    return {k for k, v in vars(module).items() if not k.startswith("_") and (inspect.isfunction(v) or inspect.isclass(v))
            and v.__module__ == module.__name__}


BADGE = {"new": ("new", "badge-new"), "renamed": ("renamed", "badge-renamed"), "changed": ("changed", "badge-changed")}
counts = {"functions": 0, "classes": 0, "new": 0, "renamed": 0, "changed": 0}
sections = []
problems = []
for module_name, alias, title, intro, rows in MODULES:
    module = importlib.import_module(f"dss_toolkit.{module_name}")
    listed = {r[0].split(".")[0] for r in rows}
    missing, extra = public_names(module) - listed, listed - public_names(module)
    if missing or extra:
        problems.append(f"{module_name}: missing {sorted(missing)}, not in code {sorted(extra)}")
    body = []
    for name, inputs, returns, use, status in rows:
        obj = module
        for part in name.split("."):
            obj = getattr(obj, part)
        if isinstance(obj, property):
            continue
        is_method = "." in name
        if not is_method:
            counts["classes" if inspect.isclass(obj) else "functions"] += 1
        if status:
            counts[status] += 1
        call_alias = alias if not is_method else alias
        sig = signature_text(call_alias, obj, name)
        if is_method and name.split(".")[0] == "Scenario":
            sig = "scenario." + sig.split(".", 2)[2]
        if is_method and name.split(".")[0] == "StudyPlan":
            sig = "plan." + sig.split(".", 2)[2]
        badge = f' <span class="badge {BADGE[status][1]}">{BADGE[status][0]}</span>' if status else ""
        body.append(f"<tr><td class='call'><code>{html.escape(sig)}</code>{badge}</td><td>{html.escape(inputs)}</td>"
                    f"<td>{html.escape(returns)}</td><td>{use}</td></tr>")
    sections.append(f"""<h2>{html.escape(title)}</h2><p>{intro}</p>
<table class="api"><colgroup><col class="c1"><col class="c2"><col class="c3"><col class="c4"></colgroup>
<thead><tr><th>Call</th><th>Inputs</th><th>Returns</th><th>Use</th></tr></thead><tbody>{''.join(body)}</tbody></table>""")

if problems:
    sys.exit("Cheatsheet does not match the code:\n" + "\n".join(problems))

rename_rows = "".join(f"<tr><td><code>{html.escape(a)}</code></td><td><code>{html.escape(b)}</code></td></tr>" for a, b in RENAMES)
rename_rows_dec21 = "".join(f"<tr><td><code>{html.escape(a)}</code></td><td><code>{html.escape(b)}</code></td></tr>" for a, b in RENAMES_DEC21)
rename_rows_nov14 = "".join(f"<tr><td><code>{html.escape(a)}</code></td><td><code>{html.escape(b)}</code></td></tr>" for a, b in RENAMES_NOV14)
rename_rows_nov13 = "".join(f"<tr><td><code>{html.escape(a)}</code></td><td><code>{html.escape(b)}</code></td></tr>" for a, b in RENAMES_NOV13)
rename_rows_nov11 = "".join(f"<tr><td><code>{html.escape(a)}</code></td><td><code>{html.escape(b)}</code></td></tr>" for a, b in RENAMES_NOV11)
rename_rows_nov02 = "".join(f"<tr><td><code>{html.escape(a)}</code></td><td><code>{html.escape(b)}</code></td></tr>" for a, b in RENAMES_NOV02)
rename_rows_oct26 = "".join(f"<tr><td><code>{html.escape(a)}</code></td><td><code>{html.escape(b)}</code></td></tr>" for a, b in RENAMES_OCT26)

COMMON = [
 ("engine", "DSS-Python engine", "From <code>eng.start_engine()</code>. Always the first argument of anything that touches OpenDSS."),
 ("circuit_source", "path or list of str", "A master file to compile, or a list of OpenDSS commands that defines the circuit in the script."),
 ("exclude", "tuple of str", 'Name prefixes to leave out, e.g. the converter\'s stub buses <code>("load", "l611cap")</code>. <code>()</code> keeps everything.'),
 ("limits", "(low, high) pu", "Allowed voltage range, e.g. <code>(0.95, 1.05)</code> ANSI or <code>(0.94, 1.10)</code> Tutorials 2-3."),
 ("bus_text", "str", 'A bus with its nodes, as OpenDSS writes it, e.g. <code>"632.1.2.3.0"</code>.'),
 ("element", "str", 'A full element name, <code>"Class.name"</code>, e.g. <code>"Load.671a"</code>, <code>"InvControl.inverter_control"</code>.'),
 ("results, a, b", "dict", "A snapshot results dictionary from <code>extract.collect_results()</code>. a, b = two cases to compare."),
 ("cases, labels", "list, list of str", 'Several results dicts and a name for each, e.g. <code>[no_pv, with_pv]</code>, <code>("No PV", "With PV")</code>.'),
 ("setup", "hosting.StudySetup", "The network and how it is judged: circuit source, voltage bases, limits, transformer, bus coordinates. No profile data."),
 ("window", "sc.TimeWindow", "Which time steps to simulate, e.g. <code>sc.TimeWindow.days(21)</code>."),
 ("scenario", "sc.Scenario", "What is simulated: each customer's demand, the DER list, the inverter control and the window, plus tags."),
 ("plan", "sc.StudyPlan", "Every Tutorial 3-4 selection: PV build, penetration run, PV modes and curves, ranked days, load day, seeds, phase randomization."),
 ("info", "topo.NetworkInfo", "What <code>topo.read_network()</code> found in a compiled circuit: graph, assets, loads, phases, fixed loads, tap points."),
 ("base, base_circuit", "basecircuit.BaseCircuit", "The study circuit built once; pass to <code>hosting.run_study(base_circuit=base)</code>."),
 ("coords", "dict {bus: (x, y)}", "Map coordinates of every bus, e.g. from <code>topo.generate_layout(info)</code>."),
 ("load_profiles_kw, pv_profiles_pu", "numpy arrays", "Profile data with days and steps as the last two axes: load (profiles, days, steps) kW, PV (days, steps) 0-1. Were <code>load_data</code>, <code>pv_data</code>."),
 ("pv_mode", "str", '"no_pv", "pv", "pv_volt_watt" or "pv_volt_var" (labels in <code>sc.PV_MODES</code>).'),
 ("*_seed", "int", "One seed per random choice: <code>pv_placement_seed</code>, <code>pv_rating_seed</code>, <code>load_profile_seed</code>, <code>power_factor_seed</code>, <code>load_day_seed</code>, <code>phase_connection_seed</code>. Same seed = same draw."),
 ("sim", "dict", "One simulation from <code>hosting.simulate()</code>: P, Q, V, V_high (customers × steps), tx_P, tx_Q, der_P, der_Q, der_available_P (steps × …), losses_kw, scenario; with assets: asset_pct."),
 ("candidates, plan", "list of cat.Candidate, list of int", "The optimizer's decision variables (one per site) and one choice per variable: 0 = no upgrade, k = the k-th fitting option."),
 ("config", "dict", "The objective config (<code>objective_config.json</code>): form, terms on/off, economics, budget, limits. Edit it in the file or the config page."),
 ("table", "pandas DataFrame", "One row per simulation, from <code>hosting.run_study()</code>."),
 ("step_minutes", "int", "Length of one time step (30 for Team Nando data)."),
 ("profiles", "2-D array", "One row per profile, one column per time step."),
 ("rng", "numpy Generator", "<code>np.random.default_rng(seed)</code>; same seed = same random draw."),
 ("reuse_circuit", "bool, default False", "Build the circuit once and swap profiles between runs; check with <code>hosting.verify_reuse()</code> first."),
 ("ax, fig", "matplotlib Axes / Figure", "<code>draw_*</code> functions draw on an ax; <code>plot_*</code> functions return a fig."),
]
common_rows = "".join(f"<tr><td><code>{html.escape(a)}</code></td><td>{html.escape(t)}</td><td>{m}</td></tr>" for a, t, m in COMMON)

RESULT_COLUMNS = [
 ("run, circuit, pv_build, pv_mode, penetration_pct, random_run, n_pv_systems, pv_total_kva", "What was simulated (run = simulation number, random_run = randomized run of the penetration)."),
 ("pv_kva_phase_a / _b / _c, pv_kva_phase_spread", "Installed PV per phase and the spread between phases (with customer phases)."),
 ("pv_rank, pv_day, pv_peak_pu, load_day_selection, load_day, window", "Which PV day (rank 0 = highest peak) and which load day."),
 ("pv_placement_seed, pv_rating_seed, load_profile_seed, power_factor_seed, load_day_seed, phase_connection_seed", "The seeds this run used (empty when a seed is not used)."),
 ("n_noncompliant_customers, n_overvoltage_customers, n_undervoltage_customers", "Customers outside the voltage limits at any step."),
 ("v_min_pu, v_max_pu, v_max_phase_a/b/c_pu, v_max_phase_spread_pu", "Lowest / highest customer voltage, highest per phase and their spread."),
 ("transformer_peak_kva, transformer_utilisation_pct, transformer_phase_utilisation_pct, transformer_overloaded, transformer_min_p_kw", "Transformer loading; overloaded = above its rating; min P &lt; 0 = reverse flow."),
 ("max_head_transformer_utilisation_pct, max_transformer_utilisation_pct, max_mv_line_utilisation_pct, max_lv_line_utilisation_pct, n_overloaded_transformers, n_overloaded_lines", "With a BaseCircuit (Tutorial 4): highest loading of each asset group over the day (% of rating; empty if the network has none) and how many went over 100 %."),
 ("voltage_violations, transformer_violations, line_violations, overload_violations, violation_score, passes", "Added by hosting.score_day_cases: the day-case's score (customers + weighted overloads) and whether it passes."),
 ("pv_available_kwh, pv_delivered_kwh, pv_curtailed_kwh, pv_curtailed_pct, pv_reactive_kvarh", "PV energy, curtailment by the inverter control, reactive energy (negative = absorbed)."),
 ("converged", "Every step of the day converged."),
]
column_rows = "".join(f"<tr><td><code>{html.escape(a)}</code></td><td>{b}</td></tr>" for a, b in RESULT_COLUMNS)

n_items = counts["functions"] + counts["classes"]
page = f"""<!doctype html><html><head><meta charset="utf-8"><title>dss_toolkit Cheatsheet</title>
<style>
@page {{ size: letter; margin: 0.75in 0.75in 0.8in 0.75in; }}
body {{ font-family: Inter, sans-serif; font-size: 10.5pt; line-height: 1.45; color: #1f1e1d; }}
h1 {{ font-family: Lora, serif; font-weight: 400; font-size: 26pt; margin: 0 0 8px; }}
h2 {{ font-family: Lora, serif; font-weight: 400; font-size: 17pt; margin: 26px 0 6px; break-after: avoid; }}
p {{ margin: 6px 0 10px; }}
code, pre {{ font-family: "DejaVu Sans Mono", monospace; font-size: 8.4pt; }}
p code, td code, li code {{ background: #f0eee6; border-radius: 3px; padding: 0 3px; }}
td.call code {{ background: #f0eee6; }}
pre {{ background: #f5f4ef; border-radius: 6px; padding: 10px 12px; white-space: pre; font-size: 7.9pt; line-height: 1.5; break-inside: avoid; }}
.chips span {{ background: #f0eee6; border-radius: 6px; padding: 2px 8px; font-size: 9.5pt; margin-right: 4px; }}
table {{ width: 100%; border-collapse: collapse; margin: 8px 0 14px; font-size: 9pt; }}
th {{ background: #f0eee6; text-align: left; font-weight: 500; color: #5e5d59; }}
th, td {{ border: 1px solid #e0ded6; padding: 5px 7px; vertical-align: top; }}
tr {{ break-inside: avoid; }}
thead {{ display: table-header-group; }}
table.api col.c1 {{ width: 37%; }} table.api col.c2 {{ width: 19%; }} table.api col.c3 {{ width: 19%; }} table.api col.c4 {{ width: 25%; }}
.badge {{ display: inline-block; font-size: 7pt; border-radius: 8px; padding: 0 6px; margin-left: 3px; font-weight: 600; }}
.badge-new {{ background: #dcefe4; color: #1d6b43; }} .badge-renamed {{ background: #fbe3d4; color: #9a3f12; }}
.badge-changed {{ background: #e3e9fb; color: #2b4a9a; }}
ul {{ margin: 4px 0 10px; padding-left: 18px; }} li {{ margin: 2px 0; }}
</style></head><body>
<h1>dss_toolkit Cheatsheet</h1>
<div class="chips"><span>Dec 21, 2026</span> · <span>@Avry</span></div>
<p>One-line reference for the {counts['functions']} functions and {counts['classes']} classes in <code>src/dss_toolkit</code>, grouped by module
from the smallest bricks (top) to the largest (bottom). Lower modules never call higher ones. Signatures are generated from the code.
Badges mark what changed in the December 21 update: <span class="badge badge-new">new</span> ({counts['new']}),
<span class="badge badge-renamed">renamed</span> ({counts['renamed']}), <span class="badge badge-changed">changed</span> ({counts['changed']}).</p>

<h2>Quick start</h2>
<p>Install once from the repo root with <code>pip install -e .</code>, then import the modules you need:</p>
<pre>from dss_toolkit import (paths, der, engine as eng, network as net, extract, topology as topo,
                         timeseries as ts, scenario as sc, results as res, reports, plots,
                         interactive, basecircuit, hosting, catalogue as cat, upgrades as upg,
                         objective as obj, optimize as opt)</pre>
<p>Every snapshot script follows the same six steps:</p>
<pre>master = paths.locate_file("Master.dss", "my_dss_folder")                   # 1. find the data
engine = eng.start_engine()                                                   # 2. start OpenDSS
eng.build_circuit(engine, master, (0.48, 4.16), der.pv_commands(PV_SITES))    # 3. create + changes
eng.set_snapshot_mode(engine); eng.solve(engine, "With PV")                   # 4. solve
results = extract.collect_results(engine, (0.95, 1.05), ("load",))            # 5. collect
reports.print_snapshot_report(results, (0.95, 1.05))                          # 6. report / plot</pre>
<p>Every time-series study follows three steps: <b>setup</b> (the network and how it is judged), <b>scenarios</b> (what is simulated), <b>run</b> (one results row per scenario):</p>
<pre>setup = hosting.StudySetup(circuit_source=str(master), voltage_bases_kv=(22.0, 0.4),
                           limits=(0.94, 1.10))
customers = hosting.list_customers(engine, setup)
scenarios = sc.penetration_scenarios(customers, load_profiles_kw, pv_profiles_pu,
                                     sc.TimeWindow.days(21), [0, 50, 100], pv_placement_seed=10,
                                     load_profile_seed=10, power_factor_seed=10)
table, sims = hosting.run_study(engine, setup, scenarios, results_file="results/study.csv")</pre>
<p>A Tutorial 3 study (randomized runs × ranked PV days × PV modes × penetrations) replaces the scenarios step with a <b>plan</b> of the user's selections, and judges each day-case against a violation threshold:</p>
<pre>plan = sc.StudyPlan(circuit_name="lv", pv_build="random", pv_modes=("no_pv", "pv", "pv_volt_var"),
                    pv_ratings_kva=(5.0, 6.6, 10.0), pv_rating_weights=(1, 1, 2),
                    penetration_run="sweep", penetrations_pct=(0, 20, 40, 60, 80, 100),
                    n_runs_per_penetration=100, redraw_pv_placement=True, redraw_load_profile=True,
                    inverter_controls={{"volt_var": VOLT_VAR_CURVE}}, rank_interval=25)
setup.customer_phases = net.customer_phases(engine)
table, _ = hosting.run_study(engine, setup, sc.iter_plan_scenarios(plan, customers, load_profiles_kw,
                             pv_profiles_pu, setup.customer_phases), results_file="runs.csv")
scored = hosting.score_day_cases(table, hosting.violation_limit(10, "pct_of_customers", 31), 5)
pass_shares = hosting.pass_share_table(scored)
capacity = hosting.hosting_capacity_from_pass_share(pass_shares[pass_shares.pv_mode != "no_pv"], 90)</pre>
<p>Tutorial 4 runs the same plan on <b>any network</b> (the data folder and master file are the only network settings): read the network once, build the study circuit once, and monitor every transformer and rated line:</p>
<pre>eng.build_circuit(engine, master, None)                    # None: voltage bases from the data
info = topo.read_network(engine)                            # source, assets, loads, phases, fixed loads
reports.print_network_checks(info, len(info.coordinates) / len(info.buses))
coords = topo.generate_layout(info)                         # coordinates for every bus
interactive.save_network_html(interactive.network_figure(info, coords), "network_map.html")
setup = hosting.StudySetup(str(master), None, (0.94, 1.10), bus_coordinates=coords)
base = basecircuit.BaseCircuit(engine, setup, info, info.random_customers, plan.inverter_controls)
table, _ = hosting.run_study(engine, setup, sc.iter_plan_scenarios(plan, info.random_customers,
                             load_profiles_kw, pv_profiles_pu, info.load_phases, tap_points=info.tap_points),
                             base_circuit=base, results_file="runs.csv")
scored = hosting.score_day_cases(table, max_violations, transformer_overload_weight=5, line_overload_weight=5)</pre>
<p>The optimization layer (Avry_dev_2) searches upgrade plans: candidates from the catalogue, every plan checked against the limits, compliant plans scored by the config's form:</p>
<pre>table = cat.load("upgrade_catalogue.csv")                         # Excel catalogue, exported to CSV
config = obj.load_config("objective_config.json")                 # form, terms, economics, limits
base_sim = hosting.simulate(engine, setup, scenario, assets=info.assets)
candidates = cat.candidate_sites(engine, info, table, base_sim)  # one decision variable per site
evaluator = opt.PlanEvaluator(engine, setup, info, candidates, [scenario], config,
                              screen_steps=sc.critical_steps(scenario))
history = opt.run(evaluator, "ga", budget=300, seed=1)             # exhaustive / random / ga / nsga2 / tpe
best = opt.best_result(history)                                    # lowest score among compliant plans</pre>
<p>Module-level functions take the engine as their first argument and never use global variables, so any function can be reused in a
new script or another project. Class methods are listed with their class; the <code>record()</code> functions returned by the
<code>record_*</code> recorders are internal.</p>

<h2>What changed on December 21</h2>
<ul>
<li><b>Optimization layer, first stage</b> (four new modules, used by <code>Avry_dev_2_upgrade_optimization.py</code>): <code>catalogue</code> (upgrade options from the Excel catalogue's CSV, candidate sites on any network), <code>upgrades</code> (a plan as OpenDSS commands), <code>objective</code> (config file, two forms: net cost default, DER energy within a budget), <code>optimize</code> (pymoo GA / NSGA-II, optional Optuna TPE, exhaustive, random).</li>
<li><b>Years</b>: load growth (2 %/year default) simulated at stage years 0, 5, 10, 15; each upgrade picks its build year, its cost is discounted to it and a plan must pass every stage. Optional salvage value at year 20 (catalogue <code>life_years</code>). <code>objective.cash_flow</code> shows the score year by year.</li>
<li><b>Energy value</b>: delivered DER energy and losses at 0.10 CAD/kWh; curtailment is not charged a second time (term off by default).</li>
<li><b>Compliance is a gate, not a cost</b>: <code>hosting.compliance</code> applies the report's limits (voltage on 10-minute averages, lines ≤ 80 %, transformers ≤ 100 %); a plan that breaks one is rejected before it is scored.</li>
<li><b>Config page</b> (<code>configui</code>, Dash, this computer only): edit and check the objective config, save it and run the script. Optional: <code>pip install pymoo dash</code> (Optuna only for <code>tpe</code>).</li>
<li><b>Simulation extras</b>: highest-phase voltage, losses, asset loading per step, a quick screen at chosen steps, DER at a bus (planner-sited PV), extra build commands in <code>StudySetup</code>.</li>
<li><b>Older scripts</b>: every earlier script gives the same results as before (all defaults unchanged). Inverter controls: one InvControl per PV phase count when a scenario mixes 1- and 3-phase PV (mixing them in one InvControl broke the power flow); unchanged where all PV have one phase count.</li>
</ul>
<table><thead><tr><th>Before</th><th>Now</th></tr></thead><tbody>{rename_rows_dec21}</tbody></table>

<h2>What changed on November 23</h2>
<ul>
<li><b>New module <code>validation</code></b> (only <code>Avry_dev_1_verification_validation.py</code> uses it): verification checks V1-V8 against first principles, IEEE 123 validation against the published radial power flow results, parity and error plots, and a GIS overlay of a public test feeder.</li>
<li><b>Internet</b>: only <code>val.plot_gis_overlay</code> uses it, and only with a basemap: contextily requests map tile images over HTTPS (z/x/y tile numbers of the area drawn, and the tool's name, which tile servers require). Default map: Esri aerial imagery (no key); <code>BASEMAP_PROVIDER</code> picks another. A refusing server is detected and the network is drawn without a map. No network data is sent; no HTML is made. <code>pip install pyproj contextily</code>.</li>
<li><b>PV voltage base fixed</b> (every script with PV): PV systems were rated at the load's kV (0.23 kV) while node voltages use the bus base (0.4 kV / √3 = 0.2309 kV), so inverter controls read voltages 0.41 % higher than reported (4.4 % on the European LV feeder). PV is now rated at the bus voltage base (<code>net.der_kv</code>), so the inverter's per-unit voltage equals the node's on any network and voltage level. Node voltages did not change; inverter readings did.</li>
<li><b><code>InverterControl.extra</code></b>: optional InvControl properties (e.g. a tighter <code>varchangetolerance</code>); empty by default, so every earlier script builds exactly the same commands.</li>
<li><b><code>interactive</code> fixed</b> (no API change): the uploaded copy crashed every map (sources lens built as a dict, a missing line in the flow lens, duplicate definitions). One sources lens, drawn once, only when there are two or more sources.</li>
</ul>
<table><thead><tr><th>Before</th><th>Now</th></tr></thead><tbody>{rename_rows}</tbody></table>

<h2>What changed on November 14</h2>
<ul>
<li><b>Any number of sources</b>: <code>topo.read_network</code> reads every Vsource; the tree grows from all of them (each bus belongs to its nearest source), ties between sources' areas are listed, and distances are from the nearest source.</li>
<li><b>Transformer classes and head transformers</b> read from OpenDSS: regulator (RegControl or 1:1), step-up, substation, distribution; head = first step-down transformers at each source's station (any number, 0 if the source is at distribution voltage).</li>
<li><b>Devices</b>: capacitors, fuses, reclosers, switches and regulators from your device files and from the data.</li>
<li><b>Per-element results</b>: <code>extract.element_flows</code> (P, Q, pf, losses, current, loading of every line and transformer), bus voltage ranges, source powers.</li>
<li><b>Map with lenses</b> (<code>interactive</code>): modes, two checklists and Show names in a panel beside the map; switching mode keeps the zoom.</li>
<li><b>Troubleshooting tables</b>: sources, out of range, loading by code. Tutorial 4c uses them.</li>
</ul>
<table><thead><tr><th>Before</th><th>Now</th></tr></thead><tbody>{rename_rows_nov14}</tbody></table>

<h2>What changed on November 13</h2>
<ul>
<li><b>One solve</b>: <code>eng.solve</code> is the only place the toolkit runs a power flow; a time series is the same solve stepped through the day. It no longer stops the script when a power flow does not settle. <code>set_snapshot_mode</code> / <code>set_daily_mode</code> share the solve settings (iteration limits, controls active or fixed).</li>
<li><b>Snapshot results on any network</b>: <code>extract.collect_results(..., info=info)</code> uses the rated assets of <code>topo.read_network</code> and distances along the network when there is no EnergyMeter; nodes that are not energized are counted separately.</li>
<li><b>Tables once, printed or saved</b>: the report bricks now build raw rows (<code>reports.snapshot_tables</code>, <code>network_checks</code>); printing is unchanged and <code>results.save_tables</code> writes the same rows to CSV.</li>
<li><b>Plots scale</b>: node voltages become a histogram and line loading shows the top N on large networks.</li>
<li>Tutorial 4b (<code>tut_4b_snapshot_power_flow.py</code>) uses only these bricks; everything is saved to files.</li>
</ul>
<table><thead><tr><th>Before</th><th>Now</th></tr></thead><tbody>{rename_rows_nov13}</tbody></table>

<h2>What changed on November 11</h2>
<ul>
<li><b>Any network</b> (<code>topology</code>): <code>read_network</code> finds the source, head (substation) transformer, other transformers, rated MV / LV lines, loads, phases, fixed-shape loads and phase tap points of any compiled circuit, from a few houses to a whole MV-LV network. Checks that do not apply are skipped.</li>
<li><b>Build once</b> (<code>basecircuit</code>): every PV system and inverter control is created once and switched per run; demand shapes are edited in place. Same results as a rebuild (<code>hosting.verify_base_circuit</code>).</li>
<li><b>Every asset monitored</b>: <code>hosting.asset_summary</code> gives the highest loading of the head transformer, distribution transformers, MV and LV lines; <code>score_day_cases</code> adds a weight per overloaded transformer and per overloaded line.</li>
<li><b>Phase randomization</b>: <code>sc.assign_phase_connections</code> with its own <code>phase_connection_seed</code>; only energized phases are chosen; PV follows its customer.</li>
<li><b>Zoomable maps</b> (<code>interactive</code>) and generated coordinates (<code>topo.generate_layout</code>) for networks without them; utility coordinate files of <code>SetBusXY</code> / <code>SetkVBase</code> lines are read as they are.</li>
<li><b>Shareable output</b>: <code>reports.Anonymiser</code> and <code>print_network_checks</code> print counts and codes only, for debugging confidential data together.</li>
<li><b>Box plots</b>: <code>plots.plot_box_by_group</code> shows the spread of every day-case per penetration and PV mode.</li>
</ul>
<table><thead><tr><th>Before</th><th>Now</th></tr></thead><tbody>{rename_rows_nov11}</tbody></table>

<h2>What changed on November 2</h2>
<ul>
<li><b>Randomized runs</b>: <code>StudyPlan</code> repeats each penetration up to 1000 times, redrawing any of PV placement, PV rating, load day, load profile and power factor per run from one <code>intra_penetration_seed</code> (run 0 keeps every item's own seed).</li>
<li><b>PV rating lists</b>: random PV systems draw their kVA from <code>pv_ratings_kva</code> with optional weights and their own <code>pv_rating_seed</code>.</li>
<li><b>Day-cases and pass share</b>: every day of every run is a day-case; <code>score_day_cases</code> counts non-compliant customers plus a weight for a transformer overload, <code>pass_share_table</code> gives the share that pass, <code>hosting_capacity_from_pass_share</code> declares hosting capacity.</li>
<li><b>Phases</b>: <code>net.customer_phases</code> traces each load's real phase; maps colour PV by phase, results give per-phase voltages and PV kVA.</li>
<li><b>Averages over runs</b>: <code>average_runs</code> (tables) and <code>res.TimeSeriesAverage</code> (time series, with min/max bands); <code>best_placement_runs</code> picks the placement drawn in fig03.</li>
</ul>
<table><thead><tr><th>Before</th><th>Now</th></tr></thead><tbody>{rename_rows_nov02}</tbody></table>
<p>Renamed on October 26 (for scripts written before then):</p>
<table><thead><tr><th>Before</th><th>Now</th></tr></thead><tbody>{rename_rows_oct26}</tbody></table>

<h2>Common inputs</h2>
<p>These argument names mean the same thing in every function below.</p>
<table><thead><tr><th style="width:22%">Argument</th><th style="width:20%">Type</th><th>Meaning</th></tr></thead><tbody>{common_rows}</tbody></table>

<h2>Result columns</h2>
<p>One row per simulation from <code>hosting.run_study()</code> (and in the results CSV): the scenario's tags, then the results of <code>hosting.summarise()</code>.</p>
<table><thead><tr><th style="width:55%">Columns</th><th>Meaning</th></tr></thead><tbody>{column_rows}</tbody></table>
{''.join(sections)}
</body></html>"""
OUT.write_text(page)
print(f"{OUT}: {counts}")
