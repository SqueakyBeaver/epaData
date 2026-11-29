# NEW: route tests. They load a small made-up database into the test database and visit the pages
# the way a browser would (Flask's test client). No network is used and your real db.sqlite is untouched.
import io

import numpy as np
import pytest

from epadata import prediction
from epadata.db.models import AnnualRecord, Base, Dataset, Facility, Unit


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    from epadata import create_app
    folder = tmp_path_factory.mktemp("app")
    return create_app({"TESTING": True, "SEARCH_INDEX_DIR": str(folder / "index"), "CACHE_TYPE": "SimpleCache",
                       "SECRET_KEY": "test"})


@pytest.fixture()
def client(app, tmp_path, monkeypatch):
    """A client over a freshly filled database: 34 units (KY coal, OH gas) x 7 years of data."""
    from epadata.db import Session, engine
    monkeypatch.setattr(prediction, "MODELS_DIR", tmp_path / "models")
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
    rng = np.random.default_rng(0)
    with Session() as s:
        d = Dataset(name="EPA CAMPD KY (bulk load)", data_source="EPA CAMPD API", reporting_years=list(range(2015, 2022)))
        s.add(d); s.flush()
        for i in range(34):
            s.add(Facility(id=i + 1, name=f"Plant {i}", state="KY" if i % 2 == 0 else "OH")); s.flush()
            unit = Unit(facility_id=i + 1, epa_unit_id="1", type="Boiler", primary_fuel="Coal" if i % 2 == 0 else "Pipeline Natural Gas")
            s.add(unit); s.flush()
            base = rng.uniform(1e4, 1e6)
            for k, year in enumerate(range(2015, 2022)):
                co2 = base * 1.04 ** k * rng.uniform(0.95, 1.05)
                s.add(AnnualRecord(dataset_id=d.id, facility_id=i + 1, unit_key=unit.internal_id, reporting_year=year,
                                   operating_time=6000.0, gross_load=co2 * 1.1, heat_input=co2 * 10, co2_mass=co2,
                                   so2_mass=None if k == 0 else co2 * 0.001, nox_mass=co2 * 0.002))
        s.commit()
    Session.remove()
    return app.test_client()


PAGES = ["/analysis/", "/analysis/stats", "/analysis/compare", "/analysis/impact", "/analysis/charts",
         "/analysis/predict", "/analysis/traci", "/explore/"]


@pytest.mark.parametrize("url", PAGES)
def test_every_page_loads(client, url):
    r = client.get(url)
    assert r.status_code == 200 and b"Traceback" not in r.data


def test_state_filter_accepts_a_name_and_a_code(client):
    by_name = client.get("/analysis/?state=Kentucky").get_data(as_text=True)
    by_code = client.get("/analysis/?state=KY").get_data(as_text=True)
    assert '<option value="KY" selected>' in by_name and '<option value="KY" selected>' in by_code
    assert "Kentucky (KY)" in by_name


@pytest.mark.parametrize("query", [
    "chart=line&group_by=state", "chart=bar&group_by=facility&n=5", "chart=histogram&variable=gross_load&log=1",
    "chart=box&group_by=year", "chart=scatter&x_var=gross_load&y_var=co2_mass&log_x=1&log_y=1", "chart=heatmap",
    "chart=line&state=Ohio", "chart=bar&n=999"])
def test_every_chart_draws(client, query):
    r = client.get("/analysis/charts?" + query)
    assert r.status_code == 200 and b'id="chart-area"' in r.data


def test_chart_data_download_has_metadata(client):
    csv = client.get("/analysis/charts?chart=bar&download=data").get_data(as_text=True)
    assert csv.startswith("# ") and "Chart" in csv.split("\n\n")[0] + csv[:2000]
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(client.get("/analysis/charts?chart=line&download=data&format=xlsx").data))
    assert wb.sheetnames == ["Data", "Metadata"]


def test_the_full_text_search_lives_on_the_explorer(client):
    page = client.get("/explore/").get_data(as_text=True)
    assert 'id="fulltext-search"' in page or 'name="q"' in page
    r = client.get("/retrieve/?q=kentucky")
    assert r.status_code == 302 and "/explore/" in r.headers["Location"]


def test_training_a_model_and_opening_its_results(client):
    r = client.post("/analysis/predict", data={"validation_years": "1", "test_years": "1"})
    assert r.status_code == 302
    results = client.get(r.headers["Location"])
    text = results.get_data(as_text=True)
    assert results.status_code == 200 and "Random forest" in text and "Persistence baseline" in text
    assert 'id="chart-mae"' in text
    experiment = r.headers["Location"].rstrip("/").split("/")[-1]
    for what in ("metrics", "predictions"):
        d = client.get(f"/analysis/predict/{experiment}/download?what={what}")
        assert d.status_code == 200 and d.get_data(as_text=True).startswith("# Analysis date")
    assert client.get("/analysis/predict/does-not-exist").status_code == 404
    assert experiment in client.get("/analysis/predict").get_data(as_text=True)


def test_prediction_explains_when_there_is_not_enough_data(client):
    r = client.post("/analysis/predict", data={"year_from": "2020", "year_to": "2021"})
    assert r.status_code == 200 and "target year" in r.get_data(as_text=True)


# NEW: sensitivity and scenario page
def test_sensitivity_without_a_model_says_to_train_one(client):
    r = client.get("/analysis/sensitivity")
    assert r.status_code == 200 and b"train" in r.data.lower() and b"Traceback" not in r.data


def test_sensitivity_runs_curve_scenarios_and_downloads(client):
    client.post("/analysis/predict", data={"validation_years": "1", "test_years": "1"})
    page = client.get("/analysis/sensitivity")
    assert page.status_code == 200 and b"Traceback" not in page.data
    html = page.get_data(as_text=True)
    assert 'id="chart-curve"' in html and 'id="chart-scenarios"' in html
    assert "Combined high-efficiency" in html and "Gross load" in html
    # absolute mode and a bad range give a message, not a crash
    assert client.get("/analysis/sensitivity?mode=absolute&min_value=5&max_value=1&step_value=1").status_code == 200
    assert client.get("/analysis/sensitivity?variable=heat_input&low_pct=-20&high_pct=20&step_pct=5").status_code == 200
    assert client.get("/analysis/sensitivity?low_pct=abc").status_code == 200
    for which in ("curve", "scenarios"):
        csv = client.get(f"/analysis/sensitivity?download={which}").get_data(as_text=True)
        assert csv.startswith("# ") and "Model" in csv[:3000]
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(client.get("/analysis/sensitivity?download=scenarios&format=xlsx").data))
    assert wb.sheetnames == ["Data", "Metadata"]