# NEW: tests for sensitivity.py (self-contained: it builds its own small made-up table). They check the grid, that other inputs are held fixed, the percent formula,
# the out-of-range warnings, and that the charts carry the baseline marker and reference lines.
import json

import numpy as np
import pandas as pd
import pytest

from epadata import prediction as P
from epadata import sensitivity as S


def panel(units=40, years=range(2016, 2022), seed=0):
    """A synthetic analysis table: each unit's CO2 grows by about 5% a year (plus noise)."""
    rng = np.random.default_rng(seed)
    rows = []
    for u in range(units):
        base = rng.uniform(1e4, 1e6)
        for i, y in enumerate(years):
            co2 = base * 1.05 ** i * rng.uniform(0.95, 1.05)
            rows.append({"unit_key": u, "year": y, "facility_name": f"Plant {u}", "unit_id": "1",
                         "state": ["KY", "OH", "TX"][u % 3], "primary_fuel": ["Coal", "Gas"][u % 2],
                         "unit_type": "Boiler", "co2_mass": co2, "so2_mass": co2 * 0.001, "nox_mass": co2 * 0.002,
                         "gross_load": co2 * 1.1, "heat_input": co2 * 10, "operating_time": 5000.0 + u,
                         "so2_controls": "Scrubber" if u % 4 == 0 else None, "nox_controls": None, "pm_controls": ""})
    return pd.DataFrame(rows)


@pytest.fixture(scope="module")
def trained():
    df = panel(units=40, years=range(2014, 2022))
    run = P.run_experiment(df, validation_years=1, test_years=1)
    model = run["fitted"]["ridge"] if "ridge" in run["fitted"] else next(iter(run["fitted"].values()))
    one = df[df.unit_key == 3].copy()
    one["facility_id"] = 3
    base = S.baseline_row(one, (3, "1", 2021))
    return model, base, run["training_ranges"]


class Linear:
    """A stand-in model: prediction = 2 x gross load, so expected results are easy to check by hand."""
    def predict(self, frame):
        return frame["gross_load"].to_numpy() * 2


def test_parse_unit():
    assert S.parse_unit("12:1A:2021") == (12, "1A", 2021)
    assert S.parse_unit("nonsense") is None and S.parse_unit(None) is None


def test_grid_percent_absolute_and_errors():
    v, e = S.make_grid(100, S.PERCENT, -10, 10, 10)
    assert e is None and list(np.round(v, 6)) == [90, 100, 110]
    v, e = S.make_grid(100, S.ABSOLUTE, 50, 70, 10)
    assert list(v) == [50, 60, 70]
    for args in [(100, S.PERCENT, 5, 1, 1), (100, S.PERCENT, 0, 10, 0), (0, S.PERCENT, -10, 10, 5),
                 (100, S.ABSOLUTE, 0, 1e6, 1), (100, S.ABSOLUTE, None, 5, 1)]:
        assert S.make_grid(*args)[0] is None and S.make_grid(*args)[1]


def test_one_at_a_time_holds_everything_else_and_uses_the_percent_formula(trained):
    _, base, ranges = trained
    base = base.copy(); base["gross_load"] = 1000.0
    table, p0 = S.one_at_a_time(Linear(), base, "gross_load", [800, 1200], ranges)
    col = table.columns[0]
    assert p0 == 2000 and list(table[col]) == [800, 1000, 1200]       # baseline value is always included
    assert list(table["Change from baseline (%)"]) == [-20, 0, 20]
    assert list(table["Change from baseline (short tons)"]) == [-400, 0, 400]
    assert list(table["Is the baseline value"]) == ["no", "yes", "no"]


def test_scenarios_and_warnings(trained):
    _, base, ranges = trained
    base = base.copy(); base["gross_load"] = 1000.0; base["heat_input"] = 500.0
    scen = S.build_scenarios(base, 10, -5, fuel="Wood", controls={"so2_control": "yes"})
    names = [s[0] for s in scen]
    assert names[0] == "Baseline" and "Combined high-efficiency" in names and "Fuel changed to Wood" in names
    assert "Control technology changed" in names
    table, p0 = S.compare_scenarios(Linear(), scen, ranges)
    load = table[table.Scenario.str.startswith("Gross load")].iloc[0]
    assert load["Change from baseline (%)"] == pytest.approx(10.0)       # (scenario - baseline) / baseline x 100
    assert pd.isna(table.iloc[0]["Change from baseline (%)"])
    wood = table[table.Scenario.str.startswith("Fuel")].iloc[0]
    assert "never seen" in wood["Outside the training data?"]


def test_out_of_range_input_is_flagged(trained):
    _, base, ranges = trained
    high = ranges["numeric"]["gross_load"][1] * 10
    base = base.copy(); base["gross_load"] = high
    scen = S.build_scenarios(base, 10, -5)
    table, _ = S.compare_scenarios(Linear(), scen, ranges)
    assert "outside the training range" in table.iloc[1]["Outside the training data?"]
    assert not S.in_range(ranges, "gross_load", high) and S.in_range(ranges, "gross_load", ranges["numeric"]["gross_load"][0])


def test_a_real_pipeline_model_predicts_without_error(trained):
    model, base, ranges = trained
    table, p0 = S.one_at_a_time(model, base, "heat_input", S.make_grid(base.iloc[0]["heat_input"], S.PERCENT, -50, 50, 25)[0], ranges)
    assert len(table) == 5 and (table.iloc[:, 1] >= 0).all() and p0 >= 0


def test_charts_have_baseline_marker_reference_lines_and_warning_shading(trained):
    _, base, ranges = trained
    base = base.copy(); base["gross_load"] = 1000.0
    low, high = ranges["numeric"]["gross_load"]
    values = [low / 2, 1000, high * 2]
    table, p0 = S.one_at_a_time(Linear(), base, "gross_load", values, ranges)
    spec = S.curve_chart(table, "gross_load", 1000.0, p0, ranges)
    text = json.dumps(spec)
    assert "@warn" in text and "star" in text and '"dash"' in text
    scen_table, p0 = S.compare_scenarios(Linear(), S.build_scenarios(base), ranges)
    bars = S.scenario_chart(scen_table, p0)
    assert bars["data"][0]["type"] == "bar" and len(bars["data"][0]["x"]) == len(scen_table)