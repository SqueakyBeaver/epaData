# NEW FILE (Phase 2): the analysis pages. Every page takes the same filters from the URL.
#   /analysis/            build an analytical dataset (filters in the URL), see counts + missing values
#   /analysis/download    the same dataset as CSV / Excel, with the metadata that makes it reproducible
#   /analysis/stats       descriptive statistics, grouped statistics, rankings
#   /analysis/compare     compare two groups (states, fuels, unit types, periods, with / without a control)
#   /analysis/impact      potential TRACI impacts, totalled by state, year, fuel, facility ...
#   /analysis/charts      interactive Plotly charts (line, bar, histogram, box, scatter, heat map)
#   /analysis/predict     train and compare prediction models (next year's CO2), see saved experiments
#   /analysis/sensitivity one-variable-at-a-time curves and scenarios for a saved prediction model
#   /analysis/traci       the stored TRACI factors, and where a reviewed factor file is imported
import math
import numbers
from pathlib import Path

import pandas as pd
from flask import Blueprint, abort, redirect, render_template, request, url_for
from sqlalchemy import select

from epadata import charts, dataset_builder, prediction, sensitivity, summary_stats, traci  # CHANGED: charts, prediction, sensitivity are new
from epadata.db import Session
from epadata.db.models import Dataset, PredictionModel, TraciFactor
from epadata.routes.utils import table_download

bp = Blueprint("analysis", __name__, url_prefix="/analysis")

# The TRACI 2.2 factors for CO2, SO2 and NOx, made from EPA's own spreadsheet by scripts/extract_traci.py
BUNDLED_TRACI_FILE = Path(__file__).resolve().parent.parent / "data" / "traci_factors.csv"

def _fmt(value):
    """Text for a number in a table. A missing value is an em dash, never 0."""
    if isinstance(value, bool) or value is None:
        return "\u2014" if value is None else str(value)
    if isinstance(value, numbers.Integral):
        return f"{int(value):,}"
    v = float(value)
    if math.isnan(v):
        return "\u2014"
    if v == 0:
        return "0"
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    if abs(v) >= 1:
        return f"{v:,.2f}"
    return f"{v:.3g}"


def _table(df, index=True):
    """(column names, rows of text) for a template. The index becomes the first column.
    A "Year" column is written plainly (2020, not 2,020)."""
    if index:
        df = df.reset_index()
    columns = [str(c) for c in df.columns]
    rows = []
    for row in df.itertuples(index=False):
        cells = []
        for name, v in zip(columns, row):
            if isinstance(v, str):
                cells.append(v)
            elif name == "Year" and isinstance(v, numbers.Integral):
                cells.append(str(int(v)))
            else:
                cells.append(_fmt(v))
        rows.append(cells)
    return columns, rows


def _choice(name, allowed, default):
    value = request.args.get(name, default)
    return value if value in allowed else default


def _common_context(f, dataset_choices):
    """What every analysis page needs: the filters, the dataset list and the link to repeat them."""
    # NEW: the lists for the filter drop-downs. A value that came in through a typed link but is
    # not in the database is kept in its list so it still shows as selected.
    with Session() as session:
        found = dict(dataset_builder.filter_options(session))
    known = {code for code, _ in found["states"]}
    found["states"] = found["states"] + [(c, c) for c in f.states if c not in known]
    for key, chosen in (("fuels", f.fuels), ("unit_types", f.unit_types),
                        ("controls", f.controls), ("programs", f.programs)):
        found[key] = found[key] + [v for v in chosen if v not in found[key]]
    return dict(f=f, form=request.args, dataset_choices=dataset_choices, options=found,
                filter_query=f.to_query(), filter_text=dataset_builder.describe_filters(f))


def _dataset_choices(session):
    return [(d.id, d.name) for d in session.scalars(select(Dataset).order_by(Dataset.id.desc())).all()]


def _download_url(**extra):
    """The same page address with download=... and optionally format=xlsx added."""
    args = request.args.to_dict()
    args.update(extra)
    return url_for(request.endpoint, **args)


PREVIEW_ROWS = 50
# the columns shown in the preview table (the download has all of them)
PREVIEW_COLUMNS = [
    ("year", "Year", 0), ("state", "State", None), ("facility_name", "Facility", None),
    ("unit_id", "Unit", None), ("primary_fuel", "Fuel", None),
    ("gross_load", "Gross load (MWh)", 0), ("co2_mass", "CO2 (short tons)", 0),
    ("co2_intensity", "CO2 intensity (short tons/MWh)", 3), ("so2_intensity", "SO2 intensity (short tons/MWh)", 5),
    ("nox_intensity", "NOx intensity (short tons/MWh)", 5), ("heat_rate", "Heat rate (MMBtu/MWh)", 2),
    ("co2_mass_yoy_pct", "CO2 change from previous year (%)", 1),
]


def _cell(value, decimals):
    """Text for a table cell. A missing value is shown as an em dash, never as 0."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    if decimals is None:
        return str(value)
    return f"{float(value):,.{decimals}f}"


@bp.get("/")
def index():
    f = dataset_builder.Filters.from_args(request.args)
    result = None
    if request.args:  # the form was submitted (or a shared link was opened)
        with Session() as session:
            df = dataset_builder.build_analysis_table(session, f)
        result = dataset_builder.summarize(df)
        result["preview"] = [
            [_cell(row[col], dec) for col, _, dec in PREVIEW_COLUMNS]
            for _, row in df.head(PREVIEW_ROWS).iterrows()
        ]
        result["shown"] = min(len(df), PREVIEW_ROWS)
    with Session() as session:
        dataset_choices = _dataset_choices(session)
    query = f.to_query()
    return render_template(
        "analysis.html",
        **_common_context(f, dataset_choices), result=result,
        columns=[label for _, label, _ in PREVIEW_COLUMNS],
        share_url=url_for("analysis.index", _external=True, **query) if query else None,
        csv_url=url_for("analysis.download", **query),
        xlsx_url=url_for("analysis.download", format="xlsx", **query),
        raw_variables=dataset_builder.RAW_VARIABLES, derived_variables=dataset_builder.DERIVED_VARIABLES,
    )


@bp.get("/download")
def download():
    f = dataset_builder.Filters.from_args(request.args)
    with Session() as session:
        df = dataset_builder.build_analysis_table(session, f)
        meta = dataset_builder.export_metadata(
            session, f, df, url=url_for("analysis.index", _external=True, **f.to_query()))
    return table_download(df[dataset_builder.EXPORT_COLUMNS], "epadata-analysis", metadata=meta)


@bp.route("/traci", methods=["GET", "POST"])
def traci_page():
    message = None
    with Session() as session:
        if request.method == "POST" and request.form.get("bundled"):
            # the button "Import the factors included with the project"
            message = traci.import_factors(session, BUNDLED_TRACI_FILE.read_text(encoding="utf-8"))
        elif request.method == "POST":
            upload = request.files.get("file")
            if not upload or not upload.filename:
                message = {"ok": False, "errors": ["Choose a .csv file first."]}
            else:
                try:
                    text = upload.read().decode("utf-8-sig")
                except UnicodeDecodeError:
                    text = None
                    message = {"ok": False, "errors": ["The file is not a UTF-8 text/CSV file."]}
                if text is not None:
                    message = traci.import_factors(session, text)
        factors = traci.load_factors(session)
    return render_template(
        "traci.html", message=message, factors=factors.to_dict("records"),
        required_columns=traci.REQUIRED_COLUMNS, short_ton_kg=traci.SHORT_TON_KG,
    )


# ---------------------------------------------------------------------------------------------
# Statistics: descriptive, grouped, rankings
# ---------------------------------------------------------------------------------------------
@bp.get("/stats")
def stats():
    f = dataset_builder.Filters.from_args(request.args)
    info = summary_stats.variable_info()
    variable = _choice("variable", info, "co2_mass")
    group_by = _choice("group_by", summary_stats.GROUP_DIMENSIONS, "state")
    rank_level = _choice("rank_level", summary_stats.GROUP_DIMENSIONS, "facility")
    rank_agg = _choice("rank_agg", ("sum", "mean", "median"), "sum")
    rank_dir = _choice("rank_dir", ("top", "bottom"), "top")
    rank_n = min(max(request.args.get("rank_n", 10, type=int), 1), 100)
    label, unit = info[variable]

    with Session() as session:
        df = dataset_builder.build_analysis_table(session, f)
        described = pd.Series(summary_stats.describe(df[variable])).to_frame("value") if len(df) else None
        grouped = summary_stats.grouped_stats(df, group_by, variable)
        ranked = summary_stats.rank(df, rank_level, variable, rank_agg, rank_n, rank_dir)
        if len(ranked):  # friendlier column names (the page and the download use the same ones)
            word = {"sum": "Total", "mean": "Average", "median": "Median"}[ranked.attrs["aggregate"]]
            ranked = ranked.rename(columns={
                "rank": "Rank", "value": f"{word} {label.lower()} ({unit})",
                "unit_years_with_value": "Unit-years with a value", "unit_years": "Unit-years"})

        download = request.args.get("download")
        if download in ("describe", "grouped", "rank"):
            meta = dataset_builder.export_metadata(session, f, df, url=url_for("analysis.stats", _external=True, **request.args.to_dict()))
            meta["Variable"] = f"{label} [{unit}]"
            meta["Standard deviation"] = "sample standard deviation (divides by n - 1)"
            meta["Quartiles / percentiles"] = "linear interpolation between the closest values"
            if download == "describe":
                out, name = described.reset_index().rename(columns={"index": "statistic"}), f"epadata-describe-{variable}"
            elif download == "grouped":
                meta["Grouped by"] = summary_stats.GROUP_DIMENSIONS[group_by]
                out, name = grouped.reset_index(), f"epadata-{variable}-by-{group_by}"
            else:
                meta["Ranking"] = f"{rank_dir} {rank_n} {summary_stats.GROUP_DIMENSIONS[rank_level]} by {rank_agg} of {label}"
                out, name = ranked, f"epadata-ranking-{variable}"
            return table_download(out, name, metadata=meta)
        dataset_choices = _dataset_choices(session)

    shown = grouped.head(summary_stats.MAX_GROUP_ROWS)
    return render_template(
        "analysis_stats.html", **_common_context(f, dataset_choices),
        active="stats", records=len(df),
        variables=[(k, v[0], v[1]) for k, v in info.items()], variable=variable, var_label=label, var_unit=unit,
        group_dims=summary_stats.GROUP_DIMENSIONS, group_by=group_by,
        described=[(k, _fmt(int(v)) if k in ("Count (not missing)", "Missing") else _fmt(v))
                   for k, v in described["value"].items()] if described is not None else None,
        grouped=_table(shown) if len(grouped) else None, grouped_total=len(grouped), grouped_shown=len(shown),
        rank_level=rank_level, rank_agg=rank_agg, rank_dir=rank_dir, rank_n=rank_n,
        ranked=_table(ranked, index=False) if len(ranked) else None,
        rank_agg_used=ranked.attrs.get("aggregate", rank_agg) if len(ranked) else rank_agg,
        dl=lambda what, fmt="csv": _download_url(download=what, **({"format": "xlsx"} if fmt == "xlsx" else {})),
    )


# ---------------------------------------------------------------------------------------------
# Comparison of two groups
# ---------------------------------------------------------------------------------------------
COMPARE_DIMENSIONS = {
    "state": "State(s)",
    "primary_fuel": "Primary fuel (contains)",
    "unit_type": "Unit type (contains)",
    "year": "Reporting period (years)",
    "control": "With and without a control technology",
}


@bp.get("/compare")
def compare():
    f = dataset_builder.Filters.from_args(request.args)
    dimension = _choice("dimension", COMPARE_DIMENSIONS, "state")
    a, b = request.args.get("a", ""), request.args.get("b", "")
    result = error = None
    labels = ("", "")
    with Session() as session:
        if request.args.get("dimension") is not None:  # the form was submitted
            df = dataset_builder.build_analysis_table(session, f)
            dfa, dfb, la, lb, error = summary_stats.split_groups(df, dimension, a, b)
            if not error:
                labels = (la, lb)
                result = summary_stats.compare_groups(dfa, dfb)
                counts = (len(dfa), len(dfb), dfa["unit_key"].nunique(), dfb["unit_key"].nunique())
                if request.args.get("download"):
                    meta = dataset_builder.export_metadata(session, f, df, url=url_for("analysis.compare", _external=True, **request.args.to_dict()))
                    meta.update({
                        "Comparison": f"{COMPARE_DIMENSIONS[dimension]}: A = {la}, B = {lb}",
                        "Differences": "B minus A. Percentage difference is relative to A's mean.",
                        "Welch t-test": "two-sample t-test that does not assume equal spread; 95% confidence interval for the difference in means",
                        "Mann-Whitney": "rank-based test that does not assume a bell-shaped distribution",
                        "Caution": "unit-years from the same unit are not independent, so p-values are optimistic",
                    })
                    return table_download(result, "epadata-comparison", metadata=meta)
        dataset_choices = _dataset_choices(session)
    display = None
    if result is not None:
        display = _table(result, index=False)
    return render_template(
        "analysis_compare.html", **_common_context(f, dataset_choices), active="compare",
        dimensions=COMPARE_DIMENSIONS, dimension=dimension, a=a, b=b, error=error,
        display=display, labels=labels, counts=counts if result is not None else None,
        submitted=request.args.get("dimension") is not None,
        dl=lambda fmt="csv": _download_url(download=1, **({"format": "xlsx"} if fmt == "xlsx" else {})),
    )


# ---------------------------------------------------------------------------------------------
# Potential TRACI impacts
# ---------------------------------------------------------------------------------------------
@bp.get("/impact")
def impact():
    f = dataset_builder.Filters.from_args(request.args)
    group_by = _choice("group_by", summary_stats.GROUP_DIMENSIONS, "state")
    with Session() as session:
        factors = traci.load_factors(session, request.args.get("version") or None)
        versions = sorted(set(session.scalars(select(TraciFactor.traci_version))))
        df = dataset_builder.build_analysis_table(session, f)
        long, info = summary_stats.impact_by_group(df, factors, group_by)
        if request.args.get("download") and len(long):
            meta = dataset_builder.export_metadata(session, f, df, url=url_for("analysis.impact", _external=True, **request.args.to_dict()))
            meta["TRACI version"] = ", ".join(sorted({m["traci_version"] for m in info.values()}))
            meta["Grouped by"] = summary_stats.GROUP_DIMENSIONS[group_by]
            meta["Method"] = ("mass_kg = short tons x 907.18474; impact = sum over pollutants of mass_kg x TRACI factor, "
                              "added up only within the same impact category; impact_per_mwh = total impact / total gross load "
                              "(unit-years with a result and a positive gross load)")
            for category, m in info.items():
                meta[f"Factors: {category} [{m['unit']}]"] = "; ".join(
                    f"{p} = {v['factor']} ({v['substance']})" for p, v in m["factors"].items())
            meta["Meaning"] = "Potential impacts for comparison. They do not measure actual harm, local exposure or illness."
            return table_download(long, "epadata-traci-impact", metadata=meta)
        dataset_choices = _dataset_choices(session)

    sections = []
    for category, m in info.items():
        part = long[long["impact_category"] == category].sort_values("total_impact", ascending=False)
        shown = part.head(summary_stats.MAX_GROUP_ROWS).drop(columns=["impact_category", "unit", "traci_version"])
        shown = shown.rename(columns={
            "unit_years_included": "unit-years included", "unit_years_missing": "unit-years missing",
            "total_impact": f"total impact ({m['unit']})", "impact_per_mwh": f"impact per MWh ({m['unit']}/MWh)"})
        sections.append({"category": category, "unit": m["unit"], "version": m["traci_version"],
                         "factors": m["factors"], "table": _table(shown, index=False), "total_groups": len(part),
                         "shown_groups": len(shown)})
    return render_template(
        "analysis_impact.html", **_common_context(f, dataset_choices), active="impact",
        group_dims=summary_stats.GROUP_DIMENSIONS, group_by=group_by, sections=sections,
        has_factors=len(factors) > 0, versions=versions, version=request.args.get("version", ""),
        records=len(df), short_ton_kg=traci.SHORT_TON_KG,
        dl=lambda fmt="csv": _download_url(download=1, **({"format": "xlsx"} if fmt == "xlsx" else {})),
    )


# ---------------------------------------------------------------------------------------------
# Charts (Plotly). The figure is built on the server (charts.py) and drawn by the page.
# ---------------------------------------------------------------------------------------------
@bp.get("/charts")
def charts_page():
    f = dataset_builder.Filters.from_args(request.args)
    info = dict(summary_stats.variable_info())
    chart = _choice("chart", charts.CHART_TYPES, "line")
    with Session() as session:
        df = dataset_builder.build_analysis_table(session, f)
        factors = traci.load_factors(session)
        if len(df) and len(factors):  # add the TRACI impact columns so they can be charted too
            df, impact_info = traci.calculate_impacts(df, factors)
            for category, item in impact_info.items():
                info[item["column"]] = (f"{category} impact (TRACI)", item["unit"])
                info[item["intensity_column"]] = (f"{category} impact per MWh (TRACI)", f"{item['unit']}/MWh")
        group_choices = {"none": "No grouping", **summary_stats.GROUP_DIMENSIONS}
        group_by = _choice("group_by", group_choices, "none" if chart in ("line", "scatter") else "state")
        if chart in ("bar", "box") and group_by == "none":
            group_by = "state"
        numeric = {k: v for k, v in info.items() if k in df.columns} if len(df) else info
        variable = _choice("variable", numeric, "co2_mass")
        p = {
            "variable": variable, "group_by": group_by,
            "aggregate": _choice("aggregate", ("sum", "mean", "median"), "sum"),
            "direction": _choice("direction", ("top", "bottom"), "top"),
            "n": min(max(request.args.get("n", 10, type=int), 1), 50),
            "x_var": _choice("x_var", numeric, "gross_load"), "y_var": _choice("y_var", numeric, "co2_mass"),
            "log": request.args.get("log") == "1", "log_x": request.args.get("log_x") == "1",
            "log_y": request.args.get("log_y") == "1",
            "method": _choice("method", ("spearman", "pearson"), "spearman"),
        }
        result = charts.build(chart, df, numeric, p)
        if request.args.get("download") == "data":
            meta = dataset_builder.export_metadata(
                session, f, df, url=url_for("analysis.charts_page", _external=True, **request.args.to_dict()))
            meta["Chart"] = charts.CHART_TYPES[chart]
            meta["Chart choices"] = ", ".join(f"{k}={v}" for k, v in p.items())
            for i, note in enumerate(result["notes"], start=1):
                meta[f"Chart note {i}"] = note
            return table_download(result["table"], f"epadata-chart-{chart}", metadata=meta)
        dataset_choices = _dataset_choices(session)

    table = result["table"]
    shown = table.head(100)
    return render_template(
        "analysis_charts.html", **_common_context(f, dataset_choices), active="charts",
        chart=chart, chart_types=charts.CHART_TYPES, p=p, group_choices=group_choices,
        variables=[(k, v[0], v[1]) for k, v in numeric.items()], records=len(df),
        spec=result["spec"], notes=result["notes"], empty=result["empty"],
        data_columns=[str(c) for c in shown.columns],
        data_rows=_table(shown, index=False)[1] if len(shown) else [], data_total=len(table),
        dl=lambda fmt="csv": _download_url(download="data", **({"format": "xlsx"} if fmt == "xlsx" else {})),
        file_name=f"epadata-{chart}",
    )


# ---------------------------------------------------------------------------------------------
# Prediction (prediction.py): train on earlier years, validate on a later one, test on the latest
# ---------------------------------------------------------------------------------------------
def _experiment_rows(session, experiment):
    rows = session.scalars(select(PredictionModel).where(PredictionModel.experiment == experiment)
                           .order_by(PredictionModel.id)).all()
    if not rows:
        abort(404)
    return rows


@bp.route("/predict", methods=["GET", "POST"])
def predict_page():
    source = request.form if request.method == "POST" else request.args
    f = dataset_builder.Filters.from_args(source)
    validation_years = min(max(source.get("validation_years", 1, type=int), 1), 5)
    test_years = min(max(source.get("test_years", 1, type=int), 1), 5)
    error = None
    with Session() as session:
        if request.method == "POST":
            if f.errors:
                error = " ".join(f.errors)
            else:
                try:
                    df = dataset_builder.build_analysis_table(session, f)
                    run = prediction.run_experiment(df, validation_years, test_years)
                    experiment = prediction.save_experiment(session, run, dataset_builder.describe_filters(f))
                    return redirect(url_for("analysis.predict_results", experiment=experiment))
                except ValueError as e:  # not enough data, not enough years ...
                    error = str(e)
                except Exception as e:  # never show internals to the user
                    error = f"Training failed ({type(e).__name__})."
        past = prediction.experiments(session)
        dataset_choices = _dataset_choices(session)
    return render_template(
        "analysis_predict.html", **_common_context(f, dataset_choices), active="predict", error=error,
        validation_years=validation_years, test_years=test_years, past=past, model_names=prediction.MODEL_NAMES,
        features=prediction.NUMERIC_FEATURES, categorical=prediction.CATEGORICAL_FEATURES,
    )


@bp.get("/predict/<experiment>")
def predict_results(experiment):
    with Session() as session:
        rows = _experiment_rows(session, experiment)
        predictions = prediction.load_predictions(experiment)
        specs = prediction.charts_for(rows, predictions)
        ranking = prediction.model_ranking_table(
            [{"name": r.name, "kind": r.kind, "metrics": r.metrics} for r in rows])
        selected = next((r for r in rows if r.selected), None)
        first = rows[0]
        detail = [{"id": r.id, "name": r.name, "kind": r.kind, "selected": r.selected, "params": r.params,
                   "file": r.file_name, "features": r.features} for r in rows]
        notes = _prediction_notes(rows)
        context = dict(
            experiment=experiment, created=first.created_at, train=first.train_period,
            validation=first.validation_period, test=first.test_period, counts=first.row_counts,
            filters=first.filters, software=first.software, specs=specs, detail=detail, notes=notes,
            selected_name=selected.name if selected else None, selected_id=selected.id if selected else None,
            table_columns=list(ranking.columns),
            table_rows=_table(ranking, index=False)[1],
        )
    return render_template("analysis_predict_results.html", active="predict", **context)


def _prediction_notes(rows):
    """Plain-language reading of the stored metrics (same rule as at training time)."""
    notes = []
    persistence = next((r for r in rows if r.name.startswith("Persistence")), None)
    best = next((r for r in rows if r.selected), None)
    if best and persistence:
        b, p = best.metrics["test"]["mae"], persistence.metrics["test"]["mae"]
        if b is not None and p is not None:
            if b >= p:
                notes.append(f"On the test period, '{best.name}' did NOT beat the persistence baseline (next year = this "
                             "year). That is a real result: CO2 changes slowly from one year to the next, so a model has to "
                             "learn something beyond 'about the same as this year'.")
            else:
                notes.append(f"On the test period, '{best.name}' has a lower error than the persistence baseline "
                             f"({b:,.0f} vs {p:,.0f} short tons on average).")
    return notes


@bp.get("/predict/<experiment>/download")
def predict_download(experiment):
    what = request.args.get("what", "metrics")
    with Session() as session:
        rows = _experiment_rows(session, experiment)
        meta = prediction.export_metadata(rows, rows[0].filters)
        if what == "predictions":
            table = prediction.load_predictions(experiment)
            if table.empty:
                abort(404)
            meta["Contents"] = "Actual and predicted next-year CO2 (short tons) for the validation and test periods"
            return table_download(table, f"epadata-predictions-{experiment}", metadata=meta)
        ranking = prediction.model_ranking_table(
            [{"name": r.name, "kind": r.kind, "metrics": r.metrics} for r in rows])
        meta["Contents"] = "Model evaluation: MAE, RMSE, R squared and MAPE for the training, validation and test periods"
        return table_download(ranking, f"epadata-model-evaluation-{experiment}", metadata=meta)


# ---------------------------------------------------------------------------------------------
# Sensitivity and scenario analysis (sensitivity.py) of a saved prediction model
# ---------------------------------------------------------------------------------------------
def _number(name, default, errors):
    """A float from the URL. Blank gives `default`; text that is not a number adds an error and gives `default`."""
    text = (request.args.get(name) or "").strip()
    if not text:
        return default
    try:
        value = float(text.replace(",", ""))
        if not math.isfinite(value):
            raise ValueError
        return value
    except ValueError:
        errors.append(f"'{text}' is not a number (in {name.replace('_', ' ')}); the default was used.")
        return default


@bp.get("/sensitivity")
def sensitivity_page():
    f = dataset_builder.Filters.from_args(request.args)
    errors = list(f.errors)
    with Session() as session:
        models = session.scalars(select(PredictionModel).where(PredictionModel.kind == "model")
                                 .order_by(PredictionModel.created_at.desc(), PredictionModel.id)).all()
        dataset_choices = _dataset_choices(session)
        context = dict(_common_context(f, dataset_choices), active="sensitivity", models=[], error=None,
                       variables=prediction.NUMERIC_FEATURES, categorical=prediction.CATEGORICAL_FEATURES)
        if not models:
            return render_template("analysis_sensitivity.html", **context)
        # which model: the one asked for, else the best model of the newest experiment
        newest = models[0].experiment
        default = next((m for m in models if m.experiment == newest and m.selected), models[0])
        chosen = next((m for m in models if str(m.id) == request.args.get("model")), default)
        context["models"] = [(m.id, f"{m.name}  |  run {m.experiment}, {m.created_at:%Y-%m-%d %H:%M}, test {m.test_period}"
                                    f"{'  (best on validation)' if m.selected else ''}") for m in models]
        context["model_id"] = chosen.id
        model = prediction.load_model(chosen)
        if model is None:
            context["error"] = "The saved model file is missing (epadata/data/models). Train the models again on the Prediction tab."
            return render_template("analysis_sensitivity.html", **context)

        # which unit: the one asked for, else the largest emitter in the (filtered) list
        units = sensitivity.unit_choices(dataset_builder.build_analysis_table(session, f))
        unit_text = request.args.get("unit") or (units[0][0] if units else "")
        context["units"] = units
        context["unit_value"] = unit_text
        parsed = sensitivity.parse_unit(unit_text)
        if parsed is None:
            context["error"] = "There are no units to use as a baseline. Load data and check the filters."
            return render_template("analysis_sensitivity.html", **context)
        one = dataset_builder.build_analysis_table(
            session, dataset_builder.Filters(facility_ids=[parsed[0]], unit_ids=[parsed[1]]))
        base = sensitivity.baseline_row(one, parsed)
        if base is None:
            context["error"] = "That unit and year were not found in the data."
            return render_template("analysis_sensitivity.html", **context)
        unit_label = next((label for value, label in units if value == unit_text),
                          f"{base.at[0, 'facility_name']} (unit {parsed[1]}), {parsed[2]}")

        # ---- one variable at a time ----
        variable = _choice("variable", prediction.NUMERIC_FEATURES, "gross_load")
        mode = _choice("mode", (sensitivity.PERCENT, sensitivity.ABSOLUTE), sensitivity.PERCENT)
        if mode == sensitivity.PERCENT:
            low, high, step = (_number("low_pct", -50.0, errors), _number("high_pct", 50.0, errors),
                               _number("step_pct", 10.0, errors))
        else:
            low, high, step = _number("min_value", None, errors), _number("max_value", None, errors), _number("step_value", None, errors)
        baseline_value = base.at[0, variable]
        grid, grid_error = sensitivity.make_grid(baseline_value, mode, low, high, step)
        ranges = chosen.training_ranges
        curve = curve_spec = None
        baseline_prediction = float(sensitivity.predict(model, base)[0])
        if grid_error:
            errors.append(grid_error)
        else:
            curve, baseline_prediction = sensitivity.one_at_a_time(model, base, variable, grid, ranges)
            curve_spec = sensitivity.curve_chart(curve, variable, float(baseline_value), baseline_prediction, ranges)

        # ---- scenarios ----
        load_pct = _number("load_pct", 10.0, errors)
        heat_pct = _number("heat_pct", -5.0, errors)
        known_fuels = ranges["categories"].get("primary_fuel", [])
        fuel = request.args.get("fuel", "")
        fuel = fuel if fuel in known_fuels else ""
        controls = {k: _choice(k, ("", "yes", "no"), "") for k in ("so2_control", "nox_control", "pm_control")}
        scenarios = sensitivity.build_scenarios(base, load_pct, heat_pct, fuel or None, controls)
        scen_table, scen_base = sensitivity.compare_scenarios(model, scenarios, ranges)
        scen_spec = sensitivity.scenario_chart(scen_table, scen_base)

        # ---- downloads ----
        what = request.args.get("download")
        if what in ("curve", "scenarios"):
            if what == "curve" and curve is None:
                abort(400)
            extra = {"Varied input": prediction.NUMERIC_FEATURES[variable][0]} if what == "curve" else {
                "Scenario settings": f"gross load {load_pct:+g}%, heat input {heat_pct:+g}%, fuel {fuel or 'unchanged'}, "
                                     f"controls {controls}"}
            if what == "curve":
                extra["Range"] = (f"{low:g} to {high:g} % of baseline, step {step:g} %" if mode == sensitivity.PERCENT
                                  else f"{low:g} to {high:g}, step {step:g}")
            meta = sensitivity.export_metadata(chosen, base, unit_label,
                                               "One-variable-at-a-time sensitivity" if what == "curve" else "Scenario comparison", extra)
            return table_download(curve if what == "curve" else scen_table, f"epadata-{what}-{chosen.id}", metadata=meta)

        inputs = []
        for key, (label, unit) in prediction.NUMERIC_FEATURES.items():
            value = base.at[0, key]
            inputs.append((label, "missing (filled with the training median)" if pd.isna(value) else f"{_fmt(float(value))} {unit}"))
        for key, label in prediction.CATEGORICAL_FEATURES.items():
            inputs.append((label, str(base.at[0, key])))
        show = curve.drop(columns="Is the baseline value").copy() if curve is not None else None
        if show is not None:
            show.insert(0, "Baseline", ["baseline" if v == "yes" else "" for v in curve["Is the baseline value"]])
        context.update(
            errors=errors, unit_label=unit_label, baseline_prediction=_fmt(baseline_prediction), inputs=inputs,
            variable=variable, mode=mode, low=low, high=high, step=step,
            min_value=request.args.get("min_value", ""), max_value=request.args.get("max_value", ""),
            step_value=request.args.get("step_value", ""),
            low_pct=request.args.get("low_pct", "-50"), high_pct=request.args.get("high_pct", "50"),
            step_pct=request.args.get("step_pct", "10"),
            curve_spec=curve_spec, curve_columns=_table(show, index=False)[0] if show is not None else [],
            curve_rows=_table(show, index=False)[1] if show is not None else [],
            scen_spec=scen_spec, scen_columns=_table(scen_table, index=False)[0], scen_rows=_table(scen_table, index=False)[1],
            load_pct=request.args.get("load_pct", "10"), heat_pct=request.args.get("heat_pct", "-5"),
            fuel=fuel, fuels=known_fuels, controls=controls, model_name=chosen.name,
            train=chosen.train_period, validation=chosen.validation_period, test=chosen.test_period,
            outside=int((curve["Inside the training range"] == "NO").sum()) if curve is not None else 0,
            dl=lambda which, fmt="csv": _download_url(download=which, **({"format": "xlsx"} if fmt == "xlsx" else {})),
        )
    return render_template("analysis_sensitivity.html", **context)