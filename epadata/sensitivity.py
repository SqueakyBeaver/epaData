# NEW FILE (Phase 2): sensitivity and scenario analysis of a saved prediction model.
#
# These tools ask "what does the MODEL predict if one input changes?". They describe the model's
# behaviour. They do not show that changing the input would change real emissions.
#
#   One variable at a time : choose a saved model, a baseline unit and one input. The input is moved from a
#                            minimum to a maximum while every other input stays exactly as it is for the
#                            baseline unit. Each step gives the input, the prediction, the change in tons and
#                            the change in %.
#   Scenarios              : named sets of changes (gross load +10%, heat input -5%, a different fuel,
#                            controls reported, and a combined high-efficiency case) compared with the baseline.
#
# Every input is checked against the range the model was TRAINED on. A value outside it is flagged, because
# a model can only be trusted where it has seen data.
import numpy as np
import pandas as pd

from epadata import prediction as P

MAX_POINTS = 201
PERCENT = "percent"
ABSOLUTE = "absolute"


# ---------------------------------------------------------------------------------------------
# The baseline unit
# ---------------------------------------------------------------------------------------------
def unit_choices(df, limit=100):
    """The units to offer as a baseline: each unit's newest year, the largest CO2 emitters first.
    Returns [(value, label)] where value is 'facility_id:unit_id:year'."""
    if df.empty:
        return []
    latest = df.sort_values("year").groupby("unit_key", as_index=False).tail(1)
    latest = latest.sort_values("co2_mass", ascending=False, na_position="last").head(limit)
    out = []
    for r in latest.itertuples():
        co2 = "no CO2 reported" if pd.isna(r.co2_mass) else f"CO2 {r.co2_mass:,.0f} short tons"
        out.append((f"{r.facility_id}:{r.unit_id}:{r.year}",
                    f"{r.facility_name} (unit {r.unit_id}), {r.state}, {r.primary_fuel or 'fuel unknown'}, {r.year}: {co2}"))
    return out


def parse_unit(text):
    """'123:1:2021' -> (123, '1', 2021), or None if it is not that form."""
    try:
        facility, unit, year = str(text).split(":")
        return int(facility), unit, int(year)
    except (ValueError, TypeError):
        return None


def baseline_row(df, unit_year):
    """The model inputs of one unit in one year (one-row DataFrame with the model's feature columns), or None.
    `df` must be the analysis table of THAT unit only (all its years, so 'CO2 last year' is available)."""
    _, unit_id, year = unit_year
    data = P.build_dataset(df, require_target=False)
    pick = data[(data["unit_id"].astype(str) == unit_id) & (data["year"] == year)]
    return None if pick.empty else pick.iloc[[0]].reset_index(drop=True)


def predict(model, frame):
    """Predicted next-year CO2 (short tons, never negative) for rows of model inputs."""
    return np.clip(np.asarray(model.predict(frame[P.FEATURES]), dtype=float), 0, None)


# ---------------------------------------------------------------------------------------------
# Training-range checks
# ---------------------------------------------------------------------------------------------
def in_range(ranges, variable, value):
    """True if value lies inside what the model was trained on. Unknown ranges count as inside."""
    bounds = (ranges or {}).get("numeric", {}).get(variable)
    if not bounds or value is None or pd.isna(value):
        return True
    return bounds[0] <= value <= bounds[1]


def category_known(ranges, variable, value):
    seen = (ranges or {}).get("categories", {}).get(variable)
    return True if seen is None else value in seen


# ---------------------------------------------------------------------------------------------
# One variable at a time
# ---------------------------------------------------------------------------------------------
def make_grid(baseline_value, mode, low, high, step):
    """The input values to try. Returns (values, error).
       percent mode : baseline x (1 + p/100) for p from low to high in steps of `step` (percent)
       absolute mode: low, low+step, ..., high"""
    if any(v is None for v in (low, high, step)):
        return None, "Enter a minimum, a maximum and a step."
    if step <= 0:
        return None, "The step must be greater than zero."
    if low >= high:
        return None, "The minimum must be below the maximum."
    if (high - low) / step > MAX_POINTS - 1:
        return None, f"That would be more than {MAX_POINTS} points. Use a bigger step."
    steps = np.arange(low, high + step / 2, step)
    if mode == PERCENT:
        if baseline_value is None or pd.isna(baseline_value) or baseline_value == 0:
            return None, ("The baseline value of this input is 0 or missing, so a percentage change means nothing. "
                          "Switch to 'absolute values' and give a minimum and maximum.")
        return baseline_value * (1 + steps / 100.0), None
    return steps, None


def one_at_a_time(model, base, variable, values, ranges):
    """Predictions as `variable` moves through `values`, all other inputs held at the baseline unit's values.
    Returns (table, baseline_prediction). The table has one row per value, with the baseline value included."""
    baseline_value = base.iloc[0][variable]
    baseline_prediction = float(predict(model, base)[0])
    grid = sorted(set(float(v) for v in values) | ({float(baseline_value)} if pd.notna(baseline_value) else set()))
    frame = pd.concat([base] * len(grid), ignore_index=True)
    frame[variable] = grid
    pred = predict(model, frame)
    label, unit = P.NUMERIC_FEATURES[variable]
    table = pd.DataFrame({
        f"{label} ({unit})": grid,
        "Predicted CO2 next year (short tons)": pred,
        "Change from baseline (short tons)": pred - baseline_prediction,
        "Change from baseline (%)": [None if baseline_prediction == 0 else (p - baseline_prediction) / baseline_prediction * 100 for p in pred],
        "Is the baseline value": ["yes" if (pd.notna(baseline_value) and g == float(baseline_value)) else "no" for g in grid],
        "Inside the training range": ["yes" if in_range(ranges, variable, g) else "NO" for g in grid],
    })
    return table, baseline_prediction


# ---------------------------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------------------------
def _scaled(base, variable, percent):
    """base with `variable` changed by percent. A missing value stays missing."""
    out = base.copy()
    value = out.at[0, variable]
    out.at[0, variable] = value * (1 + percent / 100.0) if pd.notna(value) else value
    return out


def _with_category(base, variable, value):
    out = base.copy()
    out.at[0, variable] = value
    return out


def build_scenarios(base, load_pct=10.0, heat_pct=-5.0, fuel=None, controls=None):
    """Named scenarios as [(name, description, changes, frame)] where `changes` is {feature: new value}.
    `controls` is {'so2_control': 'yes'|'no', ...} for the control-technology scenario (only the ones chosen)."""
    controls = {k: v for k, v in (controls or {}).items() if v in ("yes", "no")}
    out = [("Baseline", "The unit as reported", {}, base.copy())]

    def add(name, description, frame, changes):
        out.append((name, description, changes, frame))

    def changed(frame_base, variable, percent):
        return {variable: float(frame_base.at[0, variable] * (1 + percent / 100.0)) if pd.notna(frame_base.at[0, variable]) else None}

    load = _scaled(base, "gross_load", load_pct)
    add(f"Gross load {load_pct:+g}%", f"Gross load changed by {load_pct:+g}%, everything else as the baseline", load,
        changed(base, "gross_load", load_pct))
    heat = _scaled(base, "heat_input", heat_pct)
    add(f"Heat input {heat_pct:+g}%", f"Heat input changed by {heat_pct:+g}%, everything else as the baseline", heat,
        changed(base, "heat_input", heat_pct))
    if fuel and fuel != base.at[0, "primary_fuel"]:
        add(f"Fuel changed to {fuel}", f"Primary fuel changed from {base.at[0, 'primary_fuel']} to {fuel}",
            _with_category(base, "primary_fuel", fuel), {"primary_fuel": fuel})
    effective = {k: v for k, v in controls.items() if v != base.at[0, k]}
    if effective:
        frame = base.copy()
        for k, v in effective.items():
            frame.at[0, k] = v
        names = ", ".join(f"{P.CATEGORICAL_FEATURES[k].lower()}: {v}" for k, v in effective.items())
        add("Control technology changed", f"Set {names}", frame, dict(effective))
    combo = _scaled(_scaled(base, "gross_load", load_pct), "heat_input", heat_pct)
    add("Combined high-efficiency", f"More output for less fuel: gross load {load_pct:+g}% and heat input {heat_pct:+g}% together",
        combo, {**changed(base, "gross_load", load_pct), **changed(base, "heat_input", heat_pct)})
    return out


def compare_scenarios(model, scenarios, ranges):
    """Predict every scenario. Returns a table: scenario, what changed, prediction, change (tons), change (%),
    and a warning when any changed input is outside the training range (or a category was never seen)."""
    frame = pd.concat([s[3] for s in scenarios], ignore_index=True)
    pred = predict(model, frame)
    baseline = float(pred[0])
    rows = []
    for (name, description, changes, _), p in zip(scenarios, pred):
        problems = []
        for variable, value in changes.items():
            if variable in P.NUMERIC_FEATURES:
                if not in_range(ranges, variable, value):
                    low, high = ranges["numeric"][variable]
                    problems.append(f"{P.NUMERIC_FEATURES[variable][0]} = {value:,.0f} is outside the training range ({low:,.0f} to {high:,.0f})")
            elif not category_known(ranges, variable, value):
                problems.append(f"'{value}' was never seen for {P.CATEGORICAL_FEATURES[variable].lower()} in training")
        rows.append({
            "Scenario": name, "What changed": description, "Predicted CO2 next year (short tons)": float(p),
            "Change from baseline (short tons)": float(p) - baseline,
            "Change from baseline (%)": None if baseline == 0 or name == "Baseline" else (float(p) - baseline) / baseline * 100,
            "Outside the training data?": "; ".join(problems) if problems else "no",
        })
    return pd.DataFrame(rows), baseline


# ---------------------------------------------------------------------------------------------
# Charts (Plotly specs; colour placeholders are filled in by the page, as on the Charts tab)
# ---------------------------------------------------------------------------------------------
def curve_chart(table, variable, baseline_input, baseline_prediction, ranges):
    from epadata.charts import _hv, _layout
    label, unit = P.NUMERIC_FEATURES[variable]
    x = table[f"{label} ({unit})"].tolist()
    y = table["Predicted CO2 next year (short tons)"].tolist()
    inside = [v == "yes" for v in table["Inside the training range"]]
    change = table["Change from baseline (short tons)"].tolist()
    pct = table["Change from baseline (%)"].tolist()
    custom = [[_hv(a), _hv(b), _hv(c), "n/a" if d is None else f"{d:+,.1f}%", "inside" if ok else "OUTSIDE the training range"]
              for a, b, c, d, ok in zip(x, y, change, pct, inside)]
    hover = ("<b>" + label + ": %{customdata[0]} " + unit + "</b><br>Predicted next-year CO2: %{customdata[1]} short tons"
             "<br>Change from baseline: %{customdata[2]} short tons (%{customdata[3]})<br>%{customdata[4]}<extra></extra>")
    data = [{"type": "scatter", "mode": "lines", "x": x, "y": y, "line": {"color": "@s1", "width": 2}, "hoverinfo": "skip",
             "name": "Model prediction", "showlegend": False},
            {"type": "scatter", "mode": "markers", "x": [a for a, ok in zip(x, inside) if ok], "y": [b for b, ok in zip(y, inside) if ok],
             "customdata": [c for c, ok in zip(custom, inside) if ok], "hovertemplate": hover,
             "marker": {"size": 8, "color": "@s1"}, "name": "Inside the training range"}]
    if not all(inside):
        data.append({"type": "scatter", "mode": "markers", "x": [a for a, ok in zip(x, inside) if not ok],
                     "y": [b for b, ok in zip(y, inside) if not ok], "customdata": [c for c, ok in zip(custom, inside) if not ok],
                     "hovertemplate": hover, "marker": {"size": 9, "color": "@s4", "symbol": "diamond-open", "line": {"width": 2, "color": "@warnline"}},
                     "name": "OUTSIDE the training range"})
    data.append({"type": "scatter", "mode": "markers", "x": [baseline_input], "y": [baseline_prediction],
                 "marker": {"size": 14, "color": "@s2", "symbol": "star", "line": {"width": 1.5, "color": "@ink"}},
                 "hovertemplate": "<b>Baseline</b><br>" + label + ": " + _hv(baseline_input) + " " + unit
                                  + "<br>Predicted: " + _hv(baseline_prediction) + " short tons<extra></extra>",
                 "name": "Baseline (the unit as reported)"})
    layout = _layout(f"{label} ({unit})", "Predicted CO2 next year (short tons)", height=500)
    layout["legend"]["y"] = -0.25
    shapes = [  # reference lines through the baseline point
        {"type": "line", "xref": "x", "yref": "paper", "x0": baseline_input, "x1": baseline_input, "y0": 0, "y1": 1,
         "line": {"color": "@ink2", "width": 1.5, "dash": "dash"}},
        {"type": "line", "xref": "paper", "yref": "y", "x0": 0, "x1": 1, "y0": baseline_prediction, "y1": baseline_prediction,
         "line": {"color": "@ink2", "width": 1.5, "dash": "dash"}},
    ]
    bounds = (ranges or {}).get("numeric", {}).get(variable)
    if bounds:  # shade the parts of the axis the model never saw during training
        lo, hi = min(x), max(x)
        if lo < bounds[0]:
            shapes.append({"type": "rect", "xref": "x", "yref": "paper", "x0": lo, "x1": min(bounds[0], hi), "y0": 0, "y1": 1,
                           "fillcolor": "@warn", "line": {"width": 0}, "layer": "below"})
        if hi > bounds[1]:
            shapes.append({"type": "rect", "xref": "x", "yref": "paper", "x0": max(bounds[1], lo), "x1": hi, "y0": 0, "y1": 1,
                           "fillcolor": "@warn", "line": {"width": 0}, "layer": "below"})
    layout["shapes"] = shapes
    return {"data": data, "layout": layout}


def scenario_chart(table, baseline_prediction):
    from epadata.charts import _hv, _layout
    names = table["Scenario"].tolist()
    values = table["Predicted CO2 next year (short tons)"].tolist()
    warned = [w != "no" for w in table["Outside the training data?"]]
    pct = [None if pd.isna(x) else x for x in table["Change from baseline (%)"]]   # CHANGED: a missing % shows as n/a, never "nan"
    text = [_hv(v) if p is None else f"{_hv(v)}<br>{p:+,.1f}%" for v, p in zip(values, pct)]
    colours = ["@other" if n == "Baseline" else ("@s4" if w else "@s1") for n, w in zip(names, warned)]
    custom = [[_hv(v), _hv(c), "n/a" if p is None else f"{p:+,.1f}%", d, w] for v, c, p, d, w in
              zip(values, table["Change from baseline (short tons)"], pct, table["What changed"], table["Outside the training data?"])]
    data = [{"type": "bar", "x": names, "y": values, "text": text, "textposition": "outside", "cliponaxis": False,
             "textfont": {"color": "@ink2"}, "marker": {"color": colours, "line": {"width": [2 if w else 0 for w in warned], "color": "@warnline"}},
             "customdata": custom,
             "hovertemplate": "<b>%{x}</b><br>%{customdata[3]}<br>Predicted: %{customdata[0]} short tons"
                              "<br>Change: %{customdata[1]} short tons (%{customdata[2]})<br>Outside training data: %{customdata[4]}<extra></extra>"}]
    layout = _layout("", "Predicted CO2 next year (short tons)", height=480, showlegend=False,
                     margin={"l": 70, "r": 20, "t": 40, "b": 90})
    layout["shapes"] = [{"type": "line", "xref": "paper", "yref": "y", "x0": 0, "x1": 1, "y0": baseline_prediction,
                         "y1": baseline_prediction, "line": {"color": "@ink2", "width": 1.5, "dash": "dash"}}]
    return {"data": data, "layout": layout}


# ---------------------------------------------------------------------------------------------
# Export metadata
# ---------------------------------------------------------------------------------------------
def export_metadata(row, base, unit_text, what, extra=None):
    """Metadata for a sensitivity / scenario export. `row` is the prediction_model row used."""
    from datetime import datetime
    meta = {
        "Analysis date": f"{datetime.now():%Y-%m-%d %H:%M}",
        "Analysis": what,
        "Model": f"{row.name} (saved model {row.id}, experiment {row.experiment})",
        "Target": f"{P.TARGET_LABEL}: the same unit's CO2 in the following year",
        "Baseline unit": unit_text,
        "Baseline inputs": "; ".join(f"{k} = {base.iloc[0][k]}" for k in P.FEATURES),
        "Features": ", ".join(row.features),
        "Model parameters": str(row.params),
        "Training period (target years)": row.train_period,
        "Validation period (target years)": row.validation_period,
        "Test period (target years)": row.test_period,
        "Training data filters": "; ".join(f"{k}: {v}" for k, v in (row.filters or {}).items()),
        "Software": row.software,
        "Interpretation": "Model response only: how the prediction changes when inputs change. It is not evidence "
                          "that changing the input would change real emissions.",
    }
    meta.update(extra or {})
    return meta