# NEW FILE (Phase 2): the prediction module (scikit-learn).
#
# THE QUESTION:  "From what a unit reported in one year, how much CO2 will it report NEXT year?"
#
#   Target   : co2_mass of the SAME unit in the following year (short tons).
#   Features : only what is known at the end of year t:
#                this year's CO2, SO2, NOx, gross load, heat input and operating time,
#                last year's CO2 (year t-1, a "previous-period value"),
#                fuel, unit type, state, and whether the unit reports SO2 / NOx / PM controls.
#
# PREVENTING TARGET LEAKAGE (the assignment requires it):
#   * Nothing from year t+1 is ever a feature. The only year-t+1 number is the target itself.
#   * Intensities and heat rate are NOT features, because they are ratios of the same-year numbers
#     (CO2 / load) and a ratio built from the target year would reveal it. This model uses only
#     year-t values, but keeping the feature list to plain inputs also keeps the sensitivity analysis clean.
#   * The split is by TIME: earlier target years train, a later one validates, the latest tests.
#     A random split would let the model learn from the future of the very units it is tested on.
#   * Everything that learns from data (median imputing, scaling, one-hot categories) is inside the
#     scikit-learn Pipeline and is fitted on the training years only.
#
# THE COMPARISON (the assignment wants a simple baseline and at least two models):
#   Baselines : "median"      always predict the training-period median
#               "persistence" predict next year = this year (hard to beat: units change slowly)
#   Models    : Ridge regression, decision tree, random forest
#   The model chosen as "best" is chosen on the VALIDATION period. The TEST period is looked at once.
import json
import math
import uuid
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import sklearn
from scipy import sparse  # noqa: F401  (OneHotEncoder may return a sparse matrix)
from sklearn.compose import ColumnTransformer, TransformedTargetRegressor
from sklearn.ensemble import RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler
from sklearn.tree import DecisionTreeRegressor

from epadata.dataset_builder import ANALYSIS_VERSION

TARGET = "co2_mass_next_year"
TARGET_LABEL = "Next year's CO2 mass (short tons)"
MODELS_DIR = Path(__file__).parent / "data" / "models"
SOFTWARE = f"{ANALYSIS_VERSION}; scikit-learn {sklearn.__version__}; pandas {pd.__version__}"

# feature -> (label, unit)
NUMERIC_FEATURES = {
    "co2_mass": ("CO2 mass this year", "short tons"),
    "so2_mass": ("SO2 mass this year", "short tons"),
    "nox_mass": ("NOx mass this year", "short tons"),
    "gross_load": ("Gross load this year", "MWh"),
    "heat_input": ("Heat input this year", "MMBtu"),
    "operating_time": ("Operating time this year", "hours"),
    "co2_mass_prev": ("CO2 mass last year", "short tons"),
}
CATEGORICAL_FEATURES = {
    "primary_fuel": "Primary fuel",
    "unit_type": "Unit type",
    "state": "State",
    "so2_control": "Reports SO2 controls",
    "nox_control": "Reports NOx controls",
    "pm_control": "Reports PM controls",
}
FEATURES = list(NUMERIC_FEATURES) + list(CATEGORICAL_FEATURES)

MODEL_NAMES = {
    "median": "Median baseline",
    "persistence": "Persistence baseline (next year = this year)",
    "ridge": "Ridge regression",
    "tree": "Decision tree",
    "forest": "Random forest",
}
BASELINES = ("median", "persistence")
MODELS = ("ridge", "tree", "forest")
MIN_ROWS = 30  # per period; fewer than this and the numbers are not worth reporting


# ---------------------------------------------------------------------------------------------
# 1. The modelling table: one row per unit per year t, with the year t+1 CO2 as the target
# ---------------------------------------------------------------------------------------------
def build_dataset(df, require_target=True):
    """From an analysis table (dataset_builder.build_analysis_table) to the modelling table.

    A row needs this year's CO2 and next year's CO2 (the unit must report in consecutive years;
    not required when require_target is False).
    Rows missing either are dropped and counted; other missing features are filled later, inside the
    pipeline, using the training years only.
    """
    keep = ["unit_key", "year", "facility_name", "unit_id", "state", "primary_fuel", "unit_type",
            "co2_mass", "so2_mass", "nox_mass", "gross_load", "heat_input", "operating_time",
            "so2_controls", "nox_controls", "pm_controls"]
    base = df[keep].copy()
    nxt = df[["unit_key", "year", "co2_mass"]].copy()
    nxt["year"] = nxt["year"] - 1                       # the value reported in year+1, lined up with year
    nxt = nxt.rename(columns={"co2_mass": TARGET})
    prv = df[["unit_key", "year", "co2_mass"]].copy()
    prv["year"] = prv["year"] + 1                       # the value reported in year-1, lined up with year
    prv = prv.rename(columns={"co2_mass": "co2_mass_prev"})
    data = base.merge(nxt, on=["unit_key", "year"], how="left").merge(prv, on=["unit_key", "year"], how="left")
    total = len(data)
    # require_target=False is for the sensitivity analysis: the newest year of a unit has no "next year" yet,
    # but its features are exactly what we want to feed the model.
    data = (data.dropna(subset=["co2_mass", TARGET]) if require_target else data).copy()
    for pollutant in ("so2", "nox", "pm"):
        text = data[f"{pollutant}_controls"].astype("string").fillna("").str.strip()
        data[f"{pollutant}_control"] = np.where(text != "", "yes", "no")
    for column in ("primary_fuel", "unit_type", "state"):
        data[column] = data[column].astype("string").fillna("Unknown").replace("", "Unknown").astype(str)
    data["target_year"] = data["year"] + 1
    data.attrs["rows_before_dropping"] = total
    return data.reset_index(drop=True)


def split_years(target_years, validation_years=1, test_years=1):
    """Chronological split of the TARGET years: oldest train, then validation, newest test.
    Returns {"train": [...], "validation": [...], "test": [...]} or raises ValueError."""
    years = sorted(set(int(y) for y in target_years))
    if validation_years < 1 or test_years < 1:
        raise ValueError("Use at least one validation year and one test year.")
    if len(years) < validation_years + test_years + 1:
        raise ValueError(
            f"Only {len(years)} target year(s) are available ({', '.join(map(str, years)) or 'none'}); "
            f"need at least {validation_years + test_years + 1} (training, validation and test). "
            "Load more years, or widen the year filter.")
    test = years[-test_years:]
    validation = years[-(test_years + validation_years):-test_years]
    train = years[:-(test_years + validation_years)]
    return {"train": train, "validation": validation, "test": test}


def period_text(years):
    return "none" if not years else (str(years[0]) if len(years) == 1 else f"{years[0]}-{years[-1]}")


# ---------------------------------------------------------------------------------------------
# 2. The models
# ---------------------------------------------------------------------------------------------
def _signed_log(x):
    """log(1 + |x|) with the sign kept. Emissions span many orders of magnitude; on a log scale the
    relationships are far easier for a linear model, and a few giant units stop dominating."""
    return np.sign(x) * np.log1p(np.abs(x))


def _make_pipeline(estimator, scale):
    numeric = [
        ("log", FunctionTransformer(_signed_log, feature_names_out="one-to-one")),
        ("fill", SimpleImputer(strategy="median", add_indicator=True)),
    ]
    if scale:
        numeric.append(("scale", StandardScaler()))
    columns = ColumnTransformer([
        ("numeric", Pipeline(numeric), list(NUMERIC_FEATURES)),
        ("categorical", OneHotEncoder(handle_unknown="ignore"), list(CATEGORICAL_FEATURES)),
    ])
    # The target is also modelled on a log scale and converted back to tons for every score.
    return TransformedTargetRegressor(
        regressor=Pipeline([("columns", columns), ("model", estimator)]),
        func=np.log1p, inverse_func=np.expm1, check_inverse=False)


def make_model(key):
    if key == "ridge":
        return _make_pipeline(Ridge(alpha=1.0), scale=True)
    if key == "tree":
        return _make_pipeline(DecisionTreeRegressor(max_depth=8, min_samples_leaf=20, random_state=0), scale=False)
    if key == "forest":
        return _make_pipeline(RandomForestRegressor(n_estimators=100, max_depth=12, min_samples_leaf=10,
                                                    n_jobs=1, random_state=0), scale=False)
    raise ValueError(key)


def model_params(key):
    """The settings of the final estimator, as plain JSON (for the saved metadata and the exports)."""
    if key in BASELINES:
        return {"rule": "median of the training years' targets" if key == "median" else "prediction = this year's CO2"}
    estimator = make_model(key).regressor.named_steps["model"]
    params = {k: v for k, v in estimator.get_params().items() if isinstance(v, (int, float, str, bool, type(None)))}
    params.update(target_transform="log(1 + y), converted back to tons", numeric_transform="signed log(1 + |x|)",
                  missing_values="training-period median, plus a 'was missing' flag",
                  categories="one-hot (unseen categories ignored)")
    return params


# ---------------------------------------------------------------------------------------------
# 3. Scoring
# ---------------------------------------------------------------------------------------------
def score(actual, predicted):
    """MAE, RMSE, R-squared and MAPE, all in tons (MAPE in %). MAPE leaves out actual values of 0,
    where a percentage is undefined, and says how many."""
    actual = np.asarray(actual, dtype=float)
    predicted = np.asarray(predicted, dtype=float)
    ok = np.isfinite(actual) & np.isfinite(predicted)
    actual, predicted = actual[ok], predicted[ok]
    n = len(actual)
    if n == 0:
        return {"n": 0, "mae": None, "rmse": None, "r2": None, "mape": None, "mape_n": 0}
    nonzero = actual != 0
    out = {
        "n": int(n),
        "mae": float(mean_absolute_error(actual, predicted)),
        "rmse": float(math.sqrt(mean_squared_error(actual, predicted))),
        "r2": float(r2_score(actual, predicted)) if n > 1 and np.var(actual) > 0 else None,
        "mape": float(np.mean(np.abs((actual[nonzero] - predicted[nonzero]) / actual[nonzero])) * 100) if nonzero.any() else None,
        "mape_n": int(nonzero.sum()),
    }
    return out


def _clip(pred):
    return np.clip(np.asarray(pred, dtype=float), 0, None)  # emissions cannot be negative


# ---------------------------------------------------------------------------------------------
# 4. Run one experiment (all baselines and models, on the same split)
# ---------------------------------------------------------------------------------------------
def run_experiment(df, validation_years=1, test_years=1, model_keys=MODELS):
    """Train and evaluate. Returns a dict with:
       data / split / rows        what was used
       results                    one dict per baseline or model (metrics for train, validation and test)
       predictions                a table of actual and predicted values for the validation and test rows
       fitted                     the fitted pipelines (trained on the TRAINING years only)
       training_ranges            what the training data covered (for out-of-range warnings later)
       selected                   key of the best model on the VALIDATION period
       notes                      things the page must say
    """
    data = build_dataset(df)
    notes = []
    dropped = data.attrs.get("rows_before_dropping", len(data)) - len(data)
    if dropped:
        notes.append(f"{dropped:,} unit-years were left out because this year's or next year's CO2 is missing "
                     "(including the last year of each unit, which has no next year to predict).")
    if data.empty:
        raise ValueError("No unit has CO2 in two consecutive years, so there is nothing to predict.")
    split = split_years(data["target_year"].unique(), validation_years, test_years)
    parts = {name: data[data["target_year"].isin(years)] for name, years in split.items()}
    for name, part in parts.items():
        if len(part) < MIN_ROWS:
            raise ValueError(f"The {name} period ({period_text(split[name])}) has only {len(part)} unit-years; "
                             f"at least {MIN_ROWS} are needed. Widen the filters or load more data.")
    train = parts["train"]
    y_train = train[TARGET].to_numpy(dtype=float)

    results, fitted = [], {}
    preds = {name: part[["facility_name", "unit_id", "state", "year", "target_year", TARGET]].copy()
             for name, part in parts.items() if name != "train"}

    def record(key, predict):
        metrics = {}
        for name, part in parts.items():
            p = _clip(predict(part))
            metrics[name] = score(part[TARGET], p)
            if name != "train":
                preds[name][MODEL_NAMES[key]] = p
        results.append({"key": key, "name": MODEL_NAMES[key], "kind": "baseline" if key in BASELINES else "model",
                        "metrics": metrics, "params": model_params(key)})

    median = float(np.median(y_train))
    record("median", lambda part: np.full(len(part), median))
    record("persistence", lambda part: part["co2_mass"].to_numpy(dtype=float))
    for key in model_keys:
        model = make_model(key)
        model.fit(train[FEATURES], y_train)
        fitted[key] = model
        record(key, lambda part, m=model: m.predict(part[FEATURES]))

    trained = [r for r in results if r["kind"] == "model"]
    selected = min(trained, key=lambda r: (r["metrics"]["validation"]["mae"] is None,
                                           r["metrics"]["validation"]["mae"] or 0))["key"] if trained else None
    persistence = next(r for r in results if r["key"] == "persistence")
    best = next((r for r in results if r["key"] == selected), None)
    if best:
        if best["metrics"]["test"]["mae"] is not None and persistence["metrics"]["test"]["mae"] is not None \
                and best["metrics"]["test"]["mae"] >= persistence["metrics"]["test"]["mae"]:
            notes.append(f"On the test period, '{best['name']}' did NOT beat the persistence baseline "
                         "(next year = this year). That is a real result: CO2 from one year to the next changes "
                         "slowly, so a model needs to learn something beyond 'about the same as this year'.")
        else:
            notes.append(f"On the test period, '{best['name']}' has a lower error than the persistence baseline.")

    ranges = {"numeric": {}, "categories": {}}
    for column in NUMERIC_FEATURES:
        values = pd.to_numeric(train[column], errors="coerce").dropna()
        ranges["numeric"][column] = ([float(values.min()), float(values.max())] if len(values) else None)
    for column in CATEGORICAL_FEATURES:
        ranges["categories"][column] = sorted(train[column].astype(str).unique().tolist())

    return {
        "data": data, "split": split, "rows": {k: len(v) for k, v in parts.items()},
        "results": results, "predictions": preds, "fitted": fitted, "training_ranges": ranges,
        "selected": selected, "notes": notes,
    }


def model_ranking_table(results):
    """A flat table (one row per model and period) for the page and the export."""
    rows = []
    for r in results:
        for period in ("train", "validation", "test"):
            m = r["metrics"][period]
            rows.append({"Model": r["name"], "Type": r["kind"], "Period": period, "Unit-years": m["n"],
                         "MAE (short tons)": m["mae"], "RMSE (short tons)": m["rmse"],
                         "R squared": m["r2"], "MAPE (%)": m["mape"]})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------------------------
# 5. Saving and loading (joblib file + a row in the database for each model)
# ---------------------------------------------------------------------------------------------
def save_experiment(session, run, filters_text, experiment=None, now=None):
    """Write each trained model to a joblib file and every baseline/model to the prediction_model table.
    Also writes the validation and test predictions next to them (for the page's charts and downloads).
    Returns the experiment id."""
    from epadata.db.models import PredictionModel
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    experiment = experiment or uuid.uuid4().hex[:10]
    now = now or datetime.now()
    split = run["split"]
    periods = {k: period_text(v) for k, v in split.items()}
    for result in run["results"]:
        file_name = None
        row = PredictionModel(
            experiment=experiment, created_at=now, name=result["name"], kind=result["kind"], target=TARGET,
            features=list(FEATURES) if result["kind"] == "model" else (["co2_mass"] if result["key"] == "persistence" else []),
            params=result["params"], train_period=periods["train"], validation_period=periods["validation"],
            test_period=periods["test"], row_counts=run["rows"], metrics=result["metrics"], filters=filters_text,
            training_ranges=run["training_ranges"], software=SOFTWARE, file_name=None,
            selected=(result["key"] == run["selected"]),
        )
        session.add(row)
        session.flush()
        if result["kind"] == "model":
            file_name = f"model_{row.id}_{result['key']}.joblib"
            joblib.dump({"model": run["fitted"][result["key"]], "features": FEATURES, "key": result["key"],
                         "training_ranges": run["training_ranges"], "target": TARGET, "software": SOFTWARE},
                        MODELS_DIR / file_name)
            row.file_name = file_name
    session.commit()
    table = pd.concat(
        [p.assign(period=name) for name, p in run["predictions"].items()], ignore_index=True)
    table.to_csv(MODELS_DIR / f"experiment_{experiment}_predictions.csv.gz", index=False)
    return experiment


def load_predictions(experiment):
    path = MODELS_DIR / f"experiment_{experiment}_predictions.csv.gz"
    return pd.read_csv(path) if path.exists() else pd.DataFrame()


def load_model(row):
    """The saved scikit-learn pipeline for a prediction_model row, or None for a baseline / missing file.
    (joblib files are Python pickles: only load files this application wrote.)"""
    if not row.file_name:
        return None
    path = MODELS_DIR / row.file_name
    return joblib.load(path)["model"] if path.exists() else None


def experiments(session):
    """Past experiments, newest first: [{'experiment','created_at','selected','test_period', ...}]."""
    from sqlalchemy import select
    from epadata.db.models import PredictionModel
    rows = session.scalars(select(PredictionModel).order_by(PredictionModel.created_at.desc(), PredictionModel.id)).all()
    out, seen = [], {}
    for r in rows:
        if r.experiment not in seen:
            seen[r.experiment] = {"experiment": r.experiment, "created_at": r.created_at, "train": r.train_period,
                                  "validation": r.validation_period, "test": r.test_period, "rows": r.row_counts,
                                  "filters": r.filters, "selected": None}
            out.append(seen[r.experiment])
        if r.selected:
            seen[r.experiment]["selected"] = r.name
    return out


# ---------------------------------------------------------------------------------------------
# 6. Export metadata and charts
# ---------------------------------------------------------------------------------------------
def export_metadata(rows, filters_text):
    """What the assignment lists for reproducibility: date, filters, model name, features, parameters,
    training and testing periods, software version. `rows` are prediction_model rows of ONE experiment."""
    first = rows[0]
    meta = {
        "Analysis date": f"{first.created_at:%Y-%m-%d %H:%M}",
        "Experiment": first.experiment,
        "Target": f"{TARGET_LABEL}: the same unit's CO2 in the following year",
        "Filters": "; ".join(f"{k}: {v}" for k, v in (filters_text or {}).items()),
        "Training period (target years)": first.train_period,
        "Validation period (target years)": first.validation_period,
        "Test period (target years)": first.test_period,
        "Unit-years": ", ".join(f"{k} {v:,}" for k, v in first.row_counts.items()),
        "Features": ", ".join(FEATURES),
        "Leakage rule": "no feature comes from the target year; all fitting is on the training years only",
        "Software": first.software,
        "Metrics": "MAE and RMSE in short tons; R squared; MAPE in % (actual values of 0 left out)",
    }
    for row in rows:
        meta[f"Model: {row.name}"] = json.dumps(row.params, default=str)
    return meta


def charts_for(rows, predictions):
    """Plotly specs for the results page: (1) error of every model, (2) predicted vs actual for the chosen model.
    Colour placeholders ('@s1' ...) are filled in by the page, as on the Charts tab."""
    from epadata.charts import _axis, _hv, _layout, _log_ticks
    names = [r.name for r in rows]
    wrap = lambda name: name if len(name) < 24 else name.replace(" (", "<br>(")  # noqa: E731
    bars = []
    for period, colour, label in (("validation", "@s1", "Validation"), ("test", "@s2", "Test")):
        values = [r.metrics[period]["mae"] for r in rows]
        bars.append({
            "type": "bar", "name": f"{label} period", "x": [wrap(n) for n in names],
            "y": [None if v is None else float(v) for v in values], "marker": {"color": colour},
            "customdata": [_hv(v) for v in values],
            "hovertemplate": "<b>%{x}</b><br>" + label + " MAE: %{customdata} short tons<extra></extra>",
        })
    mae_layout = _layout("", "Mean absolute error (short tons, lower is better)", barmode="group", height=440)
    mae_layout["xaxis"]["automargin"] = True
    out = {"mae": {"data": bars, "layout": mae_layout}}

    chosen = next((r for r in rows if r.selected), None)
    if chosen is not None and len(predictions):
        test = predictions[predictions["period"] == "test"]
        col = chosen.name
        if col in test.columns:
            test = test[(test[TARGET] > 0) & (test[col] > 0)]
            sample = test.sample(3000, random_state=0) if len(test) > 3000 else test
            lo, hi = float(min(sample[TARGET].min(), sample[col].min())), float(max(sample[TARGET].max(), sample[col].max()))
            scatter = {
                "type": "scatter", "mode": "markers", "name": chosen.name, "x": sample[TARGET].tolist(),
                "y": sample[col].tolist(), "marker": {"size": 6, "color": "@s1", "opacity": 0.6},
                "customdata": [[f, u, int(y), _hv(a), _hv(p)] for f, u, y, a, p in zip(
                    sample["facility_name"], sample["unit_id"], sample["target_year"], sample[TARGET], sample[col])],
                "hovertemplate": "<b>%{customdata[0]}</b> unit %{customdata[1]}, %{customdata[2]}<br>"
                                 "Actual: %{customdata[3]} short tons<br>Predicted: %{customdata[4]} short tons<extra></extra>",
            }
            line = {"type": "scatter", "mode": "lines", "name": "Perfect prediction", "x": [lo, hi], "y": [lo, hi],
                    "line": {"color": "@ink2", "width": 2, "dash": "dash"}, "hoverinfo": "skip"}
            layout = _layout("Actual CO2 (short tons, log scale)", "Predicted CO2 (short tons, log scale)", height=500)
            _log_ticks(layout["xaxis"])
            _log_ticks(layout["yaxis"])
            out["scatter"] = {"data": [line, scatter], "layout": layout}
    return out