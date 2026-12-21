"""Turning an upgrade plan into OpenDSS changes.

A plan is one value per candidate (catalogue.Candidate): 0 = no upgrade, k = the k-th option that
fits that site. These bricks only build text commands and scenarios; they do not touch OpenDSS:
    network_commands()  -> commands added when the circuit is built (StudySetup.extra_commands):
                           reconductoring, transformer size and tap, new regulators and capacitors
    plan_scenario()     -> the scenario with the plan's planner-sited PV (as DER at a bus) and
                           fleet-wide inverter setting, plus commands to run after the scenario's
                           DER exist (export limits on customer PV)
    plan_rows()         -> one row per upgrade with its cost, for reports
Element names added by the toolkit start with "upg" so they never clash with network names.
"""
import math
from dataclasses import replace

import numpy as np

from . import catalogue as cat
from .scenario import DER

REGULATOR_BAND_V = 2.0          # regulator bandwidth [V on the 120 V base], OpenDSS / IEEE 123 practice
REGULATOR_XHL_PCT = 0.01        # regulator leakage reactance [%]: a regulator adds almost no impedance
REGULATOR_KVA_MARGIN = 1.0      # regulator kVA = margin x sqrt(3) x kV x line ampacity


def plan_actions(candidates, plan):
    """[(candidate, option row)] of every site the plan upgrades (choice > 0)."""
    if len(plan) != len(candidates):
        raise ValueError(f"plan has {len(plan)} values for {len(candidates)} candidates")
    actions = []
    for candidate, choice in zip(candidates, plan):
        choice = int(choice)
        if choice < 0 or choice >= candidate.n_choices:
            raise ValueError(f"{candidate.label}: choice {choice} outside 0..{candidate.n_choices - 1}")
        if choice:
            actions.append((candidate, candidate.options[choice - 1]))
    return actions


def plan_rows(actions, n_pv_systems=0):
    """One row per upgrade: type, site, option, rating, quantity, cost [CAD], source, assumption."""
    rows = []
    for candidate, option in actions:
        site = dict(candidate.info, n_pv_systems=n_pv_systems or candidate.info.get("n_pv_systems", 0))
        quantity = cat.cost_quantity(option, site)
        rows.append({"upgrade_type": candidate.upgrade_type, "site": candidate.site, "option_id": option["option_id"],
                     "option": option["option_label"], "rating": option["rating"], "cost_basis": option["cost_basis"],
                     "quantity": quantity, "cost_cad": cat.option_cost(option, quantity),
                     "source": option.get("source", ""), "assumption": option.get("assumption", "")})
    return rows


def plan_cost(actions, n_pv_systems=0):
    """Capital cost of a plan [CAD]."""
    return float(sum(r["cost_cad"] for r in plan_rows(actions, n_pv_systems)))


def _name(text):
    return "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in str(text).lower())


def network_commands(actions):
    """OpenDSS commands for the plan's network changes (run after the circuit is compiled and before
    the voltage bases are set, i.e. as StudySetup.extra_commands)."""
    commands, codes, new_buses = [], set(), []
    for candidate, option in actions:
        kind, info = candidate.upgrade_type, candidate.info
        if kind == "reconductor":
            phases = info["phases"]
            code = f"upg_{_name(option['option_id'])}_{phases}ph"
            if code not in codes:
                codes.add(code)
                a = option["rating"]
                commands.append(f"new LineCode.{code} nphases={phases} r1={option['r1_ohm_per_km']:.6g} "
                                f"x1={option['x1_ohm_per_km']:.6g} r0={option['r0_ohm_per_km']:.6g} "
                                f"x0={option['x0_ohm_per_km']:.6g} c1=0 c0=0 units=km normamps={a:.6g} emergamps={1.5 * a:.6g}")
            commands.append(f"edit {candidate.site} linecode={code}")
        elif kind == "transformer_upsize":
            kva = option["rating"]
            sizes = " ".join(f"{kva:.6g}" for _ in range(info["windings"]))
            commands.append(f"edit {candidate.site} kVAs=[{sizes}] normhkVA={kva * info['normhkva_ratio']:.6g} "
                            f"emerghkVA={1.5 * kva:.6g}")
        elif kind == "transformer_tap":
            commands.append(f"edit {candidate.site} wdg=2 tap={option['rating']:.6g}")
        elif kind == "voltage_regulator":
            kv = info["kv_ll"]
            bus_text = info["bus2_text"]
            bus, nodes = bus_text.split(".", 1)[0], bus_text[len(bus_text.split(".", 1)[0]):]
            new_bus = f"{bus}_upgreg"
            name = f"upgreg_{_name(candidate.site.split('.', 1)[1])}"
            kva = REGULATOR_KVA_MARGIN * math.sqrt(3) * kv * info["normamps"]
            pt_ratio = kv * 1000 / math.sqrt(3) / 120
            commands += [f"edit {candidate.site} bus2={new_bus}{nodes}",
                         f"new Transformer.{name} phases=3 windings=2 buses=[{new_bus}{nodes} {bus_text}] conns=[wye wye] "
                         f"kVs=[{kv:.6g} {kv:.6g}] kVAs=[{kva:.6g} {kva:.6g}] XHL={REGULATOR_XHL_PCT} %LoadLoss=0.0001",
                         f"new RegControl.{name} transformer={name} winding=2 vreg={120 * option['rating']:.6g} "
                         f"band={REGULATOR_BAND_V} ptratio={pt_ratio:.6g}"]
            new_buses.append((new_bus, kv))
        elif kind == "capacitor":
            commands.append(f"new Capacitor.upgcap_{_name(candidate.site)} bus1={candidate.site} phases=3 "
                            f"kvar={option['rating']:.6g} kV={info['kv_ll']:.6g}")
    if new_buses:                       # a voltage base for every bus a plan adds (MakeBusList keeps the others)
        commands += ["MakeBusList"] + [f"SetkVBase bus={bus} kVLL={kv:.6g}" for bus, kv in new_buses]
    return commands


def plan_scenario(actions, scenario, inverter_controls=None, pv_profile=None):
    """(scenario with the plan's DER and inverter setting, commands to run after the scenario is in
    the circuit). Planner-sited PV becomes DER at a bus (scenario.DER with 'bus'), following
    'pv_profile' (default: the profile of the scenario's first PV); an inverter_setting option
    applies inverter_controls[parameter] to every PV of the scenario; an export_limit caps every
    customer PV's output at 'rating' % of its Pmpp (OpenDSS %Pmpp), so the energy it holds back is
    counted as curtailment."""
    der = list(scenario.der)
    control = scenario.inverter_control
    post = []
    profile = pv_profile
    if profile is None:
        pv = [d for d in scenario.der if d.kind == "pv"]
        profile = pv[0].profile if pv else None
    for candidate, option in actions:
        kind = candidate.upgrade_type
        if kind == "utility_pv":
            if profile is None:
                raise ValueError("utility_pv needs a PV profile (pv_profile) when the scenario has no PV")
            kw = float(option["rating"])
            der.append(DER("pv", f"upgpv_{_name(candidate.site)}", kw, np.asarray(profile), kw,
                           bus=candidate.site, phases=3, kv=candidate.info["kv_ll"]))
        elif kind == "inverter_setting":
            mode = option["parameter"]
            if not inverter_controls or mode not in inverter_controls:
                raise KeyError(f"inverter_setting '{option['option_id']}' needs inverter_controls['{mode}']")
            control = inverter_controls[mode]
        elif kind == "export_limit":
            post += [f"edit PVSystem.{d.name} %Pmpp={option['rating']:.6g}" for d in scenario.der
                     if d.kind == "pv" and d.bus is None]
    tags = dict(scenario.tags)
    return replace(scenario, der=der, inverter_control=control, tags=tags), post
