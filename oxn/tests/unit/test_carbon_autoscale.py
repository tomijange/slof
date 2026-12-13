"""Test carbon_autoscale: its params, the changes through the orchestrator, and the checks of its bands"""

import copy
import unittest
from typing import Any, Dict
from unittest import mock

from oxn.common.errors import OrchestratorException, OxnException
from oxn.models.orchestrator import Orchestrator
from oxn.models.workload import AutoscalerSettings, ContainerResources, WorkloadSelector
from oxn.treatments.workload.carbon_autoscale import CarbonAutoscaleParams, CarbonAutoscaleTreatment

WORKLOAD = WorkloadSelector(namespace="sue", label_selector="app.kubernetes.io/name", label="recommendation")
FRONTEND = WorkloadSelector(namespace="sue", label_selector="app.kubernetes.io/name", label="frontend")
PARAMS: Dict[str, Any] = {
    "namespace": "sue",
    "label_selector": "app.kubernetes.io/name",
    "targets": {"recommendation": {}},
    "settings": {"replicas": 1, "limits": {"cpu": "250m"}},
}
TWO_TARGETS = {"recommendation": {}, "frontend": {"container": "frontend"}}
BEFORE = {"memory": "256Mi"}


def params(**changes) -> Dict[str, Any]:
    result = copy.deepcopy(PARAMS)
    result.update(changes)
    return result


def validated(**changes) -> CarbonAutoscaleParams:
    return CarbonAutoscaleParams.model_validate(params(**changes))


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
    result.get_autoscaler.return_value = None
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
    return mock.call.wait_for_rollout(workload, "the change of carbon")


def wait_resized(workload: WorkloadSelector):
    return mock.call.wait_for_resize(workload, "the change of carbon")


def limited(cpu: str) -> ContainerResources:
    return ContainerResources({"cpu": "100m"}, {**BEFORE, "cpu": cpu})


class ParamsTest(unittest.TestCase):
    def _error(self, **changes) -> str:
        with self.assertRaises(ValueError) as raised:
            validated(**changes)
        return str(raised.exception)

    def test_bad_params_are_rejected(self):
        cases = [
            ({"targets": {}}, "targets"),
            ({"settings": {"requests": {"cpu": "2"}, "limits": {"cpu": "1"}}}, "cpu request 2 is above its limit 1"),
            (
                {"targets": {"frontend": {"requests": {"cpu": "1"}}}},
                "Target frontend: a request must not be higher than its limit: cpu request 1",
            ),
            ({"settings": {"replicas": -1}}, "replicas"),
        ]
        for changes, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, self._error(**changes))

    def test_a_target_sets_its_own_values_on_top_of_settings(self):
        targets = {
            "recommendation": {},
            "frontend-proxy": {"namespace": "edge", "replicas": 4, "limits": {"memory": "1Gi"}},
        }
        policy = validated(targets=targets)
        none = ContainerResources()
        self.assertEqual(policy.target_settings("recommendation"), policy.settings)
        proxy = policy.target_settings("frontend-proxy")
        self.assertEqual((proxy.replicas, proxy.resources(none).limits), (4, {"cpu": "250m", "memory": "1Gi"}))
        self.assertEqual(policy.workload("frontend-proxy").namespace, "edge")
        self.assertEqual(policy.workload("recommendation"), WORKLOAD)
        self.assertEqual(
            policy.describe(),
            "1 replicas, limits cpu 250m for 2 targets, except frontend-proxy 4 replicas, limits cpu 250m, memory 1Gi",
        )

    def test_bands_need_the_same_targets_and_mode(self):
        hpa = {"mode": "hpa", "hpa": {"cpu_utilization": 70}, "settings": {"max_replicas": 2}}
        cases = [
            ([validated(), validated(targets=TWO_TARGETS)], "band 1 has other targets than band 0"),
            ([validated(), validated(namespace="other")], "band 1 has other targets than band 0"),
            ([validated(), validated(**hpa)], "band 1 is in mode hpa, band 0 in mode replicas"),
        ]
        for bands, expected in cases:
            with self.subTest(expected=expected), self.assertRaises(ValueError) as raised:
                CarbonAutoscaleTreatment.check_bands(list(bands))
            self.assertIn(expected, str(raised.exception))
        CarbonAutoscaleTreatment.check_bands([validated(), validated(settings={"replicas": 3})])


class TreatmentTest(unittest.TestCase):
    def _treatment(self, orchestrator, **changes):
        return CarbonAutoscaleTreatment(params=params(**changes), name="carbon", orchestrator=orchestrator)

    def test_inject_applies_the_params_and_a_change_applies_the_next_ones(self):
        sue = orchestrator(replicas=2)
        treatment = self._treatment(sue, targets=TWO_TARGETS)
        self.assertTrue(treatment.preconditions())
        self.assertEqual(treatment.steps(), [])
        treatment.inject()
        self.assertEqual(
            changes(sue),
            [
                mock.call.scale(WORKLOAD, 1),
                mock.call.scale(FRONTEND, 1),
                wait(WORKLOAD),
                wait(FRONTEND),
                mock.call.resize_instances(WORKLOAD, limited("250m"), None),
                mock.call.resize_instances(FRONTEND, limited("250m"), "frontend"),
                wait_resized(WORKLOAD),
                wait_resized(FRONTEND),
            ],
        )
        sue.reset_mock()
        treatment.change_params(params(targets=TWO_TARGETS, settings={"replicas": 3, "limits": {"cpu": "1"}}))
        # scaling up first, so the resize also covers the new pods
        self.assertEqual(
            changes(sue),
            [
                mock.call.scale(WORKLOAD, 3),
                mock.call.scale(FRONTEND, 3),
                wait(WORKLOAD),
                wait(FRONTEND),
                mock.call.resize_instances(WORKLOAD, limited("1"), None),
                mock.call.resize_instances(FRONTEND, limited("1"), "frontend"),
                wait_resized(WORKLOAD),
                wait_resized(FRONTEND),
            ],
        )
        sue.set_resources.assert_not_called()
        self.assertEqual(treatment.params.target_settings("frontend").replicas, 3)
        self.assertEqual([set(a.ready) for a in treatment.applications], [{"recommendation", "frontend"}] * 2)

    def test_clean_brings_back_every_target_from_before(self):
        sue = orchestrator(replicas=2)
        treatment = self._treatment(sue, targets=TWO_TARGETS)
        treatment.inject()
        treatment.change_params(params(targets=TWO_TARGETS, settings={"replicas": 3, "limits": {"cpu": "1"}}))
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

    def test_a_target_keeps_what_the_params_leave_out(self):
        sue = orchestrator(replicas=2)
        treatment = self._treatment(sue, targets={"recommendation": {}, "frontend": {"replicas": 4}}, settings={})
        treatment.inject()
        self.assertEqual(sue.scale.call_args_list, [mock.call(FRONTEND, 4)])
        # the pods run with the resources from before already, nothing to wait for
        sue.wait_for_resize.assert_not_called()

    def test_a_failing_target_does_not_stop_the_others(self):
        sue = orchestrator()
        treatment = self._treatment(sue, targets=TWO_TARGETS, settings={"replicas": 3})
        sue.scale.side_effect = lambda workload, n: (
            (_ for _ in ()).throw(OrchestratorException(message="Forbidden")) if workload == WORKLOAD else None
        )
        treatment.inject()
        self.assertEqual(sue.scale.call_count, 2)
        sue.wait_for_rollout.assert_called_once_with(FRONTEND, "the change of carbon")
        self.assertIn("Forbidden", treatment.messages)
        self.assertEqual(set(treatment.applications[0].ready), {"frontend"})

    def test_pods_that_run_with_the_resources_are_not_waited_for(self):
        sue = orchestrator()
        treatment = self._treatment(sue, settings={"replicas": 3, "limits": {"cpu": "1"}})
        treatment.inject()
        treatment.change_params(params(settings={"limits": {"cpu": "1"}}))
        self.assertEqual(sue.resize_instances.call_count, 2)
        self.assertEqual(sue.wait_for_resize.call_count, 1)

    def test_nothing_changes_if_inject_cannot_read_every_target(self):
        sue = orchestrator()
        sue.get_replicas.side_effect = lambda workload: (
            (_ for _ in ()).throw(OrchestratorException(message="No deployment")) if workload == FRONTEND else 1
        )
        treatment = self._treatment(sue, targets=TWO_TARGETS)
        self.assertFalse(treatment.preconditions())
        treatment.inject()
        treatment.change_params(params(targets=TWO_TARGETS, settings={"replicas": 3}))
        treatment.clean()
        sue.scale.assert_not_called()
        sue.resize_instances.assert_not_called()
        self.assertIn("carbon changes nothing, it could not read every target", treatment.messages)
        self.assertIsNone(treatment.records())

    def test_params_that_do_not_validate_change_nothing(self):
        sue = orchestrator()
        treatment = self._treatment(sue)
        treatment.inject()
        sue.reset_mock()
        with self.assertRaises(OxnException):
            treatment.change_params(params(settings={"replicas": -1}))
        self.assertEqual(changes(sue), [])

    def test_records_hold_every_application_and_target(self):
        sue = orchestrator()
        targets = {"recommendation": {}, "frontend": {"replicas": 4}}
        treatment = self._treatment(sue, targets=targets)
        with mock.patch("oxn.treatments.workload.carbon_autoscale.utc_timestamp", return_value=1_700_000_000.0):
            treatment.inject()
        treatment.change_params(params(targets=targets, settings={"replicas": 2, "limits": {"cpu": "500m"}}))
        records = treatment.records()
        assert records is not None
        self.assertEqual(len(records), 4)
        self.assertEqual(str(records.index[0]), "2023-11-14 22:13:20+00:00")
        last = records.iloc[2:].set_index("target")
        self.assertEqual(dict(last.replicas), {"recommendation": 2, "frontend": 4})
        self.assertEqual(dict(last.cpu_limit), {"recommendation": "500m", "frontend": "500m"})
        self.assertEqual(set(last.memory_limit), {"256Mi"})
        self.assertFalse(last.ready_at.isna().any())
        self.assertNotIn("intensity", records.columns)


HPA: Dict[str, Any] = {"mode": "hpa", "hpa": {"cpu_utilization": 70}, "settings": {"max_replicas": 3}}


def autoscaler(max_replicas: int, min_replicas: int = 1) -> AutoscalerSettings:
    return AutoscalerSettings(min_replicas, max_replicas, 70, 300.0)


def hpa(**changes) -> Dict[str, Any]:
    return params(**{**HPA, **changes})


class HpaModeTest(unittest.TestCase):
    def _treatment(self, orchestrator, **changes):
        return CarbonAutoscaleTreatment(params=hpa(**changes), name="carbon", orchestrator=orchestrator)

    def _error(self, **changes) -> str:
        with self.assertRaises(ValueError) as raised:
            CarbonAutoscaleParams.model_validate(hpa(**changes))
        return str(raised.exception)

    def test_bad_hpa_params_are_rejected(self):
        cases = [
            ({"hpa": None}, "Mode hpa needs hpa"),
            ({"settings": {"max_replicas": 3, "replicas": 2}}, "not replicas or requests"),
            ({"settings": {"max_replicas": 3, "requests": {"cpu": "50m"}}}, "not replicas or requests"),
            (
                {"settings": {"max_replicas": 3, "limits": {"cpu": "1"}}},
                "Target recommendation: limits in mode hpa need max_replicas equal to min_replicas 1",
            ),
            ({"settings": {}}, "Target recommendation: mode hpa needs max_replicas"),
            (
                {"targets": {"recommendation": {"min_replicas": 4}}},
                "Target recommendation: max_replicas 3 is below min_replicas 4",
            ),
            ({"hpa": {"cpu_utilization": 0}}, "cpu_utilization"),
            ({"mode": "replicas", "settings": {}}, "hpa only applies to mode hpa"),
            ({"mode": "replicas", "hpa": None}, "max_replicas only applies to mode hpa"),
            (
                {"mode": "replicas", "hpa": None, "settings": {}, "targets": {"ad": {"min_replicas": 2}}},
                "min_replicas only applies to mode hpa",
            ),
        ]
        for changes, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, self._error(**changes))

    def test_targets_set_their_own_bounds(self):
        targets = {"recommendation": {}, "frontend-proxy": {"min_replicas": 2, "max_replicas": 4}}
        policy = CarbonAutoscaleParams.model_validate(hpa(targets=targets))
        self.assertEqual(policy.autoscaler("recommendation"), autoscaler(3))
        self.assertEqual(policy.autoscaler("frontend-proxy"), autoscaler(4, 2))
        self.assertEqual(policy.sped_up(10).autoscaler("recommendation").scale_down_stabilization, 30.0)

    def test_inject_and_changes_set_the_bounds_of_every_autoscaler_without_waiting(self):
        sue = orchestrator(replicas=2)
        treatment = self._treatment(sue, targets=TWO_TARGETS)
        self.assertTrue(treatment.preconditions())
        treatment.inject()
        treatment.change_params(hpa(targets=TWO_TARGETS, settings={"max_replicas": 1}))
        self.assertEqual(
            sue.set_autoscaler.call_args_list,
            [
                mock.call(WORKLOAD, autoscaler(3)),
                mock.call(FRONTEND, autoscaler(3)),
                mock.call(WORKLOAD, autoscaler(1)),
                mock.call(FRONTEND, autoscaler(1)),
            ],
        )
        # the pods run with the resources of the template, so the resize changes and waits for nothing
        sue.scale.assert_not_called()
        sue.wait_for_rollout.assert_not_called()
        sue.wait_for_resize.assert_not_called()
        self.assertEqual(set(treatment.applications[1].ready), {"recommendation", "frontend"})
        self.assertEqual(treatment.messages, [])

    def test_pinned_params_resize_the_pods_and_the_next_ones_give_them_back(self):
        sue = orchestrator()
        treatment = self._treatment(sue, settings={"max_replicas": 1, "limits": {"cpu": "250m"}})
        self.assertTrue(treatment.preconditions())
        treatment.inject()
        treatment.change_params(hpa(settings={"max_replicas": 2}))
        template = ContainerResources({"cpu": "100m"}, BEFORE)
        self.assertEqual(
            changes(sue),
            [
                mock.call.resize_instances(WORKLOAD, limited("250m"), None),
                wait_resized(WORKLOAD),
                mock.call.resize_instances(WORKLOAD, template, None),
                wait_resized(WORKLOAD),
            ],
        )
        self.assertEqual(
            sue.set_autoscaler.call_args_list, [mock.call(WORKLOAD, autoscaler(1)), mock.call(WORKLOAD, autoscaler(2))]
        )
        sue.reset_mock()
        treatment.clean()
        sue.set_resources.assert_not_called()
        self.assertEqual(treatment.messages, [])

    def test_clean_removes_the_autoscalers_and_scales_back(self):
        sue = orchestrator(replicas=2)
        treatment = self._treatment(sue, targets=TWO_TARGETS)
        treatment.inject()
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
        self.assertTrue(self._treatment(sue).preconditions())

    def test_a_failing_autoscaler_does_not_stop_the_others(self):
        sue = orchestrator()
        sue.set_autoscaler.side_effect = lambda workload, settings: (
            (_ for _ in ()).throw(OrchestratorException(message="Forbidden")) if workload == WORKLOAD else None
        )
        treatment = self._treatment(sue, targets=TWO_TARGETS)
        treatment.inject()
        self.assertEqual(sue.set_autoscaler.call_count, 2)
        self.assertEqual(set(treatment.applications[0].ready), {"frontend"})
        self.assertIn("Forbidden", treatment.messages)

    def test_records_hold_the_bounds_instead_of_replicas(self):
        treatment = self._treatment(orchestrator())
        treatment.inject()
        records = treatment.records()
        assert records is not None
        first = records.iloc[0]
        self.assertEqual((first.replicas, first.min_replicas, first.max_replicas), (None, 1, 3))
