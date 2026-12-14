import unittest
from unittest import mock

from oxn.common.errors import OxnException
from oxn.core.runner import ExperimentRunner
from oxn.models.treatment import Treatment
from oxn.models.treatment_spec import TreatmentDescription
from oxn.treatments import fault, telemetry, workload
from oxn.treatments.registry import TreatmentRegistry


class TreatmentClassTest(unittest.TestCase):
    def test_every_registered_treatment_is_a_treatment_with_its_action(self):
        registry = TreatmentRegistry()
        for action in registry.actions:
            treatment_class = registry.treatment_class(action)
            with self.subTest(action=action):
                self.assertTrue(issubclass(treatment_class, Treatment))
                self.assertEqual(treatment_class.action, action)

    def test_every_built_in_treatment_is_in_one_package_by_what_it_changes(self):
        packages = {"fault": fault, "workload": workload, "telemetry": telemetry}
        found = {}
        for package_name, package in packages.items():
            for class_name in package.__all__:
                action = getattr(getattr(package, class_name), "action", None)
                # the planned treatments have no action yet
                if action is not None:
                    found.setdefault(action, []).append(package_name)
        self.assertEqual(set(found), set(TreatmentRegistry().actions) - {"empty", "empty_kubernetes"})
        for action, package_names in found.items():
            with self.subTest(action=action):
                self.assertEqual(len(package_names), 1)


def scheduled_runner(left_window: float = 0):
    """A runner without a spec, whose treatments the test sets"""
    with (
        mock.patch("oxn.core.runner.Observer") as observer,
        mock.patch.object(ExperimentRunner, "_build_treatments"),
    ):
        observer.return_value.time_to_wait_left.return_value = left_window
        return ExperimentRunner(orchestrator=mock.MagicMock(), config=mock.MagicMock())


class ScheduleTest(unittest.TestCase):
    """The runner applies treatments in the stage and order of the spec, with their wait and duration"""

    def setUp(self):
        self.events = []
        self.runner = scheduled_runner(left_window=5)
        sleep = mock.patch("oxn.core.runner.time.sleep", side_effect=lambda s: self.events.append(("sleep", s)))
        sleep.start()
        self.addCleanup(sleep.stop)

    def add(self, name, **entry):
        treatment = mock.MagicMock(start=None, end=None)
        treatment.name = name
        treatment.inject.side_effect = lambda: self.events.append(("inject", name))
        treatment.clean.side_effect = lambda: self.events.append(("clean", name))
        treatment.steps.return_value = []
        self.runner.treatments[name] = treatment
        self.runner.descriptions[name] = TreatmentDescription(name=name, action="empty", **entry)
        return treatment

    def test_setup_treatments_are_injected_in_order_and_stay(self):
        self.add("sampling", stage="setup")
        self.add("fault", duration="1m")
        self.add("scale", stage="setup")
        self.runner.apply_setup_treatments()
        self.assertEqual(self.events, [("inject", "sampling"), ("inject", "scale")])
        self.assertEqual([t.name for t in self.runner.applied], ["sampling", "scale"])

    def test_preconditions_are_checked_per_stage(self):
        setup = self.add("autoscaling", stage="setup")
        load = self.add("fault", duration="1m")
        self.runner.check_preconditions("setup")
        setup.preconditions.assert_called_once_with()
        load.preconditions.assert_not_called()

    def test_unmet_preconditions_raise_with_the_messages_of_the_treatment(self):
        setup = self.add("autoscaling", stage="setup")
        setup.preconditions.return_value = False
        setup.messages = ["ad already has an autoscaler"]
        with self.assertRaises(OxnException) as raised:
            self.runner.check_preconditions("setup")
        self.assertIn("autoscaling", str(raised.exception.message))
        self.assertEqual(raised.exception.explanation, "ad already has an autoscaler")

    def test_load_treatments_wait_and_take_their_duration_one_after_another(self):
        self.add("baseline", duration="2m")
        self.add("scale_2", wait="1m")
        self.add("scale_3", wait="30s")
        self.add("delay", duration="45s")
        self.runner.run_load_treatments()
        self.assertEqual(
            self.events,
            [
                ("sleep", 5),
                ("inject", "baseline"),
                ("sleep", 120.0),
                ("clean", "baseline"),
                ("sleep", 60.0),
                ("inject", "scale_2"),
                ("sleep", 30.0),
                ("inject", "scale_3"),
                ("inject", "delay"),
                ("sleep", 45.0),
                ("clean", "delay"),
            ],
        )
        self.assertEqual([t.name for t in self.runner.applied], ["scale_2", "scale_3"])

    def test_what_is_still_in_place_is_cleaned_last_in_first_out(self):
        setup = self.add("resources", stage="setup")
        self.add("scale_2")
        self.add("scale_3")
        self.add("delay", duration="1m")
        self.runner.apply_setup_treatments()
        self.runner.run_load_treatments()
        self.events.clear()
        self.runner.clean_treatments()
        self.assertEqual(self.events, [("clean", "scale_3"), ("clean", "scale_2"), ("clean", "resources")])
        self.assertEqual(self.runner.applied, [])
        self.assertIsNotNone(setup.end)

    def test_the_load_stage_is_cleaned_before_the_setup_stage(self):
        setup = self.add("resources", stage="setup")
        self.add("scale_2")
        self.runner.apply_setup_treatments()
        self.runner.run_load_treatments()
        self.events.clear()
        self.runner.clean_treatments(stage="load")
        self.assertEqual(self.events, [("clean", "scale_2")])
        self.assertEqual(self.runner.applied, [setup])
        self.runner.clean_treatments(stage="setup")
        self.assertEqual(self.events, [("clean", "scale_2"), ("clean", "resources")])
        self.assertEqual(self.runner.applied, [])

    def test_on_change_is_called_when_each_load_treatment_starts_and_ends(self):
        treatment = self.add("fault", duration="1m")
        seen = []
        self.runner.run_load_treatments(on_change=lambda: seen.append((treatment.start is not None, treatment.end)))
        self.assertEqual(seen[0], (True, None))
        self.assertIsNotNone(seen[1][1])
        self.assertEqual(len(seen), 2)
