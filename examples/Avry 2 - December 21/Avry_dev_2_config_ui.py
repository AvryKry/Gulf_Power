# Avry dev 2, config page (draft): a local web page that edits the objective config of
# Avry_dev_2_upgrade_optimization.py and runs it. Built with dss_toolkit.configui (Dash).
#
# What it does: opens http://127.0.0.1:8050 (this computer only; nothing is sent anywhere) with
# the objective form, the terms with their weights and values, the study years and discount rate,
# the budget and the planning limits. "Check and save" validates the values and writes the JSON
# file; "Save and run" also starts the optimization script and shows its printed lines.
# Packages (once): pip install dash
#
# Avry Krywolt, December 21, 2026

import sys
from pathlib import Path

SCRIPT_FOLDER = Path(__file__).resolve().parent
for folder in SCRIPT_FOLDER.parents:
    if (folder / "src" / "dss_toolkit").is_dir():
        sys.path.insert(0, str(folder / "src"))
        break

from dss_toolkit import configui

# ---- Settings ------------------------------------------------------------------------------
CONFIG_FILE_NAME = "objective_config.json"                   # the file the optimization script reads
SCRIPT_FILE_NAME = "Avry_dev_2_upgrade_optimization.py"      # the script "Save and run" starts
PORT = 8050                                                  # http://127.0.0.1:<PORT>

if __name__ == "__main__":
    try:
        configui.run_app(SCRIPT_FOLDER / CONFIG_FILE_NAME, SCRIPT_FOLDER / SCRIPT_FILE_NAME, PORT)
    except Exception as error:
        print(f"\nFAILED at: starting the config page\n  {type(error).__name__}: {error}")
        sys.exit(1)
