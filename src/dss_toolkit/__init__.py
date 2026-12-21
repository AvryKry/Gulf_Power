"""dss_toolkit: reusable bricks for OpenDSS studies with DSS-Python.

Levels, from the smallest bricks to the largest:
    paths, der           - file search and OpenDSS command text (no OpenDSS needed)
    engine, network      - start/compile/solve the circuit, read its topology
    topology             - read a whole network: graph, assets, fixed loads, phases, layout
    extract, timeseries  - results of a solved circuit, putting profiles/DER in and stepping time
    scenario             - what is simulated: demand, DER, time window (plain data, no OpenDSS)
    results              - results tables (pandas) and saved simulations
    reports, plots       - tables and figures built from those results
    hosting              - running scenarios and hosting capacity studies
    basecircuit          - build a circuit once and switch scenarios on it (large networks)
    interactive          - zoomable HTML network maps (needs plotly)
    catalogue, upgrades  - the upgrade catalogue (what may be built, where, at what cost) and
                           turning a plan into OpenDSS changes
    objective, optimize  - scoring compliant plans (config file) and searching for the best plan
                           (pymoo; Optuna optional)
    configui             - local Dash page that edits the objective config and runs a script
                           (needs dash; not imported here: from dss_toolkit import configui)

Typical use:
    from dss_toolkit import engine as eng, extract, reports
"""
from . import paths, der, engine, network, extract, timeseries, scenario, results, reports, plots, hosting  # noqa: F401
from . import topology, basecircuit, interactive  # noqa: F401
from . import catalogue, upgrades, objective, optimize  # noqa: F401
