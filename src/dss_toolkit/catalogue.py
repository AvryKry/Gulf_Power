"""The upgrade catalogue: what may be built, where, and what it costs.

The catalogue is kept in Excel so a planner can read and edit it (examples/.../upgrade_catalogue.xlsx,
one row per option). The program reads the CSV exported from its "catalogue" sheet. Nothing in it
names a network: every row says which kind of element it applies to, and candidate_sites() finds
the matching elements of whichever network is loaded.

Columns read by the program (other columns, e.g. source cost, currency, dollar year, are kept for
people and ignored here):
    upgrade_type        one of UPGRADE_TYPES
    option_id           unique name of the option (e.g. "336_acsr")
    enabled             yes / no (only enabled rows are used)
    option_label        plain-words name for reports and figures
    applies_to          which elements or buses it may go on (APPLIES_TO per type)
    rating              the option's size: A, kVA, pu tap, pu setpoint, kvar, kW or % (rating_unit)
    rating_unit         unit of 'rating' (for people; checked against the type)
    r1_ohm_per_km ...   x1, r0, x0: impedances of a new conductor (reconductor rows only)
    parameter           text setting (inverter_setting: "volt_var" / "volt_watt")
    cost_basis          per_km, per_unit, per_kvar, per_kw or per_pv_system (COST_QUANTITY)
    unit_cost_cad       cost per unit of the basis [CAD]
    fixed_cost_cad      cost added once per installed option [CAD]
    life_years          service life [years] (optional; blank = DEFAULT_LIFE_YEARS of the type; no
                        life = nothing to salvage). Used only for the salvage value at the end of
                        the study (objective config economics.salvage_value)
    source, assumption  where the numbers come from (kept with the results)

Decision variables: each candidate site (one element or bus, or the whole customer PV fleet) is one
variable whose value is 0 (no upgrade) or k (the k-th option that fits that site).
"""
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

UPGRADE_TYPES = {
    # type:              (what it changes, allowed applies_to values, rating unit)
    "reconductor":        ("Line: new line code", ("mv_line", "lv_line", "any_line"), "A"),
    "transformer_upsize": ("Transformer: larger kVA", ("distribution", "substation", "any_transformer"), "kVA"),
    "transformer_tap":    ("Transformer: fixed tap on the secondary winding", ("distribution", "substation", "any_transformer"), "pu"),
    "voltage_regulator":  ("New 3-phase regulator (Transformer + RegControl) in a line", ("mv", "lv", "any"), "pu"),
    "capacitor":          ("New 3-phase fixed Capacitor at a bus", ("mv", "lv", "any"), "kvar"),
    "utility_pv":         ("New 3-phase PVSystem at a bus (planner-sited PV)", ("mv", "lv", "any"), "kW"),
    "inverter_setting":   ("InvControl on every PV inverter", ("customer_pv",), "-"),
    "export_limit":       ("Output cap (% of Pmpp) on customer PV", ("customer_pv",), "%"),
    "bess":               ("New Storage element (not implemented yet)", ("mv", "lv", "any"), "kW"),
}
# Service lives when the catalogue gives none (planning assumptions, used only for salvage value):
# PV 30 years as in NREL ATB 2024; BESS 15 years as in arXiv:2402.02035; the rest typical utility
# depreciation lives (ASSUMPTION). A setting change (tap, inverter setting, export limit) has no
# equipment: None = nothing to salvage.
DEFAULT_LIFE_YEARS = {"reconductor": 40, "transformer_upsize": 35, "transformer_tap": None, "voltage_regulator": 30,
                      "capacitor": 20, "utility_pv": 30, "inverter_setting": None, "export_limit": None, "bess": 15}
NOT_IMPLEMENTED = {"bess": "BESS is planned for its own toolkit revision; keep its catalogue rows disabled"}
REQUIRED_COLUMNS = ("upgrade_type", "option_id", "enabled", "option_label", "applies_to", "rating", "cost_basis",
                    "unit_cost_cad", "fixed_cost_cad")
OPTIONAL_COLUMNS = ("rating_unit", "r1_ohm_per_km", "x1_ohm_per_km", "r0_ohm_per_km", "x0_ohm_per_km", "parameter",
                    "life_years", "source", "assumption")
COST_BASES = ("per_km", "per_unit", "per_kvar", "per_kw", "per_pv_system")
CONDUCTOR_COLUMNS = ("r1_ohm_per_km", "x1_ohm_per_km", "r0_ohm_per_km", "x0_ohm_per_km")
TRUE_WORDS = ("yes", "y", "true", "1", "x")


# --- Reading the catalogue (no OpenDSS needed) --------------------------------------------------------
def load(path):
    """Read and check a catalogue CSV (exported from the Excel sheet). Returns a DataFrame of every
    row with 'enabled' as True / False. Stops with the row number and the problem when a row is
    wrong (unknown type, applies_to or cost basis, missing number, duplicate option_id)."""
    table = pd.read_csv(path, dtype=str, keep_default_na=False, comment=None)
    table.columns = [c.strip().lower() for c in table.columns]
    missing = [c for c in REQUIRED_COLUMNS if c not in table.columns]
    if missing:
        raise ValueError(f"catalogue {Path(path).name}: missing column(s) {missing}")
    for column in OPTIONAL_COLUMNS:
        if column not in table.columns:
            table[column] = ""
    table = table[table["upgrade_type"].str.strip() != ""].copy()
    for column in table.columns:
        table[column] = table[column].str.strip()
    table["upgrade_type"] = table["upgrade_type"].str.lower()
    table["applies_to"] = table["applies_to"].str.lower()
    table["cost_basis"] = table["cost_basis"].str.lower()
    table["enabled"] = table["enabled"].str.lower().isin(TRUE_WORDS)
    problems = []
    for i, row in table.iterrows():
        where = f"row {i + 2} ({row['option_id'] or '?'})"          # +2: header line and 1-based rows
        if row["upgrade_type"] not in UPGRADE_TYPES:
            problems.append(f"{where}: unknown upgrade_type '{row['upgrade_type']}' (use one of {list(UPGRADE_TYPES)})")
            continue
        allowed = UPGRADE_TYPES[row["upgrade_type"]][1]
        if row["applies_to"] not in allowed:
            problems.append(f"{where}: applies_to '{row['applies_to']}' is not one of {list(allowed)}")
        if row["cost_basis"] not in COST_BASES:
            problems.append(f"{where}: cost_basis '{row['cost_basis']}' is not one of {list(COST_BASES)}")
        numbers = ["unit_cost_cad", "fixed_cost_cad"] + ([] if row["upgrade_type"] == "inverter_setting" else ["rating"])
        if row["upgrade_type"] == "reconductor":
            numbers += list(CONDUCTOR_COLUMNS)
        for column in numbers:
            try:
                float(row[column] or "nan")
                if not row[column]:
                    raise ValueError
            except ValueError:
                problems.append(f"{where}: '{column}' must be a number, not '{row[column]}'")
        if row["life_years"]:
            try:
                if float(row["life_years"]) <= 0:
                    raise ValueError
            except ValueError:
                problems.append(f"{where}: 'life_years' must be a number above 0 or blank, not '{row['life_years']}'")
        if row["upgrade_type"] == "inverter_setting" and row["parameter"] not in ("volt_var", "volt_watt"):
            problems.append(f"{where}: inverter_setting needs parameter volt_var or volt_watt")
    duplicated = table["option_id"][table["option_id"].duplicated()].tolist()
    if duplicated:
        problems.append(f"duplicate option_id: {duplicated}")
    if problems:
        raise ValueError(f"catalogue {Path(path).name}:\n  " + "\n  ".join(problems))
    for column in ("rating", "unit_cost_cad", "fixed_cost_cad", "life_years", *CONDUCTOR_COLUMNS):
        table[column] = pd.to_numeric(table[column], errors="coerce")
    table["life_years"] = [life if np.isfinite(life) else float(DEFAULT_LIFE_YEARS[t] or np.nan)
                           for life, t in zip(table["life_years"], table["upgrade_type"])]
    return table.reset_index(drop=True)


def enabled_rows(table, upgrade_types=None):
    """Enabled rows, optionally only of 'upgrade_types' (None = every type the catalogue enables).
    Stops if an enabled row is of a type the toolkit cannot build yet (e.g. BESS)."""
    rows = table[table["enabled"]]
    if upgrade_types is not None:
        rows = rows[rows["upgrade_type"].isin(upgrade_types)]
    for kind, reason in NOT_IMPLEMENTED.items():
        if (rows["upgrade_type"] == kind).any():
            raise NotImplementedError(f"catalogue rows of type '{kind}' are enabled: {reason}")
    return rows


def option_cost(option, quantity):
    """Cost [CAD] of one option: fixed cost + unit cost x quantity (quantity from cost_quantity())."""
    return float(option["fixed_cost_cad"]) + float(option["unit_cost_cad"]) * quantity


def cost_quantity(option, site):
    """How many units of the option's cost basis a site needs: km of line, one unit, kvar, kW or
    the number of customer PV systems."""
    basis = option["cost_basis"]
    if basis == "per_km":
        return site.get("length_km", 0.0)
    if basis == "per_kvar" or basis == "per_kw":
        return float(option["rating"])
    if basis == "per_pv_system":
        return site.get("n_pv_systems", 0)
    return 1.0


# --- Candidate sites (read from the network) --------------------------------------------------------
@dataclass
class Candidate:
    """One decision variable: an upgrade type at one site, with the options that fit it.
    site = element ('line.x', 'transformer.t') or bus, or 'customer_pv' for fleet-wide settings;
    info = what the upgrade needs to know about the site (length, phases, kV, kVA, bus text ...)."""
    upgrade_type: str
    site: str
    options: list                       # catalogue rows (dicts) that fit, in catalogue order
    info: dict = field(default_factory=dict)

    @property
    def label(self):
        return f"{self.upgrade_type}:{self.site}"

    @property
    def n_choices(self):
        """Number of values of this variable, 'no upgrade' included."""
        return len(self.options) + 1


def deepest_path(info):
    """Buses from the source to the bus farthest along the network (by tree distance), in order."""
    deepest = max(info.tree_depth_km, key=info.tree_depth_km.get)
    path = [deepest]
    while path[-1] in info.tree_parent and info.tree_parent[path[-1]][0] is not None:
        path.append(info.tree_parent[path[-1]][0])
    return path[::-1]


def spread(items, k):
    """k items spread evenly along a list (all of them if there are k or fewer)."""
    if len(items) <= k:
        return list(items)
    index = np.unique(np.round(np.linspace(0, len(items) - 1, k)).astype(int))
    return [items[i] for i in index]


def _level_ok(kv_ll, applies_to, mv_threshold_kv):
    if applies_to in ("any", "any_line"):
        return kv_ll > 0
    mv = kv_ll > mv_threshold_kv
    return mv if applies_to in ("mv", "mv_line") else (0 < kv_ll <= mv_threshold_kv)


def candidate_sites(engine, info, table, base_sim=None, upgrade_types=None, max_sites_per_type=5,
                    min_loading_pct=60.0, site_buses=None, n_pv_systems=0, mv_threshold_kv=1.0):
    """Candidates (decision variables) for every enabled upgrade type, found on the loaded network.
    Heuristics keep the search small (the report: heuristics bound the scenarios, metaheuristics
    explore them):
      reconductor / transformer_upsize: assets loaded to at least 'min_loading_pct' % of their
          rating in 'base_sim' (a hosting.simulate result with assets), most loaded first;
          without base_sim every asset of the right kind is a candidate
      transformer_tap: every transformer of the right class (regulators excluded)
      voltage_regulator: 3-phase lines on the path from the source to the farthest bus
      capacitor / utility_pv: 3-phase buses on that path (or 'site_buses' = {type: [bus]} when given)
      inverter_setting / export_limit: one fleet-wide candidate ('customer_pv')
    Each type keeps at most 'max_sites_per_type' sites, spread along the network. An option is kept
    only where it is an upgrade (a conductor with more ampacity, a larger transformer).
    min_loading_pct and max_sites_per_type may also be {upgrade_type: value} (missing types: 60 % / 5)."""
    from . import network as net
    rows = enabled_rows(table, upgrade_types)
    def per_type(setting, kind, default):
        return setting.get(kind, default) if isinstance(setting, dict) else setting
    site_buses = {k: [b.lower() for b in v] for k, v in (site_buses or {}).items()}
    loading = {}
    if base_sim is not None and "asset_pct_max" in base_sim:
        loading = {a.element: float(p) for a, p in zip(base_sim["assets"], base_sim["asset_pct_max"])}
    branch = {b[0]: b for b in info.branches}               # element -> (element, bus_from, bus_to, km, phases)
    path = deepest_path(info)
    on_path = set(path)
    candidates = []
    for kind, group in rows.groupby("upgrade_type", sort=False):
        options = group.to_dict("records")
        found = []
        if kind == "reconductor":
            lines = engine.ActiveCircuit.Lines
            for asset in info.assets:
                if not asset.kind.endswith("_line") or asset.element not in branch:
                    continue
                _, bus_from, _, km, phases = branch[asset.element]
                if loading and loading.get(asset.element, 0.0) < per_type(min_loading_pct, kind, 60.0):
                    continue
                lines.Name = asset.element.split(".", 1)[1]
                if lines.IsSwitch:
                    continue
                engine.ActiveCircuit.SetActiveElement(asset.element)
                if engine.ActiveCircuit.ActiveCktElement.NumConductors != phases:
                    continue                                   # e.g. 4-wire codes with a neutral: not swapped yet
                fits = [o for o in options if _level_ok(info.bus_kv_ll.get(bus_from, 0), o["applies_to"], mv_threshold_kv)
                        and o["rating"] > asset.rating]
                if fits:
                    found.append((loading.get(asset.element, 0.0), Candidate(kind, asset.element, fits, {
                        "length_km": km, "phases": phases, "present_rating_a": asset.rating, "line": asset.element})))
        elif kind in ("transformer_upsize", "transformer_tap"):
            tr = engine.ActiveCircuit.Transformers
            for asset in info.assets:
                if not asset.kind.endswith("transformer") or asset.group == "regulator":
                    continue
                if kind == "transformer_upsize" and loading and loading.get(asset.element, 0.0) < per_type(min_loading_pct, kind, 60.0):
                    continue
                cls = "substation" if asset.kind == "head_transformer" or asset.group == "substation" else "distribution"
                tr.Name = asset.element.split(".", 1)[1]
                kva, windings = tr.kVA, tr.NumWindings
                fits = [o for o in options if o["applies_to"] in (cls, "any_transformer")
                        and (kind == "transformer_tap" or o["rating"] > kva)]
                if fits:
                    found.append((loading.get(asset.element, 0.0), Candidate(kind, asset.element, fits, {
                        "present_kva": kva, "windings": windings, "normhkva_ratio": asset.pct_scale * asset.rating / kva})))
            if kind == "transformer_tap":
                found = [(0.0, c) for _, c in found]          # every transformer, in network order
        elif kind == "voltage_regulator":
            lines = engine.ActiveCircuit.Lines
            for element, (_, bus_from, bus_to, km, phases) in branch.items():
                if not element.startswith("line.") or phases != 3 or bus_to not in on_path or bus_from not in on_path:
                    continue
                lines.Name = element.split(".", 1)[1]
                if lines.IsSwitch:
                    continue
                kv = info.bus_kv_ll.get(bus_to, 0)
                fits = [o for o in options if _level_ok(kv, o["applies_to"], mv_threshold_kv)]
                if fits:
                    found.append((path.index(bus_to), Candidate(kind, element, fits, {
                        "kv_ll": kv, "line": element, "bus2_text": lines.Bus2, "normamps": lines.NormAmps})))
            found = [(0.0, c) for _, c in sorted(found, key=lambda x: x[0])]
        elif kind in ("capacitor", "utility_pv"):
            buses = site_buses.get(kind) or path
            source_buses = {s["bus"].lower() for s in info.sources} | {info.source_bus.lower()}
            for bus in buses:
                if bus in source_buses and kind not in site_buses:
                    continue                                   # a source bus is stiff: nothing built there changes the network
                kv = info.bus_kv_ll.get(bus, 0)
                if len(net.bus_nodes(engine, bus)) < 3:
                    continue
                fits = [o for o in options if _level_ok(kv, o["applies_to"], mv_threshold_kv)]
                if fits:
                    found.append((0.0, Candidate(kind, bus, fits, {"kv_ll": kv, "bus": bus})))
        elif kind in ("inverter_setting", "export_limit"):
            found.append((0.0, Candidate(kind, "customer_pv", options, {"n_pv_systems": n_pv_systems})))
        k = int(per_type(max_sites_per_type, kind, 5))
        if any(score for score, _ in found):
            chosen = [c for _, c in sorted(found, key=lambda x: -x[0])[:k]]
        else:
            chosen = spread([c for _, c in found], k)
        candidates += chosen
    return candidates


def candidates_table(candidates):
    """One row per candidate: label, type, site, number of options, option ids."""
    return pd.DataFrame([{"variable": i, "candidate": c.label, "upgrade_type": c.upgrade_type, "site": c.site,
                          "n_options": len(c.options), "options": " | ".join(o["option_id"] for o in c.options)}
                         for i, c in enumerate(candidates)])


def search_space_size(candidates):
    """Number of different plans the candidates allow (product of their number of choices)."""
    return int(np.prod([c.n_choices for c in candidates], dtype=float)) if candidates else 1
