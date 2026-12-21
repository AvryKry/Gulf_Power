"""Searching for the best upgrade plan.

The toolkit owns the loop: PlanEvaluator scores one plan (a tuple with one choice per candidate,
see catalogue.py), and run() asks an optimization method for plans to try. Only this module
imports an optimization library, so the library can be swapped without touching scripts.

Methods (run(..., method=...)):
    "exhaustive"  every plan (only for small catalogues; also the reference for verification:
                  an optimizer should find the plan exhaustive search finds)
    "random"      plans drawn at random (a baseline any method should beat)
    "ga"          pymoo MixedVariableGA, one objective (the config's form), constraint = compliance
    "nsga2"       pymoo MixedVariableGA with NSGA-II survival, two objectives (capital cost, DER
                  energy), constraint = compliance; gives the cost - energy trade-off directly
    "tpe"         Optuna TPE sampler with constraints (optional: pip install optuna)
pymoo (Apache 2.0) is the selected library (see the optimizer decision document); Optuna (MIT) is
kept as an optional second method. Both rank a compliant plan ahead of any non-compliant one; the
graded 'violation' (hosting.compliance) only steers the search back towards compliance.

Evaluating a plan: the circuit is rebuilt with the plan's network changes (upgrades.network_commands),
every scenario is run (scenario.py; one scenario per evaluated day now, more when Monte Carlo
draws are added), and the plan passes only if every scenario is compliant.

Years (objective config "future"): every scenario is run once per stage year with demand grown to
that year and only the upgrades built by then. With choose_build_year, each candidate's value
also picks the build year: 0 = no upgrade, 1 + option x n_build_years + year index (decode() /
plan_builds()), so the search space grows with the number of stage years. A stage whose built
upgrades were already simulated is taken from the cache (e.g. year 0 of every plan that builds
nothing until year 5). With 'screen_steps'
(e.g. the peak-PV and peak-load steps) each scenario is first solved at those steps only, and a plan
that fails there is rejected without the full run. Results are cached, so a plan tried twice costs
nothing the second time.
"""
import itertools
import math
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from . import catalogue as cat, hosting, objective as obj, results as res, scenario as sc, upgrades as upg

METHODS = ("exhaustive", "random", "ga", "nsga2", "tpe")
MAX_EXHAUSTIVE_PLANS = 20000      # protection: exhaustive search refuses larger search spaces
STALE_GENERATIONS = 10            # ga / nsga2 stop when this many generations in a row bring no new plan


METHOD_PACKAGES = {"ga": ("pymoo", "pymoo==0.6.2"), "nsga2": ("pymoo", "pymoo==0.6.2"), "tpe": ("optuna", "optuna")}


def choice_sizes(candidates, config):
    """Number of values of each decision variable: 1 (no upgrade) + options x build years."""
    n_build = len(obj.build_years(config))
    return [1 + len(c.options) * n_build for c in candidates]


def search_space_size(candidates, config):
    """Number of different plans (with build years)."""
    return int(np.prod([float(n) for n in choice_sizes(candidates, config)])) if candidates else 1


def check_method(method):
    """Stop before any work if 'method' is unknown or its package is not installed (the error
    gives the pip command). exhaustive and random need no extra package."""
    if method not in METHODS:
        raise ValueError(f"method must be one of {METHODS}, not {method!r}")
    if method in METHOD_PACKAGES:
        module, pip_name = METHOD_PACKAGES[method]
        import importlib.util
        if importlib.util.find_spec(module) is None:
            raise ModuleNotFoundError(f"method '{method}' needs {module}: run  pip install {pip_name}  "
                                      f"(or pip install -e \".[optimize]\" from the repo root), or use METHOD = \"exhaustive\" / \"random\"")


# --- One plan --------------------------------------------------------------------------------------
class PlanEvaluator:
    """Scores upgrade plans on one network.
    setup: hosting.StudySetup of the network as it is; info: topology.read_network() of it;
    candidates: catalogue.candidate_sites(); scenarios: list of scenario.Scenario (all must pass);
    config: objective config (objective.load_config); inverter_controls: {"volt_var": ..., "volt_watt":
    ...} for inverter_setting options; screen_steps: step numbers solved first as a quick screen
    (None = no screen); log_file: CSV that gets one row per new evaluation; risk_weights: {bus:
    weight} for the risk term (GROUNDWORK); year_factors: objective.year_factors() (default 365 /
    number of days for every energy); n_pv_systems: customer PV systems (cost of per_pv_system
    options; default: the most in any scenario); pv_profiles_pu: the year's PV profiles (days, steps),
    so planner-sited PV has a profile in a scenario without customer PV. screen_steps=True: the
    critical steps (scenario.critical_steps) of each stage's own scenario.
    The config's "future" settings give the stage years, load growth and build years
    (objective.stage_years / build_years)."""

    def __init__(self, engine, setup, info, candidates, scenarios, config, inverter_controls=None, screen_steps=None,
                 log_file=None, risk_weights=None, n_pv_systems=None, year_factors=None, pv_profiles_pu=None):
        self.engine, self.setup, self.info = engine, setup, info
        self.candidates, self.scenarios = list(candidates), list(scenarios)
        self.config = obj.merged(config)
        self.inverter_controls = inverter_controls or {}
        self.screen_steps = list(screen_steps) if screen_steps and screen_steps is not True else None
        self.log_file = log_file
        self.risk_weights = risk_weights or {}
        self.n_days = sum(s.window.n_steps * s.window.step_minutes for s in self.scenarios) / (24 * 60)
        self.year_factors = year_factors or obj.year_factors(self.n_days)
        self.n_pv_systems = n_pv_systems if n_pv_systems is not None else max(
            (sum(1 for d in s.der if d.kind == "pv" and d.bus is None) for s in self.scenarios), default=0)
        self.pv_profiles_pu = pv_profiles_pu
        self.stage_years = obj.stage_years(self.config)
        self.build_years = obj.build_years(self.config)
        self.sizes = choice_sizes(self.candidates, self.config)
        self.stage_scenarios = [[sc.grow_demand(s, obj.growth_factor(y, self.config), y) for s in self.scenarios]
                                for y in self.stage_years]
        self.auto_screen = screen_steps is True
        if self.auto_screen:
            self.screen_steps = None
        self.stage_cache = {}
        self.cache, self.history = {}, []
        self.started = time.perf_counter()
        limits = self.config["limits"]
        self.limits = dict(voltage_limits=tuple(limits["voltage_pu"]), voltage_average_minutes=limits["voltage_average_minutes"],
                           line_limit_pct=limits["line_loading_max_pct"], transformer_limit_pct=limits["transformer_loading_max_pct"])

    @property
    def n_evaluations(self):
        return len(self.history)

    @property
    def search_space_size(self):
        return search_space_size(self.candidates, self.config)

    def decode(self, plan):
        """[(candidate, option row, build year)] of every upgrade a plan builds."""
        if len(plan) != len(self.candidates):
            raise ValueError(f"plan has {len(plan)} values for {len(self.candidates)} candidates")
        out, nb = [], len(self.build_years)
        for c, choice, size in zip(self.candidates, plan, self.sizes):
            choice = int(choice)
            if not 0 <= choice < size:
                raise ValueError(f"{c.label}: choice {choice} outside 0..{size - 1}")
            if choice:
                k, y = divmod(choice - 1, nb)
                out.append((c, c.options[k], self.build_years[y]))
        return out

    def actions(self, plan, year=None):
        """[(candidate, option)] built by 'year' (None = every upgrade of the plan)."""
        return [(c, o) for c, o, y in self.decode(plan) if year is None or y <= year]

    def plan_builds(self, plan):
        """One row per upgrade (upgrades.plan_rows) with its build year and discounted cost."""
        rate = self.config["economics"]["discount_rate_pct"]
        rows = []
        for (c, o, y), row in zip(self.decode(plan), upg.plan_rows([(c, o) for c, o, _ in self.decode(plan)], self.n_pv_systems)):
            rows.append({**row, "build_year": y, "life_years": o.get("life_years"),
                         "cost_discounted_cad": row["cost_cad"] * obj.discount(y, rate)})
        return rows

    def plan_label(self, plan):
        timed = len(self.build_years) > 1
        return " + ".join(f"{o['option_id']}@{c.site}" + (f" (year {y})" if timed else "")
                          for c, o, y in self.decode(plan)) or "no upgrade"

    def _assets(self, actions):
        """The network's assets with the ratings a plan gives them (a larger transformer, a new conductor)."""
        new = {}
        for c, o in actions:
            if c.upgrade_type == "transformer_upsize":
                new[c.site] = dict(rating=float(o["rating"]), pct_scale=float(c.info["normhkva_ratio"]))
            elif c.upgrade_type == "reconductor":
                new[c.site] = dict(rating=float(o["rating"]), pct_scale=1.0)
        return [replace(a, **new[a.element]) if a.element in new else a for a in self.info.assets]

    def simulate(self, plan, scenario, steps=None, year=None):
        """Run one scenario with a plan (only the upgrades built by 'year'; None = all of them);
        returns the hosting.simulate result. The scenario is used as given (grow its demand first
        for a later year: scenario.grow_demand)."""
        actions = self.actions(plan, year)
        return self._simulate_actions(actions, scenario, steps)

    def _simulate_actions(self, actions, scenario, steps=None):
        setup = replace(self.setup, extra_commands=tuple(self.setup.extra_commands or ()) + tuple(upg.network_commands(actions)))
        profile = None
        if self.pv_profiles_pu is not None and not any(d.kind == "pv" for d in scenario.der):
            from . import timeseries as ts
            profile = ts.profiles_in_window(self.pv_profiles_pu, scenario.window)
        plan_scenario, after = upg.plan_scenario(actions, scenario, self.inverter_controls, profile)
        return hosting.simulate(self.engine, setup, plan_scenario, assets=self._assets(actions), steps=steps,
                                after_commands=after)

    def evaluate(self, plan):
        """Result dict of one plan (cached): compliant, violation, stage reached, worst compliance
        counts, energy and cost terms, score (objective.score, compliant plans only)."""
        plan = tuple(int(v) for v in plan)
        if plan in self.cache:
            return self.cache[plan]
        t0 = time.perf_counter()
        builds = self.decode(plan)
        actions = [(c, o) for c, o, _ in builds]
        rows = upg.plan_rows(actions, self.n_pv_systems)
        capital_items = [(r["cost_cad"], y, o.get("life_years")) for (c, o, y), r in zip(builds, rows)]
        built = [[(c, o) for c, o, y in builds if y <= year] for year in self.stage_years]
        n = len(self.stage_years)                                   # last stage (most demand), then year 0
        order = list(dict.fromkeys([n - 1, 0] + list(range(1, n - 1))))  # (least demand, most PV rise), then the rest
        checks, stage, failed_years, stage_energy = [], "full", [], [None] * len(self.stage_years)
        if self.screen_steps or self.auto_screen:
            for k in order:
                checks = self._stage(built[k], k, screen=True)[0]
                if not all(c["compliant"] for c in checks):
                    stage, failed_years = "screen", [self.stage_years[k]]
                    break
        if stage == "full":
            checks = []
            for k in order:
                stage_checks, stage_energy[k] = self._stage(built[k], k)
                checks += stage_checks
                if not all(c["compliant"] for c in stage_checks):
                    failed_years.append(self.stage_years[k])
                    break                                   # rejected: the other stages cannot change that
        zero = {"der_available_kwh": 0.0, "der_delivered_kwh": 0.0, "der_curtailed_kwh": 0.0, "losses_kwh": 0.0}
        stage_energy = [e or zero for e in stage_energy]
        compliant = all(c["compliant"] for c in checks)
        worst = {k: max(c[k] for c in checks) for k in ("n_noncompliant_customers", "n_overvoltage_customers",
                                                        "n_undervoltage_customers", "n_overloaded_lines",
                                                        "n_overloaded_transformers", "v_max_pu", "max_line_loading_pct",
                                                        "max_transformer_loading_pct")}
        worst["v_min_pu"] = min(c["v_min_pu"] for c in checks)
        terms = obj.staged_terms(capital_items, stage_energy, self.year_factors, self.config, [c.site for c, _ in actions],
                                 self.risk_weights)
        flat = {k: v for k, v in terms.items() if k not in ("capital_items", "stages")}
        result = {"evaluation": len(self.history), "plan": plan, "label": self.plan_label(plan), "stage": stage,
                  "failed_years": " ".join(str(y) for y in sorted(failed_years)),
                  "compliant": compliant, "violation": sum(c["violation"] for c in checks), **worst, **flat, "terms": terms,
                  "budget_violation": obj.budget_violation(terms, self.config),
                  "seconds": time.perf_counter() - t0}
        if compliant:
            result.update(obj.score(terms, self.config))
        else:
            result.update({"score": math.inf, "form": self.config["objective_form"], "within_budget": None,
                           "net_present_cost_cad": math.nan, **{k: math.nan for k in obj.SCORE_PARTS}})
        self.cache[plan] = result
        self.history.append(result)
        if self.log_file:
            res.append_row(self.log_file, log_row(result, self.candidates))
        return result

    def _stage(self, built, k, screen=False):
        """(compliance checks, energy summed over the scenarios) of stage k with the upgrades
        'built'; cached per stage and set of built upgrades, so plans that differ only later share it."""
        key = (k, screen, tuple(sorted((self.candidates.index(c), o["option_id"]) for c, o in built)))
        if key in self.stage_cache:
            return self.stage_cache[key]
        checks = []
        energy = {"der_available_kwh": 0.0, "der_delivered_kwh": 0.0, "der_curtailed_kwh": 0.0, "losses_kwh": 0.0}
        for s in self.stage_scenarios[k]:
            steps = None
            if screen:
                steps = sorted(sc.critical_steps(s)) if self.auto_screen else self.screen_steps
            sim = self._simulate_actions(built, s, steps)
            checks.append(hosting.compliance(sim, **self.limits))
            if not screen:
                for name, v in hosting.energy_summary(sim).items():
                    energy[name] += v
        self.stage_cache[key] = (checks, energy)
        return checks, energy

    def check(self, plan, scenarios):
        """Compliance (hosting.compliance) of a plan in other scenarios, full time series, not
        cached or logged: e.g. a penetration sweep. Every upgrade of the plan is built and the
        scenarios are used as given (no load growth)."""
        return [hosting.compliance(self.simulate(plan, s), **self.limits) for s in scenarios]

    def check_stages(self, plan, scenarios):
        """{stage year: compliance checks} of a plan in other scenarios (e.g. a week), each stage
        with its grown demand and the upgrades built by then; not cached or logged."""
        out = {}
        for year in self.stage_years:
            grown = [sc.grow_demand(s, obj.growth_factor(year, self.config), year) for s in scenarios]
            out[year] = [hosting.compliance(self.simulate(plan, s, year=year), **self.limits) for s in grown]
        return out

    def feasibility(self, result):
        """Constraint value for an optimizer (<= 0 = acceptable): 0 for a compliant plan within
        budget; otherwise the compliance violation plus 10 x the budget excess (budget_energy form)."""
        if result["compliant"] and result["budget_violation"] == 0:
            return 0.0
        return result["violation"] + 10 * result["budget_violation"]


def log_row(result, candidates):
    """Flat row of a result for eval_log.csv (the plan as one column per candidate)."""
    row = {k: v for k, v in result.items() if k not in ("plan", "terms")}
    row.update({f"x{i}": v for i, v in enumerate(result["plan"])})
    return row


POLISH_SHARE = 0.2                # share of the budget kept for polish() after ga / tpe


def polish(evaluator, budget, report=None):
    """Improve the best compliant plan one change at a time (greedy local search) until no change
    helps or 'budget' evaluations are used: drop one upgrade, or move it to another build year.
    A population method rarely tries "no upgrade" at every site but one, so this finds plans such
    as "the cheapest single upgrade" that the search came close to. Returns the best result."""
    best = best_result(evaluator.history)
    nb = len(evaluator.build_years)
    improved = best is not None
    while improved and evaluator.n_evaluations < budget:
        improved = False
        plan = list(best["plan"])
        moves = []
        for i, v in enumerate(plan):
            if v:
                moves.append((i, 0))                                  # drop this upgrade
                k = (v - 1) // nb
                moves += [(i, 1 + k * nb + y) for y in range(nb) if 1 + k * nb + y != v]   # other build year
        for i, v in moves:
            if evaluator.n_evaluations >= budget:
                break
            trial = plan.copy()
            trial[i] = v
            r = evaluator.evaluate(tuple(trial))
            if report:
                report()
            if r["compliant"] and r["score"] < best["score"] - 1e-9:
                best, improved = r, True
                break
    return best


# --- Methods ---------------------------------------------------------------------------------------
def _quiet_pymoo():
    try:
        from pymoo.config import Config
        Config.warnings["not_compiled"] = False
    except Exception:
        pass


def run(evaluator, method="ga", budget=200, seed=1, population_size=20, progress_every=None):
    """Search for good plans with 'method' (METHODS) using at most 'budget' new evaluations.
    'seed' fixes the method's random choices (same seed = same search). ga / nsga2 count the plans
    they propose, repeats included, against the budget, so they may evaluate fewer new plans (a
    repeat is answered from the cache), and stop early once STALE_GENERATIONS generations in a row
    bring nothing new. ga and tpe keep POLISH_SHARE of the budget (and whatever they did not
    use) for polish(), a greedy clean-up of the best plan. Returns the evaluator's
    history (one result per evaluated plan, in order). The plan with no upgrade is always
    evaluated first, so every run reports the network as it is."""
    check_method(method)
    sizes = list(evaluator.sizes)
    evaluator.evaluate(tuple(0 for _ in sizes))
    report = _progress(evaluator, budget, progress_every)
    if not sizes:
        return evaluator.history
    total = evaluator.search_space_size
    if method != "exhaustive" and total <= budget:
        print(f"NOTE: only {total} plans are possible (budget {budget}): every plan is evaluated instead of '{method}'")
        method = "exhaustive"
    if method == "exhaustive":
        if total > MAX_EXHAUSTIVE_PLANS:
            raise ValueError(f"exhaustive search would evaluate {total} plans (limit {MAX_EXHAUSTIVE_PLANS}); "
                             "use 'ga' or fewer candidates")
        for plan in itertools.product(*[range(n) for n in sizes]):
            evaluator.evaluate(plan)
            report()
    elif method == "random":
        rng = np.random.default_rng(seed)
        tries = 0
        while evaluator.n_evaluations < min(budget, total) and tries < 50 * budget:
            evaluator.evaluate(tuple(int(rng.integers(n)) for n in sizes))
            tries += 1
            report()
    elif method in ("ga", "nsga2"):
        _run_pymoo(evaluator, sizes, method, int(budget * (1 - POLISH_SHARE)), seed, population_size, report)
    elif method == "tpe":
        _run_optuna(evaluator, sizes, int(budget * (1 - POLISH_SHARE)), seed, report)
    if method in ("ga", "tpe"):
        polish(evaluator, budget, report)
    return evaluator.history


def _progress(evaluator, budget, every):
    shown = set()

    def report():
        n = evaluator.n_evaluations
        if every and n % every == 0 and n not in shown:
            shown.add(n)
            elapsed = time.perf_counter() - evaluator.started
            best = best_result(evaluator.history)
            best_text = f"best score {best['score']:.6g}" if best else "no compliant plan yet"
            print(f"  {n}/{budget} plans evaluated in {hosting.format_duration(elapsed)}, {best_text}", flush=True)
    return report


def _run_pymoo(evaluator, sizes, method, budget, seed, population_size, report):
    _quiet_pymoo()
    from pymoo.core.mixed import MixedVariableGA
    from pymoo.core.problem import Problem
    from pymoo.core.variable import Integer
    from pymoo.problems.static import StaticProblem
    from pymoo.algorithms.moo.nsga2 import RankAndCrowding
    names = [f"x{i}" for i in range(len(sizes))]
    n_obj = 2 if method == "nsga2" else 1
    problem = Problem(vars={n: Integer(bounds=(0, s - 1)) for n, s in zip(names, sizes)}, n_obj=n_obj, n_ieq_constr=1)
    options = {"survival": RankAndCrowding()} if method == "nsga2" else {}
    algorithm = MixedVariableGA(pop_size=population_size, **options)
    algorithm.setup(problem, termination=("n_evals", budget), seed=seed, verbose=False)
    stale = 0                                     # generations in a row that brought no new plan
    while algorithm.has_next() and evaluator.n_evaluations < budget:
        population = algorithm.ask()
        if len(population) == 0:
            break
        before = evaluator.n_evaluations
        F, G = [], []
        for x in population.get("X"):
            r = evaluator.evaluate(tuple(int(x[n]) for n in names))
            report()
            if method == "nsga2":
                F.append([r["capital_cost_cad"], -r["der_energy_kwh_per_year"]])
            else:
                F.append([r["score"] if np.isfinite(r["score"]) else 0.0])
            G.append([evaluator.feasibility(r)])
        # the algorithm's own evaluator, so its evaluation count (and budget) moves on
        algorithm.evaluator.eval(StaticProblem(problem, F=np.array(F, dtype=float), G=np.array(G, dtype=float)), population)
        algorithm.tell(infills=population)
        stale = stale + 1 if evaluator.n_evaluations == before else 0
        if stale >= STALE_GENERATIONS:
            print(f"NOTE: the search stopped early: {STALE_GENERATIONS} generations in a row brought no new plan "
                  f"({evaluator.n_evaluations} plans evaluated)")
            break


def _run_optuna(evaluator, sizes, budget, seed, report):
    try:
        import optuna
    except ImportError:
        raise ImportError("method 'tpe' needs Optuna: pip install optuna") from None
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    new_api = hasattr(optuna.trial.Trial, "set_constraint")          # Optuna 5+: constraints set on the trial
    if new_api:
        sampler = optuna.samplers.TPESampler(seed=seed)
    else:
        sampler = optuna.samplers.TPESampler(seed=seed, constraints_func=lambda t: [t.user_attrs["constraint"]])
    study = optuna.create_study(direction="minimize", sampler=sampler)
    while evaluator.n_evaluations < budget:
        trial = study.ask()
        plan = tuple(trial.suggest_int(f"x{i}", 0, s - 1) for i, s in enumerate(sizes))
        r = evaluator.evaluate(plan)
        report()
        if new_api:
            trial.set_constraint("compliance_and_budget", evaluator.feasibility(r))
        else:
            trial.set_user_attr("constraint", evaluator.feasibility(r))
        study.tell(trial, r["score"] if np.isfinite(r["score"]) else 1e30)
        if len(study.trials) > 50 * budget:
            break


# --- Results (no OpenDSS needed) ----------------------------------------------------------------------
def best_result(history):
    """The compliant result with the lowest score (None if no plan was compliant)."""
    ok = [r for r in history if r["compliant"] and np.isfinite(r["score"])]
    return min(ok, key=lambda r: (r["score"], r["evaluation"])) if ok else None


def ranked_plans(history, candidates, n=10):
    """The 'n' best compliant plans, best first, as a DataFrame (rank, score, terms, plan)."""
    ok = sorted((r for r in history if r["compliant"] and np.isfinite(r["score"])), key=lambda r: (r["score"], r["evaluation"]))
    rows = [{"rank": i + 1, **log_row(r, candidates)} for i, r in enumerate(ok[:n])]
    return pd.DataFrame(rows)


def convergence(history):
    """Best compliant score after each evaluation (NaN until a compliant plan is found)."""
    best, out = math.inf, []
    for r in history:
        if r["compliant"] and r["score"] < best:
            best = r["score"]
        out.append(best if np.isfinite(best) else np.nan)
    return np.array(out)


def pareto_front(history):
    """Compliant results that no other compliant result beats on both capital cost (lower) and
    delivered DER energy (higher), sorted by cost: the cost - energy trade-off of the run."""
    ok = sorted((r for r in history if r["compliant"]), key=lambda r: (r["capital_cost_cad"], -r["der_energy_kwh_per_year"]))
    front, best_energy = [], -math.inf
    for r in ok:
        if r["der_energy_kwh_per_year"] > best_energy + 1e-9:
            front.append(r)
            best_energy = r["der_energy_kwh_per_year"]
    return front


def best_for_form(history, config, form):
    """Best compliant plan of a run under another objective form (both forms use the same terms, so
    any run can be re-scored), e.g. to mark both forms' choices on the cost - energy figure."""
    other = obj.merged(config)
    other["objective_form"] = form
    rescored = []
    for r in history:
        if r["compliant"]:
            s = obj.score(r["terms"], other)
            if np.isfinite(s["score"]):
                rescored.append((s["score"], r["evaluation"], r))
    return min(rescored, key=lambda x: (x[0], x[1]))[2] if rescored else None
