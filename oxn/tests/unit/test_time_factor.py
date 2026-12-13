import unittest
from typing import cast

import yaml

from oxn.cli.argparser import parse_oxn_args
from oxn.common.utils import scale_time_string, time_string_to_seconds
from oxn.core.time_factor import speed_up
from oxn.core.validation import validate_syntax
from oxn.tests.unit.spec_mocks import experiment_spec_mock
from oxn.tests.unit.test_carbon import CARBON
from oxn.treatments.workload.carbon_autoscale_params import CarbonAutoscaleParams


class ScaleTimeStringTest(unittest.TestCase):
    def test_divides_and_writes_the_largest_units(self):
        self.assertEqual(scale_time_string("1h", 10), "6m")
        self.assertEqual(scale_time_string("10m", 4), "2m30s")
        self.assertEqual(scale_time_string("1s", 3), "333ms333us")
        self.assertEqual(scale_time_string("2m", 0.5), "4m")

    def test_keeps_zero_and_never_reaches_it(self):
        self.assertEqual(scale_time_string("0m", 10), "0m")
        self.assertEqual(scale_time_string("1us", 1000), "1us")

    def test_the_result_parses_back(self):
        for value, factor in [("1h30m", 7), ("45s", 2.5), ("24h", 60)]:
            scaled = scale_time_string(value, factor)
            self.assertAlmostEqual(time_string_to_seconds(scaled), time_string_to_seconds(value) / factor, places=5)


class SpeedUpTest(unittest.TestCase):
    def _spec(self, treatments=None):
        raw = yaml.safe_load(experiment_spec_mock)
        if treatments is not None:
            raw["experiment"]["treatments"] = treatments
        return validate_syntax(raw)

    def test_a_factor_of_one_keeps_the_spec(self):
        spec = self._spec()
        self.assertIs(speed_up(spec, 1), spec)

    def test_the_run_timeline_runs_faster(self):
        spec = self._spec(
            [
                {"delay": {"action": "empty", "wait": "1m", "duration": "30s"}},
                {"setup": {"action": "empty", "stage": "setup"}},
            ]
        )
        fast = speed_up(spec, 10)
        experiment = fast.experiment
        self.assertEqual(experiment.loadgen.run_time, "2s")
        self.assertEqual([(r.left_window, r.right_window) for r in experiment.responses][0], ("12s", "0m"))
        self.assertEqual([(t.wait, t.duration) for t in experiment.treatments], [("6s", "3s"), (None, None)])
        # the original stays as written
        self.assertEqual(spec.experiment.loadgen.run_time, "20s")
        self.assertEqual(spec.experiment.treatments[0].wait, "1m")

    def test_sue_times_in_params_stay(self):
        params = {
            "namespace": "sue",
            "label_selector": "app",
            "label": "recommendation",
            "interface": "eth0",
            "delay_time": "45ms",
        }
        spec = self._spec([{"delay": {"action": "delay", "duration": "1m", "params": params}}])
        fast = speed_up(spec, 10).experiment.treatments[0]
        self.assertEqual(fast.duration, "6s")
        self.assertEqual(fast.params, spec.experiment.treatments[0].params)

    def test_the_carbon_curve_and_the_bands_run_faster(self):
        params = {
            "namespace": "sue",
            "label_selector": "app",
            "targets": {"recommendation": {}},
            "mode": "hpa",
            "hpa": {"cpu_utilization": 70},
            "settings": {"max_replicas": 3},
        }
        entry = {"action": "carbon_autoscale", "params": params, "bands": [{}, {"settings": {"max_replicas": 1}}]}
        raw = yaml.safe_load(experiment_spec_mock)
        raw["experiment"]["carbon"] = {**CARBON, "bands": [200], "min_hold": "2m"}
        raw["experiment"]["treatments"] = [{"carbon": entry}]
        fast = speed_up(validate_syntax(raw), 4).experiment
        assert fast.carbon is not None
        self.assertEqual(
            (fast.carbon.replay_over, fast.carbon.evaluate_every, fast.carbon.min_hold), ("6m", "15s", "30s")
        )
        bands = [cast(CarbonAutoscaleParams, band) for band in fast.treatments[0].bands or []]
        self.assertEqual([band.hpa.scale_down_stabilization for band in bands if band.hpa], ["1m15s", "1m15s"])
        params_hpa = cast(CarbonAutoscaleParams, fast.treatments[0].params).hpa
        assert params_hpa is not None
        self.assertEqual(params_hpa.scale_down_stabilization, "1m15s")


class TimeFactorOptionTest(unittest.TestCase):
    def test_defaults_to_one(self):
        self.assertEqual(parse_oxn_args(["experiments/test.yml"]).time_factor, 1.0)

    def test_run_and_plan_take_it(self):
        self.assertEqual(parse_oxn_args(["experiments/test.yml", "--time-factor", "10"]).time_factor, 10.0)
        self.assertEqual(parse_oxn_args(["plan", "experiments/test.yml", "--time-factor", "2.5"]).time_factor, 2.5)

    def test_rejects_factors_of_zero_and_below(self):
        for value in ["0", "-2", "fast", "nan", "inf"]:
            with self.assertRaises(SystemExit):
                parse_oxn_args(["experiments/test.yml", "--time-factor", value])
