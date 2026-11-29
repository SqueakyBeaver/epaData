# NEW: tests for the prediction module. They check the things the assignment cares about: the target
# is really next year's value, nothing from the target year leaks into the features, the split is
# chronological, the scores match hand calculations, and a saved model gives the same answers.
import numpy as np
import pandas as pd
import pytest

from epadata import prediction as P
from epadata.db.models import PredictionModel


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


def test_target_is_the_same_units_next_year_and_lag_is_last_year():
    df = panel(units=2, years=range(2018, 2022))
    d = P.build_dataset(df)
    row = d[(d.unit_key == 0) & (d.year == 2019)].iloc[0]
    co2 = df[df.unit_key == 0].set_index("year")["co2_mass"]
    assert row[P.TARGET] == co2[2020] and row["co2_mass_prev"] == co2[2018] and row["target_year"] == 2020
    assert not ((d.year == 2021).any())             # the last year has no next year, so it is not a row
    assert d.attrs["rows_before_dropping"] == 8 and len(d) == 6


def test_a_gap_year_is_not_bridged():
    df = panel(units=1, years=[2018, 2019, 2021])      # no 2020 report
    d = P.build_dataset(df)
    assert list(d.year) == [2018]                       # 2019 would need 2020; 2021 has no next year


def test_missing_this_year_or_next_year_drops_the_row():
    df = panel(units=1, years=range(2018, 2023))
    df.loc[df.year == 2020, "co2_mass"] = np.nan
    d = P.build_dataset(df)
    assert sorted(d.year) == [2018, 2021]               # 2019's target and 2020's feature are missing


def test_no_feature_comes_from_the_target_year():
    assert P.TARGET not in P.FEATURES
    assert not any(("intensity" in f or "heat_rate" in f or "yoy" in f or "next" in f) for f in P.FEATURES)
    df = panel(units=3, years=range(2018, 2022))
    before = P.build_dataset(df)
    changed = df.copy()
    nxt = changed["year"] == 2020                       # change a year-t+1 input of the 2019 rows...
    changed.loc[nxt, ["gross_load", "heat_input", "so2_mass", "nox_mass", "operating_time"]] *= 100
    after = P.build_dataset(changed)
    cols = [c for c in P.FEATURES if c != "co2_mass_prev"]
    a = before[before.year == 2019][cols].reset_index(drop=True)
    b = after[after.year == 2019][cols].reset_index(drop=True)
    pd.testing.assert_frame_equal(a, b)                 # ...and the 2019 features do not move


def test_split_is_chronological():
    s = P.split_years([2017, 2018, 2019, 2020, 2021], 1, 1)
    assert s == {"train": [2017, 2018, 2019], "validation": [2020], "test": [2021]}
    s = P.split_years(range(2010, 2020), 2, 3)
    assert max(s["train"]) < min(s["validation"]) and max(s["validation"]) < min(s["test"])
    with pytest.raises(ValueError, match="need at least 3"):
        P.split_years([2020, 2021], 1, 1)
    with pytest.raises(ValueError):
        P.split_years([2018, 2019, 2020], 0, 1)


def test_scores_match_hand_calculation():
    m = P.score([100, 200, 0, 400], [110, 180, 10, 400])
    assert m["mae"] == pytest.approx((10 + 20 + 10 + 0) / 4)
    assert m["rmse"] == pytest.approx(np.sqrt((100 + 400 + 100 + 0) / 4))
    assert m["mape"] == pytest.approx((10 / 100 + 20 / 200 + 0) / 3 * 100) and m["mape_n"] == 3   # the 0 is left out
    assert m["r2"] == pytest.approx(1 - 600 / np.sum((np.array([100, 200, 0, 400]) - 175) ** 2))
    assert P.score([], [])["mae"] is None
    assert P.score([5, 5], [5, 5])["r2"] is None        # no spread in the actual values: R squared undefined


def test_experiment_runs_and_the_baselines_are_what_they_say():
    df = panel()
    run = P.run_experiment(df)
    assert run["split"] == {"train": [2017, 2018, 2019], "validation": [2020], "test": [2021]}
    by = {r["key"]: r for r in run["results"]}
    assert set(by) == {"median", "persistence", "ridge", "tree", "forest"}
    d = run["data"]
    test = d[d.target_year == 2021]
    assert by["persistence"]["metrics"]["test"]["mae"] == pytest.approx((test[P.TARGET] - test["co2_mass"]).abs().mean())
    train_median = d[d.target_year.isin([2017, 2018, 2019])][P.TARGET].median()
    assert by["median"]["metrics"]["test"]["mae"] == pytest.approx((test[P.TARGET] - train_median).abs().mean())
    assert run["selected"] in ("ridge", "tree", "forest")
    # on data where every unit grows 5% a year, a model with this year's CO2 must beat "the median"
    assert by[run["selected"]]["metrics"]["test"]["mae"] < by["median"]["metrics"]["test"]["mae"]
    assert all(v >= 0 for v in run["predictions"]["test"]["Ridge regression"])   # never negative emissions


def test_models_cope_with_missing_values_and_unseen_categories():
    run = P.run_experiment(panel())
    d = run["data"].iloc[:3].copy()
    d.loc[d.index[0], "gross_load"] = np.nan
    d.loc[d.index[1], "state"] = "ZZ"                    # a state never seen in training
    for key, model in run["fitted"].items():
        out = model.predict(d[P.FEATURES])
        assert np.isfinite(out).all(), key


def test_the_training_ranges_describe_the_training_years_only():
    run = P.run_experiment(panel())
    d = run["data"]
    train = d[d.target_year.isin(run["split"]["train"])]
    low, high = run["training_ranges"]["numeric"]["co2_mass"]
    assert low == train["co2_mass"].min() and high == train["co2_mass"].max()
    assert run["training_ranges"]["categories"]["state"] == ["KY", "OH", "TX"]


def test_too_little_data_in_a_period_is_refused():
    with pytest.raises(ValueError, match="at least 30"):
        P.run_experiment(panel(units=5))
    with pytest.raises(ValueError, match="consecutive years"):
        P.run_experiment(panel(units=3, years=[2015, 2017, 2019, 2021]))


def test_save_and_load_round_trip(session, tmp_path, monkeypatch):
    monkeypatch.setattr(P, "MODELS_DIR", tmp_path)
    run = P.run_experiment(panel())
    exp = P.save_experiment(session, run, {"Dataset": "test"})
    rows = session.query(PredictionModel).all()
    assert len(rows) == 5 and sum(r.selected for r in rows) == 1
    forest = next(r for r in rows if r.name == "Random forest")
    assert forest.file_name and (tmp_path / forest.file_name).exists()
    assert next(r for r in rows if r.kind == "baseline").file_name is None
    reloaded = P.load_model(forest)
    d = run["data"].tail(10)
    np.testing.assert_allclose(reloaded.predict(d[P.FEATURES]), run["fitted"]["forest"].predict(d[P.FEATURES]))
    assert forest.train_period == "2017-2019" and forest.test_period == "2021" and forest.features == P.FEATURES
    meta = P.export_metadata([r for r in rows if r.experiment == exp], {"Dataset": "test"})
    assert meta["Training period (target years)"] == "2017-2019" and "scikit-learn" in meta["Software"]
    assert len(P.load_predictions(exp)) == 80
    assert [e["experiment"] for e in P.experiments(session)] == [exp]