"""Test slof ui: the frames behind its views, its figures, the callbacks of the Dash app and the command"""

import contextlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import plotly
import yaml
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

import slof
from slof import connect, views
from slof.cli import main
from slof.evaluation import EvaluationError, load
from slof.models import CarbonRecord, Log
from slof.openslo import from_texts
from slof.tests import test_slo_evaluation as evaluation
from slof.ui import data, figures
from slof.ui.app import OWN, App, pick

FAST, SLOW = "speed=fast", "speed=slow"


class UiTest(unittest.TestCase):
    """The experiment of EvaluateTest, with the bands of the first fast run changing and a log of the failed run"""

    path: str
    engine: Engine
    """Set by the setUp of EvaluateTest"""

    def setUp(self):
        evaluation.EvaluateTest.setUp(self)  # ty: ignore[invalid-argument-type]
        engine = connect(self.path)
        with Session(engine) as session, session.begin():
            session.execute(delete(CarbonRecord).where(CarbonRecord.run_id == 1))
            for offset, band in ((0, 2), (60, 2), (120, 0), (240, 1)):
                session.add(
                    CarbonRecord(
                        run_id=1,
                        timestamp=evaluation.START + offset,
                        trace_time=float(offset),
                        intensity=360.0,
                        wanted_band=band,
                        band=band,
                        change=offset in (0, 120, 240),
                        applied_at=None,
                    )
                )
            session.add(
                Log(
                    run_id=5,
                    namespace="sue",
                    pod="otel-0",
                    container="otel",
                    previous=False,
                    captured_at=0.0,
                    text="2026-01-01T00:00:00Z info ready\n2026-01-01T00:01:00Z error export failed\n",
                )
            )
        engine.dispose()
        self.exp = load(self.engine)

    # --- data ----------------------------------------------------------------------------------------------------------

    def test_experiments_and_every_run_failed_ones_included(self):
        (option,) = data.experiment_options(self.engine)
        self.assertEqual(option["value"], 1)
        self.assertIn("4 completed, 1 failed", str(option["label"]))
        runs = data.run_table(self.engine, 1)
        self.assertEqual(runs["status"].tolist(), ["completed"] * 4 + ["failed"])
        self.assertEqual(runs["variant"].iloc[0], "fast")

    def test_timelines_show_the_slis_costs_and_intensity_with_their_objectives(self):
        self.assertEqual(views.timeline_rows(self.exp), ["success", "p95", "energy", "carbon", "intensity"])
        p95 = views.series(self.exp, "p95", [FAST])
        self.assertEqual(set(p95.frame["variant"]), {FAST})
        self.assertEqual([(r.value, r.text) for r in p95.references], [(0.2, "SLO lt 0.2")])
        self.assertEqual(views.series(self.exp, "success").references[0].text, "target 0.95")
        self.assertEqual(views.series(self.exp, "energy").label, "energy (W)")
        with self.assertRaises(EvaluationError):
            views.series(self.exp, "missing")

    def test_bands_become_spans_of_minutes_from_the_first_run(self):
        bands = data.band_segments(self.exp, [FAST, SLOW])
        self.assertEqual(
            bands.values.tolist(),
            [[FAST, 2, 0.0, 2.0], [FAST, 0, 2.0, 4.0], [FAST, 1, 4.0, 5.0], [SLOW, 0, 0.0, 5.0]],
        )

    def test_the_tradeoff_marks_the_front_of_the_objective_and_cost(self):
        frame = views.tradeoff(self.exp, "latency", "energy").set_index("variant")
        self.assertEqual(frame.loc[FAST, "attained"], 1.0)
        self.assertEqual(frame.loc[SLOW, "attained"], 0.0)
        # fast attains more, slow costs less: both are on the front
        self.assertTrue(frame["on_view_front"].all())
        faceted = views.tradeoff(self.exp, "latency", "energy", facet="speed")
        self.assertEqual(sorted(faceted["facet"]), ["fast", "slow"])
        with self.assertRaises(EvaluationError):
            views.tradeoff(self.exp, "latency", "watts")

    def test_refined_slos_can_be_downloaded_and_read_back(self):
        table = data.refined(self.exp, 0.001, front_only=False)
        self.assertEqual(set(table["variant"]), {"fast", "slow"})
        name, text = data.refined_file(self.exp, FAST, 0.001)
        self.assertEqual(name, "slos-speed=fast.yaml")
        self.assertEqual(sorted(from_texts({name: text}).slos), ["availability", "latency"])

    def test_logs_of_failed_runs_can_be_filtered(self):
        logs = slof.logs(self.engine, 1)
        (option,) = data.log_options(logs)
        self.assertIn("run 5 (failed)", str(option["label"]))
        text, count = data.log_lines(logs, 0, "ERROR")
        self.assertEqual((count, text), (1, "2026-01-01T00:01:00Z error export failed"))
        self.assertEqual(data.log_lines(logs, 0)[1], 2)
        for position, pattern in ((0, "("), (3, "")):
            with self.assertRaises(EvaluationError):
                data.log_lines(logs, position, pattern)

    # --- figures -------------------------------------------------------------------------------------------------------

    def test_timelines_have_a_column_per_variant_and_a_line_per_run(self):
        figure = figures.timelines(self.exp, [FAST, SLOW], ["p95"])
        self.assertEqual(len(figure.data), 4)
        self.assertEqual([a.text for a in figure.layout.annotations if a.text][:2], ["fast", "slow"])
        self.assertIn("Pick", figures.timelines(self.exp, [], ["p95"]).layout.annotations[0].text)

    def test_tradeoff_points_carry_their_variant(self):
        frame = views.tradeoff(self.exp, "latency", "energy")
        figure = figures.tradeoff(self.exp, frame, self.exp.objective("latency"), "energy", None)
        points = [trace for trace in figure.data if trace.mode.startswith("markers")]
        self.assertEqual(sorted(trace.customdata[0][0] for trace in points), [FAST, SLOW])

    def test_the_tradeoff_against_a_baseline_shows_what_each_variant_saves(self):
        frame = views.tradeoff(self.exp, "latency", "energy", baseline=FAST).set_index("variant")
        # slow uses 500 J a step where fast uses 1000 J, and misses the latency objective fast meets
        self.assertAlmostEqual(frame.loc[SLOW, "saved"], 50.0)
        self.assertAlmostEqual(frame.loc[FAST, "saved"], 0.0)
        self.assertAlmostEqual(frame.loc[SLOW, "attained_change"], -1.0)
        self.assertEqual(frame["cheapest_met"].to_dict(), {FAST: True, SLOW: False})
        self.assertFalse(frame["knee"].any())  # two points have no knee
        figure = figures.tradeoff(self.exp, frame.reset_index(), self.exp.objective("latency"), "energy", None, FAST)
        points = {trace.customdata[0][0]: trace for trace in figure.data if trace.mode.startswith("markers")}
        self.assertEqual(points[SLOW].x, (50.0,))
        self.assertEqual((points[FAST].marker.symbol, points[FAST].text), ("star", ("cheapest that meets the target",)))
        self.assertIn("saved against fast", figure.layout.xaxis.title.text)
        with self.assertRaises(EvaluationError):
            views.tradeoff(self.exp, "latency", "energy", baseline="speed=missing")

    def test_the_knee_keeps_the_most_attainment_for_the_least_cost(self):
        # the middle point has 90 % of the gain for half the cost
        self.assertEqual(views.knee([1.0, 2.0, 3.0], [0.5, 0.95, 1.0]), 1)
        self.assertIsNone(views.knee([1.0, 2.0, 3.0], [0.5, 0.6, 1.0]))  # below the line: no knee
        self.assertIsNone(views.knee([1.0, 2.0], [0.5, 1.0]))

    # --- app -----------------------------------------------------------------------------------------------------------

    def test_the_app_builds_its_layout_and_fills_it_for_an_experiment(self):
        app = App(self.engine)
        layout = json.dumps(app.dash.layout, cls=plotly.utils.PlotlyJSONEncoder)
        for id in ("experiment", "timelines", "tradeoff", "refined", "download", "log-text"):
            self.assertIn(f'"{id}"', layout)
        filled = app.select_experiment(1)
        self.assertEqual(filled[3], [FAST, SLOW])
        self.assertEqual(filled[7], "availability")
        self.assertEqual(filled[9], "energy")
        self.assertEqual((filled[-2][0]["value"], filled[-1]), (FAST, FAST))
        figure = app.tradeoff(1, OWN, "latency", "carbon", "speed", [])
        self.assertEqual(len([trace for trace in figure.data if trace.mode.startswith("markers")]), 2)
        self.assertEqual(app.select_curves(1), ([{"label": "the curve each run replayed", "value": OWN}], OWN))

    def test_errors_are_shown_instead_of_failing(self):
        app = App(self.engine)
        figure = app.tradeoff(1, OWN, "missing", "energy", None, [])
        self.assertIn("no objective missing", figure.layout.annotations[0].text)
        self.assertTrue(app.log(1, 0, "(")[0].startswith("not a regular expression:"))

    def test_clicking_a_point_adds_its_variant_to_the_timelines(self):
        click = {"points": [{"customdata": [SLOW]}]}
        self.assertEqual(pick(click, [SLOW, FAST]), ([FAST, SLOW], "timelines"))
        self.assertEqual(pick(click, ["a", "b", "c", "d"]), (["b", "c", "d", SLOW], "timelines"))
        self.assertEqual(pick(None, [FAST])[1], pick({"points": []}, [FAST])[1])

    def test_the_download_is_the_refined_slos_of_the_variant(self):
        download = App(self.engine).download(1, 1, OWN, FAST, None)
        self.assertEqual(download["filename"], "slos-speed=fast.yaml")
        self.assertEqual(len(list(yaml.safe_load_all(download["content"]))), 2)

    def test_an_unknown_experiment_is_rejected(self):
        with self.assertRaises(EvaluationError):
            App(self.engine, experiment=7)


class CurveUiTest(unittest.TestCase):
    """The experiment of CurveTest: a static run and two that follow the bands, of two replayed days"""

    path: str

    def setUp(self):
        evaluation.CurveTest.setUp(self)  # ty: ignore[invalid-argument-type]
        self.engine = connect(self.path, read_only=True)
        self.addCleanup(self.engine.dispose)

    def test_the_carbon_of_every_run_can_be_weighed_with_one_day(self):
        app = App(self.engine)
        options, value = app.select_curves(1)
        self.assertEqual([option["value"] for option in options], [OWN, "2025-04-04", "2025-03-21"])
        self.assertEqual(value, OWN)
        self.assertEqual(len(app.select_experiment(1, OWN)[2]), 3)
        day_b = app.select_experiment(1, "2025-03-21")
        self.assertEqual(day_b[3], ["setup=static", "setup=follow-b"])
        self.assertIn("left out", str(day_b[0]))
        # a curve the experiment does not have falls back to each run's own
        self.assertEqual(len(app.results.get(1, "2024-01-01").variants), 3)


class CommandTest(unittest.TestCase):
    def test_ui_serves_the_database_given_with_db(self):
        with mock.patch("slof.ui.serve") as serve:
            main(["ui", "--db", "results.sqlite", "--experiment", "3", "--port", "9000"])
        serve.assert_called_once_with("results.sqlite", 3, host="127.0.0.1", port=9000)

    def test_ui_without_dash_says_how_to_install_it(self):
        with mock.patch.dict(sys.modules, {"dash": None}), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                main(["ui"])
        self.assertIn("slof ui needs dash", str(raised.exception.code))
        self.assertIn("[ui]", str(raised.exception.code))

    def test_slof_and_its_tests_import_without_oxn_and_gevent(self):
        modules = ["slof.cli", "slof.plot", "slof.ui.app"]
        modules += [f"slof.tests.{path.stem}" for path in pathlib.Path(__file__).parent.glob("test_*.py")]
        code = (
            f"import sys, {', '.join(modules)}; print(any(m.split('.')[0] in ('oxn', 'gevent') for m in sys.modules))"
        )
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=tempfile.gettempdir())
        self.assertEqual(result.stdout.strip(), "False", result.stderr)

    def test_the_ui_and_views_import_without_matplotlib(self):
        for module in ("slof.views", "slof.ui.app"):
            code = f"import sys, {module}; print('matplotlib' in sys.modules)"
            result = subprocess.run(
                [sys.executable, "-c", code], capture_output=True, text=True, cwd=tempfile.gettempdir()
            )
            self.assertEqual(result.stdout.strip(), "False", f"{module}: {result.stderr}")
