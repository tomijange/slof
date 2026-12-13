"""Test the SQLite database runs are stored in, and reading it back through the models of the slof package"""

import math
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

import slof
from oxn.models.workload import ContainerLog
from oxn.observability.responses import MetricResponseVariable, TraceResponseVariable
from oxn.storage import Database
from slof import connect
from slof.evaluation.data import intensity_records
from slof.models import Experiment, LoadgenStat, MetricSample, ResponseType, Run, RunStatus, Span


def metric_response(data: pd.DataFrame) -> MetricResponseVariable:
    response = MetricResponseVariable.__new__(MetricResponseVariable)
    response.name, response.metric_name, response.start, response.end = "cpu", "cpu_seconds", 100.0, 200.0
    response.data = data
    return response


def trace_response(data: pd.DataFrame) -> TraceResponseVariable:
    response = TraceResponseVariable.__new__(TraceResponseVariable)
    response.name, response.start, response.end = "traces", 100.0, 200.0
    response.data = data
    return response


class DatabaseTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "oxn.sqlite")
        self.database = Database(self.path)
        self.addCleanup(self.database.close)
        self.experiment = self.database.start_experiment(
            spec_path="/specs/x.yml", spec_yaml="experiment: {}\n", runs_per_variant=2, only=["a=1"], time_factor=1.0
        )
        self.run_id = self.database.start_run(self.experiment, number=1, repetition=1, variant="a=1", factors={"a": 1})

    def session(self) -> Session:
        session = Session(self.database.engine)
        self.addCleanup(session.close)
        return session

    def run_row(self) -> Run:
        run = self.session().get(Run, self.run_id)
        assert run is not None
        return run

    def test_experiments_and_runs_get_consecutive_ids(self):
        second = self.database.start_run(self.experiment, number=2, repetition=1, variant="a=2", factors={"a": 2})
        self.assertEqual((self.experiment, self.run_id, second), (1, 1, 2))
        self.assertEqual(self.database.start_experiment("/specs/x.yml", "", 1, [], 1.0), 2)

    def test_an_experiment_lists_its_runs_in_the_order_of_the_schedule(self):
        self.database.start_run(self.experiment, number=2, repetition=1, variant="a=2", factors={"a": 2})
        experiment = self.session().get(Experiment, self.experiment)
        assert experiment is not None
        self.assertEqual([(r.number, r.variant) for r in experiment.runs], [(1, "a=1"), (2, "a=2")])
        self.assertEqual(experiment.only, ["a=1"])

    def test_an_experiment_stores_its_openslo_files(self):
        experiment_id = self.database.start_experiment(
            "/specs/x.yml", "", 1, [], 1.0, slo_texts={"/specs/slos.yaml": "kind: SLO\n"}
        )
        experiment = self.session().get(Experiment, experiment_id)
        assert experiment is not None
        self.assertEqual([(d.path, d.yaml) for d in experiment.slo_documents], [("/specs/slos.yaml", "kind: SLO\n")])

    def test_a_new_run_is_running(self):
        self.assertIs(self.run_row().status, RunStatus.RUNNING)

    def test_a_run_records_its_variant_and_how_it_ended(self):
        self.database.end_run(self.run_id, RunStatus.FAILED, phase="load", error="deploy failed")
        self.database.end_experiment(self.experiment)
        run = self.run_row()
        self.assertEqual(
            (run.variant, run.factors, run.status, run.phase, run.error),
            ("a=1", {"a": 1}, RunStatus.FAILED, "load", "deploy failed"),
        )
        self.assertIsNotNone(run.ended_at)
        self.assertIsNotNone(run.experiment.ended_at)

    def test_the_status_is_stored_as_its_value(self):
        self.database.end_run(self.run_id, RunStatus.COMPLETED)
        with self.database.engine.connect() as connection:
            self.assertEqual(connection.exec_driver_sql("SELECT status FROM run").scalar(), "completed")

    def test_metric_samples_keep_their_labels(self):
        data = pd.DataFrame({"pod": ["a", "b"], "timestamp": [100.0, 105.0], "cpu_seconds": [0.5, "NaN"]})
        self.assertEqual(self.database.write_response(self.run_id, metric_response(data)), 2)
        (response,) = self.run_row().responses
        self.assertEqual(
            (response.name, response.type, response.observed_from, response.observed_to, response.rows),
            ("cpu", ResponseType.METRIC, 100.0, 200.0, 2),
        )
        self.assertEqual(
            [(s.timestamp, s.value, s.labels) for s in response.samples],
            [(100.0, 0.5, {"pod": "a"}), (105.0, None, {"pod": "b"})],
        )

    def test_samples_can_be_read_with_pandas(self):
        data = pd.DataFrame({"pod": ["a"], "timestamp": [100.0], "cpu_seconds": [0.5]})
        self.database.write_response(self.run_id, metric_response(data))
        frame = pd.read_sql(
            select(MetricSample.timestamp, MetricSample.value).where(MetricSample.run_id == self.run_id),
            self.database.engine,
        )
        self.assertEqual(frame.to_dict("records"), [{"timestamp": 100.0, "value": 0.5}])

    def test_spans_are_stored_in_microseconds(self):
        data = pd.DataFrame(
            {
                "trace_id": ["t"],
                "span_id": ["s"],
                "operation": ["GET"],
                "start_time": [np.int64(1_000_000)],
                "end_time": [np.int64(1_000_250)],
                "duration": [np.int64(250)],
                "service_name": ["frontend"],
            }
        )
        self.database.write_response(self.run_id, trace_response(data))
        (span,) = self.session().scalars(select(Span)).all()
        self.assertEqual(
            (span.response.type, span.service, span.start_us, span.duration_us),
            (ResponseType.TRACE, "frontend", 1_000_000, 250),
        )

    def test_treatments_and_their_records(self):
        self.database.write_treatments(
            self.run_id,
            [
                {
                    "name": "scale",
                    "action": "scale_deployment",
                    "stage": "load",
                    "params": {"replicas": 2},
                    "started_at": 1.0,
                    "ended_at": None,
                }
            ],
        )
        records = pd.DataFrame(
            {"timestamp": [2.0, 1.0], "replicas": [np.int64(3), np.int64(2)], "ready_at": [math.nan, 1.5]}
        )
        self.assertEqual(self.database.write_treatment_records(self.run_id, "scale", records), 2)
        (treatment,) = self.run_row().treatments
        self.assertEqual((treatment.params, treatment.ended_at), ({"replicas": 2}, None))
        self.assertEqual(
            [r.data for r in treatment.records], [{"replicas": 2, "ready_at": 1.5}, {"replicas": 3, "ready_at": None}]
        )

    def test_loadgen_statistics(self):
        stats = [{"method": "GET", "name": "/", "num_requests": 10, "num_failures": 1, "avg_response_time": 12.5}]
        self.assertEqual(self.database.write_loadgen_stats(self.run_id, stats), 1)
        (stat,) = self.run_row().loadgen_stats
        self.assertEqual(
            (stat.method, stat.name, stat.requests, stat.failures, stat.avg_response_time, stat.median_response_time),
            ("GET", "/", 10, 1, 12.5, None),
        )

    def test_carbon_records_and_the_intensity_they_replayed(self):
        records = pd.DataFrame(
            {
                "timestamp": [10.0, 70.0],
                "trace_time": [0.0, 3600.0],
                "intensity": [320.0, 180.0],
                "wanted_band": [np.int64(2), np.int64(1)],
                "band": [np.int64(2), np.int64(1)],
                "change": [np.True_, np.True_],
                "applied_at": [11.0, math.nan],
            }
        )
        self.assertEqual(self.database.write_carbon_records(self.run_id, records), 2)
        rows = self.run_row().carbon_records
        self.assertEqual([(r.band, r.change, r.applied_at) for r in rows], [(2, True, 11.0), (1, True, None)])
        intensity = intensity_records(self.database.engine, self.run_id)
        self.assertEqual(intensity.values.tolist(), [[10.0, 320.0], [70.0, 180.0]])

    def test_only_carbon_records_give_the_intensity_of_a_run(self):
        self.database.write_treatments(
            self.run_id,
            [{"name": "carbon", "action": "carbon_autoscale", "stage": "load", "params": {}, "started_at": 1.0}],
        )
        records = pd.DataFrame(
            {"timestamp": [5.0, 5.0, 1.0], "target": ["a", "b", "a"], "intensity": [180.0, 180.0, 320.0]}
        )
        self.database.write_treatment_records(self.run_id, "carbon", records)
        # an intensity in the records of a treatment, as runs from before the carbon section stored it, is not read
        self.assertTrue(intensity_records(self.database.engine, self.run_id).empty)

    def test_container_logs_of_completed_and_failed_runs(self):
        failed = self.database.start_run(self.experiment, number=2, repetition=1, variant="a=2", factors={"a": 2})
        self.database.end_run(self.run_id, RunStatus.COMPLETED)
        self.database.end_run(failed, RunStatus.FAILED, phase="load", error="broken")
        collector = ContainerLog(instance="otel-0", namespace="sue", container="otel", previous=False, text="a\nb\n")
        crashed = ContainerLog(instance="otel-0", namespace="sue", container="otel", previous=True, text="oom\n")
        self.assertEqual(self.database.write_logs(self.run_id, [collector]), 1)
        self.assertEqual(self.database.write_logs(failed, [collector, crashed]), 2)
        self.assertEqual(self.database.write_logs(failed, []), 0)
        (log,) = self.run_row().logs
        self.assertEqual((log.pod, log.container, log.previous, log.text), ("otel-0", "otel", False, "a\nb\n"))

        frame = slof.logs(self.path, self.experiment)
        self.assertEqual(
            frame[["run", "variant", "status", "pod", "container", "previous", "text"]].values.tolist(),
            [
                [self.run_id, "a=1", "completed", "otel-0", "otel", False, "a\nb\n"],
                [failed, "a=2", "failed", "otel-0", "otel", True, "oom\n"],
                [failed, "a=2", "failed", "otel-0", "otel", False, "a\nb\n"],
            ],
        )
        self.assertTrue(slof.logs(self.path, self.experiment + 1).empty)

    def test_reopening_appends_to_the_same_file(self):
        self.database.close()
        reopened = Database(self.path)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.start_experiment("/specs/y.yml", "", 1, [], 1.0), 2)

    def test_data_of_an_unknown_run_is_rejected(self):
        with self.assertRaises(IntegrityError):
            self.database.write_loadgen_stats(99, [{"name": "/", "num_requests": 1, "num_failures": 0}])

    def test_samples_of_an_unknown_response_are_rejected(self):
        with Session(self.database.engine) as session, self.assertRaises(IntegrityError):
            session.add(MetricSample(run_id=self.run_id, response_name="missing", timestamp=1.0, value=1.0, labels={}))
            session.commit()


class ConnectTest(unittest.TestCase):
    def test_read_only_needs_an_existing_file_and_refuses_writes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "results.sqlite")
            with self.assertRaises(FileNotFoundError):
                connect(path, read_only=True)
            Database(path).close()
            engine = connect(path, read_only=True)
            with Session(engine) as session, self.assertRaises(OperationalError):
                session.add(LoadgenStat(run_id=1, name="/", requests=1, failures=0))
                session.commit()
            engine.dispose()

    def test_the_models_import_without_oxn_and_gevent(self):
        code = "import sys, slof.models, slof; print(any(m.split('.')[0] in ('oxn', 'gevent') for m in sys.modules))"
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=tempfile.gettempdir())
        self.assertEqual(result.stdout.strip(), "False", result.stderr)


class LoadgenStatsTest(unittest.TestCase):
    def test_in_cluster_statistics_are_returned_as_locust_sent_them(self):
        from oxn.loadgen.locust_kubernetes import LocustKubernetesLoadgenerator

        generator = LocustKubernetesLoadgenerator.__new__(LocustKubernetesLoadgenerator)
        generator.target = mock.MagicMock()
        generator.stats = {"stats": [{"name": "/", "num_requests": 3}]}
        self.assertEqual(generator.request_stats(), [{"name": "/", "num_requests": 3}])
        generator.stats = None
        self.assertEqual(generator.request_stats(), [])
