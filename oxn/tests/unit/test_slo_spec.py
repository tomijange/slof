"""Test the slos and evaluation sections of a spec: the responses oxn derives from the SLIs, and the checks"""

import os
import tempfile
import unittest

import pydantic
import yaml

from oxn.core.time_factor import speed_up
from oxn.models.experiment_spec import SPEC_DIR_CONTEXT_KEY, ExperimentSpec, MetricResponseDescription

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
        bad: { metricSource: { type: Prometheus, spec: { query: sum(failures_total), target: oxn } } }
        total: { metricSource: { type: Prometheus, spec: { query: sum(requests_total), target: oxn } } }
  budgetingMethod: Occurrences
  timeWindow: [{ duration: 28d, isRolling: true }]
  objectives: [{ target: 0.99 }]
"""

SPEC = """
experiment:
  version: 0.0.1
  orchestrator: kubernetes
  services:
    jaeger: { name: jaeger, namespace: sue }
    prometheus:
      - { name: prometheus, namespace: sue, target: sue }
      - { name: prometheus, namespace: monitoring, target: oxn }
  responses:
    - energy:
        type: metric
        metric_name: sum(joules_total)
        target: oxn
        step: 30
        left_window: 2m
        right_window: 1m
  slos:
    files: [slos.yaml]
    step: 15
  evaluation:
    costs:
      - { name: energy, response: energy, aggregate: increase, unit: J }
  sue: { exclude: [loadgenerator] }
  loadgen:
    run_time: 10m
    target: { name: frontend-proxy, namespace: sue, port: 8080 }
"""


class SloSpecTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.write_slos(SLOS)

    def write_slos(self, text: str) -> None:
        with open(os.path.join(self.folder, "slos.yaml"), "w") as file:
            file.write(text)

    def parse(self, spec: str = SPEC) -> ExperimentSpec:
        return ExperimentSpec.model_validate(yaml.safe_load(spec), context={SPEC_DIR_CONTEXT_KEY: self.folder})

    def assertRejected(self, message: str, spec: str = SPEC):
        with self.assertRaises(pydantic.ValidationError) as raised:
            self.parse(spec)
        self.assertIn(message, str(raised.exception))

    def test_it_derives_a_response_for_every_query_of_an_sli(self):
        experiment = self.parse().experiment
        derived = {response.name: response for response in experiment.responses if response.name.startswith("sli:")}
        self.assertEqual(["sli:success:bad", "sli:success:total"], list(derived))
        total = derived["sli:success:total"]
        assert isinstance(total, MetricResponseDescription)
        self.assertEqual(
            ("sum(requests_total)", "oxn", 15, "60s", "0s"),
            (
                total.metric_name,
                total.target,
                total.step,
                total.left_window,
                total.right_window,
            ),
        )

    def test_it_keeps_the_text_of_the_files_for_the_database(self):
        experiment = self.parse().experiment
        path = os.path.join(self.folder, "slos.yaml")
        self.assertEqual({path: SLOS}, experiment.slo_texts)

    def test_the_time_factor_speeds_up_the_derived_responses(self):
        fast = speed_up(self.parse(), 10).experiment
        total = next(response for response in fast.responses if response.name == "sli:success:total")
        self.assertEqual("6s", total.left_window)
        self.assertEqual(self.parse().experiment.slo_texts, fast.slo_texts)

    def test_it_needs_a_target_with_several_prometheus(self):
        self.write_slos(SLOS.replace(", target: oxn", ""))
        self.assertRejected("name the Prometheus with target")

    def test_it_rejects_unknown_targets(self):
        self.write_slos(SLOS.replace("target: oxn", "target: elsewhere"))
        self.assertRejected("target elsewhere is none of the Prometheus targets")

    def test_it_rejects_a_response_named_like_a_derived_one(self):
        self.assertRejected(
            "reserved",
            SPEC.replace("    - energy:\n", "    - sli:success:total:\n").replace(
                "response: energy,", "response: sli:success:total,"
            ),
        )

    def test_an_sli_can_read_a_response_of_the_spec(self):
        self.write_slos(SLOS.replace("query: sum(failures_total), target: oxn", "response: energy"))
        names = [response.name for response in self.parse().experiment.responses]
        self.assertEqual(["energy", "sli:success:total"], names)

    def test_it_rejects_an_sli_that_names_an_unknown_response(self):
        self.write_slos(SLOS.replace("query: sum(failures_total), target: oxn", "response: missing"))
        self.assertRejected("response missing is no metric response of the spec")

    def test_it_reports_invalid_openslo_with_the_file(self):
        self.write_slos(SLOS.replace("target: 0.99", "target: 2"))
        self.assertRejected("slos.yaml")

    def test_it_rejects_costs_of_unknown_responses(self):
        self.assertRejected("cost energy names missing", SPEC.replace("response: energy,", "response: missing,"))

    def cost_spec(self, *costs: str) -> str:
        return SPEC.replace(
            "      - { name: energy, response: energy, aggregate: increase, unit: J }\n",
            "".join(f"      - {c}\n" for c in costs),
        )

    def test_a_cost_with_a_query_gets_a_response(self):
        spec = self.cost_spec("{ name: cpu, query: sum(cpu), target: sue, aggregate: mean }")
        cpu = next(r for r in self.parse(spec).experiment.responses if r.name == "cost:cpu")
        assert isinstance(cpu, MetricResponseDescription)
        self.assertEqual(
            ("sum(cpu)", "sue", 30, "60s", "0s"),
            (cpu.metric_name, cpu.target, cpu.step, cpu.left_window, cpu.right_window),
        )

    def test_costs_with_the_same_query_share_a_response(self):
        spec = self.cost_spec(
            "{ name: energy, query: sum(joules), target: oxn, aggregate: increase }",
            "{ name: carbon, query: sum(joules), target: oxn, aggregate: carbon }",
        )
        experiment = self.parse(spec).experiment
        self.assertEqual(["cost:energy"], [r.name for r in experiment.responses if r.name.startswith("cost:")])
        assert experiment.evaluation is not None
        self.assertEqual({"energy": "cost:energy", "carbon": "cost:energy"}, experiment.evaluation.cost_responses())

    def test_a_cost_needs_a_target_with_several_prometheus(self):
        self.assertRejected(
            "name the Prometheus with target", self.cost_spec("{ name: cpu, query: sum(cpu), aggregate: mean }")
        )

    def test_a_cost_takes_either_a_query_or_a_response(self):
        self.assertRejected("exactly one of query and response", self.cost_spec("{ name: cpu, aggregate: mean }"))
        self.assertRejected(
            "exactly one of query and response",
            self.cost_spec("{ name: cpu, query: sum(cpu), response: energy, aggregate: mean }"),
        )
        self.assertRejected(
            "target only applies to a query",
            self.cost_spec("{ name: cpu, response: energy, target: oxn, aggregate: mean }"),
        )

    def test_the_time_factor_speeds_up_the_cost_responses(self):
        spec = self.cost_spec("{ name: cpu, query: sum(cpu), target: sue, aggregate: mean }")
        cpu = next(r for r in speed_up(self.parse(spec), 10).experiment.responses if r.name == "cost:cpu")
        self.assertEqual("6s", cpu.left_window)

    def test_slis_and_costs_can_carry_every_query(self):
        spec = yaml.safe_load(self.cost_spec("{ name: cpu, query: sum(cpu), target: sue, aggregate: mean }"))
        del spec["experiment"]["responses"]
        experiment = ExperimentSpec.model_validate(spec, context={SPEC_DIR_CONTEXT_KEY: self.folder}).experiment
        self.assertEqual(["sli:success:bad", "sli:success:total", "cost:cpu"], [r.name for r in experiment.responses])

    def test_slos_and_evaluation_are_optional(self):
        spec = yaml.safe_load(SPEC)
        del spec["experiment"]["slos"], spec["experiment"]["evaluation"]
        experiment = ExperimentSpec.model_validate(spec).experiment
        self.assertEqual(["energy"], [response.name for response in experiment.responses])
        self.assertEqual({}, experiment.slo_texts)


if __name__ == "__main__":
    unittest.main()
