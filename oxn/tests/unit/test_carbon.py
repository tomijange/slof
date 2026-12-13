"""Test experiment.carbon: the curve, the bands and their evaluations, bands of treatments, and the replay"""

import copy
import math
import os
import tempfile
import unittest
from typing import Any, Dict, List, cast
from unittest import mock

import yaml

from oxn.common.errors import OxnException
from oxn.common.utils import merge_patch
from oxn.core.runner import ExperimentRunner
from oxn.core.validation import validate_syntax
from oxn.models.carbon import CarbonSchedule
from oxn.models.treatment_spec import TreatmentDescription
from oxn.tests.unit.spec_mocks import experiment_spec_mock
from oxn.treatments.workload.carbon_autoscale_params import CarbonAutoscaleParams

CURVE: Dict[str, Any] = {"points": [["0h", 320], ["6h", 180], ["12h", 120], ["18h", 410]], "length": "24h"}
CARBON: Dict[str, Any] = {"intensity": CURVE, "replay_over": "24m", "evaluate_every": "1m", "bands": [150, 300]}
"""Bands 2, 1, 0 and 2 along the curve, a change every 6 minutes of the replay"""
VALUE_COLUMN = "Carbon intensity gCO₂eq/kWh (Life cycle)"
ELECTRICITY_MAPS = f"""Datetime (UTC),Country,Zone name,Zone id,Carbon intensity gCO₂eq/kWh (direct),{VALUE_COLUMN}
2025-04-04T00:00:00.000000,Germany,Germany,DE,450.1,320.5
2025-04-04T01:00:00.000000,Germany,Germany,DE,430,300
2025-04-04T02:00:00.000000,Germany,Germany,DE,100,140
2025-04-04T03:00:00.000000,Germany,Germany,DE,500,410
"""


def carbon(**changes) -> Dict[str, Any]:
    result = copy.deepcopy(CARBON)
    result.update(changes)
    return result


def schedule(**changes) -> CarbonSchedule:
    return CarbonSchedule.model_validate(carbon(**changes))


def spec(carbon_section: Any = None, treatments: Any = None) -> Dict[str, Any]:
    raw = yaml.safe_load(experiment_spec_mock)
    if carbon_section is not None:
        raw["experiment"]["carbon"] = carbon_section
    if treatments is not None:
        raw["experiment"]["treatments"] = treatments
    return raw


def spec_error(raw: Dict[str, Any], spec_dir: str | None = None) -> str:
    with unittest.TestCase().assertRaises(OxnException) as raised:
        validate_syntax(raw, spec_dir=spec_dir)
    return f"{raised.exception.message} {raised.exception.explanation}"


class CurveTest(unittest.TestCase):
    def _curve(self, **changes):
        return schedule(intensity={**CURVE, **changes}).intensity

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
            intensity = {"file": "de.csv", "value_column": VALUE_COLUMN, "length": "4h"}
            parsed = validate_syntax(spec(carbon(intensity=intensity)), spec_dir=folder).experiment.carbon
        assert parsed is not None
        self.assertEqual(parsed.intensity.file, os.path.join(folder, "de.csv"))
        self.assertEqual([parsed.intensity.intensity_at(h * 3600) for h in (0, 1, 2, 3.5)], [320.5, 300, 140, 410])

    def test_bad_curves_stop_the_spec(self):
        cases = [
            ({"points": CURVE["points"], "file": "x.csv"}, "Set either points or file"),
            ({"points": [["0h", 1], ["2024-06-12T00:00:00Z", 2]]}, "either offsets or dates and times"),
            ({"points": [["1h", 1], ["0h", 2]]}, "have to increase"),
            ({"points": [["0h", -1], ["1h", 2]]}, "cannot be negative"),
            ({"points": [["0h", 1], ["noon", 2]]}, "neither an offset"),
            ({**CURVE, "start": "19h"}, "outside of the trace"),
            ({**CURVE, "interpolation": "linear"}, "linear cannot interpolate"),
            ({"file": "missing.csv"}, "Cannot read"),
            ({**CURVE, "time_column": "time"}, "only apply to a file"),
        ]
        for intensity, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, spec_error(spec(carbon(intensity=intensity))))

    def test_bad_files_name_the_problem(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "de.csv")
            with open(path, "w", encoding="utf-8") as file:
                file.write(ELECTRICITY_MAPS)
            for column, expected in (
                ("gCO2", "has no column 'gCO2'"),
                (None, "line 2: Country is 'Germany', not a number"),
                ("Carbon Intensity gCO2eq/kWh (Life cycle)", "its columns are Datetime (UTC)"),
            ):
                with self.subTest(expected=expected):
                    intensity = {"file": path, "value_column": column}
                    self.assertIn(expected, spec_error(spec(carbon(intensity=intensity))))


class ScheduleTest(unittest.TestCase):
    def test_bad_schedules_are_rejected(self):
        cases = [
            ({"bands": [300, 150]}, "The bounds of the bands have to increase"),
            ({"evaluate_every": "25m"}, "at most replay_over"),
            ({"replay_over": "0s"}, "longer than 0s"),
            ({"mode": "fixed"}, "Mode fixed needs band"),
            ({"mode": "fixed", "band": 3}, "band 3 does not exist, the 3 bands go from 0 to 2"),
            ({"band": 1}, "band only applies to mode fixed"),
        ]
        for changes, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, spec_error(spec(carbon(**changes))))

    def test_the_bounds_sort_intensities_into_bands(self):
        bands = schedule()
        self.assertEqual(bands.band_count, 3)
        self.assertEqual([bands.band_for(i) for i in (0, 149.9, 150, 299, 300, 1000)], [0, 0, 1, 1, 2, 2])
        self.assertEqual(
            [bands.describe_band(b) for b in range(3)],
            ["below 150 gCO2/kWh", "150 to 300 gCO2/kWh", "300 gCO2/kWh and above"],
        )
        self.assertEqual(schedule(bands=[]).describe_band(0), "every intensity")

    def test_the_bands_change_where_the_curve_crosses_them(self):
        evaluations = schedule().evaluations()
        self.assertEqual(len(evaluations), 24)
        changes = [(e.offset, e.intensity, e.band) for e in evaluations if e.change]
        self.assertEqual(changes, [(0, 320, 2), (360, 180, 1), (720, 120, 0), (1080, 410, 2)])

    def test_the_same_params_give_the_same_evaluations(self):
        self.assertEqual(schedule().evaluations(), schedule().evaluations())

    def test_min_hold_delays_a_change(self):
        points = [["0h", 320], ["1h", 120], ["2h", 320], ["5h", 320]]
        evaluations = schedule(intensity={"points": points}, replay_over="5m", min_hold="3m").evaluations()
        self.assertEqual(
            [(e.wanted, e.band, e.change) for e in evaluations][:4],
            [(2, 2, True), (0, 2, False), (2, 2, False), (2, 2, False)],
        )
        points = [["0h", 320], ["1h", 120], ["5h", 120]]
        evaluations = schedule(intensity={"points": points}, replay_over="5m", min_hold="3m").evaluations()
        self.assertEqual([e.offset for e in evaluations if e.change], [0, 180])

    def test_the_last_evaluation_comes_before_the_end_of_the_replay(self):
        evaluations = schedule(replay_over="25m", evaluate_every="2m").evaluations()
        self.assertEqual([e.offset for e in evaluations][-2:], [1320, 1440])

    def test_fixed_holds_its_band_and_still_records_the_curve(self):
        evaluations = schedule(mode="fixed", band=1).evaluations()
        self.assertEqual([(e.offset, e.band) for e in evaluations if e.change], [(0, 1)])
        self.assertEqual({e.band for e in evaluations}, {1})
        self.assertEqual([e.wanted for e in evaluations if e.offset in (0, 360, 720, 1080)], [2, 1, 0, 2])
        self.assertEqual(
            [e.intensity for e in evaluations], [e.intensity for e in schedule().evaluations()], "the same curve"
        )

    def test_sped_up_replays_the_same_window_faster(self):
        params = schedule(min_hold="2m")
        fast = params.sped_up(4)
        self.assertEqual((fast.replay_over, fast.evaluate_every, fast.min_hold), ("6m", "15s", "30s"))
        self.assertEqual(fast.intensity, params.intensity)
        slow = [(e.offset / 4, e.intensity, e.band, e.change) for e in params.evaluations()]
        self.assertEqual([(e.offset, e.intensity, e.band, e.change) for e in fast.evaluations()], slow)


class MergePatchTest(unittest.TestCase):
    def test_merges_mappings_removes_nulls_and_replaces_the_rest(self):
        target = {"a": {"b": 1, "c": [1, 2]}, "d": "x", "e": 1}
        patch = {"a": {"c": [3], "f": {"g": 1}}, "d": None, "e": 2}
        self.assertEqual(merge_patch(target, patch), {"a": {"b": 1, "c": [3], "f": {"g": 1}}, "e": 2})
        self.assertEqual(target, {"a": {"b": 1, "c": [1, 2]}, "d": "x", "e": 1}, "the target stays as it was")
        self.assertEqual(merge_patch(target, [1]), [1])
        self.assertEqual(merge_patch(None, {"a": None, "b": 1}), {"b": 1})


AUTOSCALE: Dict[str, Any] = {
    "namespace": "sue",
    "label_selector": "app.kubernetes.io/name",
    "targets": {"recommendation": {}, "frontend": {"replicas": 2}},
    "settings": {"replicas": 1},
}


def follower(**changes) -> Dict[str, Any]:
    entry = {"action": "carbon_autoscale", "params": AUTOSCALE, "bands": [{"settings": {"replicas": 3}}, {}, {}]}
    entry.update(changes)
    return {"carbon": entry}


HPA_PATCH = {
    "mode": "hpa",
    "hpa": {"cpu_utilization": 70},
    "settings": {"replicas": None, "max_replicas": 2},
    "targets": {"frontend": {"replicas": None}},
}


class SpecBandsTest(unittest.TestCase):
    def test_every_band_patches_the_params(self):
        parsed = validate_syntax(spec(carbon(), [follower(bands=[{"settings": {"replicas": 3}}, {}, {}])]))
        treatment = parsed.experiment.treatments[0]
        bands = [cast(CarbonAutoscaleParams, band) for band in treatment.bands or []]
        replicas = [{label: band.target_settings(label).replicas for label in band.targets} for band in bands]
        self.assertEqual(
            replicas,
            [
                {"recommendation": 3, "frontend": 2},
                {"recommendation": 1, "frontend": 2},
                {"recommendation": 1, "frontend": 2},
            ],
        )
        self.assertIs(treatment.params_in_band(1), (treatment.bands or [])[1])

    def test_a_band_patches_a_single_target_and_null_removes_a_setting(self):
        bands = [{"targets": {"frontend": {"replicas": None}}}, {}, {"targets": {"frontend": {"replicas": 4}}}]
        treatment = validate_syntax(spec(carbon(), [follower(bands=bands)])).experiment.treatments[0]
        bands = [cast(CarbonAutoscaleParams, band) for band in treatment.bands or []]
        frontend = [band.target_settings("frontend").replicas for band in bands]
        self.assertEqual(frontend, [1, 2, 4])

    def test_bands_that_do_not_fit_stop_the_spec(self):
        cases = [
            (spec(None, [follower()]), "has bands, which need experiment.carbon"),
            (spec(carbon(bands=[150]), [follower()]), "has 3 bands, experiment.carbon has 2"),
            (spec(carbon(), [follower(stage="setup")]), "needs stage: load and no wait or duration"),
            (spec(carbon(), [follower(duration="10m")]), "needs stage: load and no wait or duration"),
            (
                spec(carbon(), [{"x": {"action": "empty", "bands": [{}, {}, {}]}}]),
                "empty cannot follow the carbon curve",
            ),
            (spec(carbon(), [follower(bands=[])]), "one entry per band"),
            (spec(carbon(), [follower(bands=[{"settings": {"replicas": -1}}, {}, {}])]), "band 0: settings.replicas"),
            (
                spec(carbon(), [follower(bands=[{"targets": {"ad": {}}}, {}, {}])]),
                "band 1 has other targets than band 0",
            ),
            (
                spec(
                    carbon(),
                    [follower(bands=[HPA_PATCH, {}, {}])],
                ),
                "band 1 is in mode replicas, band 0 in mode hpa",
            ),
        ]
        for raw, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, spec_error(raw))

    def test_without_bands_carbon_is_only_recorded(self):
        parsed = validate_syntax(spec(carbon(mode="fixed", band=0)))
        self.assertIsNotNone(parsed.experiment.carbon)


def runner(carbon_section: Dict[str, Any] | None, descriptions: List[TreatmentDescription]) -> ExperimentRunner:
    """A runner of fake treatments, which record what happens to them in events"""
    with mock.patch("oxn.core.runner.Observer") as observer:
        observer.return_value.time_to_wait_left.return_value = 0
        config = mock.MagicMock()
        config.experiment.carbon = None if carbon_section is None else CarbonSchedule.model_validate(carbon_section)
        config.experiment.treatments = []
        result = ExperimentRunner(orchestrator=mock.MagicMock(), config=config)
    for description in descriptions:
        result.descriptions[description.name] = description
        fake = mock.MagicMock(name=description.name)
        fake.name = description.name
        fake.steps.return_value = []
        result.treatments[description.name] = fake
    return result


def band_description(name: str) -> TreatmentDescription:
    """Bands without a catalog stay unchecked: band i holds {"band": i}"""
    return TreatmentDescription.model_validate(
        {"name": name, "action": "carbon_autoscale", "params": {"band": -1}, "bands": [{"band": i} for i in range(3)]}
    )


class RunnerCarbonTest(unittest.TestCase):
    def _run(self, sue: ExperimentRunner) -> list:
        clock = {"now": 100.0}
        events: list = []

        def sleep(seconds):
            events.append(("sleep", seconds))
            clock["now"] += seconds

        for name, built in sue.treatments.items():
            treatment = cast(mock.MagicMock, built)

            def inject(name=name, treatment=treatment):
                band = treatment.params.model_dump()["band"] if sue.descriptions[name].bands else None
                events.append(("inject", name, band))

            def change(params, name=name):
                events.append(("change", name, params.model_dump()["band"]))
                # a rollout that takes 30 seconds
                clock["now"] += 30

            treatment.inject.side_effect = inject
            treatment.change_params.side_effect = change
            treatment.clean.side_effect = lambda name=name: events.append(("clean", name))
        with (
            mock.patch("oxn.core.runner.time.sleep", side_effect=sleep),
            mock.patch("oxn.core.runner.time.monotonic", side_effect=lambda: clock["now"]),
        ):
            sue.run_load_treatments()
        return events

    def test_followers_get_every_band_change_at_its_offset(self):
        before = TreatmentDescription(name="before", action="empty", duration="1m")
        sue = runner(CARBON, [before, band_description("scale"), band_description("telemetry")])
        events = self._run(sue)
        self.assertEqual(
            events,
            [
                ("sleep", 0),
                ("inject", "before", None),
                ("sleep", 60.0),
                ("clean", "before"),
                ("inject", "scale", 2),
                ("inject", "telemetry", 2),
                ("sleep", 360),
                ("change", "scale", 1),
                ("change", "telemetry", 1),
                ("sleep", 300),
                ("change", "scale", 0),
                ("change", "telemetry", 0),
                ("sleep", 300),
                ("change", "scale", 2),
                ("change", "telemetry", 2),
                ("sleep", 300),
                ("clean", "telemetry"),
                ("clean", "scale"),
            ],
        )
        self.assertEqual(sorted(sue.carbon_applied), [0, 360, 720, 1080])

    def test_fixed_injects_its_band_and_changes_nothing(self):
        sue = runner(carbon(mode="fixed", band=1), [band_description("scale")])
        events = self._run(sue)
        self.assertEqual(events, [("sleep", 0), ("inject", "scale", 1), ("sleep", 1440), ("clean", "scale")])

    def test_without_followers_the_replay_starts_with_the_load_stage(self):
        sue = runner(CARBON, [TreatmentDescription(name="before", action="empty", duration="1m")])
        self._run(sue)
        self.assertIsNotNone(sue.carbon_start)
        self.assertEqual(sue.carbon_applied, {})
        self.assertIsNone(runner(None, []).carbon_records())

    def test_records_hold_every_evaluation_until_the_end(self):
        sue = runner(CARBON, [])
        sue.carbon_start = 1000.0
        sue.carbon_applied = {0: 1001.0, 360: 1365.0}
        sue.experiment_end = 1400.0
        records = sue.carbon_records()
        assert records is not None
        self.assertEqual(list(records.timestamp), [1000.0 + 60 * i for i in range(7)])
        self.assertEqual(list(records.band), [2] * 6 + [1])
        self.assertEqual(list(records.change), [True] + [False] * 5 + [True])
        self.assertEqual(records.applied_at[6], 1365.0)
        self.assertTrue(math.isnan(records.applied_at[1]))
        self.assertEqual(
            list(records.columns),
            ["timestamp", "trace_time", "intensity", "wanted_band", "band", "change", "applied_at"],
        )
