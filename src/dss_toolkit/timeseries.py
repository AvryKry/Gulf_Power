"""Time-series simulation bricks: profile data, putting a scenario's demand, DER and inverter
control into the circuit, stepping through time and recording results.
"""
import numpy as np

from . import der as der_text, engine as eng, extract, network as net


# --- Profile data (no OpenDSS needed) ---------------------------------------------------------
def read_profile_file(path, mmap=False, print_shape=False):
    """Read a .npy profile file (and print its shape if print_shape). mmap=True reads it lazily from
    disk (for files too large for memory; only the slices used are read)."""
    data = np.load(path, mmap_mode="r" if mmap else None)
    if print_shape:
        print(f"{getattr(path, 'name', path)}: shape {data.shape}")
    return data


def profiles_in_window(data, window):
    """The part of 'data' inside a TimeWindow. data has days and steps as its last two axes:
    (days, steps) -> (n_steps,); (profiles, days, steps) -> (profiles, n_steps). Windows may span days."""
    days, steps = data.shape[-2:]
    if steps != window.steps_per_day:
        raise ValueError(f"data has {steps} steps per day but the window expects {window.steps_per_day}")
    end = window.start_step + window.n_steps
    if window.start_step < 0 or end > days * steps:
        raise ValueError(f"window steps {window.start_step}-{end - 1} are outside the data ({days} days)")
    flat = np.asarray(data).reshape(*data.shape[:-2], days * steps)
    return np.array(flat[..., window.start_step:end])


def reactive_power(p, power_factor):
    """Q [kvar] for active power p [kW] at a (lagging) power factor; both can be arrays."""
    return np.asarray(p) * np.tan(np.arccos(power_factor))


def random_power_factors(rng, n_steps, pf_range):
    """A random power factor for every time step, uniform within pf_range = (low, high)."""
    return rng.uniform(pf_range[0], pf_range[1], n_steps)


def customer_order(names, seed):
    """A fixed random order of the customers. Taking the first n of the same order for every
    penetration keeps the customers that already have PV when the penetration increases."""
    return list(np.random.default_rng(seed).permutation(names))


def pv_customers(order, penetration_pct):
    """The customers with PV for a penetration (% of customers), taken from 'order'."""
    return order[:round(len(order) * penetration_pct / 100)]


# --- Putting a scenario into the circuit -----------------------------------------------------------
def demand_commands(demand, step_minutes):
    """Commands that give every load its (P, Q) profile: {load: (P, Q)} -> list of text commands."""
    commands = []
    for load, (p, q) in demand.items():
        shape = f"load_shape_{load}"
        commands += [der_text.loadshape_command(shape, p, q, step_minutes),
                     der_text.assign_daily_shape_command(f"Load.{load}", shape)]
    return commands


def pv_der_commands(d, load_info, step_minutes):
    """Commands for one PV DER: its own normalised shape + a PVSystem at the customer's bus. The
    inverter may use its full kVA as reactive power (kvarMax), which a volt-var control needs; with
    no control the PV runs at unity power factor. Its kV is the bus voltage base (network.der_kv), so
    an inverter control reads the same per-unit voltage as the node voltages the tool reports."""
    shape = f"shape_{d.name}"
    if getattr(d, "bus", None):                         # a DER at a bus (e.g. planner-sited PV), not behind a customer
        bus, phases, kv = d.bus, d.phases or len(net.bus_phases(d.bus)), d.kv
    else:
        bus, phases, kv = load_info["bus"], len(net.bus_phases(load_info["bus"])), net.der_kv(load_info)
    return [der_text.loadshape_command(shape, d.profile, interval_minutes=step_minutes, use_actual=False),
            der_text.pv_command(d.name, bus, phases, kv, d.kva, d.pmpp, daily_shape=shape, kvar_max=d.kva)]


# One command builder per DER kind: add "storage", "ev" ... here as the toolkit grows
DER_BUILDERS = {"pv": pv_der_commands}
DER_CLASSES = {"pv": "PVSystem"}
CONTROL_CLASSES = ("InvControl", "XYCurve")       # control elements a scenario may define
INVERTER_CONTROL_NAME = "inverter_control"       # name of the InvControl (and its curve) of a scenario


def der_commands(der_list, inventory, step_minutes):
    """Commands for every DER of a scenario; 'inventory' = net.load_inventory(engine)."""
    commands = []
    for d in der_list:
        if d.kind not in DER_BUILDERS:
            raise NotImplementedError(f"DER kind '{d.kind}' has no builder yet (see timeseries.DER_BUILDERS)")
        commands += DER_BUILDERS[d.kind](d, None if getattr(d, "bus", None) else inventory[d.customer], step_minutes)
    return commands


def control_groups(der_phases, name=INVERTER_CONTROL_NAME):
    """{InvControl name: DER elements}: one InvControl per phase count of {element: number of phases}.
    OpenDSS gives an InvControl the bus of the FIRST element of its DERList but the phase count of
    the LAST: a 3-phase DER listed after a 1-phase one on a single-node bus adds floating nodes to
    that bus and the power flow fails (wrong or huge voltages). Same phase count = same InvControl
    behaviour; one phase count keeps the plain name, so networks with one kind of PV are unchanged."""
    counts = sorted(set(der_phases.values()))
    return {name if len(counts) == 1 else f"{name}_{n}ph": [e for e, p in der_phases.items() if p == n] for n in counts}


def inverter_control_commands(control, der_elements):
    """Commands for a scenario's InverterControl: one curve + InvControl acting on 'der_elements'
    (a list), or one InvControl per phase count when 'der_elements' is {element: number of phases}
    (see control_groups); [] when there is no control or no DER."""
    if control is None or not der_elements:
        return []
    groups = control_groups(der_elements) if isinstance(der_elements, dict) else {INVERTER_CONTROL_NAME: list(der_elements)}
    curve = f"{INVERTER_CONTROL_NAME}_curve"
    return [der_text.xy_curve_command(curve, control.voltage_pu, control.output_pu)] + [
        der_text.inverter_control_command(name, control.mode, curve, elements, extra=getattr(control, "extra", ""))
        for name, elements in groups.items()]


def existing_der(engine):
    """Lower-case names ('pvsystem.pv_x', 'invcontrol.inverter_control') of the DER and control
    elements already in the circuit."""
    found = set()
    for cls in DER_CLASSES.values():
        found.update(f"{cls.lower()}.{n.lower()}" for n in net.element_names(getattr(engine.ActiveCircuit, cls + "s")))
    for cls in CONTROL_CLASSES:
        found.update(f"{cls.lower()}.{n.lower()}" for n in net.class_element_names(engine, cls))
    return found


def edit_if_exists(commands, existing):
    """Turn 'new <Class.name> ...' into 'edit <Class.name> ...' for elements that already exist
    (OpenDSS refuses to define a DER element twice)."""
    out = []
    for c in commands:
        words = c.split(maxsplit=2)
        if words[0].lower() == "new" and words[1].lower() in existing:
            c = "edit " + " ".join(words[1:])
        out.append(c)
    return out


def apply_scenario(engine, scenario):
    """Give the loads the scenario's demand, add its DER and its inverter control (elements already
    in the circuit, e.g. when the circuit is reused, are edited instead).
    Returns (DER element names, control element names)."""
    inventory = net.load_inventory(engine)
    missing = [c for c in scenario.customers if c not in inventory]
    if missing:
        raise KeyError(f"customers not in the circuit: {missing[:5]}")
    step = scenario.window.step_minutes
    der_elements = [f"{DER_CLASSES[d.kind]}.{d.name}" for d in scenario.der]
    # the scenario's inverter control acts on every PV (customer and planner-sited), one InvControl per
    # phase count (see control_groups)
    pv_phases = {e: _der_phases(d, inventory) for e, d in zip(der_elements, scenario.der) if d.kind == "pv"}
    control = inverter_control_commands(scenario.inverter_control, pv_phases)
    commands = demand_commands(scenario.demand, step) + der_commands(scenario.der, inventory, step) + control
    eng.run_commands(engine, edit_if_exists(commands, existing_der(engine)))
    existing = {e.lower() for e in der_elements} | {f"load.{c.lower()}" for c in inventory} | {"line." + n.lower() for n in net.element_names(engine.ActiveCircuit.Lines)}
    eng.run_commands(engine, [f"edit {element} bus1={bus}" for element, bus in (getattr(scenario, "connections", None) or {}).items()
                              if element.lower() in existing])
    names = control_groups(pv_phases) if control else {}
    return der_elements, [f"InvControl.{name}" for name in names]


def _der_phases(d, inventory):
    if getattr(d, "bus", None):
        return d.phases or len(net.bus_phases(d.bus))
    return len(net.bus_phases(inventory[d.customer]["bus"]))


def set_elements_enabled(engine, elements, enabled):
    """Switch elements (e.g. 'PVSystem.pv_load_1', 'InvControl.inverter_control') on or off
    without removing them."""
    eng.run_commands(engine, [f"edit {e} enabled={'yes' if enabled else 'no'}" for e in elements])


# --- Stepping through time ---------------------------------------------------------------------------
def run_daily(engine, n_steps, step_minutes, recorders, steps=None):
    """Solve n_steps time steps in daily mode (works for windows longer than one day). 'recorders' =
    {name: function(engine)} is called after every step; returns ({name: array, one row per step},
    whether every step converged). steps: solve only these step numbers (0 = first step of the
    window), e.g. the peak-PV and peak-load steps for a quick screen; each is solved from the
    state the previous solve left (controls such as regulator taps carry over), so results can
    differ slightly from the same step of a full run."""
    eng.set_daily_mode(engine, step_minutes)
    records = {name: [] for name in recorders}
    converged = True
    for k in (range(n_steps) if steps is None else steps):
        if steps is not None:
            eng.run_commands(engine, [f"Set sec={k * step_minutes * 60:g} hour=0"])
        converged &= eng.solve(engine, verbose=False)
        for name, record in recorders.items():
            records[name].append(record(engine))
    return {name: np.array(rows) for name, rows in records.items()}, converged


def record_loads(load_names):
    """Recorder: (P, Q, lowest phase V [pu]) of every load, as an array of shape (3, n_loads)."""
    def record(engine):
        results = extract.load_results(engine, extract.node_voltages(engine))
        return np.array([[results[n][1], results[n][2], results[n][3]] for n in load_names]).T
    return record


def record_losses():
    """Recorder: total circuit losses (P [kW], Q [kvar]) of the step."""
    def record(engine):
        return np.asarray(engine.ActiveCircuit.Losses, dtype=float) / 1000
    return record


def record_asset_loading(positions):
    """Recorder: loading [% of rating] of every asset of extract.asset_positions()."""
    def record(engine):
        return extract.asset_loading(engine, positions)
    return record


def load_node_index(engine, load_names):
    """(positions in AllBusVmagPu of every node of every load, start of each load's nodes), for
    record_load_voltage_range()."""
    nodes = {n.lower(): i for i, n in enumerate(engine.ActiveCircuit.AllNodeNames)}
    flat, starts = [], []
    for load in load_names:
        bus_text = net.element_bus(engine, f"Load.{load}").lower()
        bus = net.bus_name(bus_text)
        starts.append(len(flat))
        flat += [nodes[f"{bus}.{p}"] for p in sorted(net.bus_phases(bus_text)) if f"{bus}.{p}" in nodes]
    return np.array(flat, dtype=int), np.array(starts, dtype=int)


def record_load_voltage_range(engine, load_names):
    """Recorder: (lowest, highest) phase voltage [pu] of every load, shape (2, n_loads). The
    highest phase matters for over-voltage at 3-phase customers (record_loads keeps the lowest)."""
    flat, starts = load_node_index(engine, load_names)
    def record(eng_):
        v = np.asarray(eng_.ActiveCircuit.AllBusVmagPu)[flat]
        return np.array([np.minimum.reduceat(v, starts), np.maximum.reduceat(v, starts)])
    return record


def record_transformer(name):
    """Recorder: (P per phase, Q per phase) out of winding 2 of one transformer, shape (2, n_phases)."""
    def record(engine):
        p, q, _, _ = extract.transformer_results(engine)[name]
        return np.array([p, q])
    return record


def record_der(elements):
    """Recorder: (P out, Q out) of every DER element (e.g. 'PVSystem.pv_x'), shape (2, n_der)."""
    def record(engine):
        out = np.zeros((2, len(elements)))
        for i, e in enumerate(elements):
            p, q = extract.element_powers(engine, e)
            out[:, i] = -p.sum(), -q.sum()
        return out
    return record


_SEQ_A = np.exp(2j * np.pi / 3)   # 120-degree rotation, for positive/negative sequence voltages


def phase_unbalance_node_index(engine, buses):
    """Position of nodes '<bus>.1', '.2', '.3' of every bus in AllNodeNames (-1 when a node is
    missing), for record_phase_unbalance(). Built once from one bulk read (AllNodeNames), not one
    engine call per bus, so it stays fast on a network with thousands of three-phase buses."""
    nodes = {n.lower(): i for i, n in enumerate(engine.ActiveCircuit.AllNodeNames)}
    return np.array([[nodes.get(f"{bus.lower()}.{p}", -1) for p in (1, 2, 3)] for bus in buses], dtype=int)


def phase_unbalance_from_volts(volts, index):
    """VUF [%] of every bus of 'index' (phase_unbalance_node_index()) from one step's AllBusVolts:
    |negative sequence| / |positive sequence| of its three phase voltages, vectorised (no per-bus
    engine call). NaN for a bus missing a phase at this step (e.g. de-energized). Shared by
    record_phase_unbalance() and basecircuit.BaseCircuit (which keeps its own per-step loop)."""
    valid = (index >= 0).all(axis=1)
    safe_index = np.where(index >= 0, index, 0)
    phasors = np.asarray(volts, dtype=float)
    phasors = phasors[0::2] + 1j * phasors[1::2]
    va, vb, vc = (phasors[safe_index[:, k]] for k in range(3))
    v1 = (va + _SEQ_A * vb + _SEQ_A ** 2 * vc) / 3
    v2 = (va + _SEQ_A ** 2 * vb + _SEQ_A * vc) / 3
    with np.errstate(divide="ignore", invalid="ignore"):
        vuf = 100 * np.abs(v2) / np.abs(v1)
    return np.where(valid & (np.abs(v1) > 0), vuf, np.nan)


def record_phase_unbalance(engine, buses):
    """Recorder: voltage unbalance factor [%] (phase_unbalance_from_volts) of every bus in 'buses'
    (e.g. network.three_phase_buses(engine)), as an array of shape (n_buses,). Vectorised from one
    bulk read (AllBusVolts) per step -- no per-bus engine call in the step loop, so it stays fast on
    a network with thousands of three-phase buses."""
    index = phase_unbalance_node_index(engine, buses)

    def record(engine):
        return phase_unbalance_from_volts(engine.ActiveCircuit.AllBusVolts, index)
    return record
