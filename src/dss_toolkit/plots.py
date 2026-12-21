"""Figures. Each plot_* brick creates one figure and returns it; draw_* bricks draw on an
existing axis so they can be combined. save_figure() decides what happens to a figure.
"""
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from . import extract, network as net

INK, LIMIT = "#52514e", "#e34948"
PHASE_COLOURS = {1: "#2a78d6", 2: "#eb6834", 3: "#1baf7a"}
CASE_COLOURS = ["#9a9893", "#2a78d6", "#eb6834", "#1baf7a", "#6250d6", "#e87ba4"]
PV_MODE_COLOURS = {"no_pv": "#9a9893", "pv": "#2a78d6", "pv_volt_watt": "#eb6834", "pv_volt_var": "#1baf7a",
                   "available": "#52514e"}   # the same colour for a PV mode in every figure
LINE_WIDTH = {3: 4.0, 2: 2.0, 1: 0.8}
LOAD_MARKERS = {"3-phase": ("s", 260, 2.0), "phase-to-phase": ("D", 170, 1.5), "1-phase": ("s", 120, 1.2)}


def apply_style():
    plt.rcParams.update({"axes.spines.top": False, "axes.spines.right": False,
                         "axes.grid": True, "grid.alpha": 0.3, "font.size": 10})


def save_figure(fig, file_path=None, show=False):
    """Save the figure to 'file_path' (folders are created; None = not saved), show it on screen
    only if 'show', then close it. A skipped figure (None, e.g. a map without coordinates) is ignored."""
    if fig is None:
        return
    if file_path:
        Path(file_path).parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(file_path, dpi=150, bbox_inches="tight")
    if show:
        plt.show()
    plt.close(fig)


def draw_limits(ax, limits, horizontal=True):
    for v in limits:
        (ax.axhline if horizontal else ax.axvline)(v, color=LIMIT, ls="--", lw=1)


def hide_axes(ax):
    ax.set_xticks([]); ax.set_yticks([]); ax.grid(False)
    for side in ax.spines.values():
        side.set_visible(False)
    ax.margins(0.1)


# --- Network map -----------------------------------------------------------------------------
def draw_branches(ax, engine, exclude=()):
    """Lines (thickness = phases) and transformers (dotted)."""
    for b1, b2, n_ph, _ in net.line_segments(engine, exclude):
        (x1, y1), (x2, y2) = net.bus_xy(engine, b1), net.bus_xy(engine, b2)
        ax.plot([x1, x2], [y1, y2], color=INK, lw=LINE_WIDTH.get(n_ph, 1), solid_capstyle="butt", zorder=1)
    for b1, b2 in net.transformer_segments(engine):
        (x1, y1), (x2, y2) = net.bus_xy(engine, b1), net.bus_xy(engine, b2)
        ax.plot([x1, x2], [y1, y2], color=INK, lw=1.5, ls=":", zorder=1)


def short_labels(names):
    """{name: shortest ending of the name (split at '_') that is still unique among 'names'},
    e.g. 'bus_mg1_t1_f1_b12' -> 'b12', but 'bus_mg1_t1_f1_b1' -> 'f1_b1' if 'bus_mg1_t1_f2_b1' exists.
    Names without '_' (e.g. '632') stay as they are."""
    parts = {n: n.split("_") for n in names}
    out = {}
    for n, p in parts.items():
        for k in range(1, len(p) + 1):
            candidate = "_".join(p[-k:])
            if sum("_".join(q[-k:]) == candidate for q in parts.values() if len(q) >= k) == 1:
                break
        out[n] = candidate
    return out


def bus_label_texts(buses, labels):
    """{bus: text} for a label option: True / "full" = full name, "short" = short_labels(),
    False / None = no labels ({}), or a function name -> text."""
    if not labels:
        return {}
    if callable(labels):
        return {b: labels(b) for b in buses}
    if labels == "short":
        return short_labels(buses)
    if labels in (True, "full"):
        return {b: b for b in buses}
    raise ValueError(f"labels must be True, 'full', 'short', False/None or a function, not {labels!r}")


def draw_buses(ax, engine, exclude=(), values=None, cmap="Blues", labels=True, fontsize=8):
    """Bus circles; if 'values' {bus: number} is given the circles are coloured by it.
    'labels': True / "full", "short", False / None, or a function (see bus_label_texts)."""
    buses = net.bus_names(engine, exclude)
    xy = np.array([net.bus_xy(engine, b) for b in buses])
    colours = [values[b] for b in buses] if values else "white"
    sc = ax.scatter(xy[:, 0], xy[:, 1], s=160 if values else 60, c=colours, cmap=cmap if values else None,
                    edgecolors=INK, lw=0.8, zorder=2)
    texts = bus_label_texts(buses, labels)
    for b, (x, y) in zip(buses, xy):
        if b in texts:
            text = f"{texts[b]}\n{values[b]:+.1f}" if values else texts[b]
            ax.annotate(text, (x, y), xytext=(8, 8), textcoords="offset points", fontsize=fontsize)
    return sc


def draw_loads_and_capacitors(ax, engine):
    for bus, kind in net.load_bus_types(engine).items():
        marker, size, lw = LOAD_MARKERS[kind]
        x, y = net.bus_xy(engine, bus)
        ax.scatter(x, y, marker=marker, s=size, facecolors="none", edgecolors="#2a78d6", lw=lw, zorder=3)
    for bus in net.capacitor_buses(engine):
        x, y = net.bus_xy(engine, bus)
        ax.scatter(x, y, marker="^", s=70, color="#eb6834", zorder=3)


def draw_map_legend(ax):
    for n_ph in (3, 2, 1):
        ax.plot([], [], color=INK, lw=LINE_WIDTH[n_ph], label=f"{n_ph}-phase line")
    ax.plot([], [], color=INK, lw=1.5, ls=":", label="Transformer / regulator")
    for kind, (marker, size, lw) in LOAD_MARKERS.items():
        ax.scatter([], [], marker=marker, s=size / 2, facecolors="none", edgecolors="#2a78d6", lw=lw, label=f"{kind} load")
    ax.scatter([], [], marker="^", s=50, color="#eb6834", label="Capacitor")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.02), ncol=4, frameon=False)


def plot_network_map(engine, exclude=(), title="Network", labels=True):
    """Map of the circuit from its bus coordinates. Returns None if there are no coordinates.
    'labels': True / "full", "short", False / None, or a function (see bus_label_texts)."""
    if not net.has_coordinates(engine, exclude):
        print("No bus coordinates in this circuit: the network map is skipped.")
        return None
    fig, ax = plt.subplots(figsize=(9, 6))
    draw_branches(ax, engine, exclude)
    draw_buses(ax, engine, exclude, labels=labels)
    draw_loads_and_capacitors(ax, engine)
    draw_map_legend(ax)
    hide_axes(ax)
    ax.set_title(title)
    return fig


# Outline marker, colour and legend label per DER kind. Kinds at the same bus are drawn as nested
# outlines in this order (first = smallest), so nothing underneath is hidden.
DER_STYLES = {"pv": ("*", "#eda100", "PV system"),
              "storage": ("h", "#6250d6", "Battery (BESS)"),
              "ev": ("v", "#1baf7a", "EV charger")}
OTHER_DER_STYLE = ("P", "#e87ba4", None)


def der_style(kind):
    """(marker, colour, label) for a DER kind; unknown kinds get a fallback style labelled by kind."""
    marker, colour, label = DER_STYLES.get(kind, OTHER_DER_STYLE)
    return marker, colour, label or kind


def der_at_buses(engine, scenario):
    """{bus: {kind: (number of DER, total kVA)}} of a scenario's DER, by the bus of each DER's customer."""
    inventory = net.load_inventory(engine)
    found = {}
    for d in scenario.der:
        bus = net.bus_name(inventory[d.customer]["bus"])
        count, kva = found.setdefault(bus, {}).get(d.kind, (0, 0.0))
        found[bus][d.kind] = (count + 1, kva + d.kva)
    return found


PV_PHASE_COLOURS = {"A": "#2a78d6", "B": "#eb6834", "C": "#1baf7a"}   # PV outline colour by feeder phase


def draw_der(ax, engine, scenario, base_size=260, layer_step=1.7, lw=1.6, show_counts=True, customer_phases=None):
    """Mark every DER of a scenario at its customer's bus as an unfilled outline (the bus and load
    markers stay visible). Several kinds on one bus are nested outlines, each 'layer_step' times the
    area of the one inside it; more than one unit of a kind on a bus is labelled e.g. '2x'.
    With 'customer_phases' ({load: "A"/"B"/"C"}) PV outlines are coloured by phase (PV_PHASE_COLOURS)."""
    order = list(DER_STYLES)
    pv_phase_at_bus = {}
    if customer_phases:
        inventory = net.load_inventory(engine)
        for d in scenario.der:
            if d.kind == "pv":
                pv_phase_at_bus[net.bus_name(inventory[d.customer]["bus"])] = customer_phases.get(d.customer)
    for bus, kinds in der_at_buses(engine, scenario).items():
        x, y = net.bus_xy(engine, bus)
        ranked = sorted(kinds, key=lambda k: order.index(k) if k in order else len(order))
        for layer, kind in enumerate(ranked):
            marker, colour, _ = der_style(kind)
            if kind == "pv" and pv_phase_at_bus.get(bus) in PV_PHASE_COLOURS:
                colour = PV_PHASE_COLOURS[pv_phase_at_bus[bus]]
            ax.scatter(x, y, marker=marker, s=base_size * layer_step ** layer, facecolors="none",
                       edgecolors=colour, lw=lw, zorder=4 + layer)
            count = kinds[kind][0]
            if show_counts and count > 1:
                ax.annotate(f"{count}x", (x, y), xytext=(-10, -14 - 9 * layer), textcoords="offset points",
                            fontsize=7, color=colour, ha="right", zorder=6)


def plot_der_map(engine, scenario, exclude=(), title=None, labels="short", customer_phases=None):
    """Network map with the scenario's DER (PV, batteries, ...) marked as outlines where they were
    placed. With 'customer_phases' the PV is coloured by the phase it is connected to, and the legend
    gives the number and kVA of PV on each phase. Returns None if the circuit has no bus coordinates."""
    if not net.has_coordinates(engine, exclude):
        print("No bus coordinates in this circuit: the DER map is skipped.")
        return None
    fig, ax = plt.subplots(figsize=(9, 6))
    draw_branches(ax, engine, exclude)
    draw_buses(ax, engine, exclude, labels=labels)
    draw_loads_and_capacitors(ax, engine)
    draw_der(ax, engine, scenario, customer_phases=customer_phases)
    draw_map_legend(ax)
    for kind in sorted({d.kind for d in scenario.der}, key=lambda k: list(DER_STYLES).index(k) if k in DER_STYLES else 99):
        marker, colour, label = der_style(kind)
        units = [d for d in scenario.der if d.kind == kind]
        if kind == "pv" and customer_phases:
            for phase, phase_colour in PV_PHASE_COLOURS.items():
                on_phase = [d for d in units if customer_phases.get(d.customer) == phase]
                ax.scatter([], [], marker=marker, s=140, facecolors="none", edgecolors=phase_colour, lw=1.6,
                           label=f"PV on phase {phase} ({len(on_phase)} x, {sum(d.kva for d in on_phase):.1f} kVA)")
            continue
        ax.scatter([], [], marker=marker, s=140, facecolors="none", edgecolors=colour, lw=1.6,
                   label=f"{label} ({len(units)} x, {sum(d.kva for d in units):.0f} kVA total)")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.02), ncol=4, frameon=False)
    hide_axes(ax)
    ax.set_title(title or f"DER placement: {len(scenario.der)} DER on {len(scenario.customers)} customers "
                          f"({scenario.window.label})")
    return fig


def bus_voltage_change(engine, a, b, exclude=()):
    """{bus: largest change of its phase voltages from case a to case b [% of nominal]}"""
    return {bus: 100 * max((b["vnode"][f"{bus}.{n}"] - a["vnode"][f"{bus}.{n}"] for n in net.bus_nodes(engine, bus)), key=abs)
            for bus in net.bus_names(engine, exclude)}


def plot_voltage_change_map(engine, a, b, exclude=(), highlight=(), title="Voltage change", labels=True):
    """Network map with buses coloured by the voltage change from case a to case b;
    'highlight' buses (e.g. PV locations) get an orange square. 'labels' as in plot_network_map;
    with labels off the change values are not printed either (the colour bar still shows them)."""
    if not net.has_coordinates(engine, exclude):
        print("No bus coordinates in this circuit: the voltage change map is skipped.")
        return None
    change = bus_voltage_change(engine, a, b, exclude)
    fig, ax = plt.subplots(figsize=(9, 6))
    draw_branches(ax, engine, exclude)
    sc = draw_buses(ax, engine, exclude, values=change, cmap="Blues" if min(change.values()) >= 0 else "RdBu_r",
                    labels=labels)
    for bus in highlight:
        x, y = net.bus_xy(engine, net.bus_name(bus))
        ax.scatter(x, y, marker="s", s=420, facecolors="none", edgecolors="#eda100", lw=2, zorder=3)
    fig.colorbar(sc, ax=ax, label="Voltage change [% of nominal]")
    hide_axes(ax)
    ax.set_title(title)
    return fig


# --- Snapshot comparisons --------------------------------------------------------------------
def plot_voltage_profiles(cases, labels, limits, exclude=(), title="Voltage profile"):
    """Node voltage vs distance from the substation, one panel per case (smaller markers on
    networks with many nodes; nodes that are not energized are left out)."""
    fig, axes = plt.subplots(1, len(cases), figsize=(6 * len(cases), 4.5), sharey=True, squeeze=False)
    for ax, res, label in zip(axes[0], cases, labels):
        n_nodes = sum(len(names) for _, _, names in res["profile"].values())
        size = 6 if n_nodes <= 300 else 2
        for ph, (dist, volt, names) in res["profile"].items():
            keep = [i for i, n in enumerate(names) if not net.is_excluded(n, exclude) and volt[i] >= extract.DEAD_NODE_PU]
            ax.plot(dist[keep], volt[keep], "o", ms=size, alpha=1 if size == 6 else 0.5, color=PHASE_COLOURS[ph],
                    label=f"Phase {ph}")
        draw_limits(ax, limits)
        ax.set_title(label); ax.set_xlabel("Distance from the nearest source [km]")
    axes[0][0].set_ylabel("Node voltage [pu]"); axes[0][0].legend(loc="lower left")
    fig.suptitle(title); fig.tight_layout()
    return fig


def draw_grouped_bars(ax, categories, series, labels, ylabel=None, value_labels=False):
    """Side-by-side bars: one group per category, one bar per series."""
    x = np.arange(len(categories))
    width = 0.8 / len(series)
    for i, (values, label) in enumerate(zip(series, labels)):
        bars = ax.bar(x + (i - (len(series) - 1) / 2) * width, values, width, color=CASE_COLOURS[i], label=label)
        if value_labels:
            ax.bar_label(bars, fmt="%.3g", fontsize=8)
    ax.set_xticks(x, categories, rotation=90 if len(categories) > 12 else 0)
    if ylabel:
        ax.set_ylabel(ylabel)
    if len(series) > 1:                    # one series: its label goes in the title instead
        ax.legend()


def plot_node_voltages(cases, labels, limits, exclude=(), title="Node voltages", max_bars=60):
    """One bar per node and case; with more than 'max_bars' nodes, a histogram of the energized
    node voltages by phase instead (one panel per case)."""
    nodes = [n for n in cases[0]["vnode"] if not net.is_excluded(n, exclude)]
    if len(nodes) > max_bars:
        fig, axes = plt.subplots(1, len(cases), figsize=(7 * len(cases), 4.5), sharey=True, squeeze=False)
        for ax, case, label in zip(axes[0], cases, labels):
            values = {ph: [v for n, v in case["vnode"].items() if n.rsplit(".", 1)[-1] == str(ph)
                           and not net.is_excluded(n, exclude) and v >= extract.DEAD_NODE_PU] for ph in (1, 2, 3)}
            dead = sum(1 for v in case["vnode"].values() if v < extract.DEAD_NODE_PU)
            label = label + (f" ({dead} nodes not energized left out)" if dead else "")
            ax.hist([values[ph] for ph in (1, 2, 3)], bins=40, stacked=True,
                    color=[PHASE_COLOURS[ph] for ph in (1, 2, 3)], label=[f"Phase {ph}" for ph in (1, 2, 3)])
            draw_limits(ax, limits, horizontal=False)
            ax.set_xlabel("Node voltage [pu]"); ax.set_title(label)
        axes[0][0].set_ylabel("Nodes"); axes[0][0].legend()
        fig.suptitle(title); fig.tight_layout()
        return fig
    fig, ax = plt.subplots(figsize=(13, 4.5))
    draw_grouped_bars(ax, nodes, [[c["vnode"][n] for n in nodes] for c in cases], labels, "Voltage [pu]")
    draw_limits(ax, limits)
    ax.set_ylim(min(limits[0], min(min(c["vnode"][n] for n in nodes) for c in cases)) - 0.02, limits[1] + 0.05)
    ax.set_title(title if len(cases) > 1 else f"{title}\n{labels[0]}"); fig.tight_layout()
    return fig


def plot_power_and_loading(cases, labels, title="Active power and line loading", max_lines=None):
    """Left: active power of each case - sources, PV, loads, and losses split into lines and
    transformers [kW]. Right: line loading bars (% of ampacity); with 'max_lines', only the
    lines with the highest loading (in any case) are shown, for networks with many lines."""
    fig, axes = plt.subplots(1, 2, figsize=(13, 4.5), gridspec_kw={"width_ratios": [1.1, 1.5]})
    keys = [("Sources", lambda c: c["P_source"]), ("PV", lambda c: c["P_pv"]), ("Loads", lambda c: c["P_load"]),
            ("Line\nlosses", lambda c: c["P_line_loss"]), ("Transformer\nlosses", lambda c: c["P_loss"] - c["P_line_loss"])]
    draw_grouped_bars(axes[0], [k for k, _ in keys], [[f(c) for _, f in keys] for c in cases], labels,
                      "Active power [kW]", value_labels=True)
    axes[0].set_title("Active power")
    lines = list(cases[0]["lines"])
    shown = ""
    if max_lines and len(lines) > max_lines:
        lines = sorted(lines, key=lambda n: -max(c["lines"][n][2] for c in cases))[:max_lines]
        shown = f" ({max_lines} highest of {len(cases[0]['lines'])})"
    draw_grouped_bars(axes[1], lines, [[c["lines"][n][2] for n in lines] for c in cases], labels, "Loading [% of ampacity]")
    axes[1].axhline(100, color=LIMIT, ls="--", lw=1)
    axes[1].tick_params(axis="x", rotation=45)
    axes[1].set_title("Line loading, highest conductor" + shown)
    fig.suptitle(title if len(cases) > 1 else f"{title}\n{labels[0]}"); fig.tight_layout()
    return fig


# --- Time series -----------------------------------------------------------------------------
def time_labels(n_steps, step_minutes):
    """Tick positions and 'hh:mm' labels, one label per hour."""
    per_hour = max(1, 60 // step_minutes)
    ticks = list(range(0, n_steps, per_hour))
    return ticks, [f"{t * step_minutes // 60:02d}:00" for t in ticks]


def draw_time_series(ax, profiles, step_minutes, labels=None, styles=None, colour=None, alpha=1.0, colours=None):
    """Draw each row of 'profiles' (n_profiles x n_steps) against time of day; 'colour' for every
    line, or 'colours' with one colour per line."""
    profiles = np.atleast_2d(profiles)
    for i, row in enumerate(profiles):
        ax.plot(row, ls=styles[i] if styles else "-", color=colours[i] if colours else colour, alpha=alpha,
                label=labels[i] if labels else None)
    ticks, text = time_labels(profiles.shape[1], step_minutes)
    ax.set_xticks(ticks, text, rotation=60)
    ax.set_xlabel("Time (hh:mm)")
    if labels:
        ax.legend()


def plot_time_series(profiles, title, ylabel, step_minutes=30, labels=None, styles=None, limits=None, hline=None,
                     colour=None, alpha=1.0, figsize=(10, 3.5), colours=None):
    """One figure with one line per profile; optional voltage 'limits' or a single 'hline' (e.g. a rating)."""
    fig, ax = plt.subplots(figsize=figsize)
    draw_time_series(ax, profiles, step_minutes, labels, styles, colour, alpha, colours)
    if limits:
        draw_limits(ax, limits)
    if hline is not None:
        ax.axhline(hline, color=LIMIT, ls="--", lw=1)
    ax.set_ylabel(ylabel); ax.set_title(title); fig.tight_layout()
    return fig


def plot_panels(panel_data, ylabel, step_minutes=30, limits=None, hline=None, title="", colour="#2a78d6", alpha=0.6, ncols=2,
                labels=None):
    """Grid of time-series panels: panel_data = {panel title: profiles (n_profiles x n_steps)}.
    With 'labels' (one per profile) every line gets its own colour and a legend; otherwise all
    lines use 'colour'."""
    n = len(panel_data)
    nrows = int(np.ceil(n / ncols))
    fig, axes = plt.subplots(nrows, ncols, figsize=(6 * ncols, 3.4 * nrows), sharey=True, squeeze=False)
    for ax, (name, profiles) in zip(axes.flat, panel_data.items()):
        draw_time_series(ax, profiles, step_minutes, labels=labels, colour=None if labels else colour,
                         alpha=1.0 if labels else alpha)
        if limits:
            draw_limits(ax, limits)
        if hline is not None:
            ax.axhline(hline, color=LIMIT, ls="--", lw=1)
        ax.set_title(name); ax.set_ylabel(ylabel)
    for ax in list(axes.flat)[n:]:
        ax.set_visible(False)
    fig.suptitle(title); fig.tight_layout()
    return fig


def plot_lines_vs_x(x, series, xlabel, ylabel, title, hline=None, markers=True):
    """series = {label: y values}; e.g. non-compliant customers vs PV penetration per season."""
    fig, ax = plt.subplots(figsize=(8, 4.5))
    for i, (label, y) in enumerate(series.items()):
        ax.plot(x, y, "o-" if markers else "-", color=CASE_COLOURS[(i + 1) % len(CASE_COLOURS)], lw=2, label=label)
    if hline is not None:
        ax.axhline(hline, color=LIMIT, ls="--", lw=1)
    ax.set_xlabel(xlabel); ax.set_ylabel(ylabel); ax.set_title(title); ax.legend(); fig.tight_layout()
    return fig

# --- Ranked days and grouped results (Tutorial 3) ------------------------------------------------
def plot_pv_day_ranking(pv_profiles_pu, ranked_days, sampled_days, title="PV days ranked by daily peak"):
    """Left: daily PV peak against rank (0 = highest peak), with the simulated days marked.
    Right: the PV profiles of the simulated days. sampled_days = [(rank, day)]."""
    profiles = np.asarray(pv_profiles_pu)
    peaks = profiles.max(axis=1)[ranked_days]
    fig, (left, right) = plt.subplots(1, 2, figsize=(13, 4.2), gridspec_kw={"width_ratios": [1, 1.3]})
    left.plot(np.arange(len(peaks)), peaks, color=INK, lw=1.2)
    left.plot([r for r, _ in sampled_days], [peaks[r] for r, _ in sampled_days], "o", color="#eda100",
              label=f"Simulated ({len(sampled_days)} days)")
    left.set_xlabel("Rank (0 = highest peak)"); left.set_ylabel("Daily PV peak (pu)"); left.legend()
    colours = plt.cm.viridis(np.linspace(0, 0.9, len(sampled_days)))
    for (rank, day), colour in zip(sampled_days, colours):
        right.plot(profiles[day], color=colour, lw=1.2, label=f"rank {rank} (day {day})")
    ticks, text = time_labels(profiles.shape[1], 24 * 60 // profiles.shape[1])
    right.set_xticks(ticks, text, rotation=60); right.set_ylabel("PV output (pu)"); right.set_xlabel("Time (hh:mm)")
    right.legend(fontsize=7, ncol=2, loc="upper left")
    fig.suptitle(title); fig.tight_layout()
    return fig


def plot_metrics_vs_x(table, x_column, metrics, group_column, title, group_labels=None, xlabel=None,
                      hlines=None, ncols=2, group_colours=None):
    """One panel per metric of a results table, one line per group, e.g. every PV mode's highest
    voltage against PV day rank. metrics = {column: axis label}; group_labels = {group: legend
    text}; group_colours = {group: colour}; hlines = {column: value} for a reference line."""
    nrows = int(np.ceil(len(metrics) / ncols))
    fig, axes = plt.subplots(nrows, ncols, figsize=(6.5 * ncols, 3.6 * nrows), squeeze=False)
    groups = list(dict.fromkeys(table[group_column]))
    for ax, (column, label) in zip(axes.flat, metrics.items()):
        for i, group in enumerate(groups):
            rows = table[table[group_column] == group].sort_values(x_column)
            colour = (group_colours or {}).get(group, CASE_COLOURS[i % len(CASE_COLOURS)])
            ax.plot(rows[x_column], rows[column], "o-", ms=4, lw=1.6, color=colour,
                    label=(group_labels or {}).get(group, group))
        if hlines and column in hlines:
            ax.axhline(hlines[column], color=LIMIT, ls="--", lw=1)
        ax.set_xlabel(xlabel or x_column); ax.set_ylabel(label)
    axes.flat[0].legend(fontsize=8)
    for ax in list(axes.flat)[len(metrics):]:
        ax.set_visible(False)
    fig.suptitle(title); fig.tight_layout()
    return fig


def plot_bars(categories, values, ylabel, title, value_format="%.0f", missing_text="below lowest", colours=None,
              notes=None, footnote=None):
    """One bar per category (e.g. hosting capacity per PV mode); None / NaN values are drawn as 0
    and labelled with 'missing_text'. 'notes' = one extra text line per bar, under its label
    (e.g. how many runs passed); 'footnote' = a line of text under the chart."""
    fig, ax = plt.subplots(figsize=(2.2 * len(categories) + 3, 4.6))
    if notes:
        categories = [f"{c}\n{n}" for c, n in zip(categories, notes)]
    values = [None if v is None or v != v else v for v in values]          # v != v is True for NaN
    heights = [0 if v is None else v for v in values]
    bars = ax.bar(categories, heights, color=colours or [CASE_COLOURS[(i + 1) % len(CASE_COLOURS)] for i in range(len(values))])
    ax.bar_label(bars, labels=[missing_text if v is None else value_format % v for v in values], fontsize=9)
    ax.set_ylabel(ylabel); ax.set_title(title)
    if footnote:
        fig.text(0.01, 0.01, footnote, fontsize=8, color=INK, ha="left", va="bottom")
    fig.tight_layout(rect=(0, 0.05 if footnote else 0, 1, 1))
    return fig


def plot_voltage_bands(panel_data, limits=None, step_minutes=30, title="", ncols=2, colour="#2a78d6",
                       band_label="range over all runs", line_label="customer mean over runs"):
    """Customer voltages averaged over randomized runs, with the range seen across all runs.
    panel_data = {panel title: (V_mean, V_min, V_max)}, each customers x steps [pu]: one thin line per
    customer's mean, and a shaded band from the lowest to the highest customer voltage of any run.
    band_label / line_label: legend texts (e.g. for a single run: lowest to highest phase)."""
    n = len(panel_data)
    nrows = int(np.ceil(n / ncols))
    fig, axes = plt.subplots(nrows, ncols, figsize=(6 * ncols, 3.4 * nrows), sharey=True, squeeze=False)
    for ax, (name, (v_mean, v_min, v_max)) in zip(axes.flat, panel_data.items()):
        steps = np.arange(np.asarray(v_mean).shape[1])
        ax.fill_between(steps, np.min(v_min, axis=0), np.max(v_max, axis=0), color=colour, alpha=0.15, lw=0,
                        label=band_label)
        draw_time_series(ax, v_mean, step_minutes, colour=colour, alpha=0.6)
        ax.plot([], [], color=colour, alpha=0.6, label=line_label)
        if limits:
            draw_limits(ax, limits)
        ax.set_title(name); ax.set_ylabel("Customer voltage (pu)")
    axes.flat[0].legend(fontsize=8, loc="lower left")
    for ax in list(axes.flat)[n:]:
        ax.set_visible(False)
    fig.suptitle(title); fig.tight_layout()
    return fig


# --- Spread over randomized runs (Tutorial 4) -----------------------------------------------------
def plot_box_by_group(table, value_column, ylabel, title, x_column="penetration_pct", group_column="pv_mode",
                      group_labels=None, group_colours=None, hline=None, xlabel="PV penetration (% of customers)"):
    """Box plot of one result column: one cluster of boxes per x value (e.g. penetration), one box per
    group (e.g. PV mode) inside it, each box = every row of that x and group (e.g. all day-cases of
    all runs). Boxes show the median, quartiles and whiskers (1.5 x IQR); points beyond are outliers.
    'hline' = reference line (e.g. 100 % rating). Returns None if the column has no values."""
    data = table.dropna(subset=[value_column])
    if data.empty:
        return None
    xs = sorted(data[x_column].dropna().unique())
    groups = list(dict.fromkeys(data[group_column]))
    width = 0.8 / max(len(groups), 1)
    fig, ax = plt.subplots(figsize=(max(7, 1.3 * len(xs) * max(len(groups), 1) / 2 + 3), 4.6))
    for g, group in enumerate(groups):
        rows = data[data[group_column] == group]
        values = [rows.loc[rows[x_column] == x, value_column].values for x in xs]
        positions = [i - 0.4 + width * (g + 0.5) for i in range(len(xs))]
        keep = [(p, v) for p, v in zip(positions, values) if len(v)]
        if not keep:
            continue
        colour = (group_colours or {}).get(group, CASE_COLOURS[g % len(CASE_COLOURS)])
        box = ax.boxplot([v for _, v in keep], positions=[p for p, _ in keep], widths=width * 0.85, patch_artist=True,
                         medianprops=dict(color=INK, lw=1.2), flierprops=dict(marker=".", markersize=3, alpha=0.5),
                         whiskerprops=dict(color=colour), capprops=dict(color=colour))
        for patch in box["boxes"]:
            patch.set(facecolor=colour, alpha=0.55, edgecolor=colour)
        ax.plot([], [], "s", color=colour, alpha=0.7, label=(group_labels or {}).get(group, group))
    if hline is not None:
        ax.axhline(hline, color=LIMIT, ls="--", lw=1)
    ax.set_xticks(range(len(xs)), [f"{x:g}" for x in xs])
    ax.set_xlabel(xlabel); ax.set_ylabel(ylabel); ax.set_title(title)
    ax.legend(fontsize=8)
    fig.tight_layout()
    return fig


# --- Upgrade optimization (optimize.py) ----------------------------------------------------------------
def plot_convergence(series, title="Best compliant plan found so far", ylabel="Score (lower is better)"):
    """Best score after each evaluated plan, one line per method / run: series = {label: array}."""
    fig, ax = plt.subplots(figsize=(8, 4.5))
    for label, values in series.items():
        values = np.asarray(values, dtype=float)
        ax.plot(np.arange(1, len(values) + 1), values, lw=1.8, label=label)
    ax.set_xlabel("Plans evaluated")
    ax.set_ylabel(ylabel)
    ax.set_title(title)
    if len(series) > 1:
        ax.legend()
    fig.tight_layout()
    return fig


def plot_plan_timeline(rows, stage_years, study_years, title="When each upgrade is built", growth_pct=None):
    """A plan over the study years: one bar per upgrade from its build year to the end of the study
    (rows = optimize.PlanEvaluator.plan_builds()), labelled with its cost, and the stage years as
    dashed lines (with the demand multiplier when growth_pct is given)."""
    rows = list(rows)
    fig, ax = plt.subplots(figsize=(9, 1.6 + 0.55 * max(len(rows), 1)))
    colours = {"reconductor": "#7f77dd", "transformer_upsize": "#534ab7", "transformer_tap": "#878787",
               "voltage_regulator": "#d85a30", "capacitor": "#ba7517", "utility_pv": "#1d9e75",
               "inverter_setting": "#2a78d6", "export_limit": "#d4537e", "bess": "#639922"}
    for i, r in enumerate(rows):
        y0 = r["build_year"]
        ax.barh(i, study_years - y0, left=y0, height=0.55, color=colours.get(r["upgrade_type"], "#878787"))
        ax.text(y0 + 0.2, i, f"{r['option_id']} @ {r['site']}  ({r['cost_cad'] / 1e3:,.{1 if r['cost_cad'] < 1e4 else 0}f} k CAD)", va="center",
                fontsize=8.5, color="white" if study_years - y0 > 6 else "black")
    for y in stage_years:
        ax.axvline(y, color="#5f5e5a", ls="--", lw=0.8)
        if growth_pct:
            ax.text(y + 0.1, len(rows) - 0.35, f"demand x{(1 + growth_pct / 100) ** y:.2f}", fontsize=8, color="#5f5e5a")
    if not rows:
        ax.text(study_years / 2, 0, "No upgrade", ha="center", va="center")
    ax.set_xlim(0, study_years)
    ax.set_ylim(-0.6, max(len(rows), 1) - 0.4 + (0.5 if growth_pct else 0))
    ax.set_yticks([])
    ax.invert_yaxis()
    ax.set_xlabel("Study year")
    ax.set_title(title)
    fig.tight_layout()
    return fig


def plot_cost_energy(history, front, marks=None, budget_cad=None, title="Capital cost and DER energy of every plan tried"):
    """Every evaluated plan (compliant = filled, rejected = hollow grey) by capital cost and delivered
    DER energy, the trade-off front of compliant plans, and marked plans: marks = {label: result}."""
    fig, ax = plt.subplots(figsize=(8.5, 5))
    ok = [r for r in history if r["compliant"]]
    bad = [r for r in history if not r["compliant"] and r.get("stage") == "full"]
    if bad:
        ax.scatter([r["capital_cost_cad"] / 1e3 for r in bad], [r["der_energy_kwh_per_year"] / 1e3 for r in bad],
                   s=18, facecolors="none", edgecolors="#b4b2a9", label="Rejected (breaks a limit)")
    if ok:
        ax.scatter([r["capital_cost_cad"] / 1e3 for r in ok], [r["der_energy_kwh_per_year"] / 1e3 for r in ok],
                   s=18, color="#7f9fc6", label="Compliant")
    if front:
        ax.plot([r["capital_cost_cad"] / 1e3 for r in front], [r["der_energy_kwh_per_year"] / 1e3 for r in front],
                "-o", color="#1f4e8c", ms=4, lw=1.5, label="Trade-off front")
    for (label, r), marker, colour in zip((marks or {}).items(), ("*", "D", "s", "^"), ("#d85a30", "#1d9e75", "#7f77dd", "#ba7517")):
        if r is not None:
            ax.scatter([r["capital_cost_cad"] / 1e3], [r["der_energy_kwh_per_year"] / 1e3], marker=marker, s=160,
                       color=colour, edgecolors="black", linewidths=0.6, zorder=5, label=label)
    if budget_cad is not None:
        ax.axvline(budget_cad / 1e3, color="#5f5e5a", ls="--", lw=1, label="Budget")
    ax.set_xlabel("Capital cost (thousand CAD)")
    ax.set_ylabel("Delivered DER energy (MWh per year)")
    ax.set_title(title)
    ax.legend(fontsize=8, loc="lower right")
    fig.tight_layout()
    return fig


def plot_upgrade_map(engine, rows, title="Upgrade plan", labels=False):
    """Network map with the sites of a plan marked: rows = upgrades.plan_rows(); a site is an
    element ('line.x', 'transformer.t'; marked at its first bus) or a bus. Fleet-wide options
    (customer PV settings) are listed in the legend."""
    fig = plot_network_map(engine, title=title, labels=labels)
    ax = fig.axes[0]
    styles = {"reconductor": ("#d85a30", "o"), "transformer_upsize": ("#7f77dd", "s"), "transformer_tap": ("#7f77dd", "v"),
              "voltage_regulator": ("#1d9e75", "D"), "capacitor": ("#ba7517", "^"), "utility_pv": ("#e8b923", "*")}
    shown = set()
    fleet = []
    for r in rows:
        kind, site = r["upgrade_type"], r["site"]
        if kind not in styles:
            fleet.append(r["option"])
            continue
        bus = net.bus_name(net.element_bus(engine, site)) if "." in site else site
        xy = net.bus_xy(engine, bus)
        if xy is None:
            continue
        colour, marker = styles[kind]
        label = kind.replace("_", " ") if kind not in shown else None
        shown.add(kind)
        ax.scatter([xy[0]], [xy[1]], s=170, marker=marker, color=colour, edgecolors="black", linewidths=0.6, zorder=6, label=label)
    for text in fleet:
        ax.scatter([], [], s=0, label=f"All customer PV: {text}")
    ax.legend(fontsize=7, loc="best")
    return fig
