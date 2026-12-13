"""Test the evaluation: SLIs from samples, budgeting methods, costs, the frames of slof.load, refined SLOs, plots, CLI"""

import contextlib
import io
import math
import os
import tempfile
import unittest
from typing import Dict, List, Optional

import pandas as pd
import yaml
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

import slof
from slof import connect
from slof.cli import main
from slof.evaluation import EvaluationError, load
from slof.evaluation.config import Cost, EvaluationConfig
from slof.evaluation.costs import aggregate
from slof.evaluation.curves import label, replayed, resolve, weighed_with
from slof.evaluation.indicators import SliData, counter_steps
from slof.evaluation.objectives import attainment_ratio
from slof.evaluation.optimize import optimize_target, optimize_value, pareto, pareto_front, round_away_from_tight
from slof.models import (
    CarbonRecord,
    Experiment,
    MetricSample,
    Response,
    ResponseType,
    Run,
    RunStatus,
    SloDocument,
    Treatment,
    TreatmentRecord,
)
from slof.openslo import Objective

SLOS = """
apiVersion: openslo/v1
kind: SLO
metadata: { name: availability }
spec:
  service: shop
  indicator:
    metadata: { name: success }
    spec:
      ratioMetric:
        counter: true
        bad: { metricSource: { type: Prometheus, spec: { query: failures } } }
        total: { metricSource: { type: Prometheus, spec: { query: requests } } }
  budgetingMethod: Occurrences
  timeWindow: [{ duration: 28d, isRolling: true }]
  objectives: [{ displayName: succeed, target: 0.95 }]
---
apiVersion: openslo/v1
kind: SLO
metadata: { name: latency }
spec:
  service: shop
  indicator:
    metadata: { name: p95 }
    spec:
      thresholdMetric: { metricSource: { type: Prometheus, spec: { query: p95 } } }
  budgetingMethod: Occurrences
  timeWindow: [{ duration: 28d, isRolling: true }]
  objectives: [{ displayName: fast, op: lt, value: 0.2, target: 0.9 }]
"""

SPEC = """
experiment:
  evaluation:
    costs:
      - { name: energy, query: sum(joules), aggregate: increase, unit: J }
      - { name: carbon, query: sum(joules), aggregate: carbon, unit: g }
"""


def number(value: Optional[float]) -> float:
    """A result that has to be there, for assertAlmostEqual"""
    assert value is not None
    return value


START, END, STEP = 1000.0, 1300.0, 30.0
"""The window of the load-stage treatment of every run"""


def frame(points, labels=None) -> pd.DataFrame:
    return pd.DataFrame(
        {"timestamp": [t for t, _ in points], "value": [v for _, v in points], "labels": [labels or {}] * len(points)}
    )


def counter(per_step: float, reset_at=None):
    """A counter from START - STEP to END that grows per_step per step, reset to 0 at reset_at"""
    points, value = [], 1000.0
    times = [START - STEP + STEP * index for index in range(int((END - START) / STEP) + 2)]
    for time in times:
        points.append((time, value))
        value = per_step if reset_at is not None and time + STEP == reset_at else value + per_step
    return points


class CounterTest(unittest.TestCase):
    def test_it_sums_the_steps_from_the_sample_before_the_window(self):
        steps = counter_steps(frame(counter(10)), START, END)
        self.assertAlmostEqual(100, steps["increase"].sum())

    def test_a_drop_gets_the_rate_of_the_steps_around_it(self):
        steps = counter_steps(frame(counter(10, reset_at=START + 5 * STEP)), START, END)
        self.assertAlmostEqual(100, steps["increase"].sum())

    def test_it_sums_series(self):
        both = pd.concat([frame(counter(10), {"pod": "a"}), frame(counter(5), {"pod": "b"})])
        self.assertAlmostEqual(150, counter_steps(both, START, END)["increase"].sum())


class AttainmentTest(unittest.TestCase):
    def setUp(self):
        # 4 slices of 60s: ratios 1, 1, 0.5, 0
        self.counts = SliData(
            "counts",
            pd.DataFrame({"time": [1030, 1090, 1150, 1210], "good": [10, 10, 5, 0], "total": [10, 10, 10, 10]}),
        )
        self.threshold = SliData("threshold", pd.DataFrame({"time": [1030, 1090, 1150, 1210], "value": [1, 2, 3, 4]}))

    def test_occurrences(self):
        self.assertAlmostEqual(
            25 / 40, number(attainment_ratio(self.counts, "Occurrences", Objective(target=0.9), 1000, None))
        )
        objective = Objective(op="lte", value=2, target=0.9)
        self.assertAlmostEqual(0.5, number(attainment_ratio(self.threshold, "Occurrences", objective, 1000, None)))

    def test_timeslices_count_the_slices_that_reach_the_slice_target(self):
        objective = Objective(target=0.9, time_slice_target=0.5, time_slice_window="1m")
        self.assertAlmostEqual(0.75, number(attainment_ratio(self.counts, "Timeslices", objective, 1000, 60)))

    def test_ratio_timeslices_average_the_slices(self):
        objective = Objective(target=0.9, time_slice_window="1m")
        self.assertAlmostEqual(2.5 / 4, number(attainment_ratio(self.counts, "RatioTimeslices", objective, 1000, 60)))

    def test_a_threshold_can_be_replaced(self):
        objective = Objective(op="lt", value=2, target=0.9)
        self.assertAlmostEqual(
            0.75, number(attainment_ratio(self.threshold, "Occurrences", objective, 1000, None, value=4))
        )


class OptimizeTest(unittest.TestCase):
    def test_targets_keep_a_margin_on_a_grid_below_one(self):
        self.assertAlmostEqual(0.9935, number(optimize_target([0.99456, 0.9999], 0.001)))
        self.assertAlmostEqual(0.9995, number(optimize_target([1.0], 0.0)))
        self.assertIsNone(optimize_target([0.99, None], 0.001))

    def test_values_round_away_from_tight(self):
        self.assertEqual(0.047, round_away_from_tight(0.0461, "lt"))
        self.assertEqual(0.046, round_away_from_tight(0.0469, "gt"))
        self.assertEqual(120, round_away_from_tight(111, "lte"))

    def test_the_tightest_value_every_run_meets(self):
        runs = [
            SliData("threshold", pd.DataFrame({"time": [1, 2, 3, 4], "value": [0.1, 0.2, 0.3, 0.4]})),
            SliData("threshold", pd.DataFrame({"time": [1, 2, 3, 4], "value": [0.1, 0.1, 0.1, 0.5]})),
        ]
        objective = Objective(op="lte", value=1, target=0.75)
        self.assertEqual(0.3, optimize_value(runs, [0, 0], "Occurrences", objective, None))

    def test_a_strict_operator_does_not_land_on_a_sample(self):
        runs = [SliData("threshold", pd.DataFrame({"time": [1, 2], "value": [10.0, 10.0]}))]
        objective = Objective(op="lt", value=1, target=0.9)
        self.assertEqual(11, optimize_value(runs, [0], "Occurrences", objective, None))

    def test_greater_is_tighter_for_gt(self):
        runs = [SliData("threshold", pd.DataFrame({"time": [1, 2, 3, 4], "value": [5.0, 6.0, 7.0, 8.0]}))]
        objective = Objective(op="gte", value=1, target=0.5)
        self.assertEqual(7, optimize_value(runs, [0], "Occurrences", objective, None))

    def test_the_front_keeps_the_points_nothing_dominates(self):
        points: Dict[str, List[Optional[float]]] = {
            "strict": [0.99, 10.0],
            "cheap": [0.9, 5.0],
            "worse": [0.9, 10.0],
            "missing": [None, 1.0],
        }
        self.assertEqual(["strict", "cheap", "missing"], pareto_front(points, [True, False]))

    def test_pareto_marks_the_rows_of_any_frame(self):
        frame = pd.DataFrame({"attained": [0.99, 0.9, 0.9], "carbon": [10.0, 5.0, 10.0]}, index=["a", "b", "c"])
        self.assertEqual([True, True, False], pareto(frame, maximize=["attained"], minimize=["carbon"]).tolist())


class CostTest(unittest.TestCase):
    def test_carbon_uses_the_intensity_in_force(self):
        energy = frame([(0, 0.0), (10, 3.6e6), (20, 7.2e6)])
        records = pd.DataFrame({"timestamp": [0.0, 10.0], "intensity": [100.0, 300.0]})
        cost = Cost(name="carbon", response="energy", aggregate="carbon")
        self.assertAlmostEqual(400, number(aggregate(cost, energy, 0, 20, records)))
        self.assertIsNone(aggregate(cost, energy, 0, 20, pd.DataFrame()))
        constant = Cost(name="carbon", response="energy", aggregate="carbon", intensity=50)
        self.assertAlmostEqual(100, number(aggregate(constant, energy, 0, 20, pd.DataFrame())))

    def test_a_gauge_of_watts_is_integrated_over_time(self):
        # 2 series of watts, summed: 100 W then 300 W, as the mean of each step's two samples
        watts = pd.concat(
            [
                frame([(0, 50.0), (10, 50.0), (20, 250.0)], {"a": 1}),
                frame([(0, 50.0), (10, 50.0), (20, 50.0)], {"a": 2}),
            ]
        )
        energy = Cost(name="energy", response="power", aggregate="increase", gauge=True)
        self.assertAlmostEqual(100 * 10 + 200 * 10, number(aggregate(energy, watts, 0, 20, pd.DataFrame())))
        # the step from the base sample before the window only counts for its part inside
        self.assertAlmostEqual(100 * 5 + 200 * 10, number(aggregate(energy, watts, 5, 20, pd.DataFrame())))
        carbon = Cost(name="carbon", response="power", aggregate="carbon", gauge=True)
        records = pd.DataFrame({"timestamp": [0.0, 10.0], "intensity": [360.0, 720.0]})
        self.assertAlmostEqual((1000 * 360 + 2000 * 720) / 3.6e6, number(aggregate(carbon, watts, 0, 20, records)))
        with self.assertRaises(ValueError):
            Cost(name="cpu", response="cpu", aggregate="mean", gauge=True)

    def test_mean_sums_series_per_timestamp(self):
        gauge = pd.concat([frame([(0, 1.0), (10, 3.0)], {"a": 1}), frame([(0, 1.0), (10, 1.0)], {"a": 2})])
        self.assertAlmostEqual(
            3, number(aggregate(Cost(name="cpu", response="cpu", aggregate="mean"), gauge, 0, 10, pd.DataFrame()))
        )


class EvaluateTest(unittest.TestCase):
    """Two variants, two runs each: fast serves every request quickly with more energy, slow fails 2 % and is slow"""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.path = os.path.join(self.folder, "oxn.sqlite")
        engine = connect(self.path)
        with Session(engine) as session, session.begin():
            experiment = Experiment(
                spec_path="/spec.yml", spec_yaml=SPEC, runs_per_variant=2, only=[], time_factor=1.0, started_at=0
            )
            session.add(experiment)
            session.flush()
            session.add(SloDocument(experiment_id=experiment.id, path="slos.yaml", yaml=SLOS))
            number = 0
            for repetition in (1, 2):
                for level in ("fast", "slow"):
                    number += 1
                    run = Run(
                        experiment_id=experiment.id,
                        number=number,
                        repetition=repetition,
                        variant=f"speed={level}",
                        factors={"speed": level},
                        status=RunStatus.COMPLETED,
                        started_at=0,
                        load_start=START - 60,
                        load_end=END + 60,
                    )
                    session.add(run)
                    session.flush()
                    session.add(
                        Treatment(
                            run_id=run.id,
                            name="observe",
                            action="empty",
                            stage="load",
                            params={},
                            started_at=START,
                            ended_at=END,
                        )
                    )
                    session.flush()
                    session.add(
                        TreatmentRecord(run_id=run.id, treatment_name="observe", timestamp=START, data={"replicas": 2})
                    )
                    session.add(
                        CarbonRecord(
                            run_id=run.id,
                            timestamp=START,
                            trace_time=0.0,
                            intensity=360.0,
                            wanted_band=0,
                            band=0,
                            change=True,
                            applied_at=None,
                        )
                    )
                    fast = level == "fast"
                    reset = START + 4 * STEP if repetition == 2 else None
                    series = {
                        "sli:success:total": counter(100, reset_at=reset),
                        "sli:success:bad": counter(0 if fast else 2),
                        "sli:p95:value": [(START + STEP * i, 0.05 if fast else 0.3) for i in range(10)],
                        "cost:energy": counter(1000 if fast else 500),
                    }
                    for name, points in series.items():
                        session.add(
                            Response(
                                run_id=run.id,
                                name=name,
                                type=ResponseType.METRIC,
                                observed_from=START - STEP,
                                observed_to=END,
                                rows=len(points),
                            )
                        )
                        session.flush()
                        session.add_all(
                            MetricSample(run_id=run.id, response_name=name, timestamp=t, value=v, labels={})
                            for t, v in points
                        )
            session.add(
                Run(
                    experiment_id=experiment.id,
                    number=5,
                    repetition=2,
                    variant="speed=fast",
                    factors={"speed": "fast"},
                    status=RunStatus.FAILED,
                    started_at=0,
                )
            )
        engine.dispose()
        self.engine = connect(self.path, read_only=True)
        self.addCleanup(self.engine.dispose)

    def load(self, **options):
        return load(self.path, **options)

    def summary(self, **options) -> pd.DataFrame:
        return self.load().summary(by="variant", **options).set_index("variant")

    def refined(self, variant: str, objective: str) -> pd.Series:
        rows = self.load().refine()
        return rows[(rows.variant == variant) & (rows.objective == objective)].iloc[0]

    def test_it_loads_every_completed_run_and_skips_the_others(self):
        exp = self.load()
        self.assertEqual(4, len(exp.runs))
        self.assertEqual(["run", "variant", "repetition", "speed"], exp.keys)
        self.assertEqual(["speed=fast", "speed=slow"], exp.variants)
        self.assertTrue(any("run 5" in warning and "failed" in warning for warning in exp.warnings))

    def change(self, *statements) -> None:
        """Run statements against the database of setUp, which load opens anew"""
        engine = connect(self.path)
        with Session(engine) as session, session.begin():
            for statement in statements:
                session.execute(statement)
        engine.dispose()

    def test_warnings_do_not_depend_on_what_was_read_first(self):
        self.change(
            delete(MetricSample).where(MetricSample.run_id == 1, MetricSample.response_name == "cost:energy"),
            delete(MetricSample).where(MetricSample.run_id == 2, MetricSample.response_name == "sli:p95:value"),
        )
        first = self.load().warnings
        exp = self.load()
        exp.summary(by="variant")
        self.assertEqual(first, exp.warnings)
        self.assertIn("run 1 has no energy, see the response cost:energy", first)
        self.assertTrue(any(w.startswith("run 2 recorded no samples for SLI p95") for w in first), first)

    def test_an_experiment_without_evaluated_runs_has_empty_frames(self):
        self.change(update(Run).values(status=RunStatus.FAILED))
        exp = self.load()
        by_run = exp.summary()
        self.assertTrue(by_run.empty)
        self.assertIn("latency", by_run.columns)
        self.assertTrue(exp.summary(by="variant").empty)
        self.assertEqual([], exp.front())
        self.assertIn("no completed run with a load window", exp.warnings)
        import matplotlib.pyplot as plt

        plt.close(slof.plot.tradeoff(exp))

    def test_the_package_exposes_load(self):
        self.assertEqual(4, len(slof.load(self.path, 1).runs))
        self.assertEqual(1, slof.experiments(self.path).iloc[0]["experiment"])

    def test_samples_and_slis_line_up_on_the_window(self):
        exp = self.load()
        samples = exp.samples("sli:p95:value", window=True)
        self.assertEqual({"run", "variant", "repetition", "speed", "t", "timestamp", "value", "labels"}, set(samples))
        self.assertEqual(0, samples.t.min())
        p95 = exp.sli("p95")
        self.assertEqual({0.05}, set(p95[p95.speed == "fast"]["value"]))
        success = exp.sli("availability")  # by the name of its SLO
        self.assertTrue(all(math.isclose(value, 0.98) for value in success[success.speed == "slow"]["value"]))

    def test_attainment_has_a_row_per_run_and_objective(self):
        attainment = self.load().attainment()
        self.assertEqual(8, len(attainment))
        slow = attainment[(attainment.variant == "speed=slow") & (attainment.objective == "availability")]
        self.assertTrue(all(math.isclose(value, 0.98) for value in slow["attained"]))
        self.assertTrue(all(slow["met"]))

    def test_it_aggregates_costs_per_run_and_over_time(self):
        exp = self.load()
        costs = exp.costs().set_index("run")
        self.assertEqual({10000.0, 5000.0}, set(costs["energy"].round(6)))
        self.assertAlmostEqual(0.5, costs[costs.speed == "slow"]["carbon"].iloc[0])  # 5000 J at 360 g/kWh
        power = exp.cost_series("energy")
        self.assertAlmostEqual(1000 / STEP, power[power.speed == "fast"]["value"].mean())
        self.assertEqual({"energy": "J", "carbon": "g"}, exp.units)

    def test_the_summary_trades_attainment_against_cost(self):
        variants = self.summary()
        self.assertAlmostEqual(10000, variants.loc["speed=fast", "energy"])
        self.assertAlmostEqual(0.98, variants.loc["speed=slow", "availability.min"])
        self.assertEqual([True, False], variants["met"].tolist())
        self.assertEqual([True, True], variants["on_front"].tolist())
        self.assertEqual([True, False], self.summary(require_met=True)["on_front"].tolist())
        self.assertEqual(["speed=fast", "speed=slow"], self.load().front())

    def test_it_refines_targets_and_thresholds_per_variant(self):
        self.assertAlmostEqual(0.999, self.refined("speed=fast", "availability")["refined_target"])
        self.assertAlmostEqual(0.979, self.refined("speed=slow", "availability")["refined_target"])
        self.assertAlmostEqual(0.051, self.refined("speed=fast", "latency")["refined_value"])
        self.assertAlmostEqual(0.31, self.refined("speed=slow", "latency")["refined_value"])
        self.assertTrue(self.refined("speed=fast", "latency")["met"])
        self.assertFalse(self.refined("speed=slow", "latency")["met"])

    def test_the_attainment_curve_crosses_the_target_at_the_refined_threshold(self):
        curve = self.load().attainment_curve("latency", thresholds=[0.1, 0.31])
        slow = curve[curve.variant == "speed=slow"].groupby("threshold")["attained"].min()
        self.assertEqual({0.1: 0.0, 0.2: 0.0, 0.31: 1.0}, slow.to_dict())
        with self.assertRaises(EvaluationError):
            self.load().attainment_curve("availability")

    def test_refined_slos_carry_their_origin(self):
        slos = {slo.metadata.name: slo for slo in self.load().refined_slos("speed=slow")}
        latency = slos["latency"]
        self.assertAlmostEqual(0.31, number(latency.spec.objectives[0].value))
        annotations = latency.metadata.annotations or {}
        self.assertEqual("slow", annotations["slof/factor.speed"])
        self.assertEqual("2", annotations["slof/runs"])
        self.assertEqual("5000", annotations["slof/cost.energy"])

    def test_given_files_and_config_replace_the_stored_ones(self):
        path = os.path.join(self.folder, "other.yaml")
        with open(path, "w") as file:
            file.write(SLOS.split("---")[0])
        exp = self.load(slos=path, config=EvaluationConfig())
        self.assertEqual(["availability"], [info.column for info in exp.objectives])
        self.assertEqual(
            ["variant", "speed", "runs", "availability", "availability.min", "availability.max", "met"],
            list(exp.summary(by="variant").columns[:7]),
        )

    def test_records_and_treatments_are_keyed_by_run(self):
        exp = self.load()
        records = exp.records()
        self.assertEqual([2] * 4, records["replicas"].tolist())
        self.assertEqual([360.0] * 4, exp.intensity()["intensity"].tolist())
        self.assertEqual([0.0] * 4, records["t"].tolist())
        self.assertEqual([300.0] * 4, exp.treatments()["ended_at"].tolist())
        self.assertIn("sli:p95:value", exp.responses()["response"].tolist())

    def test_the_plots_draw_every_panel(self):
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        exp = self.load()
        figure = slof.plot.timelines(exp)
        self.assertEqual(5 * 2, len(figure.axes))  # success, p95, energy, carbon and the intensity
        plt.close(figure)
        figure = slof.plot.tradeoff(exp)
        self.assertEqual(2 * 2, len(figure.axes))
        plt.close(figure)
        plt.close(slof.plot.attainment_curve(exp, "latency"))

    def test_the_cli_writes_the_report_figures_and_refined_slos(self):
        out = os.path.join(self.folder, "report")
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            main(["evaluate", "--db", self.path, "--out", out])
        self.assertIn("2 on the Pareto front", printed.getvalue())
        for name in (
            "report.md",
            "runs.csv",
            "variants.csv",
            "attainment.csv",
            "refined.csv",
            "timelines.png",
            "tradeoff.png",
            "curve-latency.png",
        ):
            self.assertTrue(os.path.isfile(os.path.join(out, name)), name)
        with open(os.path.join(out, "refined", "speed=fast", "slos.yaml")) as file:
            documents = list(yaml.safe_load_all(file))
        self.assertEqual(["availability", "latency"], [document["metadata"]["name"] for document in documents])
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            main(["experiments", "--db", self.path])
        self.assertIn("4 completed", printed.getvalue())

    def test_the_cli_reads_oxn_sqlite_in_the_working_directory_by_default(self):
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.folder)
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            main(["experiments"])
        self.assertIn("4 completed", printed.getvalue())

    def test_the_cli_explains_missing_slos(self):
        with Session(connect(self.path)) as session, session.begin():
            session.query(SloDocument).delete()
        self.assertEqual([], self.load().objectives)  # the data stays usable without SLOs
        with self.assertRaises(SystemExit) as raised:
            main(["evaluate", "--db", self.path, "--out", os.path.join(self.folder, "report"), "--no-figures"])
        self.assertIn("has no SLOs stored", str(raised.exception.code))


CURVE_SPEC = """
matrix:
  setup:
    static: { day: "2025-04-04T00:00:00Z" }
    follow-a: { day: "2025-04-04T00:00:00Z" }
    follow-b: { day: "2025-03-21T00:00:00Z" }
experiment:
  carbon:
    intensity:
      file: day.csv
      start: ${{ setup.day }}
      length: 24h
    replay_over: 300s
    bands: [300]
  evaluation:
    costs:
      - { name: carbon, query: sum(joules), aggregate: carbon, unit: g }
"""


class CurveTest(unittest.TestCase):
    """A static run and two that follow the bands, of two replayed days, each using 1000 J a step"""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "oxn.sqlite")
        engine = connect(self.path)
        # day a is 100 then 200 gCO2eq/kWh, day b 400 then 600, each half of the window
        days = {"static": (100.0, 200.0), "follow-a": (100.0, 200.0), "follow-b": (400.0, 600.0)}
        with Session(engine) as session, session.begin():
            experiment = Experiment(
                spec_path="/spec.yml", spec_yaml=CURVE_SPEC, runs_per_variant=1, only=[], time_factor=1.0, started_at=0
            )
            session.add(experiment)
            session.flush()
            for number, (setup, (first, second)) in enumerate(days.items(), start=1):
                # each run starts at another real time, the trace times are the same
                shift = 10000.0 * number
                run = Run(
                    experiment_id=experiment.id,
                    number=number,
                    repetition=1,
                    variant=f"setup={setup}",
                    factors={"setup": setup},
                    status=RunStatus.COMPLETED,
                    started_at=0,
                    load_start=shift + START - 60,
                    load_end=shift + END + 60,
                )
                session.add(run)
                session.flush()
                session.add(
                    Treatment(
                        run_id=run.id,
                        name="observe",
                        action="empty",
                        stage="load",
                        params={},
                        started_at=shift + START,
                        ended_at=shift + END,
                    )
                )
                follows = setup != "static"
                for offset, intensity in ((0.0, first), (150.0, second)):
                    session.add(
                        CarbonRecord(
                            run_id=run.id,
                            timestamp=shift + START + offset,
                            trace_time=offset * 288,
                            intensity=intensity,
                            wanted_band=0,
                            band=0,
                            change=offset == 0,
                            applied_at=shift + START + offset if follows else None,
                        )
                    )
                session.add(
                    Response(
                        run_id=run.id,
                        name="cost:carbon",
                        type=ResponseType.METRIC,
                        observed_from=shift + START - STEP,
                        observed_to=shift + END,
                        rows=12,
                    )
                )
                session.flush()
                session.add_all(
                    MetricSample(run_id=run.id, response_name="cost:carbon", timestamp=shift + t, value=v, labels={})
                    for t, v in counter(1000)
                )
        engine.dispose()

    def carbon(self, exp) -> Dict[str, float]:
        return exp.costs().set_index("setup")["carbon"].to_dict()

    def test_placeholders_resolve_from_the_factors_of_a_run(self):
        matrix = {"setup": {"a": {"day": "2025-04-04T00:00:00Z"}}, "day": ["x", "y"]}
        self.assertEqual("2025-04-04T00:00:00Z", resolve("${{ setup.day }}", matrix, {"setup": "a"}))
        self.assertEqual("on y", resolve("on ${{ day }}", matrix, {"day": "y"}))
        self.assertEqual(3, resolve(3, matrix, {}))
        with self.assertRaises(KeyError):
            resolve("${{ setup.missing }}", matrix, {"setup": "a"})
        self.assertEqual("2025-04-04", label("2025-04-04T00:00:00Z"))
        self.assertEqual("2025-04-04T06:00:00Z", label("2025-04-04T06:00:00Z"))
        spec = yaml.safe_load(CURVE_SPEC)
        self.assertEqual({"curve": "2025-03-21", "follow": True}, replayed(spec, {"setup": "follow-b"}))
        spec["experiment"]["carbon"]["mode"] = "fixed"
        self.assertEqual({"curve": "2025-04-04", "follow": False}, replayed(spec, {"setup": "static"}))
        self.assertIsNone(replayed({"experiment": {}}, {}))

    def test_another_curve_is_read_at_the_same_trace_times(self):
        own = pd.DataFrame({"timestamp": [5.0, 6.0, 7.0], "trace_time": [0.0, 100.0, 200.0], "intensity": [1.0] * 3})
        reference = pd.DataFrame({"trace_time": [0.0, 150.0], "intensity": [400.0, 600.0]})
        self.assertEqual([400.0, 400.0, 600.0], weighed_with(own, reference)["intensity"].tolist())

    def test_runs_name_the_curve_they_replayed_and_whether_they_followed_it(self):
        exp = load(self.path)
        self.assertEqual(["2025-04-04", "2025-03-21"], exp.curves)
        self.assertEqual(
            {"static": False, "follow-a": True, "follow-b": True},
            exp.replayed().set_index("setup")["follows"].to_dict(),
        )

    def test_with_curve_weighs_static_runs_with_another_day_and_leaves_out_followers_of_others(self):
        exp = load(self.path)
        # 10 steps of 1000 J, 5 at each intensity: 5000 J at 100 and 200 is 0.4167 g, at 400 and 600 1.3889 g
        own = self.carbon(exp)
        self.assertAlmostEqual(5000 * 300 / 3.6e6, own["static"])
        self.assertAlmostEqual(5000 * 1000 / 3.6e6, own["follow-b"])
        day_b = exp.with_curve("2025-03-21")
        self.assertEqual(["setup=static", "setup=follow-b"], day_b.variants)
        self.assertAlmostEqual(5000 * 1000 / 3.6e6, self.carbon(day_b)["static"])
        self.assertTrue(any("left out" in warning for warning in day_b.warnings))
        self.assertEqual({400.0, 600.0}, set(day_b.intensity()["intensity"]))
        self.assertEqual(["setup=static", "setup=follow-a"], day_b.with_curve("2025-04-04").variants)
        self.assertIs(exp, day_b.with_curve(None))
        with self.assertRaises(EvaluationError):
            exp.with_curve("2025-01-01")


if __name__ == "__main__":
    unittest.main()
