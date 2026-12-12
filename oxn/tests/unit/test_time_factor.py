import copy
import unittest

import yaml

from oxn.cli.argparser import parse_oxn_args
from oxn.common.utils import scale_time_string, time_string_to_seconds
from oxn.core.time_factor import speed_up
from oxn.core.validation import validate_syntax
from oxn.tests.unit.spec_mocks import experiment_spec_mock
from oxn.tests.unit.test_carbon_autoscale import PARAMS
from oxn.treatments.workload.carbon_autoscale import CarbonAutoscaleParams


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

    def test_carbon_autoscale_replays_the_same_window_faster(self):
        params = CarbonAutoscaleParams.model_validate({**copy.deepcopy(PARAMS), "min_hold": "2m"})
        fast = params.sped_up(4)
        self.assertEqual((fast.replay_over, fast.evaluate_every, fast.min_hold), ("6m", "15s", "30s"))
        self.assertEqual(fast.intensity, params.intensity)
        slow_steps = [(e.offset / 4, e.intensity, e.band, e.change) for e in params.evaluations()]
        fast_steps = [(e.offset, e.intensity, e.band, e.change) for e in fast.evaluations()]
        self.assertEqual(fast_steps, slow_steps)

    def test_carbon_autoscale_in_mode_hpa_also_stabilizes_faster(self):
        policy = [{"below": 150, "max_replicas": 3}, {"below": 300, "max_replicas": 2}, {"max_replicas": 1}]
        params = CarbonAutoscaleParams.model_validate(
            {**copy.deepcopy(PARAMS), "mode": "hpa", "hpa": {"cpu_utilization": 70}, "policy": policy}
        )
        fast = params.sped_up(10).hpa
        assert fast is not None
        self.assertEqual((fast.scale_down_stabilization, fast.cpu_utilization), ("30s", 70))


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
