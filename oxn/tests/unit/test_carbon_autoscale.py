"""Test carbon_autoscale: the curve, the policy, the planned steps and the changes through the orchestrator"""

import copy
import os
import tempfile
import unittest
from typing import Any, Dict
from unittest import mock

import yaml

from oxn.common.errors import OrchestratorException, OxnException
from oxn.core.runner import ExperimentRunner
from oxn.core.validation import validate_syntax
from oxn.models.experiment_spec import TreatmentDescription
from oxn.models.orchestrator import Orchestrator
from oxn.models.workload import AutoscalerSettings, ContainerResources, WorkloadSelector
from oxn.tests.unit.spec_mocks import experiment_spec_mock
from oxn.treatments.workload.carbon_autoscale import CarbonAutoscaleParams, CarbonAutoscaleTreatment

SELECTOR = {"namespace": "sue", "label_selector": "app.kubernetes.io/name"}
WORKLOAD = WorkloadSelector(namespace="sue", label_selector="app.kubernetes.io/name", label="recommendation")
FRONTEND = WorkloadSelector(namespace="sue", label_selector="app.kubernetes.io/name", label="frontend")
POLICY = [
    {"below": 150, "replicas": 3, "limits": {"cpu": "1"}},
    {"below": 300, "replicas": 2, "limits": {"cpu": "500m"}},
    {"replicas": 1, "limits": {"cpu": "250m"}},
]
PARAMS: Dict[str, Any] = {
    **SELECTOR,
    "targets": [{"label": "recommendation"}],
    "intensity": {"points": [["0h", 320], ["6h", 180], ["12h", 120], ["18h", 410]], "length": "24h"},
    "replay_over": "24m",
    "evaluate_every": "1m",
    "policy": POLICY,
}
VALUE_COLUMN = "Carbon intensity gCO₂eq/kWh (Life cycle)"
ELECTRICITY_MAPS = f"""Datetime (UTC),Country,Zone name,Zone id,Carbon intensity gCO₂eq/kWh (direct),{VALUE_COLUMN}
2025-04-04T00:00:00.000000,Germany,Germany,DE,450.1,320.5
2025-04-04T01:00:00.000000,Germany,Germany,DE,430,300
2025-04-04T02:00:00.000000,Germany,Germany,DE,100,140
2025-04-04T03:00:00.000000,Germany,Germany,DE,500,410
"""


def params(**changes) -> dict:
    result = copy.deepcopy(PARAMS)
    result.update(changes)
    return result


def curve(**changes) -> dict:
    return {**PARAMS["intensity"], **changes}


class CurveTest(unittest.TestCase):
    def _curve(self, **changes):
        return CarbonAutoscaleParams.model_validate(params(intensity=curve(**changes))).intensity

    def _error(self, **changes) -> str:
        spec = yaml.safe_load(experiment_spec_mock)
        entry = {"action": "carbon_autoscale", "params": params(**changes)}
        spec["experiment"]["treatments"] = [{"carbon": entry}]
        with self.assertRaises(OxnException) as raised:
            validate_syntax(spec)
        return str(raised.exception)

    def test_step_holds_each_value_until_the_next_time(self):
        intensity = self._curve()
        self.assertEqual(intensity.length_seconds, 24 * 3600)
        self.assertEqual([intensity.intensity_at(h * 3600) for h in (0, 5.9, 6, 13, 23.9)], [320, 320, 180, 120, 410])

    def test_linear_interpolates_between_the_times(self):
        intensity = self._curve(interpolation="linear", length="18h")
        self.assertEqual(intensity.intensity_at(3 * 3600), 250)
        self.assertEqual(intensity.intensity_at(18 * 3600), 410)

    def test_the_window_starts_and_ends_where_the_spec_says(self):
        intensity = self._curve(start="6h", length="6h")
        self.assertEqual(intensity.length_seconds, 6 * 3600)
        self.assertEqual([intensity.intensity_at(0), intensity.intensity_at(6 * 3600)], [180, 120])

    def test_dates_and_times_work_like_offsets(self):
        points = [["2024-06-12T00:00:00Z", 320], ["2024-06-12T06:00:00Z", 180]]
        intensity = self._curve(points=points, start="2024-06-12T03:00:00+00:00", length="6h")
        self.assertEqual([intensity.intensity_at(0), intensity.intensity_at(3 * 3600)], [320, 180])

    def test_yaml_dates_are_read_as_dates(self):
        text = "points: [[2024-06-12T00:00:00Z, 320], [2024-06-12T06:00:00Z, 180]]\nlength: 12h\n"
        intensity = self._curve(**yaml.safe_load(text))
        self.assertEqual(intensity.intensity_at(7 * 3600), 180)

    def test_a_csv_file_is_read_relative_to_the_spec(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "de.csv"), "w", encoding="utf-8") as file:
                file.write(ELECTRICITY_MAPS)
            spec = yaml.safe_load(experiment_spec_mock)
            intensity = {"file": "de.csv", "value_column": VALUE_COLUMN, "length": "4h"}
            entry = {"action": "carbon_autoscale", "params": params(intensity=intensity)}
            spec["experiment"]["treatments"] = [{"carbon": entry}]
            parsed = validate_syntax(spec, spec_dir=folder).experiment.treatments[0].params
        assert isinstance(parsed, CarbonAutoscaleParams)
        self.assertEqual(parsed.intensity.file, os.path.join(folder, "de.csv"))
        self.assertEqual([parsed.intensity.intensity_at(h * 3600) for h in (0, 1, 2, 3.5)], [320.5, 300, 140, 410])

    def test_bad_curves_stop_the_spec(self):
        both = {"points": PARAMS["intensity"]["points"], "file": "x.csv"}
        cases = [
            (both, "Set either points or file"),
            ({"points": [["0h", 1], ["2024-06-12T00:00:00Z", 2]]}, "either offsets or dates and times"),
            ({"points": [["1h", 1], ["0h", 2]]}, "have to increase"),
            ({"points": [["0h", -1], ["1h", 2]]}, "cannot be negative"),
            ({"points": [["0h", 1], ["noon", 2]]}, "neither an offset"),
            ({**PARAMS["intensity"], "start": "19h"}, "outside of the trace"),
            ({**PARAMS["intensity"], "interpolation": "linear"}, "linear cannot interpolate"),
            ({"file": "missing.csv"}, "Cannot read"),
            ({**PARAMS["intensity"], "time_column": "time"}, "only apply to a file"),
        ]
        for intensity, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, self._error(intensity=intensity))

    def test_bad_files_name_the_problem(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "de.csv")
            for text, column, expected in (
                (ELECTRICITY_MAPS, "gCO2", "has no column 'gCO2'"),
                (ELECTRICITY_MAPS, None, "line 2: Country is 'Germany', not a number"),
                (ELECTRICITY_MAPS, "Carbon Intensity gCO2eq/kWh (Life cycle)", "its columns are Datetime (UTC)"),
            ):
                with open(path, "w", encoding="utf-8") as file:
                    file.write(text)
                with self.subTest(expected=expected):
                    self.assertIn(expected, self._error(intensity={"file": path, "value_column": column}))


class PolicyTest(unittest.TestCase):
    def _error(self, **changes) -> str:
        with self.assertRaises(ValueError) as raised:
            CarbonAutoscaleParams.model_validate(params(**changes))
        return str(raised.exception)

    def test_bad_policies_targets_and_schedules_are_rejected(self):
        two = [{"label": "recommendation"}, {"label": "frontend"}]
        cases = [
            ({"policy": [{"below": 100, "replicas": 1}]}, "last band of the policy has no below"),
            ({"policy": [{"replicas": 1}, {"replicas": 2}]}, "but the last needs below"),
            ({"policy": [{"below": 300, "replicas": 1}, {"below": 100, "replicas": 2}, {}]}, "have to increase"),
            ({"policy": [{"below": 100}, {}]}, "has to set replicas, max_replicas, requests or limits"),
            ({"policy": [{"requests": {"cpu": "2"}, "limits": {"cpu": "1"}}]}, "cpu request 2 is above its limit 1"),
            ({"targets": []}, "targets"),
            ({"targets": [two[0], two[0]]}, "Target recommendation is listed twice"),
            ({"targets": [{"label": "frontend", "overrides": [{}]}]}, "has 1 overrides, give one per band"),
            (
                {"targets": [{"label": "frontend", "overrides": [{"requests": {"cpu": "2"}}, {}, {}]}]},
                "Target frontend in band 0: a request must not be higher than its limit: cpu request 2",
            ),
            ({"evaluate_every": "25m"}, "at most replay_over"),
            ({"replay_over": "0s"}, "longer than 0s"),
        ]
        for changes, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, self._error(**changes))

    def test_the_first_band_above_the_intensity_applies(self):
        policy = CarbonAutoscaleParams.model_validate(PARAMS)
        self.assertEqual([policy.band_for(i) for i in (0, 149.9, 150, 299, 300, 1000)], [0, 0, 1, 1, 2, 2])

    def test_overrides_go_on_top_of_the_band_of_a_target(self):
        targets = [
            {"label": "recommendation"},
            {
                "label": "frontend-proxy",
                "namespace": "edge",
                "overrides": [{"replicas": 4}, {}, {"limits": {"memory": "1Gi"}}],
            },
        ]
        policy = CarbonAutoscaleParams.model_validate(params(targets=targets))
        self.assertEqual(policy.settings(0, 0), policy.policy[0])
        none = ContainerResources()
        self.assertEqual(
            (policy.settings(1, 0).replicas, policy.settings(1, 0).resources(none).limits), (4, {"cpu": "1"})
        )
        self.assertEqual(
            (policy.settings(1, 1).replicas, policy.settings(1, 1).resources(none).limits), (2, {"cpu": "500m"})
        )
        self.assertEqual(policy.settings(1, 2).resources(none).limits, {"cpu": "250m", "memory": "1Gi"})
        self.assertEqual(policy.settings(1, 2).replicas, 1)
        self.assertEqual(policy.workload(policy.targets[1]).namespace, "edge")
        self.assertEqual(policy.workload(policy.targets[0]), WORKLOAD)


class EvaluationTest(unittest.TestCase):
    def test_the_bands_change_where_the_curve_crosses_them(self):
        evaluations = CarbonAutoscaleParams.model_validate(PARAMS).evaluations()
        self.assertEqual(len(evaluations), 24)
        changes = [(e.offset, e.intensity, e.band) for e in evaluations if e.change]
        self.assertEqual(changes, [(0, 320, 2), (360, 180, 1), (720, 120, 0), (1080, 410, 2)])

    def test_the_same_params_give_the_same_evaluations(self):
        first = CarbonAutoscaleParams.model_validate(PARAMS).evaluations()
        self.assertEqual(first, CarbonAutoscaleParams.model_validate(copy.deepcopy(PARAMS)).evaluations())

    def test_min_hold_delays_a_change(self):
        points = [["0h", 320], ["1h", 120], ["2h", 320], ["5h", 320]]
        evaluations = CarbonAutoscaleParams.model_validate(
            params(intensity={"points": points}, replay_over="5m", min_hold="3m")
        ).evaluations()
        self.assertEqual(
            [(e.wanted, e.band, e.change) for e in evaluations][:4],
            [(2, 2, True), (0, 2, False), (2, 2, False), (2, 2, False)],
        )
        evaluations = CarbonAutoscaleParams.model_validate(
            params(intensity={"points": [["0h", 320], ["1h", 120], ["5h", 120]]}, replay_over="5m", min_hold="3m")
        ).evaluations()
        self.assertEqual([e.offset for e in evaluations if e.change], [0, 180])

    def test_the_last_evaluation_comes_before_the_end_of_the_replay(self):
        evaluations = CarbonAutoscaleParams.model_validate(params(replay_over="25m", evaluate_every="2m")).evaluations()
        self.assertEqual([e.offset for e in evaluations][-2:], [1320, 1440])


def orchestrator(replicas: int = 1) -> mock.Mock:
    """
    An orchestrator of the interface that remembers the replicas each workload was scaled to, and the resources its
    pods were resized to. A resize changes the pods unless they run with the resources already
    """
    result = mock.Mock(spec=Orchestrator)
    state: Dict[WorkloadSelector, int] = {}
    result.get_replicas.side_effect = lambda workload: state.get(workload, replicas)
    result.scale.side_effect = lambda workload, n: state.update({workload: n})
    template = ContainerResources(requests={"cpu": "100m"}, limits={"memory": "256Mi"})
    result.get_resources.return_value = template
    pods: Dict[WorkloadSelector, ContainerResources] = {}

    def resize(workload: WorkloadSelector, resources: ContainerResources, container=None) -> int:
        if pods.get(workload, template) == resources:
            return 0
        pods[workload] = resources
        return state.get(workload, replicas)

    result.resize_instances.side_effect = resize
    return result


def changes(sue: mock.Mock) -> list:
    """The calls that change the SUE or wait for it, in order"""
    names = ("scale", "set_resources", "resize_instances", "wait_for_rollout", "wait_for_resize")
    return [call for call in sue.mock_calls if call[0] in names]


def wait(workload: WorkloadSelector):
    return mock.call.wait_for_rollout(workload, "the carbon-aware change of carbon")


def wait_resized(workload: WorkloadSelector):
    return mock.call.wait_for_resize(workload, "the carbon-aware change of carbon")


BEFORE = {"memory": "256Mi"}
TWO_TARGETS = [{"label": "recommendation"}, {"label": "frontend", "container": "frontend"}]


class TreatmentTest(unittest.TestCase):
    def _treatment(self, orchestrator, **changes):
        return CarbonAutoscaleTreatment(params=params(**changes), name="carbon", orchestrator=orchestrator)

    def test_steps_are_the_band_changes(self):
        steps = self._treatment(orchestrator()).steps()
        self.assertEqual([(s.offset, s.target) for s in steps], [(0, 2), (360, 1), (720, 0), (1080, 2)])
        self.assertEqual(
            steps[1].description,
            "180 gCO2/kWh at 06:00 of the trace, band 1: 2 replicas, limits cpu 500m for 1 targets",
        )
        targets = [{"label": "recommendation"}, {"label": "frontend", "overrides": [{}, {"replicas": 4}, {}]}]
        steps = self._treatment(orchestrator(), targets=targets).steps()
        self.assertTrue(steps[1].description.endswith("for 2 targets, except frontend 4 replicas, limits cpu 500m"))

    def test_a_band_changes_every_target_before_it_waits_for_them(self):
        sue = orchestrator(replicas=2)
        treatment = self._treatment(sue, targets=TWO_TARGETS)
        self.assertTrue(treatment.preconditions())
        treatment.inject()
        steps = treatment.steps()
        sue.reset_mock()
        treatment.apply_step(steps[0])
        quarter = ContainerResources({"cpu": "100m"}, {**BEFORE, "cpu": "250m"})
        self.assertEqual(
            changes(sue),
            [
                mock.call.scale(WORKLOAD, 1),
                mock.call.scale(FRONTEND, 1),
                wait(WORKLOAD),
                wait(FRONTEND),
                mock.call.resize_instances(WORKLOAD, quarter, None),
                mock.call.resize_instances(FRONTEND, quarter, "frontend"),
                wait_resized(WORKLOAD),
                wait_resized(FRONTEND),
            ],
        )
        sue.set_resources.assert_not_called()
        sue.reset_mock()
        treatment.apply_step(steps[2])
        whole = ContainerResources({"cpu": "100m"}, {**BEFORE, "cpu": "1"})
        # scaling up first, so the resize also covers the new pods
        self.assertEqual(
            changes(sue),
            [
                mock.call.scale(WORKLOAD, 3),
                mock.call.scale(FRONTEND, 3),
                wait(WORKLOAD),
                wait(FRONTEND),
                mock.call.resize_instances(WORKLOAD, whole, None),
                mock.call.resize_instances(FRONTEND, whole, "frontend"),
                wait_resized(WORKLOAD),
                wait_resized(FRONTEND),
            ],
        )
        self.assertEqual(set(treatment.applied), {0, 720})
        self.assertEqual(set(treatment.applied[720][1]), {0, 1})

    def test_an_override_gives_a_target_its_own_values(self):
        sue = orchestrator()
        targets = [
            {"label": "recommendation"},
            {"label": "frontend", "overrides": [{"replicas": 4}, {}, {"replicas": 2}]},
        ]
        treatment = self._treatment(sue, targets=targets, policy=[{"below": 200, "replicas": 3}, {"below": 300}, {}])
        treatment.inject()
        for step in treatment.steps():
            treatment.apply_step(step)
        scaled = [(call.args[0].label, call.args[1]) for call in sue.scale.call_args_list]
        # bands 2, 0, 2 along the curve, 320, 180, 410: band 2 sets no replicas, so recommendation keeps its 1, and
        # goes back to it after band 0
        self.assertEqual(
            scaled,
            [("frontend", 2), ("recommendation", 3), ("frontend", 4), ("recommendation", 1), ("frontend", 2)],
        )

    def test_clean_brings_back_every_target_from_before(self):
        sue = orchestrator(replicas=2)
        treatment = self._treatment(sue, targets=TWO_TARGETS)
        treatment.inject()
        treatment.apply_step(treatment.steps()[2])
        sue.reset_mock()
        treatment.clean()
        before = sue.get_resources.return_value
        self.assertEqual(
            changes(sue),
            [
                mock.call.scale(WORKLOAD, 2),
                mock.call.scale(FRONTEND, 2),
                wait(WORKLOAD),
                wait(FRONTEND),
                mock.call.resize_instances(WORKLOAD, before, None),
                mock.call.resize_instances(FRONTEND, before, "frontend"),
                wait_resized(WORKLOAD),
                wait_resized(FRONTEND),
            ],
        )

    def test_a_failing_target_does_not_stop_the_others(self):
        sue = orchestrator()
        treatment = self._treatment(sue, targets=TWO_TARGETS, policy=[{"below": 200, "replicas": 3}, {}])
        treatment.inject()
        sue.scale.side_effect = lambda workload, n, wait=True: (
            (_ for _ in ()).throw(OrchestratorException(message="Forbidden")) if workload == WORKLOAD else None
        )
        treatment.apply_step(treatment.steps()[1])
        self.assertEqual(sue.scale.call_count, 2)
        sue.wait_for_rollout.assert_called_once_with(FRONTEND, "the carbon-aware change of carbon")
        self.assertIn("Forbidden", treatment.messages)

    def test_only_replicas_leave_the_resources_alone(self):
        sue = orchestrator()
        treatment = self._treatment(sue, policy=[{"below": 200, "replicas": 3}, {}])
        self.assertTrue(treatment.preconditions())
        treatment.inject()
        for step in treatment.steps():
            treatment.apply_step(step)
        treatment.clean()
        sue.get_resources.assert_not_called()
        sue.set_resources.assert_not_called()
        self.assertEqual(sue.scale.call_args_list, [mock.call(WORKLOAD, 3), mock.call(WORKLOAD, 1)])

    def test_pods_that_run_with_the_resources_are_not_waited_for(self):
        sue = orchestrator()
        policy = [{"below": 200, "replicas": 3, "limits": {"cpu": "1"}}, {"limits": {"cpu": "1"}}]
        treatment = self._treatment(sue, policy=policy)
        treatment.inject()
        for step in treatment.steps():
            treatment.apply_step(step)
        self.assertEqual(sue.resize_instances.call_count, 3)
        self.assertEqual(sue.wait_for_resize.call_count, 1)

    def test_nothing_changes_if_inject_cannot_read_every_target(self):
        sue = orchestrator()
        sue.get_replicas.side_effect = lambda workload: (
            (_ for _ in ()).throw(OrchestratorException(message="No deployment")) if workload == FRONTEND else 1
        )
        treatment = self._treatment(sue, targets=TWO_TARGETS)
        self.assertFalse(treatment.preconditions())
        treatment.inject()
        for step in treatment.steps():
            treatment.apply_step(step)
        treatment.clean()
        sue.scale.assert_not_called()
        sue.set_resources.assert_not_called()
        self.assertIn("carbon changes nothing, it could not read every target", treatment.messages)
        self.assertIsNone(treatment.records())

    def test_records_hold_every_evaluation_and_target_until_the_end(self):
        sue = orchestrator()
        targets = [{"label": "recommendation"}, {"label": "frontend", "overrides": [{}, {"replicas": 4}, {}]}]
        treatment = self._treatment(sue, targets=targets)
        treatment.start = 1_700_000_000.0
        treatment.inject()
        for step in treatment.steps()[:2]:
            treatment.apply_step(step)
        treatment.end = treatment.start + 600
        records = treatment.records()
        assert records is not None
        self.assertEqual(len(records), 22)
        at_six = records[records.timestamp == 1_700_000_360.0].set_index("target")
        self.assertEqual(dict(at_six.replicas), {"recommendation": 2, "frontend": 4})
        self.assertEqual(dict(at_six.cpu_limit), {"recommendation": "500m", "frontend": "500m"})
        self.assertEqual(set(at_six.memory_limit), {"256Mi"})
        self.assertTrue(at_six.change.all())
        self.assertFalse(at_six.ready_at.isna().any())
        self.assertTrue(records[~records.change].ready_at.isna().all())
        self.assertEqual(str(records.index[0]), "2023-11-14 22:13:20+00:00")


HPA_POLICY = [{"below": 150, "max_replicas": 3}, {"below": 300, "max_replicas": 2}, {"max_replicas": 1}]
HPA: Dict[str, Any] = {"mode": "hpa", "hpa": {"cpu_utilization": 70}, "policy": HPA_POLICY}


def autoscaler(max_replicas: int, min_replicas: int = 1) -> AutoscalerSettings:
    return AutoscalerSettings(min_replicas, max_replicas, 70, 300.0)


class HpaModeTest(unittest.TestCase):
    def _treatment(self, orchestrator, **changes):
        return CarbonAutoscaleTreatment(params=params(**{**HPA, **changes}), name="carbon", orchestrator=orchestrator)

    def _error(self, **changes) -> str:
        with self.assertRaises(ValueError) as raised:
            CarbonAutoscaleParams.model_validate(params(**{**HPA, **changes}))
        return str(raised.exception)

    def test_bad_hpa_params_are_rejected(self):
        cases = [
            ({"hpa": None}, "Mode hpa needs hpa"),
            ({"policy": [{"below": 150, "max_replicas": 3}, {"replicas": 2}]}, "mode hpa only sets max_replicas"),
            ({"policy": [{"below": 150, "max_replicas": 3}, {"limits": {"cpu": "1"}}]}, "mode hpa only sets"),
            ({"policy": [{"below": 150, "max_replicas": 3}, {}]}, "Target recommendation in band 1: mode hpa needs"),
            (
                {"targets": [{"label": "recommendation", "min_replicas": 2}]},
                "Target recommendation in band 2: max_replicas 1 is below min_replicas 2",
            ),
            ({"hpa": {"cpu_utilization": 0}}, "cpu_utilization"),
            ({"mode": "replicas", "policy": POLICY}, "hpa only applies to mode hpa"),
            ({"mode": "replicas", "hpa": None, "policy": HPA_POLICY}, "max_replicas only applies to mode hpa"),
            (
                {"mode": "replicas", "hpa": None, "policy": POLICY, "targets": [{"label": "ad", "min_replicas": 2}]},
                "min_replicas only applies to mode hpa",
            ),
        ]
        for changes, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, self._error(**changes))

    def test_targets_and_overrides_set_their_own_bounds(self):
        targets = [
            {"label": "recommendation"},
            {"label": "frontend-proxy", "min_replicas": 2, "overrides": [{"max_replicas": 4}, {}, {"max_replicas": 2}]},
        ]
        policy = CarbonAutoscaleParams.model_validate(params(**{**HPA, "targets": targets}))
        self.assertEqual(policy.autoscaler(0, 2), autoscaler(1))
        self.assertEqual(policy.autoscaler(1, 0), autoscaler(4, 2))
        self.assertEqual(policy.autoscaler(1, 1), autoscaler(2, 2))

    def test_steps_set_the_bounds_of_every_autoscaler_without_waiting(self):
        sue = orchestrator(replicas=2)
        sue.get_autoscaler.return_value = None
        treatment = self._treatment(sue, targets=TWO_TARGETS)
        self.assertTrue(treatment.preconditions())
        treatment.inject()
        steps = treatment.steps()
        self.assertEqual([(s.offset, s.target) for s in steps], [(0, 2), (360, 1), (720, 0), (1080, 2)])
        self.assertTrue(steps[1].description.endswith("band 1: at most 2 replicas for 2 targets"))
        for step in steps[:3]:
            treatment.apply_step(step)
        self.assertEqual(
            sue.set_autoscaler.call_args_list,
            [
                mock.call(WORKLOAD, autoscaler(1)),
                mock.call(FRONTEND, autoscaler(1)),
                mock.call(WORKLOAD, autoscaler(2)),
                mock.call(FRONTEND, autoscaler(2)),
                mock.call(WORKLOAD, autoscaler(3)),
                mock.call(FRONTEND, autoscaler(3)),
            ],
        )
        self.assertEqual(changes(sue), [])
        self.assertEqual(set(treatment.applied[360][1]), {0, 1})
        self.assertEqual(treatment.messages, [])

    def test_clean_removes_the_autoscalers_and_scales_back(self):
        sue = orchestrator(replicas=2)
        treatment = self._treatment(sue, targets=TWO_TARGETS)
        treatment.inject()
        treatment.apply_step(treatment.steps()[0])
        # what the autoscalers left
        sue.scale(WORKLOAD, 1)
        sue.scale(FRONTEND, 3)
        sue.reset_mock()
        treatment.clean()
        self.assertEqual(
            [call for call in sue.mock_calls if call[0] in ("remove_autoscaler", "scale", "wait_for_rollout")],
            [
                mock.call.remove_autoscaler(WORKLOAD),
                mock.call.remove_autoscaler(FRONTEND),
                mock.call.scale(FRONTEND, 2),
                wait(FRONTEND),
                mock.call.scale(WORKLOAD, 2),
                wait(WORKLOAD),
            ],
        )
        sue.set_resources.assert_not_called()

    def test_preconditions_need_no_autoscaler_and_a_cpu_request_or_limit(self):
        sue = orchestrator()
        sue.get_autoscaler.return_value = autoscaler(5)
        sue.get_resources.return_value = ContainerResources(limits={"memory": "256Mi"})
        treatment = self._treatment(sue)
        self.assertFalse(treatment.preconditions())
        self.assertIn("already has an autoscaler", treatment.messages[0])
        self.assertIn("has no CPU request or limit", treatment.messages[1])
        sue.get_autoscaler.return_value = None
        sue.get_resources.return_value = ContainerResources(limits={"cpu": "300m"})
        treatment = self._treatment(sue)
        self.assertTrue(treatment.preconditions())

    def test_a_failing_autoscaler_does_not_stop_the_others(self):
        sue = orchestrator()
        sue.set_autoscaler.side_effect = lambda workload, settings: (
            (_ for _ in ()).throw(OrchestratorException(message="Forbidden")) if workload == WORKLOAD else None
        )
        treatment = self._treatment(sue, targets=TWO_TARGETS)
        treatment.inject()
        treatment.apply_step(treatment.steps()[0])
        self.assertEqual(sue.set_autoscaler.call_count, 2)
        self.assertEqual(set(treatment.applied[0][1]), {1})
        self.assertIn("Forbidden", treatment.messages)

    def test_records_hold_the_bounds_instead_of_replicas(self):
        treatment = self._treatment(orchestrator())
        treatment.start = 1_700_000_000.0
        treatment.inject()
        treatment.apply_step(treatment.steps()[0])
        records = treatment.records()
        assert records is not None
        first = records.iloc[0]
        self.assertEqual((first.replicas, first.min_replicas, first.max_replicas), (None, 1, 1))
        self.assertEqual(first.intensity, 320)


class RunnerStepTest(unittest.TestCase):
    def _runner(self):
        with (
            mock.patch("oxn.core.runner.Observer") as observer,
            mock.patch.object(ExperimentRunner, "_build_treatments"),
        ):
            observer.return_value.time_to_wait_left.return_value = 0
            return ExperimentRunner(orchestrator=mock.MagicMock(), config=mock.MagicMock())

    def test_steps_are_applied_at_their_offsets_after_the_injection(self):
        runner = self._runner()
        treatment = CarbonAutoscaleTreatment(params=PARAMS, name="carbon", orchestrator=orchestrator())
        runner.treatments["carbon"] = treatment
        runner.descriptions["carbon"] = TreatmentDescription(name="carbon", action="carbon_autoscale", duration="24m")
        clock = {"now": 100.0}
        events = []

        def sleep(seconds):
            events.append(("sleep", seconds))
            clock["now"] += seconds

        def apply_step(step):
            events.append(("step", step.offset))
            # a rollout that takes 30 seconds
            clock["now"] += 30

        with (
            mock.patch("oxn.core.runner.time.sleep", side_effect=sleep),
            mock.patch("oxn.core.runner.time.monotonic", side_effect=lambda: clock["now"]),
            mock.patch.object(treatment, "apply_step", side_effect=apply_step),
        ):
            runner.run_load_treatments()
        self.assertEqual(
            events,
            [
                ("sleep", 0),
                ("step", 0),
                ("sleep", 330),
                ("step", 360),
                ("sleep", 330),
                ("step", 720),
                ("sleep", 330),
                ("step", 1080),
                ("sleep", 330),
            ],
        )
        self.assertIsNotNone(treatment.end)

    def test_steps_need_the_load_stage_and_a_long_enough_duration(self):
        treatment = CarbonAutoscaleTreatment(params=PARAMS, name="carbon", orchestrator=orchestrator())
        for entry, expected in (
            ({"stage": "setup"}, "needs stage: load"),
            ({"duration": "10m"}, "ends before its last step"),
        ):
            description = TreatmentDescription.model_validate({"name": "carbon", "action": "carbon_autoscale", **entry})
            with self.subTest(expected=expected), self.assertRaises(OxnException) as raised:
                ExperimentRunner._check_steps(treatment, description)
            self.assertIn(expected, str(raised.exception.message))
        ExperimentRunner._check_steps(treatment, TreatmentDescription(name="c", action="carbon_autoscale"))
