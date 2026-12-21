"""A local page for editing the objective config and launching an optimization run (draft).

    pip install dash        (Dash, MIT licence; Plotly is already a toolkit dependency)

build_app(config_file, script_file) returns a Dash app; run_app() serves it at
http://127.0.0.1:<port> - this computer only (127.0.0.1 is not reachable from other machines) and
nothing is sent anywhere: the page reads and writes the JSON config file and starts the script
with this computer's Python. The script's printed lines are written to run_log.txt next to the
config file and shown on the page.

What the page does: choose the objective form, switch terms on or off, set their weights and
values, the study years and discount rate, the budget and the planning limits; check them
(objective.validate_config); save the file; save and run the script; follow the run.
"""
import subprocess
import sys
from pathlib import Path

from . import objective as obj

TERM_LABELS = {"capital_cost": "Capital cost", "losses": "Losses", "curtailment": "Curtailed DER energy (extra penalty; counted twice if on)",
               "der_energy": "Delivered DER energy (credit)", "risk": "Siting risk (groundwork, see objective.py)"}
VALUE_KEYS = {"losses": "value_cad_per_kwh", "curtailment": "value_cad_per_kwh", "der_energy": "value_cad_per_kwh",
              "risk": "value_cad_per_risk_point"}
VALUE_UNITS = {"value_cad_per_kwh": "CAD/kWh", "value_cad_per_risk_point": "CAD/point"}
_RUN = {"process": None}


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return value


def _years_list(text):
    """'0, 5, 10' -> [0, 5, 10] (text left as it is when it is not a list of whole numbers, so
    objective.validate_config reports it)."""
    try:
        return [int(x) for x in str(text).replace(";", ",").split(",") if x.strip()]
    except ValueError:
        return text


def config_from_inputs(base, form, enabled, weights, values, years, rate, budget, v_low, v_high, minutes, line_pct, tx_pct,
                       salvage=None, growth=None, stage_years=None, build_year=None):
    """A config dict from the page's inputs (terms in objective.TERMS order). The last four (None =
    keep the base config's value): salvage on, load growth %/year, stage years text, choose build year."""
    c = obj.merged(base)
    c["objective_form"] = form
    for term, on, weight, value in zip(obj.TERMS, enabled, weights, values):
        c["terms"][term]["enabled"] = bool(on)
        c["terms"][term]["weight"] = _number(weight)
        if term in VALUE_KEYS:
            c["terms"][term][VALUE_KEYS[term]] = _number(value)
    c["economics"] = {"study_years": _number(years), "discount_rate_pct": _number(rate),
                      "salvage_value": c["economics"]["salvage_value"] if salvage is None else bool(salvage)}
    if growth is not None:
        c["future"]["load_growth_pct_per_year"] = None if growth == "" else _number(growth)
    if stage_years is not None:
        c["future"]["stage_years"] = _years_list(stage_years)
    if build_year is not None:
        c["future"]["choose_build_year"] = bool(build_year)
    c["budget_cad"] = _number(budget)
    c["limits"] = {"voltage_pu": [_number(v_low), _number(v_high)], "voltage_average_minutes": _number(minutes),
                   "line_loading_max_pct": _number(line_pct), "transformer_loading_max_pct": _number(tx_pct)}
    return c


def build_app(config_file, script_file=None, log_file=None):
    """Dash app editing 'config_file' (created from objective.DEFAULT_CONFIG if missing) and, with
    'script_file', a button that saves the config and runs that script."""
    try:
        from dash import ALL, Dash, Input, Output, State, dcc, html
    except ImportError:
        raise ImportError("the config page needs Dash: pip install dash") from None
    config_file = Path(config_file)
    log_file = Path(log_file) if log_file else config_file.parent / "run_log.txt"
    config = obj.load_config(config_file) if config_file.exists() else obj.default_config()
    t = config["terms"]
    box = {"border": "1px solid #d3d1c7", "borderRadius": "8px", "padding": "12px 16px", "marginBottom": "12px"}
    number = {"width": "150px", "marginRight": "8px"}
    term_rows = []
    for term in obj.TERMS:
        value_key = VALUE_KEYS.get(term)
        term_rows.append(html.Tr([
            html.Td(dcc.Checklist(id={"k": "on", "t": term}, options=[{"label": f" {TERM_LABELS[term]}", "value": "on"}],
                                  value=["on"] if t[term]["enabled"] else [])),
            html.Td(dcc.Input(id={"k": "weight", "t": term}, type="number", min=0, step="any", value=t[term]["weight"], style=number)),
            html.Td([dcc.Input(id={"k": "value", "t": term}, type="number", min=0, step="any",
                               value=t[term].get(value_key) if value_key else None, disabled=value_key is None, style=number),
                     html.Span(VALUE_UNITS.get(value_key, "") if value_key else "(cost from the catalogue)")])]))
    limits = config["limits"]
    app = Dash(__name__, title="Gulf Power - objective config")
    app.layout = html.Div(style={"fontFamily": "sans-serif", "maxWidth": "900px", "margin": "20px auto"}, children=[
        html.H2("Upgrade optimization - objective config (draft)"),
        html.P(f"Config file: {config_file}"),
        html.Div(style=box, children=[
            html.H4("1. Objective form"),
            dcc.RadioItems(id="form", value=config["objective_form"],
                           options=[{"label": f" {label}", "value": key} for key, label in obj.FORMS.items()]),
            html.Div(["Budget (CAD, budget form only): ",
                      dcc.Input(id="budget", type="number", min=0, step="any", value=config["budget_cad"], style={**number, "width": "190px"})]),
            html.P("Only plans that meet every planning limit are scored; a plan that breaks a limit is rejected.",
                   style={"color": "#5f5e5a"})]),
        html.Div(style=box, children=[
            html.H4("2. Terms (net cost form; weight 1 = as costed)"),
            html.Table([html.Tr([html.Th("Term"), html.Th("Weight"), html.Th("Value")])] + term_rows)]),
        html.Div(style=box, children=[
            html.H4("3. Economics"),
            html.Div(["Study years: ", dcc.Input(id="years", type="number", min=1, step=1, value=config["economics"]["study_years"], style=number),
                      "Discount rate (%): ", dcc.Input(id="rate", type="number", min=0, step="any",
                                                       value=config["economics"]["discount_rate_pct"], style=number)])]),
        html.Div(style=box, children=[
            html.H4("4. Years: load growth and build year"),
            html.Div(["Load growth (%/year): ", dcc.Input(id="growth", type="number", min=0, step="any",
                                                          value=config["future"]["load_growth_pct_per_year"], style=number),
                      "Stage years: ", dcc.Input(id="stages", type="text",
                                                 value=", ".join(str(y) for y in config["future"]["stage_years"]),
                                                 style={**number, "width": "190px"})]),
            dcc.Checklist(id="build_year", options=[{"label": " Choose the build year of each upgrade (one of the stage years)",
                                                    "value": "on"}],
                          value=["on"] if config["future"]["choose_build_year"] else []),
            dcc.Checklist(id="salvage", options=[{"label": " Salvage value: credit equipment still in service at the end "
                                                           "of the study (catalogue life_years)", "value": "on"}],
                          value=["on"] if config["economics"]["salvage_value"] else []),
            html.P("Every stage is simulated with demand grown to that year and the upgrades built by then; a plan must "
                   "meet the limits in every stage.", style={"color": "#5f5e5a"})]),
        html.Div(style=box, children=[
            html.H4("5. Planning limits (report section 4.1)"),
            html.Div(["Voltage (pu): ", dcc.Input(id="v_low", type="number", step="any", value=limits["voltage_pu"][0], style=number),
                      "to ", dcc.Input(id="v_high", type="number", step="any", value=limits["voltage_pu"][1], style=number),
                      "averaged over (min): ", dcc.Input(id="minutes", type="number", min=1, step="any",
                                                         value=limits["voltage_average_minutes"], style=number)]),
            html.Div(["Line loading max (%): ", dcc.Input(id="line_pct", type="number", min=1, step="any",
                                                          value=limits["line_loading_max_pct"], style=number),
                      "Transformer loading max (%): ", dcc.Input(id="tx_pct", type="number", min=1, step="any",
                                                                 value=limits["transformer_loading_max_pct"], style=number)])]),
        html.Div([html.Button("Check and save", id="save", n_clicks=0, style={"marginRight": "10px"}),
                  html.Button("Save and run", id="run", n_clicks=0, disabled=script_file is None)]),
        html.Div(id="status", style={"margin": "10px 0", "whiteSpace": "pre-wrap"}),
        html.H4("Run log"),
        html.Pre(id="log", style={"background": "#f1efe8", "padding": "10px", "height": "300px", "overflowY": "scroll"}),
        dcc.Interval(id="tick", interval=2000)])
    inputs = [State("form", "value"), State({"k": "on", "t": ALL}, "value"), State({"k": "weight", "t": ALL}, "value"),
              State({"k": "value", "t": ALL}, "value"), State("years", "value"), State("rate", "value"),
              State("budget", "value"), State("v_low", "value"), State("v_high", "value"), State("minutes", "value"),
              State("line_pct", "value"), State("tx_pct", "value"), State("salvage", "value"), State("growth", "value"),
              State("stages", "value"), State("build_year", "value")]

    @app.callback(Output("status", "children"), Input("save", "n_clicks"), Input("run", "n_clicks"), *inputs,
                  prevent_initial_call=True)
    def save_or_run(_save, _run, form, on, weights, values, years, rate, budget, v_low, v_high, minutes, line_pct, tx_pct,
                    salvage, growth, stages, build_year):
        from dash import ctx
        new = config_from_inputs(config, form, [bool(x) for x in on], weights, values, years, rate, budget,
                                 v_low, v_high, minutes, line_pct, tx_pct, bool(salvage), "" if growth is None else growth,
                                 stages, bool(build_year))
        problems = obj.validate_config(new)
        if problems:
            return "Not saved - please fix:\n  " + "\n  ".join(problems)
        obj.save_config(new, config_file)
        if ctx.triggered_id != "run":
            return f"Saved {config_file.name}."
        if _RUN["process"] is not None and _RUN["process"].poll() is None:
            return f"Saved {config_file.name}. A run is still going; wait for it to finish."
        log = open(log_file, "w", encoding="utf-8")
        _RUN["process"] = subprocess.Popen([sys.executable, "-u", str(script_file)], cwd=str(Path(script_file).parent),
                                           stdout=log, stderr=subprocess.STDOUT)
        return f"Saved {config_file.name} and started {Path(script_file).name}."

    @app.callback(Output("log", "children"), Input("tick", "n_intervals"))
    def show_log(_):
        if not log_file.exists():
            return "(no run yet)"
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        state = ""
        if _RUN["process"] is not None:
            code = _RUN["process"].poll()
            state = "\n[running]" if code is None else f"\n[finished, exit code {code}]"
        return "\n".join(lines[-200:]) + state

    return app


def run_app(config_file, script_file=None, port=8050, log_file=None):
    """Serve the page on this computer only (http://127.0.0.1:port) until the terminal is stopped."""
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)   # no line per page request in the terminal
    app = build_app(config_file, script_file, log_file)
    print(f"Open http://127.0.0.1:{port} in a browser (this computer only). Stop with Ctrl+C.")
    app.run(host="127.0.0.1", port=port, debug=False)
