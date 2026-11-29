#  tests for the Plotly chart builders (charts.py). They check the numbers inside each figure
# against hand calculations, and that missing values stay gaps and never become 0.
import json

import numpy as np
import pandas as pd
import pytest

from epadata import charts, dataset_builder, summary_stats


def table(session, **filters):
    return dataset_builder.build_analysis_table(session, dataset_builder.Filters(**filters))


INFO = summary_stats.variable_info()


def make(rows):
    """A small analysis-like table: facility_name, unit_id, state, primary_fuel, unit_type, year, values."""
    df = pd.DataFrame(rows)
    for col, default in (("facility_name", "Plant"), ("unit_id", "1"), ("state", "KY"),
                         ("primary_fuel", "Coal"), ("unit_type", "Boiler"), ("facility_id", 1)):
        if col not in df:
            df[col] = default
    return df


def test_line_total_by_year_and_a_gap_stays_a_gap():
    df = make([{"year": 2019, "co2_mass": 10.0, "state": "KY"}, {"year": 2019, "co2_mass": 5.0, "state": "KY"},
               {"year": 2020, "co2_mass": 7.0, "state": "KY"}, {"year": 2020, "co2_mass": 4.0, "state": "OH"},
               {"year": 2021, "co2_mass": np.nan, "state": "OH"}, {"year": 2021, "co2_mass": 1.0, "state": "KY"}])
    r = charts.line_chart(df, "co2_mass", "CO2 mass", "short tons", "state", "sum")
    by = {t["name"]: t for t in r["spec"]["data"]}
    assert by["KY"]["y"] == [15.0, 7.0, 1.0]
    assert by["OH"]["y"] == [None, 4.0, None]        # 2019 had no OH record, 2021 OH value is missing -> gaps, not 0
    json.dumps(r["spec"], allow_nan=False)           # no NaN anywhere: the page's JSON would break


def test_line_pools_the_smallest_groups_into_a_grey_line():
    rows = [{"year": 2020, "co2_mass": float(100 - i), "state": f"S{i}"} for i in range(9)]
    r = charts.line_chart(make(rows), "co2_mass", "CO2", "short tons", "state", "sum")
    names = [t["name"] for t in r["spec"]["data"]]
    assert len(names) == charts.MAX_SERIES + 1 and names[-1].startswith("All other (3 groups)")
    assert r["spec"]["data"][-1]["line"]["color"] == "@other"
    # S0..S5 (100..95) get lines; S6, S7, S8 (94, 93, 92) are pooled: 94 + 93 + 92
    assert r["spec"]["data"][-1]["y"] == [279.0]


def test_line_never_sums_a_ratio():
    df = make([{"year": 2020, "co2_intensity": 1.0}, {"year": 2020, "co2_intensity": 3.0}])
    r = charts.line_chart(df, "co2_intensity", "CO2 intensity", "short tons/MWh", "none", "sum")
    assert r["spec"]["data"][0]["y"] == [2.0]        # the average, not 4
    assert "Average" in r["spec"]["layout"]["yaxis"]["title"]["text"]


def test_bar_ranks_and_reports_counts():
    df = make([{"year": 2020, "co2_mass": 5.0, "state": "KY"}, {"year": 2020, "co2_mass": 9.0, "state": "OH"},
               {"year": 2020, "co2_mass": np.nan, "state": "OH"}, {"year": 2020, "co2_mass": 1.0, "state": "TX"},
               {"year": 2020, "co2_mass": np.nan, "state": "ZZ"}])
    r = charts.bar_chart(df, "co2_mass", "CO2 mass", "short tons", "state", "sum", "top", 2)
    t = r["spec"]["data"][0]
    assert t["y"] == ["OH", "KY"] and t["x"] == [9.0, 5.0]
    assert t["customdata"][0][1:] == [1, 2]              # OH: 1 of 2 unit-years has a value
    assert "Showing 2 of 3" in " ".join(r["notes"])  # ZZ has no value at all, so it cannot be ranked
    low = charts.bar_chart(df, "co2_mass", "CO2 mass", "short tons", "state", "sum", "bottom", 1)
    assert low["spec"]["data"][0]["y"] == ["TX"]


def test_histogram_counts_add_up_and_log_drops_zeros():
    df = make([{"year": 2020, "co2_mass": v} for v in [1, 10, 100, 1000, 0, np.nan]])
    lin = charts.histogram_chart(df, "co2_mass", "CO2", "short tons")
    assert sum(lin["spec"]["data"][0]["y"]) == 5     # one value is missing
    log = charts.histogram_chart(df, "co2_mass", "CO2", "short tons", log=True)
    assert sum(log["spec"]["data"][0]["y"]) == 4     # the 0 cannot be drawn on a log scale
    assert any("0 or less" in n for n in log["notes"])


def test_histogram_with_one_value_or_none():
    one = charts.histogram_chart(make([{"year": 2020, "co2_mass": 5.0}] * 3), "co2_mass", "CO2", "short tons")
    assert one["spec"]["data"][0]["y"] == [3]
    none = charts.histogram_chart(make([{"year": 2020, "co2_mass": np.nan}]), "co2_mass", "CO2", "short tons")
    assert none["empty"]


def test_box_quartiles_match_numpy():
    values = [1, 2, 3, 4, 5, 6, 7, 8, 9, 100]
    r = charts.box_chart(make([{"year": 2020, "co2_mass": float(v)} for v in values]), "co2_mass", "CO2", "short tons", "state")
    t = r["spec"]["data"][0]
    q1, med, q3 = np.percentile(values, [25, 50, 75])
    assert (t["q1"][0], t["median"][0], t["q3"][0]) == (pytest.approx(q1), pytest.approx(med), pytest.approx(q3))
    assert t["upperfence"][0] == 9.0                 # 100 is an outlier beyond 1.5 x IQR, so the whisker stops at 9


def test_scatter_correlation_and_missing():
    df = make([{"year": 2020, "gross_load": float(i), "co2_mass": 2.0 * i} for i in range(1, 11)]
              + [{"year": 2020, "gross_load": 5.0, "co2_mass": np.nan}])
    r = charts.scatter_chart(df, "gross_load", "co2_mass", INFO)
    assert "Pearson r = 1.00" in r["notes"][0]
    assert any("1 unit-years are missing" in n for n in r["notes"])
    assert len(r["table"]) == 10


def test_scatter_colours_at_most_three_groups():
    rows = [{"year": 2020, "gross_load": float(i + 1), "co2_mass": float(i + 2), "state": f"S{i % 5}"} for i in range(20)]
    r = charts.scatter_chart(make(rows), "gross_load", "co2_mass", INFO, color_by="state")
    colours = [t["marker"]["color"] for t in r["spec"]["data"]]
    assert colours[:3] == ["@s1", "@s2", "@s3"] and colours[-1] == "@other" and len(colours) == 4


def test_scatter_samples_large_data_but_keeps_stats_on_all():
    n = charts.SCATTER_POINTS + 500
    df = make([{"year": 2020, "gross_load": float(i + 1), "co2_mass": float(2 * i + 1)} for i in range(n)])
    r = charts.scatter_chart(df, "gross_load", "co2_mass", INFO)
    assert len(r["spec"]["data"][0]["x"]) == charts.SCATTER_POINTS and len(r["table"]) == n


def test_heatmap_is_symmetric_with_ones_on_the_diagonal():
    rng = np.random.default_rng(1)
    base = rng.uniform(1, 10, 50)
    df = make([{"year": 2020, "co2_mass": b, "so2_mass": b * 2 + rng.normal(), "nox_mass": rng.uniform(1, 5),
                "gross_load": b + 1, "heat_input": b * 3, "co2_intensity": rng.uniform(0.5, 1.5),
                "so2_intensity": 1.0, "nox_intensity": rng.uniform(0, 1), "heat_rate": rng.uniform(8, 12),
                "operating_utilization": rng.uniform(0, 1)} for b in base])
    r = charts.heatmap_chart(df, INFO, "pearson")
    z = np.array(r["spec"]["data"][0]["z"], dtype=float)
    assert np.allclose(np.diag(z), 1.0) and np.allclose(z, z.T)
    assert "Spearman" not in r["spec"]["data"][0]["colorbar"]["title"]["text"]
    assert "SO2 intensity" not in r["spec"]["data"][0]["x"]   # constant column: no correlation, so left out
    json.dumps(r["spec"], allow_nan=False)


def test_empty_data_gives_a_message_not_an_error(session):
    df = table(session)
    assert charts.build("line", df, INFO, dict(variable="co2_mass", group_by="none", aggregate="sum"))["empty"]


def test_every_chart_runs_on_the_real_builder_output(small_db):
    df = table(small_db)
    p = dict(variable="co2_mass", group_by="state", aggregate="sum", direction="top", n=5, x_var="gross_load",
             y_var="co2_mass", log=False, log_x=False, log_y=False, method="spearman")
    for chart in charts.CHART_TYPES:
        r = charts.build(chart, df, INFO, p)
        assert r["spec"] or r["empty"], chart
        if r["spec"]:
            json.dumps(r["spec"], allow_nan=False)