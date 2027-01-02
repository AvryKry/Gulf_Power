"""Running scenarios and hosting capacity studies.

Randomized studies: each penetration is repeated over many randomized runs. Every day of every run
is a day-case; score_day_cases() counts its violations (non-compliant customers, plus a weight for a
transformer overload, a line overload or a phase balance violation), pass_share_table() gives the
share of day-cases that pass, and hosting_capacity_from_pass_share() declares the hosting capacity
from a pass-share threshold.

StudySetup = the network and how it is judged (circuit, voltage bases, limits, transformer).
Scenario   = what is simulated (demand, DER, inverter control, time window), see scenario.py.
simulate() runs one scenario; run_study() runs many and returns one table row per run.

Result columns (one row per simulation, from summarise()):
    n_noncompliant_customers   customers outside the voltage limits at any step
    n_overvoltage_customers / n_undervoltage_customers
    v_min_pu / v_max_pu        lowest / highest customer voltage
    transformer_peak_kva       highest |S| through the monitored transformer
    transformer_utilisation_pct / transformer_phase_utilisation_pct   peak |S| as % of the rating
    transformer_overloaded     peak |S| above the transformer rating
    transformer_min_p_kw       lowest active power (negative = reverse flow)
    v_max_phase_a_pu ... _c_pu, v_max_phase_spread_pu   per phase (when StudySetup.customer_phases is set)
    max_vuf_pct / n_unbalanced_buses   phase balance (when StudySetup.phase_unbalance_limits_pct is set)
    pv_available_kwh / pv_delivered_kwh / pv_curtailed_kwh / pv_curtailed_pct
    pv_reactive_kvarh          reactive energy out of the PV (negative = absorbed, e.g. volt-var)

reuse_circuit (off by default): build the circuit once and only swap profiles / switch DER between
runs instead of recompiling for every run. Faster on large feeders; verify_reuse() checks that it
gives the same results as a rebuild before relying on it. Runs with an inverter control are always
rebuilt (see prepare_circuit).
"""
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from pandas.api import types as pd_types

from . import engine as eng, extract, network as net, results as res, timeseries as ts


@dataclass
class StudySetup:
    circuit_source: object           # master file path, or a list of OpenDSS commands
    voltage_bases_kv: tuple          # line-to-line voltage bases, e.g. (22.0, 0.4)
    limits: tuple                    # (lowest, highest) allowed customer voltage [pu]
    transformer: str = None          # transformer to monitor (None = the first one)
    transformer_rating_kva: float = None   # rating used for the utilisation (None = nameplate)
    bus_coordinates: object = None   # coordinates file, {bus: (x, y)}, or a list of them (None = none)
    customer_phases: dict = None     # {load: "A"/"B"/"C"} (network.customer_phases) for per-phase results
    extra_commands: tuple = ()       # commands run after compiling, before the voltage bases (e.g. upgrades.network_commands)
    phase_unbalance_limits_pct: dict = None   # {bus: VUF limit %} to monitor for phase balance (see
                                               # phase_balance_limits()); None / {} = not checked (e.g. a
                                               # network with no three-phase bus)


# --- The circuit ---------------------------------------------------------------------------------
_BASE = {}   # reuse_circuit state per engine: circuit, marker, DER / control elements, initial taps


def build_study_circuit(engine, setup):
    """Build the circuit of a setup (with its bus coordinates). Returns the circuit name."""
    return eng.build_circuit(engine, setup.circuit_source, setup.voltage_bases_kv,
                             extra_commands=tuple(getattr(setup, "extra_commands", ()) or ()),
                             bus_coordinates=setup.bus_coordinates)


def list_customers(engine, setup):
    """Build the circuit and return its load (customer) names."""
    build_study_circuit(engine, setup)
    return net.element_names(engine.ActiveCircuit.Loads)


def transformer_taps(engine):
    """{transformer: [tap of each winding]}, e.g. to restore regulator taps between runs."""
    tr = engine.ActiveCircuit.Transformers
    taps = {}
    for name in net.element_names(tr):
        tr.Name = name
        taps[name] = []
        for w in range(1, tr.NumWindings + 1):
            tr.Wdg = w
            taps[name].append(tr.Tap)
    return taps


def phase_balance_buses(engine, buses, min_vpu=0.1):
    """'buses' (e.g. network.three_phase_buses(engine)) that are genuinely three-phase in the
    circuit's current solve: all of .1/.2/.3 carry at least min_vpu [pu] voltage. network.
    three_phase_buses() only checks that a bus has three declared nodes; some networks use a bus
    with a non-physical third node for a split-phase (2-wire) service, which carries almost no
    voltage. Such a bus has two live phases plus a near-zero one, which the symmetrical-component
    VUF formula reads as close to 100% unbalance -- true by the formula, but not a real phase
    balance problem, so it is excluded here before phase_balance_limits() rather than reported as
    a violation on every run. Call once, on a solved base-case circuit (e.g. right after
    eng.build_circuit() + the first eng.solve())."""
    names = {n.lower(): i for i, n in enumerate(engine.ActiveCircuit.AllNodeNames)}
    vmag = np.asarray(engine.ActiveCircuit.AllBusVmagPu, dtype=float)
    kept = []
    for b in buses:
        idx = [names.get(f"{b.lower()}.{p}") for p in (1, 2, 3)]
        if all(i is not None and vmag[i] >= min_vpu for i in idx):
            kept.append(b)
    return kept


def phase_balance_limits(buses, tree_depth_km, near_limit_pct, far_limit_pct, far_distance_km):
    """{bus: VUF limit [%]} for every bus in 'buses' (e.g. network.three_phase_buses(engine)):
    'far_limit_pct' for a bus more than 'far_distance_km' from its nearest source
    (NetworkInfo.tree_depth_km), 'near_limit_pct' otherwise (including a bus with no known
    distance, e.g. one an island does not reach). {} (not {bus: ...} for every bus) when 'buses'
    is empty, so StudySetup.phase_unbalance_limits_pct can be set from this directly: a falsy
    result turns the phase balance check off for a network with no three-phase bus."""
    return {b: (far_limit_pct if tree_depth_km.get(b.lower(), 0.0) > far_distance_km else near_limit_pct)
            for b in buses}


def restore_transformer_taps(engine, taps):
    tr = engine.ActiveCircuit.Transformers
    for name, values in taps.items():
        tr.Name = name
        for w, tap in enumerate(values, start=1):
            tr.Wdg = w
            tr.Tap = tap


def prepare_circuit(engine, setup, scenario, reuse_circuit=False):
    """Put the scenario into the circuit. Rebuild (default): build, then add everything.
    Reuse: keep the circuit built for this setup, switch off DER and controls not in the scenario,
    restore the initial taps and reset controls, then swap in the scenario's profiles, DER and
    control. Returns the scenario's DER element names.
    A scenario with an inverter control is always rebuilt: OpenDSS (DSS C-API 0.14) crashes when an
    InvControl is added to a circuit that has already been solved."""
    if reuse_circuit and scenario.inverter_control is not None:
        _BASE.pop(id(engine), None)          # the rebuilt circuit is not a clean base for reuse
        reuse_circuit = False
    state = _BASE.get(id(engine))
    key = repr((setup.circuit_source, tuple(getattr(setup, "extra_commands", ()) or ())))
    circuit_ok = (reuse_circuit and state is not None and state["circuit"] == key
                  and state["marker"] in net.element_names(engine.ActiveCircuit.LoadShapes))
    if not circuit_ok:
        build_study_circuit(engine, setup)
        if reuse_circuit:
            marker = f"toolkit_base_{len(_BASE) + 1}"
            eng.run_commands(engine, [f"new LoadShape.{marker} npts=1 mult=(1)"])
            state = _BASE[id(engine)] = {"circuit": key, "marker": marker, "elements": set(),
                                         "taps": transformer_taps(engine)}
    if reuse_circuit:
        loads = net.element_names(engine.ActiveCircuit.Loads)
        if sorted(scenario.customers) != sorted(loads):
            raise ValueError("reuse_circuit needs a demand profile for every load of the circuit")
        ts.set_elements_enabled(engine, sorted(state["elements"]), False)
        restore_transformer_taps(engine, state["taps"])
        eng.run_commands(engine, ["Reset"])
    der_elements, control_elements = ts.apply_scenario(engine, scenario)
    if reuse_circuit:
        ts.set_elements_enabled(engine, der_elements + control_elements, True)
        state["elements"].update(der_elements + control_elements)
    return der_elements


# --- One scenario ----------------------------------------------------------------------------------
def simulate(engine, setup, scenario, reuse_circuit=False, assets=None, steps=None, after_commands=()):
    """Run a scenario over its whole time window. Returns P, Q, V (customers x steps; V = lowest
    phase), V_high (highest phase), tx_P, tx_Q (steps x phases), der_P, der_Q (steps x DER),
    der_available_P (steps x DER, what the DER could have delivered), losses_kw (steps) and the
    scenario itself.
    assets: topology.Asset list (NetworkInfo.assets) to monitor -> asset_pct_max / assets, as with
    basecircuit.BaseCircuit (needed for asset_summary and compliance). steps: solve only these step
    numbers (a quick screen, see timeseries.run_daily); the results then have one column per
    solved step. after_commands: commands run once the scenario's DER are in the circuit (e.g. an
    export limit from upgrades.plan_scenario)."""
    elements = prepare_circuit(engine, setup, scenario, reuse_circuit)
    eng.run_commands(engine, list(after_commands))
    loads = net.element_names(engine.ActiveCircuit.Loads)
    transformer = setup.transformer or net.element_names(engine.ActiveCircuit.Transformers)[0]
    w = scenario.window
    recorders = {"loads": ts.record_loads(loads), "transformer": ts.record_transformer(transformer),
                 "der": ts.record_der(elements), "losses": ts.record_losses(),
                 "v_range": ts.record_load_voltage_range(engine, loads)}
    positions = None
    if assets is not None:
        positions = extract.asset_positions(engine, assets)
        recorders["assets"] = ts.record_asset_loading(positions)
    phase_buses = list(getattr(setup, "phase_unbalance_limits_pct", None) or {})
    if phase_buses:
        recorders["vuf"] = ts.record_phase_unbalance(engine, phase_buses)
    records, converged = ts.run_daily(engine, w.n_steps, w.step_minutes, recorders, steps=steps)
    n = w.n_steps if steps is None else len(steps)
    engine.ActiveCircuit.Transformers.Name = transformer
    der = records["der"] if elements else np.zeros((n, 2, 0))
    available = np.array([d.available_power_kw for d in scenario.der]).T if scenario.der else np.zeros((w.n_steps, 0))
    if steps is not None:
        available = available[list(steps)]
    sim = {"scenario": scenario, "loads": loads, "der": elements, "converged": converged,
           "transformer": transformer,
           "transformer_kva": setup.transformer_rating_kva or engine.ActiveCircuit.Transformers.kVA,
           "P": records["loads"][:, 0, :].T, "Q": records["loads"][:, 1, :].T, "V": records["loads"][:, 2, :].T,
           "V_high": records["v_range"][:, 1, :].T,
           "tx_P": records["transformer"][:, 0, :], "tx_Q": records["transformer"][:, 1, :],
           "der_P": der[:, 0, :], "der_Q": der[:, 1, :], "der_available_P": available,
           "losses_kw": records["losses"][:, 0], "steps": None if steps is None else list(steps)}
    if positions is not None:
        sim["assets"] = positions[0]
        sim["asset_pct_max"] = records["assets"].max(axis=0) if len(positions[0]) else np.zeros(0)
    if phase_buses:
        sim["vuf_pct"] = records["vuf"]
        sim["vuf_buses"] = phase_buses
        sim["vuf_limits_pct"] = np.array([setup.phase_unbalance_limits_pct[b] for b in phase_buses])
    return sim


# --- Metrics (no OpenDSS needed) ---------------------------------------------------------------------
def noncompliant_customers(voltages, names, limits):
    """Customers whose voltage is outside 'limits' at any time step: {'under': [...], 'over': [...]}"""
    return {"under": [n for n, v in zip(names, voltages) if v.min() < limits[0]],
            "over": [n for n, v in zip(names, voltages) if v.max() > limits[1]]}


def transformer_apparent_power(p, q):
    """|S| [kVA] per step: (total of the three phases, per phase). p, q have shape (n_steps, n_phases)."""
    return np.hypot(p.sum(axis=1), q.sum(axis=1)), np.hypot(p, q)


def pv_energy(sim):
    """(available, delivered, curtailed [kWh], curtailed [% of available], reactive [kvarh]) of
    the simulation's DER. Curtailed = what an inverter control (or the kVA limit) held back."""
    hours = sim["scenario"].window.hours_per_step
    available = float(sim["der_available_P"].sum() * hours)
    delivered = float(sim["der_P"].sum() * hours)
    curtailed = max(available - delivered, 0.0)
    return available, delivered, curtailed, 100 * curtailed / available if available else 0.0, float(sim["der_Q"].sum() * hours)


def phase_voltage_maxima(sim, customer_phases):
    """{"v_max_phase_a_pu": ..., "v_max_phase_b_pu": ..., "v_max_phase_c_pu": ...,
    "v_max_phase_spread_pu": highest minus lowest of the three} over the simulation's customers."""
    maxima = {}
    for ph in "ABC":
        rows = [i for i, c in enumerate(sim["loads"]) if customer_phases.get(c) == ph]
        maxima[f"v_max_phase_{ph.lower()}_pu"] = float(sim["V"][rows].max()) if rows else np.nan
    values = [v for v in maxima.values() if not np.isnan(v)]
    maxima["v_max_phase_spread_pu"] = max(values) - min(values) if values else np.nan
    return maxima


ASSET_KINDS = {"head_transformer": "head_transformer", "transformer": "transformer", "mv_line": "mv_line", "lv_line": "lv_line"}


def asset_summary(sim, line_limit_pct=100, transformer_limit_pct=100):
    """All-asset columns of a simulation that monitored assets (BaseCircuit, or simulate with
    'assets'): highest loading of the head (substation) transformer, of any other transformer, of
    any MV and of any LV line [% of rating], and how many transformers / lines went over their
    limit (default 100 %; the report's planning limit for lines is 80 %). NaN where a network has
    none."""
    if "asset_pct_max" not in sim:
        return {}
    pct, kinds = np.asarray(sim["asset_pct_max"]), np.array([a.kind for a in sim["assets"]])
    out = {}
    for kind in ASSET_KINDS:
        values = pct[kinds == kind]
        out[f"max_{kind}_utilisation_pct"] = float(values.max()) if len(values) else np.nan
    transformer = np.isin(kinds, ["head_transformer", "transformer"])
    line = np.isin(kinds, ["mv_line", "lv_line"])
    out["n_overloaded_transformers"] = int((pct[transformer] > transformer_limit_pct).sum())
    out["n_overloaded_lines"] = int((pct[line] > line_limit_pct).sum())
    return out


def phase_balance_summary(sim):
    """Phase balance columns of a simulation that monitored it (StudySetup.phase_unbalance_limits_pct,
    see phase_balance_limits()): max_vuf_pct (highest voltage unbalance factor of any monitored bus,
    any step) and n_unbalanced_buses (buses whose own limit, vuf_limits_pct, is exceeded at their
    worst step). {} when phase balance was not monitored, or the network has no three-phase bus."""
    if "vuf_pct" not in sim or not len(sim["vuf_buses"]):
        return {}
    worst = np.nanmax(np.asarray(sim["vuf_pct"], dtype=float), axis=0)   # worst case per bus over the day
    over = np.nan_to_num(worst, nan=-np.inf) > np.asarray(sim["vuf_limits_pct"], dtype=float)
    return {"max_vuf_pct": float(np.nanmax(worst)), "n_unbalanced_buses": int(over.sum())}


INVALID_VOLTAGE_PU = 2.0      # compliance(): a customer voltage above this means the power flow result is not valid


def window_average(values, step_minutes, window_minutes):
    """Moving average of 'values' (..., steps) over 'window_minutes' (whole steps, at least one).
    With steps of 10 minutes or longer (e.g. 30-minute profiles) each step already is a 10-minute
    or longer average, so the values come back unchanged."""
    width = max(1, int(round(window_minutes / step_minutes)))
    values = np.asarray(values, dtype=float)
    if width == 1 or values.shape[-1] < width:
        return values
    kernel = np.ones(width) / width
    return np.apply_along_axis(lambda row: np.convolve(row, kernel, mode="valid"), -1, values)


def compliance(sim, voltage_limits, voltage_average_minutes=10, line_limit_pct=80, transformer_limit_pct=100,
              vuf_limits_pct=None):
    """Does a simulation meet the planning limits? Report section 4.1: customer voltage within
    'voltage_limits' [pu] on 'voltage_average_minutes' averages (lowest phase against the lower
    limit, highest phase against the upper), every rated line below 'line_limit_pct' % of its
    ampacity and every transformer below 'transformer_limit_pct' % of nameplate (regulators are not
    judged on loading). A power flow that did not converge, or that gives impossible values (not
    finite, or a voltage above INVALID_VOLTAGE_PU), counts as non-compliant.
    vuf_limits_pct: {bus: limit_pct} (phase_balance_limits()) to also judge voltage unbalance (VUF)
    on the same voltage_average_minutes rolling average, at every monitored bus against its own
    limit; None (default) skips the VUF check, as before. The sim needs monitored assets
    (simulate(..., assets=...)), and monitored phase balance (StudySetup.phase_unbalance_limits_pct)
    for the VUF check.
    Returns a dict: compliant, the counts of each violation, the extreme values, and 'violation'
    = one graded number (0 when compliant) that tells an optimizer how far a plan is from passing."""
    step = sim["scenario"].window.step_minutes
    minutes = voltage_average_minutes if sim.get("steps") is None else 0     # screened steps are not consecutive
    v_low = window_average(sim["V"], step, minutes)
    v_high = window_average(sim.get("V_high", sim["V"]), step, minutes)
    low, high = voltage_limits
    under = set(np.flatnonzero((v_low < low).any(axis=1)))
    over = set(np.flatnonzero((v_high > high).any(axis=1)))
    pct = np.asarray(sim.get("asset_pct_max", []), dtype=float)
    assets = sim.get("assets", [])
    is_line = np.array([a.kind.endswith("_line") for a in assets], dtype=bool)
    is_tx = np.array([a.kind.endswith("transformer") and a.group != "regulator" for a in assets], dtype=bool)
    line_pct = pct[is_line] if len(pct) else np.zeros(0)
    tx_pct = pct[is_tx] if len(pct) else np.zeros(0)
    n_lines, n_tx = int((line_pct > line_limit_pct).sum()), int((tx_pct > transformer_limit_pct).sum())
    v_min, v_max = float(v_low.min()), float(v_high.max())
    line_max = float(line_pct.max()) if len(line_pct) else 0.0
    tx_max = float(tx_pct.max()) if len(tx_pct) else 0.0
    n_unbalanced, vuf_max = 0, 0.0
    if vuf_limits_pct and "vuf_pct" in sim and len(sim.get("vuf_buses", [])):
        vuf = window_average(np.asarray(sim["vuf_pct"], dtype=float).T, step, minutes).T
        worst = np.nanmax(vuf, axis=0)
        bus_limits = np.array([vuf_limits_pct.get(b, np.inf) for b in sim["vuf_buses"]])
        n_unbalanced = int((np.nan_to_num(worst, nan=-np.inf) > bus_limits).sum())
        vuf_max = float(np.nanmax(worst)) if len(worst) else 0.0
    # a solution with impossible values (not finite, or above INVALID_VOLTAGE_PU) is not a real solution
    valid = np.isfinite([v_min, v_max, line_max, tx_max]).all() and v_max < INVALID_VOLTAGE_PU
    converged = bool(sim["converged"]) and bool(valid)
    if not valid:
        v_max, line_max, tx_max = (min(x, INVALID_VOLTAGE_PU) if np.isfinite(x) else INVALID_VOLTAGE_PU
                                   for x in (v_max, line_max, tx_max))
    violation = (len(under | over) + n_lines + n_tx + n_unbalanced + (0 if converged else 10)
                 + 100 * (max(0.0, v_max - high) + max(0.0, low - v_min))
                 + max(0.0, line_max - line_limit_pct) / 10 + max(0.0, tx_max - transformer_limit_pct) / 10)
    return {"compliant": converged and not under and not over and n_lines == 0 and n_tx == 0 and n_unbalanced == 0,
            "n_noncompliant_customers": len(under | over), "n_undervoltage_customers": len(under),
            "n_overvoltage_customers": len(over), "n_overloaded_lines": n_lines,
            "n_overloaded_transformers": n_tx, "n_unbalanced_buses": n_unbalanced, "max_vuf_pct": vuf_max,
            "v_min_pu": v_min, "v_max_pu": v_max,
            "max_line_loading_pct": line_max, "max_transformer_loading_pct": tx_max,
            "converged": converged, "violation": float(violation)}


def energy_summary(sim):
    """Energy over the simulated window [kWh]: DER available / delivered / curtailed (every DER,
    customer and planner-sited) and circuit losses."""
    hours = sim["scenario"].window.hours_per_step
    available, delivered, curtailed, _, _ = pv_energy(sim)
    losses = float(np.sum(sim.get("losses_kw", 0.0)) * hours)
    return {"der_available_kwh": available, "der_delivered_kwh": delivered, "der_curtailed_kwh": curtailed,
            "losses_kwh": losses}


def summarise(sim, limits, customer_phases=None, steady_state_average_minutes=None):
    """One results row: the scenario's tags + the key numbers of the simulation (see the module
    docstring for the columns). With 'customer_phases' the row also gives the highest voltage on
    each phase and their spread. 'steady_state_average_minutes' (e.g. 10, the BC Hydro ES55 / ANSI
    C84.1 "steady state" convention): customer voltage and phase balance (VUF) are judged on a
    rolling average of this many minutes instead of the instantaneous per-step reading (window_average
    -- a no-op while the scenario's step is already this long or longer, e.g. today's 30-minute
    profiles). Transformer, line and regulator loading (asset_summary) always use the instantaneous
    (one-time) peak: a single over-limit step is enough to flag them, averaging would hide it."""
    steady_v = sim["V"]
    vuf_sim = sim
    if steady_state_average_minutes:
        step_minutes = sim["scenario"].window.step_minutes
        steady_v = window_average(sim["V"], step_minutes, steady_state_average_minutes)
        if "vuf_pct" in sim:   # vuf_pct is (steps, buses): average over axis 0, not window_average's last axis
            vuf_sim = {**sim, "vuf_pct": window_average(sim["vuf_pct"].T, step_minutes, steady_state_average_minutes).T}
    bad = noncompliant_customers(steady_v, sim["loads"], limits)
    s_total, s_phase = transformer_apparent_power(sim["tx_P"], sim["tx_Q"])
    available, delivered, curtailed, curtailed_pct, reactive = pv_energy(sim)
    tags = {k: v for k, v in sim["scenario"].tags.items() if not isinstance(v, (dict, list))}
    customer_phases = getattr(sim["scenario"], "customer_phases", None) or customer_phases
    phases = phase_voltage_maxima({**sim, "V": steady_v}, customer_phases) if customer_phases else {}
    assets = asset_summary(sim)
    phase_balance = phase_balance_summary(vuf_sim)
    utilisation = 100 * s_total.max() / sim["transformer_kva"]
    return {**tags, "n_noncompliant_customers": len(set(bad["under"]) | set(bad["over"])),
            "n_overvoltage_customers": len(bad["over"]), "n_undervoltage_customers": len(bad["under"]),
            "v_min_pu": steady_v.min(), "v_max_pu": steady_v.max(), **phases,
            "transformer_peak_kva": s_total.max(), "transformer_utilisation_pct": utilisation,
            "transformer_overloaded": bool(utilisation > 100),
            "transformer_phase_utilisation_pct": 100 * s_phase.max() / (sim["transformer_kva"] / s_phase.shape[1]),
            "transformer_min_p_kw": sim["tx_P"].sum(axis=1).min(), **assets, **phase_balance,
            "pv_available_kwh": available, "pv_delivered_kwh": delivered, "pv_curtailed_kwh": curtailed,
            "pv_curtailed_pct": curtailed_pct, "pv_reactive_kvarh": reactive, "converged": sim["converged"]}


# --- Many scenarios ----------------------------------------------------------------------------------
def run_study(engine, setup, scenarios, results_file=None, simulations_folder=None, keep_simulations=False,
              reuse_circuit=False, verbose=False, on_simulation=None, n_scenarios=None, progress_every=None,
              base_circuit=None, steady_state_average_minutes=None):
    """Simulate every scenario (a list or any iterable, e.g. scenario.iter_plan_scenarios). Returns
    (DataFrame with one row per scenario, list of simulations or None).
    results_file: CSV to append each row to as it is done, or a function row -> CSV path (e.g. one
    file per penetration). simulations_folder: folder (or function row -> folder) to save each full
    simulation as run_<n>.npz. keep_simulations=False keeps only the table in memory.
    on_simulation(sim, row): called after every simulation (e.g. to average time series without
    keeping them). verbose: one line per run; progress_every=n: a progress line with the time left
    every n runs (n_scenarios = total, for an iterable without a length). base_circuit: a
    basecircuit.BaseCircuit to run the scenarios on (built once, switched per scenario, all
    assets monitored) instead of rebuilding the circuit for every scenario. steady_state_average_minutes:
    passed to summarise() -- judges voltage and phase balance on a rolling average instead of the
    instantaneous reading; None (default) keeps today's instantaneous behaviour."""
    rows = []
    sims = [] if keep_simulations else None
    total = n_scenarios if n_scenarios is not None else (len(scenarios) if hasattr(scenarios, "__len__") else None)
    started = time.perf_counter()
    for i, scenario in enumerate(scenarios):
        sim = base_circuit.simulate(scenario) if base_circuit else simulate(engine, setup, scenario, reuse_circuit)
        row = {"run": i, **summarise(sim, setup.limits, setup.customer_phases, steady_state_average_minutes)}
        rows.append(row)
        if results_file:
            res.append_row(results_file(row) if callable(results_file) else results_file, row)
        if simulations_folder:
            folder = simulations_folder(row) if callable(simulations_folder) else simulations_folder
            res.save_simulation(sim, Path(folder) / f"run_{i}.npz")
        if on_simulation:
            on_simulation(sim, row)
        if keep_simulations:
            sims.append(sim)
        if verbose:
            tags = scenario.tags
            print(f"run {i + 1}/{total or '?'}: {tags.get('window', '')} {tags.get('pv_mode', '')} "
                  f"{tags.get('penetration_pct', '')}% -> {row['n_noncompliant_customers']} non-compliant, "
                  f"V max {row['v_max_pu']:.4f} pu")
        elif progress_every and ((i + 1) % progress_every == 0 or i + 1 == total):
            elapsed = time.perf_counter() - started
            left = f", about {format_duration(elapsed / (i + 1) * (total - i - 1))} left" if total else ""
            print(f"  {i + 1}/{total or '?'} runs done in {format_duration(elapsed)}{left}", flush=True)
    return res.to_table(rows), sims


def format_duration(seconds):
    """'45 s', '12.5 min' or '3.2 h'."""
    return f"{seconds:.0f} s" if seconds < 90 else f"{seconds / 60:.1f} min" if seconds < 5400 else f"{seconds / 3600:.1f} h"


def estimate_runtime(engine, setup, scenarios, n_total, n_sample=8, base_circuit=None, pool=None):
    """Seconds the whole study should take, from timing 'n_sample' scenarios of an iterable (they are
    simulated and thrown away). Use it to print the expected run time before a long study.
    pool: take the sample evenly from the first 'pool' scenarios (e.g. every PV mode and penetration
    of the first day) instead of the first n_sample. base_circuit: time BaseCircuit.simulate()."""
    candidates = []
    for scenario in scenarios:
        candidates.append(scenario)
        if len(candidates) == (pool or n_sample):
            break
    picks = np.unique(np.linspace(0, len(candidates) - 1, min(n_sample, len(candidates))).round().astype(int))
    sample = [candidates[i] for i in picks] if candidates else []
    started = time.perf_counter()
    for scenario in sample:
        base_circuit.simulate(scenario) if base_circuit else simulate(engine, setup, scenario)
    return (time.perf_counter() - started) / max(len(sample), 1) * n_total


def worst_case_pv_profile(engine, setup, scenario, candidates, reuse_circuit=False):
    """Index of the candidate PV profile (rows of 'candidates') that gives the highest customer
    voltage when swapped into 'scenario', and the highest voltage of each candidate."""
    v_max = [simulate(engine, setup, scenario.with_pv_profile(c), reuse_circuit)["V"].max() for c in candidates]
    return int(np.argmax(v_max)), v_max


def bisect_hosting_capacity(try_kva, start_high_kva=10.0, max_high_kva=1000.0, tolerance_kva=1.0):
    """Binary search the largest PV size [kVA] at one site that still passes 'try_kva(kva) -> bool'
    (True = compliant, e.g. hosting.compliance(...)["compliant"]). Assumes failure is monotonic: once
    a size fails, every larger size also fails (true of thermal and steady-state voltage/VUF limits).
    0 kVA is tried first (a background-only check); if that already fails, returns (0.0, trials)
    without searching further. Otherwise doubles 'start_high_kva' until a failing size turns up or
    'max_high_kva' is reached (then that ceiling is returned as the capacity, with its own trial
    marked passed, so the caller can tell the search never found a failure), then bisects between the
    last passing and first failing size until the gap is under 'tolerance_kva'.
    Returns (hosting_capacity_kva, trials): trials is [(kva, passed)] in the order tried."""
    trials = [(0.0, try_kva(0.0))]
    if not trials[0][1]:
        return 0.0, trials
    low, high = 0.0, start_high_kva
    passed = try_kva(high)
    trials.append((high, passed))
    while passed and high < max_high_kva:
        low = high
        high = min(high * 2, max_high_kva)
        passed = try_kva(high)
        trials.append((high, passed))
    if passed:        # never failed, even at the ceiling
        return high, trials
    while high - low > tolerance_kva:
        mid = (low + high) / 2
        ok = try_kva(mid)
        trials.append((mid, ok))
        if ok:
            low = mid
        else:
            high = mid
    return low, trials


def hosting_capacity(table, max_utilisation_pct=100, passed_column=None):
    """Largest penetration for which this and every lower penetration has no non-compliant customer
    and a transformer utilisation within 'max_utilisation_pct' %. 'table' = DataFrame or list of rows
    with 'penetration_pct', 'n_noncompliant_customers' and 'transformer_utilisation_pct'.
    passed_column: instead, judge each row by this True / False column (e.g. "compliant" from
    compliance()). None if even the lowest fails."""
    rows = table.to_dict("records") if hasattr(table, "to_dict") else list(table)
    capacity = None
    for r in sorted(rows, key=lambda r: r["penetration_pct"]):
        if passed_column is not None:
            if not r[passed_column]:
                break
        elif r["n_noncompliant_customers"] > 0 or r["transformer_utilisation_pct"] > max_utilisation_pct:
            break
        capacity = r["penetration_pct"]
    return capacity


def hosting_capacity_table(table, group_by=("pv_mode",), max_utilisation_pct=100):
    """Hosting capacity of every group of rows (e.g. per PV mode, or per PV mode and day). Within a
    group, each penetration is judged by its worst row (most non-compliant customers, highest
    utilisation), so a penetration passes only if it passes on every day of the group.
    Returns a DataFrame: the group columns, hosting_capacity_pct, and the PV systems at that %."""
    group_by = list(group_by)
    rows = []
    for keys, group in table.dropna(subset=["penetration_pct"]).groupby(group_by, sort=False):
        keys = keys if isinstance(keys, tuple) else (keys,)
        worst = group.groupby("penetration_pct", as_index=False).agg(
            n_noncompliant_customers=("n_noncompliant_customers", "max"),
            transformer_utilisation_pct=("transformer_utilisation_pct", "max"),
            n_pv_systems=("n_pv_systems", "max"))
        capacity = hosting_capacity(worst, max_utilisation_pct)
        n_pv = None if capacity is None else int(worst.loc[worst["penetration_pct"] == capacity, "n_pv_systems"].iloc[0])
        rows.append({**dict(zip(group_by, keys)), "hosting_capacity_pct": capacity, "n_pv_systems_at_capacity": n_pv,
                     "highest_penetration_tested_pct": worst["penetration_pct"].max()})
    return res.to_table(rows)


def summarise_groups(table, group_by=("pv_mode", "penetration_pct")):
    """One row per group of results rows (e.g. per PV mode and penetration, over all simulated
    days): days simulated, days with a non-compliant customer, the worst values, and the PV
    curtailment over the whole group (curtailed energy / available energy)."""
    grouped = table.groupby(list(group_by), sort=False, dropna=False)
    summary = grouped.agg(n_days=("pv_day", "nunique"),
                          n_days_noncompliant=("n_noncompliant_customers", lambda n: int((n > 0).sum())),
                          max_noncompliant_customers=("n_noncompliant_customers", "max"),
                          v_max_pu=("v_max_pu", "max"), v_min_pu=("v_min_pu", "min"),
                          max_transformer_utilisation_pct=("transformer_utilisation_pct", "max"),
                          pv_available_kwh=("pv_available_kwh", "sum"), pv_curtailed_kwh=("pv_curtailed_kwh", "sum"),
                          pv_reactive_kvarh=("pv_reactive_kvarh", "sum")).reset_index()
    available = summary["pv_available_kwh"].where(summary["pv_available_kwh"] > 0)
    summary["pv_curtailed_pct"] = (100 * summary["pv_curtailed_kwh"] / available).fillna(0.0)
    return summary


# --- Randomized runs: day-cases, pass share and hosting capacity --------------------------------------
# A day-case is one simulation: one randomized run of one penetration and PV mode, on one day.
def violation_limit(threshold, unit, n_customers):
    """Largest violation score a day-case may have and still pass. unit "customers": 'threshold'
    customers; unit "pct_of_customers": 'threshold' % of the circuit's customers."""
    if unit == "customers":
        return float(threshold)
    if unit == "pct_of_customers":
        return threshold / 100 * n_customers
    raise ValueError(f"unit must be 'customers' or 'pct_of_customers', not {unit!r}")


def score_day_cases(table, max_violations, transformer_overload_weight=5, line_overload_weight=5,
                    phase_balance_weight=5):
    """Add to a results table: voltage_violations (= non-compliant customers),
    transformer_violations (= transformer_overload_weight x overloaded transformers, the head
    transformer included), line_violations (= line_overload_weight x overloaded lines),
    phase_violations (= phase_balance_weight x buses over their voltage-unbalance limit; 0 where
    phase balance was not monitored, see hosting.phase_balance_limits), overload_violations (their
    sum), violation_score (all violations) and passes (violation_score <= max_violations). Tables
    without all-asset columns (one monitored transformer, as in Tutorial 3) count that transformer
    only."""
    table = table.copy()
    table["voltage_violations"] = table["n_noncompliant_customers"]
    if "n_overloaded_transformers" in table:
        overloaded_transformers = table["n_overloaded_transformers"].fillna(0)
        overloaded_lines = table["n_overloaded_lines"].fillna(0)
    else:
        overloaded_transformers = table["transformer_overloaded"].astype(int)
        overloaded_lines = 0
    table["transformer_violations"] = transformer_overload_weight * overloaded_transformers
    table["line_violations"] = line_overload_weight * overloaded_lines
    table["phase_violations"] = (phase_balance_weight * table["n_unbalanced_buses"].fillna(0)
                                 if "n_unbalanced_buses" in table else 0)
    table["overload_violations"] = table["transformer_violations"] + table["line_violations"] + table["phase_violations"]
    table["violation_score"] = table["voltage_violations"] + table["overload_violations"]
    table["passes"] = table["violation_score"] <= max_violations
    return table


def pass_share_table(scored, group_by=("pv_mode", "penetration_pct")):
    """Per group (by default each PV mode and penetration), every day of every run counted as its own
    day-case: n_day_cases, n_passed, pass_share_pct, day-cases with voltage violations, a
    transformer overload or a phase balance violation, and the mean / worst violation score."""
    grouped = scored.groupby(list(group_by), sort=False, dropna=False)
    table = grouped.agg(n_runs=("random_run", "nunique"), n_days=("pv_day", "nunique"),
                        n_day_cases=("passes", "size"), n_passed=("passes", "sum"),
                        n_voltage_violation_cases=("voltage_violations", lambda v: int((v > 0).sum())),
                        n_overload_cases=("overload_violations", lambda v: int((v > 0).sum())),
                        n_transformer_overload_cases=("transformer_violations", lambda v: int((v > 0).sum())),
                        n_line_overload_cases=("line_violations", lambda v: int((v > 0).sum())),
                        n_phase_violation_cases=("phase_violations", lambda v: int((v > 0).sum())),
                        mean_violation_score=("violation_score", "mean"),
                        max_violation_score=("violation_score", "max")).reset_index()
    table["n_passed"] = table["n_passed"].astype(int)
    table["pass_share_pct"] = 100 * table["n_passed"] / table["n_day_cases"]
    table["voltage_violation_case_pct"] = 100 * table["n_voltage_violation_cases"] / table["n_day_cases"]
    table["overload_case_pct"] = 100 * table["n_overload_cases"] / table["n_day_cases"]
    table["transformer_overload_case_pct"] = 100 * table["n_transformer_overload_cases"] / table["n_day_cases"]
    table["line_overload_case_pct"] = 100 * table["n_line_overload_cases"] / table["n_day_cases"]
    table["phase_violation_case_pct"] = 100 * table["n_phase_violation_cases"] / table["n_day_cases"]
    return table


def hosting_capacity_from_pass_share(pass_shares, pass_share_threshold_pct, group_by=("pv_mode",)):
    """Hosting capacity per group (e.g. PV mode): the highest penetration whose pass share, and the
    pass share of every lower penetration, is at least 'pass_share_threshold_pct'. Returns a
    DataFrame with hosting_capacity_pct (None if the lowest fails) and the day-cases passed there."""
    rows = []
    for keys, group in pass_shares.dropna(subset=["penetration_pct"]).groupby(list(group_by), sort=False):
        keys = keys if isinstance(keys, tuple) else (keys,)
        capacity, at_capacity = None, None
        for r in group.sort_values("penetration_pct").to_dict("records"):
            if r["pass_share_pct"] < pass_share_threshold_pct:
                break
            capacity, at_capacity = r["penetration_pct"], r
        rows.append({**dict(zip(group_by, keys)), "hosting_capacity_pct": capacity,
                     "n_day_cases": None if at_capacity is None else at_capacity["n_day_cases"],
                     "n_passed": None if at_capacity is None else at_capacity["n_passed"],
                     "pass_share_pct": None if at_capacity is None else at_capacity["pass_share_pct"],
                     "pass_share_threshold_pct": pass_share_threshold_pct,
                     "highest_penetration_tested_pct": group["penetration_pct"].max()})
    return res.to_table(rows)


def average_runs(table, group_by=("pv_mode", "penetration_pct", "pv_rank")):
    """Mean of every numeric result over the randomized runs of each group (by default each PV mode,
    penetration and PV day), plus n_runs. Days stay separate unless 'group_by' leaves pv_rank out."""
    numeric = [c for c in table.columns if c not in group_by and c not in ("run", "random_run")
               and pd_types.is_numeric_dtype(table[c]) and not pd_types.is_bool_dtype(table[c])]
    grouped = table.groupby(list(group_by), sort=False, dropna=False)
    averaged = grouped[numeric].mean().reset_index()
    averaged.insert(len(group_by), "n_runs", grouped.size().values)
    return averaged


PLACEMENT_RANKING = [("violation_score", True), ("pv_delivered_kwh", False), ("pv_curtailed_kwh", True),
                     ("pv_reactive_abs_kvarh", True), ("pv_kva_phase_spread", True), ("v_max_phase_spread_pu", True),
                     ("first_simulation", True)]


def best_placement_runs(scored, group_by=("penetration_pct",)):
    """The best (randomized run, PV mode) of each group, every day of the run added together, ranked by
    PLACEMENT_RANKING: fewest violations, most PV energy delivered, least curtailed, least reactive
    energy, best phase balance (smallest spread of installed PV kVA between phases, then of the
    phases' highest voltages), then the first evaluated. "no_pv" rows are left out.
    Returns one row per group: random_run, pv_mode and the ranking values."""
    with_pv = scored[scored["pv_mode"] != "no_pv"].copy()
    with_pv["pv_reactive_abs_kvarh"] = with_pv["pv_reactive_kvarh"].abs()
    for column in ("pv_kva_phase_spread", "v_max_phase_spread_pu"):
        if column not in with_pv:
            with_pv[column] = 0.0
    keys = list(group_by) + ["random_run", "pv_mode"]
    runs = with_pv.groupby(keys, sort=False, dropna=False).agg(
        violation_score=("violation_score", "sum"), pv_delivered_kwh=("pv_delivered_kwh", "sum"),
        pv_curtailed_kwh=("pv_curtailed_kwh", "sum"), pv_reactive_abs_kvarh=("pv_reactive_abs_kvarh", "sum"),
        pv_kva_phase_spread=("pv_kva_phase_spread", "first"), v_max_phase_spread_pu=("v_max_phase_spread_pu", "mean"),
        first_simulation=("run", "min")).reset_index()
    columns, ascending = zip(*PLACEMENT_RANKING)
    ranked = runs.sort_values(list(columns), ascending=list(ascending), kind="stable")
    return ranked.groupby(list(group_by), sort=False, dropna=False).head(1).reset_index(drop=True)


def verify_base_circuit(engine, setup, info, scenarios, inverter_controls=None, atol_pu=1e-3, atol_kw=0.1, atol_kvar=1.0):
    """Run scenarios with a full rebuild and on a BaseCircuit and compare customer voltages [pu],
    transformer flows and PV output [kW / kvar]. Inverter controls converge to a tolerance, so
    small differences (~1e-4 pu, a few tenths of a kvar with volt-var) are expected. Returns {array: largest difference} and prints
    PASS/FAIL. Run it on a new network before relying on BaseCircuit for a study."""
    from . import basecircuit
    rebuilt = [simulate(engine, setup, s) for s in scenarios]
    candidates = sorted({d.customer for s in scenarios for d in s.der})
    base = basecircuit.BaseCircuit(engine, setup, info, candidates, inverter_controls,
                                   scenarios[0].window.n_steps, scenarios[0].window.step_minutes)
    on_base = [base.simulate(s) for s in scenarios]
    diff = {}
    for key in ("V", "tx_P", "tx_Q", "der_P", "der_Q"):
        diff[key] = max(float(np.abs(a[key] - b[key]).max()) if a[key].size else 0.0 for a, b in zip(rebuilt, on_base))
    p_diff, q_diff = max(diff["tx_P"], diff["der_P"]), max(diff["tx_Q"], diff["der_Q"])
    ok = diff["V"] <= atol_pu and p_diff <= atol_kw and q_diff <= atol_kvar
    print(f"BaseCircuit check on {len(scenarios)} scenarios: largest differences V {diff['V']:.1e} pu, "
          f"P {p_diff:.1e} kW, Q {q_diff:.1e} kvar -> {'PASS' if ok else 'FAIL'} "
          f"(tolerances {atol_pu:g} pu, {atol_kw:g} kW, {atol_kvar:g} kvar)")
    return diff


def verify_reuse(engine, setup, scenarios, atol=1e-6):
    """Run the scenarios with a full rebuild and with reuse_circuit=True and compare every recorded
    array. Returns {array: largest difference} and prints PASS/FAIL. Run this on a new network
    before using reuse_circuit for a study."""
    rebuilt = [simulate(engine, setup, s, reuse_circuit=False) for s in scenarios]
    _BASE.pop(id(engine), None)
    reused = [simulate(engine, setup, s, reuse_circuit=True) for s in scenarios]
    diff = {k: max(float(np.abs(a[k] - b[k]).max()) if a[k].size else 0.0 for a, b in zip(rebuilt, reused))
            for k in res.SIM_ARRAYS}
    worst = max(diff.values())
    print(f"reuse_circuit check on {len(scenarios)} scenarios: largest difference {worst:.2e} -> "
          f"{'PASS' if worst <= atol else 'FAIL'} (tolerance {atol:g})")
    return diff
