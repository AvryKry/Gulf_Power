"""The objective: how a compliant upgrade plan is scored.

Compliance comes first and is not part of the score: a plan that breaks a planning limit (voltage,
line or transformer loading, hosting.compliance) is rejected and never ranked, as in the report and
the presentations. Only compliant plans are scored, in one of two forms chosen in the config file:

  "net_cost" (default, report section 2.2): minimise the net present cost [CAD]
        capital cost, discounted to each upgrade's build year
      + present value of losses x their value per kWh
      - present value of delivered DER energy x its value per kWh (DER add value through the
        energy they deliver and the losses they avoid)
      + curtailment term (off by default: curtailed energy is already missing from the delivered
        energy, so this term counts it a second time; turn it on only as a deliberate extra penalty)
      - salvage value (off by default): what the equipment is still worth at the end of the study
      + risk term (GROUNDWORK, off by default, see below)
    every term can be switched off and has a weight (1 = as costed).
  "budget_energy": maximise the delivered DER energy [kWh per year] with a capital cost within
      the budget; a plan over budget is rejected like a non-compliant plan.

Both forms use the same terms, so one run also gives the trade-off between capital cost and DER
energy (optimize.pareto_front), on which both forms' best plans can be marked.

Energy per year: the evaluated days are hard days (e.g. the highest PV peak), so they are scaled to a
year with factors the script works out from its profile data (year_factors()): DER energy and
curtailment by the year's PV energy / the evaluated days' PV energy, losses by 365 / number of
days. Curtailment then scales like PV energy, which overstates it (curtailment happens mostly on
high-PV days): a conservative estimate for comparing plans, not a forecast.

Years ("future" in the config): the study is split into stages that start at stage_years (e.g. 0,
5, 10, 15 of 20 study years); each stage is simulated with demand grown by load_growth_pct_per_year
(compounded) and the upgrades built by then, and stands for every year until the next stage. A
plan must be compliant in every stage. With choose_build_year, every upgrade also has a build
year (one of the stage years): its cost is discounted to that year and its energy counts from then
on, so a plan can wait until growth makes an upgrade necessary. Without load growth and build
year there is one stage (year 0), as before.

The config file is JSON (edited by hand or with the Dash UI, configui.py); DEFAULT_CONFIG shows
every key.

GROUNDWORK - risk term: placeholder for siting risk (outage-prone areas, single-feeder islands,
critical facilities), discussed with the community groups and Siemens (Oct 2026). It adds
value_per_risk_point_cad x (sum of the risk weights of the buses where the plan builds something),
with weights from a CSV file (bus, risk_weight). It may be removed or replaced when the team
settles how risk is quantified (e.g. reliability indices such as SAIDI / SAIFI, or islanding with
disconnect switches and local DER + BESS); nothing else depends on it.
"""
import copy
import json
from pathlib import Path

import pandas as pd

SCORE_PARTS = ("capital_cost_part_cad", "losses_pv_cad", "curtailment_pv_cad", "der_energy_pv_cad", "salvage_cad", "risk_cad")
FORMS = {"net_cost": "Net present cost (minimise)", "budget_energy": "DER energy within a budget (maximise)"}
TERMS = ("capital_cost", "losses", "curtailment", "der_energy", "risk")
DEFAULT_CONFIG = {
    "objective_form": "net_cost",
    "terms": {
        "capital_cost": {"enabled": True, "weight": 1.0},
        "losses": {"enabled": True, "weight": 1.0, "value_cad_per_kwh": 0.10},
        "curtailment": {"enabled": False, "weight": 1.0, "value_cad_per_kwh": 0.10},
        "der_energy": {"enabled": True, "weight": 1.0, "value_cad_per_kwh": 0.10},
        "risk": {"enabled": False, "weight": 1.0, "value_cad_per_risk_point": 0.0, "bus_risk_file": ""},
    },
    "economics": {"study_years": 20, "discount_rate_pct": 5.0, "salvage_value": False},
    "budget_cad": 250000.0,
    "limits": {"voltage_pu": [0.94, 1.06], "voltage_average_minutes": 10, "line_loading_max_pct": 80.0,
               "transformer_loading_max_pct": 100.0},
    "future": {"load_growth_pct_per_year": 2.0, "stage_years": [0, 5, 10, 15], "choose_build_year": True},
    "notes": {
        "value_cad_per_kwh": "Placeholder 0.10 CAD/kWh: BC Hydro pays community generators 10 cents/kWh for "
                             "energy returned to the grid (rate design changes effective July 1, 2026). "
                             "Losses are valued at the same price (assumption). For comparison: BC Hydro "
                             "residential energy charge 10.97 (Step 1) / 14.08 (Step 2) c/kWh, flat rate 12.63 c/kWh.",
        "curtailment": "Off by default: curtailed energy is already missing from delivered DER energy; "
                       "turning this on counts it twice (a deliberate extra penalty only).",
        "discount_rate_pct": "Assumption: 5 % real discount rate, 20 study years.",
        "salvage_value": "Off by default. On: equipment still in service at the end of the study is credited "
                         "with its remaining value (straight line over the catalogue's life_years), discounted.",
        "future": "Assumption: 2 %/year load growth on every customer, compounded; stages at years 0, 5, 10, 15, "
                  "each standing for the years until the next stage.",
        "limits": "Report section 4.1: 0.94-1.06 pu on 10-minute averages, lines below 80 % of ampacity, "
                  "transformers below nameplate.",
    },
}


# --- The config file ------------------------------------------------------------------------------
def default_config():
    return copy.deepcopy(DEFAULT_CONFIG)


def merged(config):
    """'config' with every missing key taken from DEFAULT_CONFIG (so older files still work)."""
    out = default_config()
    for key, value in (config or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            for sub, sub_value in value.items():
                if isinstance(sub_value, dict) and isinstance(out[key].get(sub), dict):
                    out[key][sub].update(sub_value)
                else:
                    out[key][sub] = sub_value
        else:
            out[key] = value
    return out


def validate_config(config):
    """List of problems (empty = the config can be used): unknown form, negative or missing
    numbers, limits in the wrong order, no enabled term for the chosen form."""
    problems = []
    c = merged(config)
    if c["objective_form"] not in FORMS:
        problems.append(f"objective_form must be one of {list(FORMS)}")
    for name in TERMS:
        term = c["terms"].get(name, {})
        for key, value in term.items():
            if key in ("enabled", "bus_risk_file"):
                continue
            if value is None or not isinstance(value, (int, float)) or value < 0:
                problems.append(f"terms.{name}.{key} must be a number of 0 or more")
    years, rate = c["economics"]["study_years"], c["economics"]["discount_rate_pct"]
    if not isinstance(years, (int, float)) or years < 1:
        problems.append("economics.study_years must be 1 or more")
    if not isinstance(rate, (int, float)) or rate < 0:
        problems.append("economics.discount_rate_pct must be 0 or more")
    if not isinstance(c["economics"].get("salvage_value"), bool):
        problems.append("economics.salvage_value must be true or false")
    f = c["future"]
    growth = f.get("load_growth_pct_per_year")
    if growth is not None and (not isinstance(growth, (int, float)) or growth < 0):
        problems.append("future.load_growth_pct_per_year must be 0 or more (or null for none)")
    stages = f.get("stage_years")
    if (not isinstance(stages, list) or not stages or stages[0] != 0
            or any(not isinstance(y, int) or isinstance(y, bool) for y in stages)
            or any(b <= a for a, b in zip(stages, stages[1:]))
            or (isinstance(years, (int, float)) and stages[-1] >= years)):
        problems.append("future.stage_years must be whole years from 0, increasing, below study_years (e.g. [0, 5, 10, 15])")
    if not isinstance(f.get("choose_build_year"), bool):
        problems.append("future.choose_build_year must be true or false")
    low, high = c["limits"]["voltage_pu"]
    if not (0 < low < 1 < high < 2):
        problems.append("limits.voltage_pu must be [low, high] with low < 1 < high")
    for key in ("line_loading_max_pct", "transformer_loading_max_pct", "voltage_average_minutes"):
        if not isinstance(c["limits"][key], (int, float)) or c["limits"][key] <= 0:
            problems.append(f"limits.{key} must be above 0")
    if c["objective_form"] == "budget_energy":
        if not isinstance(c["budget_cad"], (int, float)) or c["budget_cad"] < 0:
            problems.append("budget_cad must be 0 or more for the budget_energy form")
        if not c["terms"]["der_energy"]["enabled"]:
            problems.append("the budget_energy form needs the der_energy term enabled")
    elif not any(c["terms"][t]["enabled"] for t in TERMS):
        problems.append("enable at least one term for the net_cost form")
    risk = c["terms"]["risk"]
    if risk["enabled"] and risk["bus_risk_file"] and not Path(risk["bus_risk_file"]).exists():
        problems.append(f"terms.risk.bus_risk_file not found: {risk['bus_risk_file']}")
    return problems


def load_config(path):
    """Read a JSON config (missing keys filled from DEFAULT_CONFIG); stops with the problems if it
    cannot be used."""
    with open(path, encoding="utf-8") as f:
        config = merged(json.load(f))
    problems = validate_config(config)
    if problems:
        raise ValueError(f"objective config {Path(path).name}:\n  " + "\n  ".join(problems))
    return config


def save_config(config, path):
    """Write a config to JSON (only after validate_config finds no problem)."""
    problems = validate_config(config)
    if problems:
        raise ValueError("config not saved:\n  " + "\n  ".join(problems))
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(merged(config), f, indent=2)


# --- Scoring (no OpenDSS needed) --------------------------------------------------------------------
def present_value_factor(study_years, discount_rate_pct):
    """Present value of 1 CAD per year for 'study_years' years (uniform series)."""
    r = discount_rate_pct / 100
    return float(study_years) if r == 0 else (1 - (1 + r) ** -study_years) / r


def stage_years(config):
    """Years at which the study is simulated: [0] without load growth and build year, otherwise
    future.stage_years."""
    f = merged(config)["future"]
    return [0] if not (f["load_growth_pct_per_year"] or f["choose_build_year"]) else [int(y) for y in f["stage_years"]]


def build_years(config):
    """Years an upgrade may be built in: the stage years with choose_build_year, otherwise [0]."""
    return stage_years(config) if merged(config)["future"]["choose_build_year"] else [0]


def growth_factor(year, config):
    """Demand multiplier in 'year': (1 + load growth) ** year (1 without load growth)."""
    g = merged(config)["future"]["load_growth_pct_per_year"] or 0.0
    return (1 + g / 100) ** year


def stage_spans(config):
    """[(first year, end year)] each stage stands for; the last runs to study_years."""
    years = stage_years(config)
    end = merged(config)["economics"]["study_years"]
    return list(zip(years, years[1:] + [end]))


def discount(year, discount_rate_pct):
    """Present value of 1 CAD paid at the start of 'year' (year 0 = today)."""
    return (1 + discount_rate_pct / 100) ** -year


def bus_risk_weights(path):
    """{bus: risk weight} from a CSV with columns bus, risk_weight (GROUNDWORK, see module docstring)."""
    if not path:
        return {}
    table = pd.read_csv(path)
    return {str(b).lower(): float(w) for b, w in zip(table["bus"], table["risk_weight"])}


def risk_points(sites, weights):
    """Sum of the risk weights of the buses (or elements' first bus) where a plan builds (GROUNDWORK)."""
    return float(sum(weights.get(str(s).lower().split(".")[-1], 0.0) for s in sites))


def year_factors(n_days, pv_profiles_pu=None, evaluated_pv_pu=None):
    """Factors that turn the energy of the evaluated days into energy per year: {"losses": 365 /
    n_days, "der": the year's PV energy / the evaluated days' PV energy}. pv_profiles_pu = the
    year's PV profiles (days, steps); evaluated_pv_pu = the PV profile(s) of the evaluated days,
    concatenated. Without PV data both factors are 365 / n_days."""
    per_day = 365.0 / n_days
    factors = {"losses": per_day, "der": per_day}
    if pv_profiles_pu is not None and evaluated_pv_pu is not None:
        evaluated = float(sum(float(sum(p)) for p in evaluated_pv_pu))
        if evaluated > 0:
            year = float(pv_profiles_pu.sum()) * 365.0 / pv_profiles_pu.shape[0]
            factors["der"] = year / evaluated
    return factors


def staged_terms(capital_items, stage_energy, factors, config, sites=(), risk_weights=None):
    """Like yearly_terms, for a study in stages (stage_years): capital_items = [(cost CAD, build
    year, life years or NaN)]; stage_energy = one hosting.energy_summary (summed over scenarios) per
    stage. Returns the flat terms (capital cost undiscounted; energies averaged over the study
    years, so they read as kWh per year) plus "capital_items" and "stages" ([kWh per year of each
    stage]) that score() discounts year by year."""
    spans = stage_spans(config)
    n_years = spans[-1][1]
    stages = []
    for (a, b), energy in zip(spans, stage_energy):
        stages.append({"first_year": a, "end_year": b,
                       "losses_kwh_per_year": energy["losses_kwh"] * factors["losses"],
                       "curtailment_kwh_per_year": energy["der_curtailed_kwh"] * factors["der"],
                       "der_energy_kwh_per_year": energy["der_delivered_kwh"] * factors["der"]})
    average = {k: sum(s[k] * (s["end_year"] - s["first_year"]) for s in stages) / n_years
               for k in ("losses_kwh_per_year", "curtailment_kwh_per_year", "der_energy_kwh_per_year")}
    return {"capital_cost_cad": float(sum(c for c, _, _ in capital_items)), **average,
            "risk_points": risk_points(sites, risk_weights or {}),
            "capital_items": [tuple(item) for item in capital_items], "stages": stages}


def yearly_terms(capital_cost_cad, energy, factors, sites=(), risk_weights=None):
    """The quantities a plan is scored on: capital cost [CAD], and losses / curtailment / delivered
    DER energy [kWh per year] from 'energy' (hosting.energy_summary summed over the evaluated
    scenarios) times 'factors' (year_factors()), plus the plan's risk points (GROUNDWORK)."""
    return {"capital_cost_cad": float(capital_cost_cad),
            "losses_kwh_per_year": energy["losses_kwh"] * factors["losses"],
            "curtailment_kwh_per_year": energy["der_curtailed_kwh"] * factors["der"],
            "der_energy_kwh_per_year": energy["der_delivered_kwh"] * factors["der"],
            "risk_points": risk_points(sites, risk_weights or {})}


def score(terms, config):
    """Score of a compliant plan (lower is better in both forms) and its parts.
    Returns {"score", "form", "within_budget", "net_present_cost_cad", and the value [CAD] of each
    enabled term (SCORE_PARTS; capital cost x weight, present values of the energy terms)}."""
    c = merged(config)
    t = c["terms"]
    years, rate = c["economics"]["study_years"], c["economics"]["discount_rate_pct"]
    pvf = present_value_factor(years, rate)
    # stages: [(present value of 1 CAD per year over the stage, kWh per year)]; one stage = the whole study
    stages = terms.get("stages") or [{"first_year": 0, "end_year": years, **{k: terms[k] for k in (
        "losses_kwh_per_year", "curtailment_kwh_per_year", "der_energy_kwh_per_year")}}]
    weight = [present_value_factor(s["end_year"], rate) - present_value_factor(s["first_year"], rate) for s in stages]
    capital_items = terms.get("capital_items") or [(terms["capital_cost_cad"], 0, float("nan"))]

    def energy_value(key, term):
        return t[term]["weight"] * t[term]["value_cad_per_kwh"] * sum(w * s[key] for w, s in zip(weight, stages))

    parts = {}
    if t["capital_cost"]["enabled"]:
        parts["capital_cost_part_cad"] = t["capital_cost"]["weight"] * sum(cost * discount(y, rate) for cost, y, _ in capital_items)
    if t["losses"]["enabled"]:
        parts["losses_pv_cad"] = energy_value("losses_kwh_per_year", "losses")
    if t["curtailment"]["enabled"]:
        parts["curtailment_pv_cad"] = energy_value("curtailment_kwh_per_year", "curtailment")
    if t["der_energy"]["enabled"]:
        parts["der_energy_pv_cad"] = -energy_value("der_energy_kwh_per_year", "der_energy")
    if c["economics"]["salvage_value"] and t["capital_cost"]["enabled"]:
        parts["salvage_cad"] = -t["capital_cost"]["weight"] * sum(salvage(cost, y, life, years) for cost, y, life in capital_items) * discount(years, rate)
    if t["risk"]["enabled"]:
        parts["risk_cad"] = t["risk"]["weight"] * terms["risk_points"] * t["risk"]["value_cad_per_risk_point"]
    net = float(sum(parts.values()))
    within = terms["capital_cost_cad"] <= c["budget_cad"]
    if c["objective_form"] == "net_cost":
        value = net
    else:
        value = -terms["der_energy_kwh_per_year"] if within else float("inf")
    return {"score": value, "form": c["objective_form"], "within_budget": bool(within), "net_present_cost_cad": net,
            **{k: parts.get(k, 0.0) for k in SCORE_PARTS}}


def salvage(cost_cad, build_year, life_years, study_years):
    """Value left at the end of the study [CAD, not discounted]: straight line over the life;
    0 without a life (a setting change) or when the life ends before the study does."""
    if not life_years or life_years != life_years:              # None or NaN
        return 0.0
    left = build_year + life_years - study_years
    return cost_cad * min(max(left, 0.0), life_years) / life_years


def cash_flow(terms, config):
    """Year-by-year view of a plan's score (net_cost terms): capital, losses, curtailment, DER
    energy value and salvage per year [CAD], the discount factor and the present value. The sum
    of the present values equals score()'s net present cost."""
    c = merged(config)
    t = c["terms"]
    years, rate = c["economics"]["study_years"], c["economics"]["discount_rate_pct"]
    stages = terms.get("stages") or [{"first_year": 0, "end_year": years, **{k: terms[k] for k in (
        "losses_kwh_per_year", "curtailment_kwh_per_year", "der_energy_kwh_per_year")}}]
    items = terms.get("capital_items") or [(terms["capital_cost_cad"], 0, float("nan"))]
    rows = []
    for year in range(int(years) + 1):
        row = {"year": year, "capital_cad": 0.0, "losses_cad": 0.0, "curtailment_cad": 0.0, "der_energy_value_cad": 0.0,
               "salvage_cad": 0.0}
        if t["capital_cost"]["enabled"]:
            row["capital_cad"] = t["capital_cost"]["weight"] * sum(cost for cost, y, _ in items if y == year)
        stage = next((s for s in stages if s["first_year"] <= year - 1 < s["end_year"]), None)
        if stage is not None:                       # energy of year 'year - 1', counted at its end
            for key, term, sign, col in (("losses_kwh_per_year", "losses", 1, "losses_cad"),
                                         ("curtailment_kwh_per_year", "curtailment", 1, "curtailment_cad"),
                                         ("der_energy_kwh_per_year", "der_energy", -1, "der_energy_value_cad")):
                if t[term]["enabled"]:
                    row[col] = sign * t[term]["weight"] * t[term]["value_cad_per_kwh"] * stage[key]
        if year == years and c["economics"]["salvage_value"] and t["capital_cost"]["enabled"]:
            row["salvage_cad"] = -t["capital_cost"]["weight"] * sum(salvage(cost, y, life, years) for cost, y, life in items)
        row["net_cad"] = sum(row[k] for k in ("capital_cad", "losses_cad", "curtailment_cad", "der_energy_value_cad", "salvage_cad"))
        row["discount_factor"] = discount(year, rate)
        row["present_value_cad"] = row["net_cad"] * row["discount_factor"]
        rows.append(row)
    return pd.DataFrame(rows)


def budget_violation(terms, config):
    """How far a plan is over budget [as a fraction of the budget] for the budget_energy form; 0
    otherwise. Used with the compliance violation so an optimizer is steered back within budget."""
    c = merged(config)
    if c["objective_form"] != "budget_energy":
        return 0.0
    over = terms["capital_cost_cad"] - c["budget_cad"]
    return max(0.0, over) / max(c["budget_cad"], 1.0)
