# Running

Create a Python virtual environment
```sh
python -m venv .venv
source .venv/bin/activate
```

Install dependencies:
```sh
pip install -r requirements.txt
```

Create the file `.env` and add your EPA CAMPD API key to it like so (example also found in .env.example):
```
CAMPD_API_KEY=<your_key_here>
```

Run the flask application:
```sh
python -m epadata
```

Run the automated tests (they use small made-up data and a temporary database, so your `db.sqlite` is not touched and no
internet or API key is needed):
```sh
python -m pytest
```

Keep your real API key out of git: `.env` is listed in `.gitignore`, and only `.env.example` (no key) is committed.

# What the application does
epaData collects EPA power-sector data (CAMPD) and lets you store, search, analyze, visualize and model it.

| Page | What it is for |
| --- | --- |
| EPA Retrieval | Pull annual unit data from the CAMPD API, one state or all states (bulk load) |
| Upload | Check a CSV or Excel file and add it to the database |
| Dataset Explorer | Browse the saved datasets, full-text search, rank the highest and lowest emitters, download |
| Analysis > Dataset builder | Pick the records to analyze with filters (years, state, facility, unit, fuel, unit type, controls, program, minimum hours or load). The filters are in the page address, so a link repeats the analysis |
| Analysis > Statistics | Count, missing, min, max, mean, median, standard deviation, quartiles, IQR and percentiles, overall and by group |
| Analysis > Compare | Two groups side by side with differences, confidence interval, Welch t-test and Mann-Whitney test |
| Analysis > Charts | Line, bar, histogram, box plot, scatter and correlation heat map (Plotly) |
| Analysis > Prediction | Predict a unit's CO2 next year; compares two baselines with Ridge, decision tree and random forest |
| Analysis > Sensitivity | Change one input at a time or run named scenarios on a trained model, with out-of-range warnings |
| Analysis > TRACI impact / factors | Potential impact (kg per category) from CO2, SO2 and NOx using the stored TRACI 2.2 factors |

## How data is saved (datasets)
- **One dataset per state.** A bulk load saves each state into a dataset called `EPA CAMPD <state> (bulk load)`, for example
  `EPA CAMPD KY (bulk load)`. Loading that state again adds the new years to the same dataset instead of making a copy.
- If nothing new came back from the EPA, no dataset is created, so the Dataset Explorer never shows an empty dataset.
- If the EPA revises a unit-year that is already saved, the revised value goes into a separate dataset called
  `<name> revised <timestamp>`. The database allows only one record per unit and year in a dataset, and keeping the old
  value means the change can be seen.
- A single retrieval from the EPA Retrieval page, or a file from the Upload page, is saved as its own dataset.
- Analysis pages use every dataset by default. If the same unit and year is in more than one, the newest copy is used.

## Database and migrations
- SQLite, file `db.sqlite` in the project folder (start the app from that folder). It is created on the first run.
- Tables are created automatically at start-up (`Base.metadata.create_all`). The one column added after the first
  version (`dataset.query_params`) is added automatically to an older `db.sqlite`, so no data is lost and nothing has to be run by hand.
- To start fresh, stop the app and delete `db.sqlite`.
- Trained prediction models are saved as `.joblib` files in `epadata/data/models/` (not committed) with a row in the
  `prediction_model` table that stores the settings, years, features and scores.
- TRACI 2.2 factors are loaded from `epadata/data/traci_factors.csv`. `scripts/extract_traci.py` rebuilds that file from EPA's TRACI 2.2 spreadsheet.

## Exports
Chart data, statistics, comparisons, impact results, model scores and predictions, and sensitivity and scenario tables can be
downloaded as CSV or Excel. Each export carries the analysis date, the dataset, the filters, the variables, how derived values
are defined, and (for models) the model, features, parameters, training and test years, and software versions.

## Limits to keep in mind
- TRACI results are potential impacts for comparing groups. They do not measure illness, exposure or proven damage.
- NOx is reported by CAMPD as NO2 and is matched to the TRACI nitrogen-oxides factor.
- The same unit appears in several years, so p-values in the comparison page are somewhat optimistic.
- The prediction looks one year ahead and is regression only. Sensitivity curves show how the model reacts, not what would
  happen at a real plant.
- Plotly, Bootstrap and the fonts load from CDNs, so the pages need an internet connection.

# Codebase overview
## Directory structure
```
epadata/
| general backend python source files
|
|_routes
| | backend http(s) routes
|
| importer.py, bulkload.py, campd.py   get data from the EPA and save it
| dataset_builder.py, summary_stats.py  filters, derived values, statistics
| traci.py                              TRACI factors and impact calculation
| charts.py                             builds the Plotly charts
| prediction.py, sensitivity.py         models, scenarios, sensitivity
|
|_static/
| | frontend css and js files
|
|_templates/
| | base html for pages
| |
| |_fragments/
| | | html fragments for data that will be updated with htmx
```
## Frontend
- HTML [Jinja2](https://jinja.palletsprojects.com) templates
- [htmx v4](https://four.htmx.org/docs) for easy reactivity
- [Boostrap v5.3](https://getbootstrap.com/docs/5.3/getting-started/introduction/)
  because I don't particularly want to write a bunch of CSS/JS for this project

## Backend
- [Flask](https://flask.palletsprojects.com) application
- Uses Flask [blueprints](https://flask.palletsprojects.com/en/stable/tutorial/views/) in the `routes/` directory for routing
  - Note: all routes should return HTML in order for htmx to work properly.
    For routes that might return a JSON response typically,
    use Flask's `render_template()` function to render an HTML fragment

    Example:

    `routes/example.py`
    ```py
    @app.route("/")
    def index():
        return render_template("index.html")

    @app.post("/submit_form")
    def submit_form():
        content = request.form.get("content", "No content submitted :(")
        return render_template("fragments/test.html", content=content)
    ```

    `templates/index.html`
    ```html
    <!-- Pretend there's some boilerplate stuff here -->
    <form hx-post="{{ url_for(".submit_form") }}" hx-target="next output">
        <input name="content" value="empty" />
        <button type="button">Click meeee</button>
    </form>
    <output id="output">OOh will I change???</output>
    ```

    `templates/fragments/test.html`
    ```html
    {% if content %}
        <p>{{ content }}</p>
    {% else %}
        <p>Hm something went wrong</p>
    {% endif %}
    ```