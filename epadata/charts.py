#  (Phase 2): the interactive charts (Plotly).
#
# Every function here takes the analysis table (one row per unit per year, built by
# dataset_builder.build_analysis_table, optionally with the TRACI impact columns added) and returns
# a "chart result" dictionary:
#     spec   - the Plotly figure ({"data": [...], "layout": {...}}), sent to the page as JSON
#     table  - the numbers behind the chart (a pandas table: shown as a table view and downloadable)
#     notes  - short sentences the page shows under the chart (what was left out, and why)
#     empty  - a message instead of a chart when there is nothing to draw
#
# Colours are NOT written into the figure. They are placeholders such as "@s1" (categorical colour
# number 1) or "@ink", which the page replaces with the light or dark palette. That keeps the colours
# in one place and lets the charts follow the page theme.
#
# Rules that match the rest of the project: missing is not zero (a missing value leaves a gap or is
# left out, and the note says how many), and totals are only offered for variables where adding makes
# sense (intensities and heat rate are averaged, never summed).
import math

import numpy as np
import pandas as pd
from scipy import stats as scipy_stats

from epadata.summary_stats import COMPARE_VARIABLES, GROUP_DIMENSIONS, SUMMABLE, group_labels

CHART_TYPES = {
    "line": "Line: change over time",
    "bar": "Bar: ranking of groups",
    "histogram": "Histogram: distribution",
    "box": "Box plot: spread by group",
    "scatter": "Scatter: two variables",
    "heatmap": "Correlation heat map",
}
MAX_SERIES = 6          # lines per chart; the rest are pooled into one grey "All other" line
SCATTER_SERIES = 3      # colours that stay tellable apart when points overlap; the rest are grey
SCATTER_POINTS = 3000   # at most this many points are drawn (a random sample); stats use all of them
HISTOGRAM_BINS = 40
HEATMAP_VARIABLES = COMPARE_VARIABLES + ("operating_utilization",)


def is_summable(variable):
    """Totals make sense for emission masses, loads and heat input, and for TRACI impact totals."""
    return variable in SUMMABLE or (variable.startswith("impact_") and not variable.endswith("_per_mwh"))


# ---------------------------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------------------------
def _num(df, variable):
    return pd.to_numeric(df[variable], errors="coerce").astype(float)


def _clean(values):
    """A list for JSON: missing / infinite numbers become None (a gap), never 0."""
    out = []
    for v in values:
        out.append(None if v is None or (isinstance(v, float) and not math.isfinite(v)) else
                   (float(v) if isinstance(v, (float, np.floating, int, np.integer)) else v))
    return out


def _aggregate(grouped, how):
    """sum / mean / median of a groupby. An all-missing group stays missing (not 0)."""
    return grouped.sum(min_count=1) if how == "sum" else getattr(grouped, how)()


def _how(aggregate, variable):
    """A total of a ratio is meaningless, so 'sum' falls back to the average for those."""
    return aggregate if aggregate != "sum" or is_summable(variable) else "mean"


def _word(how):
    return {"sum": "Total", "mean": "Average", "median": "Median"}[how]


def _axis(title, **extra):
    axis = {"title": {"text": title, "standoff": 10}, "gridcolor": "@grid", "linecolor": "@grid",
            "zeroline": False, "automargin": True}
    axis.update(extra)
    return axis


def _layout(xtitle, ytitle, **extra):
    layout = {
        "paper_bgcolor": "rgba(0,0,0,0)", "plot_bgcolor": "rgba(0,0,0,0)",
        "font": {"color": "@ink2", "size": 13},
        "margin": {"l": 70, "r": 20, "t": 20, "b": 60},
        "xaxis": _axis(xtitle), "yaxis": _axis(ytitle),
        "hoverlabel": {"font": {"size": 13}},
        "legend": {"orientation": "h", "y": -0.2, "font": {"color": "@ink2"}},
        "height": 480,
    }
    layout.update(extra)
    return layout


def _empty(message):
    return {"spec": None, "table": pd.DataFrame(), "notes": [], "empty": message}


def _result(data, layout, table, notes=()):
    return {"spec": {"data": data, "layout": layout}, "table": table, "notes": list(notes), "empty": None}


def _hv(v):
    """A number as text for hover boxes and bar labels (same style as the tables): 127,100,000 / 12.35 / 0.000412."""
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return "\u2014"
    v = float(v)
    if v == 0:
        return "0"
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    if abs(v) >= 1:
        return f"{v:,.2f}"
    return f"{v:.3g}"


def _lc(label):
    """'Gross load' -> 'gross load', but 'CO2 mass' and 'NOx mass' keep their capitals."""
    return label if label[:2].isupper() else label[:1].lower() + label[1:]


def _log_ticks(axis):
    """Log axes: one labelled tick per power of ten (the in-between ticks only add clutter)."""
    axis["type"] = "log"
    axis["dtick"] = 1


# ---------------------------------------------------------------------------------------------
# Line: one variable over the years, optionally one line per state / fuel / unit type / facility
# ---------------------------------------------------------------------------------------------
def line_chart(df, variable, label, unit, group_by="none", aggregate="sum"):
    how = _how(aggregate, variable)
    work = pd.DataFrame({"year": df["year"], "value": _num(df, variable)})
    notes = []
    if group_by == "none" or group_by in ("year", "unit"):
        work["group"] = "All selected records"
    else:
        work["group"] = group_labels(df, group_by).astype(str)
        order = _aggregate(work.groupby("group")["value"], how).dropna().sort_values(ascending=False)
        keep = list(order.index[:MAX_SERIES])
        rest = len(order) - len(keep)
        work["group"] = work["group"].where(work["group"].isin(keep), f"All other ({rest} groups)")
        if rest > 0:
            notes.append(f"Only the {MAX_SERIES} highest groups get their own line; the other {rest} are pooled "
                         f"into one grey line ({_word(how).lower()} of all their records).")
            keep.append(f"All other ({rest} groups)")
        else:
            work["group"] = work["group"].astype(str)
        work = work[work["group"].isin(keep)]
    table = _aggregate(work.groupby(["year", "group"])["value"], how).unstack("group")
    if group_by not in ("none", "year", "unit") and len(table.columns):
        table = table[[c for c in keep if c in table.columns]]
    table = table.dropna(how="all")
    if table.empty:
        return _empty(f"No record has a value for {_lc(label)}.")
    data = []
    for i, name in enumerate(table.columns):
        color = "@other" if name.startswith("All other (") else f"@s{i + 1}"
        data.append({
            "type": "scatter", "mode": "lines+markers", "name": name,
            "x": [int(y) for y in table.index], "y": _clean(table[name].tolist()),
            "line": {"color": color, "width": 2}, "marker": {"size": 7, "color": color},
            "connectgaps": False, "customdata": [_hv(v) for v in table[name].tolist()],
            "hovertemplate": "<b>%{fullData.name}</b>: %{customdata} " + unit + "<extra></extra>",
        })
    layout = _layout("Year", f"{_word(how)} {_lc(label)} ({unit})",
                     showlegend=len(data) > 1)
    layout["xaxis"]["tickformat"] = "d"
    layout["xaxis"]["dtick"] = 1 if len(table) <= 15 else None
    layout["hovermode"] = "x unified"
    if len(data) > 1:
        notes.append("A gap in a line means that group has no value for that year; it is not zero.")
    out = table.copy()
    out.index = out.index.astype(int)
    out.index.name = "Year"
    return _result(data, layout, out.reset_index(), notes)


# ---------------------------------------------------------------------------------------------
# Bar: ranking. The highest or lowest N groups by total, average or median
# ---------------------------------------------------------------------------------------------
def bar_chart(df, variable, label, unit, group_by="state", aggregate="sum", direction="top", n=10):
    how = _how(aggregate, variable)
    groups = group_labels(df, group_by).astype(str)
    if group_by == "year":
        groups = df["year"].astype(int).astype(str)
    work = pd.DataFrame({"group": groups, "value": _num(df, variable)})
    g = work.groupby("group")["value"]
    ranked = pd.DataFrame({"value": _aggregate(g, how), "with_value": g.count(), "unit_years": g.size()})
    ranked = ranked[ranked["with_value"] > 0].sort_values("value", ascending=(direction == "bottom"))
    total_groups = len(ranked)
    ranked = ranked.head(n)
    if ranked.empty:
        return _empty(f"No record has a value for {_lc(label)}.")
    name = f"{_word(how)} {_lc(label)}"
    data = [{
        "type": "bar", "orientation": "h", "x": _clean(ranked["value"].tolist()), "y": list(ranked.index),
        "marker": {"color": "@s1"}, "cliponaxis": False,
        "text": [_hv(v) for v in ranked["value"]] if len(ranked) <= 20 else None,
        "textposition": "outside", "textfont": {"color": "@ink2"},
        "customdata": [[_hv(v), int(a), int(b)] for v, a, b in zip(ranked["value"], ranked["with_value"], ranked["unit_years"])],
        "hovertemplate": "<b>%{y}</b><br>" + name + ": %{customdata[0]} " + unit
                         + "<br>%{customdata[1]:,} of %{customdata[2]:,} unit-years have a value<extra></extra>",
    }]
    layout = _layout(f"{name} ({unit})", GROUP_DIMENSIONS[group_by], showlegend=False,
                     height=max(320, 70 + 34 * len(ranked)), margin={"l": 70, "r": 70, "t": 20, "b": 60})
    layout["yaxis"]["autorange"] = "reversed"
    layout["yaxis"]["gridcolor"] = "rgba(0,0,0,0)"
    table = ranked.reset_index().rename(columns={
        "group": GROUP_DIMENSIONS[group_by], "value": f"{name} ({unit})",
        "with_value": "Unit-years with a value", "unit_years": "Unit-years"})
    table.insert(0, "Rank", range(1, len(table) + 1))
    notes = []
    if total_groups > len(ranked):
        notes.append(f"Showing {len(ranked)} of {total_groups:,} groups. The data download has the same {len(ranked)}; "
                     "raise the number of groups to see more.")
    if aggregate == "sum" and how != aggregate:
        notes.append(f"A total of {_lc(label)} would add up ratios, so the average is shown instead.")
    return _result(data, layout, table, notes)


# ---------------------------------------------------------------------------------------------
# Histogram: how the unit-year values are distributed
# ---------------------------------------------------------------------------------------------
def histogram_chart(df, variable, label, unit, log=False):
    values = _num(df, variable)
    present = values.dropna()
    notes = []
    missing = len(values) - len(present)
    if missing:
        notes.append(f"{missing:,} unit-years have no value and are not in the histogram.")
    if log:
        zeros = int((present <= 0).sum())
        if zeros:
            notes.append(f"{zeros:,} unit-years with a value of 0 or less cannot be drawn on a log scale and are left out.")
        present = present[present > 0]
    if present.empty:
        return _empty(f"No values to draw for {_lc(label)}.")
    if present.nunique() == 1:
        edges = np.array([present.iloc[0] - 0.5, present.iloc[0] + 0.5])
        counts = np.array([len(present)])
    else:
        source = np.log10(present.to_numpy()) if log else present.to_numpy()
        counts, edges = np.histogram(source, bins=HISTOGRAM_BINS)
    centers = (edges[:-1] + edges[1:]) / 2
    widths = edges[1:] - edges[:-1]
    low, high = (10 ** edges[:-1], 10 ** edges[1:]) if log else (edges[:-1], edges[1:])
    data = [{
        "type": "bar", "x": centers.tolist(), "y": counts.tolist(), "width": (widths * 0.96).tolist(),
        "marker": {"color": "@s1"},
        "customdata": [[_hv(a), _hv(b)] for a, b in zip(low, high)],
        "hovertemplate": "%{customdata[0]} to %{customdata[1]} " + unit
                         + "<br>%{y:,} unit-years<extra></extra>",
    }]
    layout = _layout(f"{label} ({unit})" + (", log scale" if log else ""), "Number of unit-years", showlegend=False)
    if log:  # the axis is log10 of the value; label the ticks with the real numbers
        ticks = list(range(math.floor(edges[0]), math.ceil(edges[-1]) + 1))
        step = max(1, len(ticks) // 8)
        ticks = ticks[::step]
        layout["xaxis"]["tickvals"] = ticks
        layout["xaxis"]["ticktext"] = [_hv(10.0 ** t) for t in ticks]
    table = pd.DataFrame({f"From ({unit})": low, f"To ({unit})": high, "Unit-years": counts})
    if log:
        notes.append("Each bar covers the same ratio (for example 1 to 1.3), so a very skewed variable is readable.")
    return _result(data, layout, table, notes)


# ---------------------------------------------------------------------------------------------
# Box plot: spread of one variable in each group
# ---------------------------------------------------------------------------------------------
def box_chart(df, variable, label, unit, group_by="state", n=10, log=False):
    work = pd.DataFrame({"group": group_labels(df, group_by).astype(str), "value": _num(df, variable)})
    if group_by == "year":
        work["group"] = df["year"].astype(int).astype(str)
    notes = []
    work = work.dropna(subset=["value"])
    if log:
        dropped = int((work["value"] <= 0).sum())
        if dropped:
            notes.append(f"{dropped:,} unit-years with a value of 0 or less cannot be drawn on a log scale and are left out.")
        work = work[work["value"] > 0]
    if work.empty:
        return _empty(f"No values to draw for {_lc(label)}.")
    sizes = work.groupby("group")["value"].size().sort_values(ascending=False)
    chosen = list(sizes.index[:n])
    if len(sizes) > len(chosen):
        notes.append(f"Showing the {len(chosen)} groups with the most records, of {len(sizes):,}.")
    if group_by == "year":
        chosen = sorted(chosen, key=int)
    rows = []
    for name in chosen:
        v = work.loc[work["group"] == name, "value"]
        q1, med, q3 = v.quantile([0.25, 0.5, 0.75])
        iqr = q3 - q1
        lower = v[v >= q1 - 1.5 * iqr].min()   # whiskers reach the furthest value within 1.5 x IQR
        upper = v[v <= q3 + 1.5 * iqr].max()
        rows.append({"Group": name, "Count": int(len(v)), "Min": v.min(), "Lower whisker": lower, "Q1": q1,
                     "Median": med, "Q3": q3, "Upper whisker": upper, "Max": v.max(), "Mean": v.mean()})
    t = pd.DataFrame(rows)
    data = [{
        "type": "box", "x": t["Group"].tolist(), "q1": _clean(t["Q1"]), "median": _clean(t["Median"]),
        "q3": _clean(t["Q3"]), "lowerfence": _clean(t["Lower whisker"]), "upperfence": _clean(t["Upper whisker"]),
        "mean": _clean(t["Mean"]), "boxmean": False, "name": label,
        "marker": {"color": "@s1"}, "line": {"color": "@s1", "width": 2}, "fillcolor": "rgba(42,120,214,0.25)",
        "hoverinfo": "y+x",
    }]
    layout = _layout(GROUP_DIMENSIONS[group_by], f"{label} ({unit})" + (", log scale" if log else ""),
                     showlegend=False)
    if log:
        _log_ticks(layout["yaxis"])
    notes.append("The box is the middle half of the values (Q1 to Q3) with the median inside; the whiskers reach "
                 "the furthest value within 1.5 times that range. Values beyond the whiskers are not drawn.")
    out = t.rename(columns={"Group": GROUP_DIMENSIONS[group_by]})
    return _result(data, layout, out, notes)


# ---------------------------------------------------------------------------------------------
# Scatter: one variable against another (optionally coloured by state / fuel / unit type)
# ---------------------------------------------------------------------------------------------
def scatter_chart(df, x_var, y_var, info, color_by="none", log_x=False, log_y=False):
    xl, xu = info[x_var]
    yl, yu = info[y_var]
    work = pd.DataFrame({
        "x": _num(df, x_var), "y": _num(df, y_var), "year": df["year"],
        "facility": df["facility_name"].astype(str), "unit": df["unit_id"].astype(str),
        "group": group_labels(df, color_by).astype(str) if color_by in ("state", "primary_fuel", "unit_type") else "All",
    })
    notes = []
    both = work.dropna(subset=["x", "y"])
    if len(both) < len(work):
        notes.append(f"{len(work) - len(both):,} unit-years are missing {_lc(xl)} or {_lc(yl)} and are not drawn.")
    drawn = both
    for flag, column, name in ((log_x, "x", xl), (log_y, "y", yl)):
        if flag:
            bad = int((drawn[column] <= 0).sum())
            if bad:
                notes.append(f"{bad:,} unit-years with {_lc(name)} of 0 or less cannot be drawn on a log scale and are left out.")
            drawn = drawn[drawn[column] > 0]
    if len(drawn) < 2:
        return _empty("Fewer than two unit-years have both values, so there is nothing to plot.")
    # how strongly the two move together, from ALL the drawn unit-years (not just the sample)
    pearson = scipy_stats.pearsonr(drawn["x"], drawn["y"])[0] if drawn["x"].nunique() > 1 and drawn["y"].nunique() > 1 else float("nan")
    spearman = scipy_stats.spearmanr(drawn["x"], drawn["y"])[0] if len(drawn) > 2 else float("nan")
    notes.insert(0, f"Correlation of the {len(drawn):,} unit-years drawn: Pearson r = {pearson:.2f}, Spearman rho = {spearman:.2f}. "
                    "A correlation shows that two variables move together, not that one causes the other.")
    shown = drawn.sample(SCATTER_POINTS, random_state=0) if len(drawn) > SCATTER_POINTS else drawn
    if len(drawn) > SCATTER_POINTS:
        notes.append(f"A random sample of {SCATTER_POINTS:,} of the {len(drawn):,} points is drawn so the page stays fast. "
                     "The data download has all of them.")
    if color_by != "none" and shown["group"].nunique() > 1:
        order = drawn["group"].value_counts()
        keep = list(order.index[:SCATTER_SERIES])
        shown = shown.assign(group=shown["group"].where(shown["group"].isin(keep), "All other"))
        names = keep + (["All other"] if (shown["group"] == "All other").any() else [])
        if len(order) > SCATTER_SERIES:
            notes.append(f"Only the {SCATTER_SERIES} groups with the most points get a colour; the rest are grey. "
                         "More colours would be hard to tell apart where points overlap.")
    else:
        names = ["All"]
        shown = shown.assign(group="All")
    data = []
    for i, name in enumerate(names):
        part = shown[shown["group"] == name]
        color = "@other" if name == "All other" else f"@s{i + 1}"
        data.append({
            "type": "scattergl" if len(part) > 1000 else "scatter", "mode": "markers",
            "name": name, "x": part["x"].tolist(), "y": part["y"].tolist(),
            "marker": {"size": 6, "color": color, "opacity": 0.7, "line": {"width": 0}},
            "customdata": [[f, u, int(y), _hv(a), _hv(b)] for f, u, y, a, b in
                           zip(part["facility"], part["unit"], part["year"], part["x"], part["y"])],
            "hovertemplate": "<b>%{customdata[0]}</b> unit %{customdata[1]}, %{customdata[2]}<br>"
                             + xl + ": %{customdata[3]} " + xu + "<br>" + yl + ": %{customdata[4]} " + yu + "<extra></extra>",
        })
    layout = _layout(f"{xl} ({xu})" + (", log scale" if log_x else ""),
                     f"{yl} ({yu})" + (", log scale" if log_y else ""), showlegend=len(data) > 1)
    if log_x:
        _log_ticks(layout["xaxis"])
    if log_y:
        _log_ticks(layout["yaxis"])
    table = drawn.rename(columns={"x": f"{xl} ({xu})", "y": f"{yl} ({yu})", "year": "Year",
                                  "facility": "Facility", "unit": "Unit", "group": "Group"})
    if color_by == "none":
        table = table.drop(columns="Group")
    return _result(data, layout, table.reset_index(drop=True), notes)


# ---------------------------------------------------------------------------------------------
# Correlation heat map
# ---------------------------------------------------------------------------------------------
def heatmap_chart(df, info, method="spearman"):
    cols = [v for v in HEATMAP_VARIABLES if v in df.columns and _num(df, v).nunique() > 1]
    if len(cols) < 2:
        return _empty("Fewer than two variables have varying values, so no correlations can be calculated.")
    numeric = pd.DataFrame({v: _num(df, v) for v in cols})
    corr = numeric.corr(method=method, min_periods=3)
    labels = [info[v][0] for v in cols]
    z = [[None if pd.isna(v) else round(float(v), 3) for v in row] for row in corr.to_numpy()]
    text = [["" if v is None else ("0.00" if abs(v) < 0.005 else f"{v:.2f}") for v in row] for row in z]
    data = [{
        "type": "heatmap", "x": labels, "y": labels, "z": z, "text": text, "texttemplate": "%{text}",
        "zmin": -1, "zmax": 1, "zmid": 0, "xgap": 2, "ygap": 2, "hoverongaps": False,
        "colorscale": [[0, "@div0"], [0.25, "@div1"], [0.5, "@div2"], [0.75, "@div3"], [1, "@div4"]],
        "colorbar": {"title": {"text": f"{method.title()} correlation"}, "tickfont": {"color": "@ink2"}},
        "hovertemplate": "%{y}<br>vs %{x}<br>r = %{z:.2f}<extra></extra>",
    }]
    layout = _layout("", "", showlegend=False, height=620, margin={"l": 190, "r": 20, "t": 20, "b": 170})
    layout["xaxis"] = {"tickangle": -40, "automargin": True, "showgrid": False}
    layout["yaxis"] = {"autorange": "reversed", "automargin": True, "showgrid": False}
    notes = [f"{method.title()} correlation between every pair of variables, using the unit-years that have both values. "
             "+1 means they rise together, -1 means one rises as the other falls, 0 means no linear (Pearson) or "
             "rank (Spearman) relationship.",
             "Variables that come from the same numbers (for example CO2 and heat input) correlate strongly by construction."]
    if method == "spearman":
        notes.append("Spearman compares ranks, so a few very large units do not dominate the result.")
    table = corr.copy()
    table.index = labels
    table.columns = labels
    return _result(data, layout, table.round(4).reset_index().rename(columns={"index": "Variable"}), notes)


# ---------------------------------------------------------------------------------------------
# One entry point for the page
# ---------------------------------------------------------------------------------------------
def build(chart, df, info, p):
    """p holds the choices: variable, group_by, aggregate, direction, n, x_var, y_var, log, log_x, log_y, method."""
    if df.empty:
        return _empty("No records match these filters, so there is nothing to draw.")
    label, unit = info[p["variable"]]
    if chart == "line":
        return line_chart(df, p["variable"], label, unit, p["group_by"], p["aggregate"])
    if chart == "bar":
        return bar_chart(df, p["variable"], label, unit, p["group_by"], p["aggregate"], p["direction"], p["n"])
    if chart == "histogram":
        return histogram_chart(df, p["variable"], label, unit, p["log"])
    if chart == "box":
        return box_chart(df, p["variable"], label, unit, p["group_by"], p["n"], p["log"])
    if chart == "scatter":
        return scatter_chart(df, p["x_var"], p["y_var"], info, p["group_by"], p["log_x"], p["log_y"])
    if chart == "heatmap":
        return heatmap_chart(df, info, p["method"])
    raise ValueError(chart)