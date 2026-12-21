# Avry dev 2: first-stage upgrade optimization

| File | What it is |
|---|---|
| `Avry_dev_2_upgrade_optimization.py` | The optimization run: network as it is, candidate sites, search, week check, hosting capacity before / after, tables and figures. Settings at the top, in decision-tree order. |
| `Avry_dev_2_config_ui.py` | Local page (Dash) that edits `objective_config.json` and runs the script: http://127.0.0.1:8050, this computer only. |
| `objective_config.json` | The objective: form (`net_cost` default, or `budget_energy`), terms on / off, weights, values per kWh, study years, discount rate, salvage value, budget, planning limits, and the years (`future`: load growth, stage years, choose build year). Edit by hand or with the page. |
| `upgrade_catalogue.xlsx` | DRAFT upgrade catalogue for people to read and edit (sheets: catalogue, read_me, sources). Public or placeholder costs only, no BC Hydro data. |
| `upgrade_catalogue.csv` | What the program reads: File > Save As > CSV (comma delimited) of the `catalogue` sheet. Export again after every change to the Excel file. |

Packages (once): `pip install pymoo==0.6.2 dash` (optional: `pip install optuna` for METHOD = "tpe").

## Data and assumptions to know

* Network: the LV test circuit of Tutorial 3 (`examples/Tut 3/tut_3_data`). Its transformer secondary is 0.433 kV on a
  0.4 kV base, so every customer is above the report's 1.06 pu limit before any PV: the run starts non-compliant and
  the cheapest fix (a secondary tap) is the expected answer. IEEE 123 runs with `LOAD_PROFILE_SCALING = "to_load_rating"`.
* Profiles: the Team Nando 30-minute load and PV profiles (Melbourne, Australia - southern hemisphere: the highest PV
  peak is in late December). Replace with Gulf Islands profiles for real studies.
* Evaluated days: the highest-PV-peak day (over-voltage) and the highest-demand day (`EVALUATION_PEAK_DEMAND_DAYS`;
  under-voltage and overloads, where load growth bites).
* Yearly energy: evaluated days scaled to a year with the PV profile's yearly total (DER energy, curtailment) and
  365 / days (losses). A comparison estimate, not a forecast.
* Years: 2 %/year load growth on every customer (compounded), simulated at stages 0, 5, 10 and 15 of 20 study years;
  each stage stands for the years until the next. Every upgrade picks its build year (a stage year): its cost is
  discounted to that year and its energy counts from then on. A plan must be compliant in every stage.
  `cash_flow_by_year.csv` shows the best plan's score year by year (its present values add up to the score) and
  `stage_compliance.csv` what each stage looks like as it is and with the plan.
* Energy value: delivered DER energy and losses at 0.10 CAD/kWh (BC Hydro's community generator credit from July 1,
  2026). Curtailment is not charged separately (it is already missing from delivered energy). Salvage value (off by
  default) credits equipment still in service at year 20, straight line over the catalogue's `life_years`.
* On the LV test circuit 2 %/year changes nothing: the lines stay below 40 % and voltages within limits in year 15,
  so the answer is still the tap. Planner-sited PV does not pay at 0.10 CAD/kWh (a 50 kW system: 139,500 CAD for
  about 72 MWh/year, about 90,000 CAD of energy over 20 years at 5 %); it breaks even at about 0.16 CAD/kWh.
* Costs: see the `source` and `assumption` columns; rows marked PLACEHOLDER have no source yet.
* Not modelled yet: BESS (row present, disabled; next iteration), customer PV adoption growth, voltage unbalance limit,
  siting risk (groundwork term, off; see `dss_toolkit/objective.py`).
* Search: with build years the search space is much larger (200 million plans on the LV circuit), so the budget is
  1,000 plans; `ga` and `tpe` keep 20 % of it for a greedy clean-up of the best plan (drop an upgrade or move its
  build year).
