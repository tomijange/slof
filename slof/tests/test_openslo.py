"""Test the OpenSLO v1 models of the slof package: the rules of v1, references and writing SLOs back"""

import unittest

import yaml

from slof.openslo import Objective, OpenSloError, dump, duration_seconds, from_texts, with_objectives

SLI = """
apiVersion: openslo/v1
kind: SLI
metadata: { name: success }
spec:
  ratioMetric:
    counter: true
    good: { metricSource: { type: Prometheus, spec: { query: sum(good_total) } } }
    total: { metricSource: { type: Prometheus, spec: { query: sum(all_total) } } }
"""

SLO = """
apiVersion: openslo/v1
kind: SLO
metadata: { name: availability }
spec:
  service: shop
  indicatorRef: success
  budgetingMethod: Occurrences
  timeWindow: [{ duration: 28d, isRolling: true }]
  objectives: [{ target: 0.99 }]
"""

LATENCY = """
apiVersion: openslo/v1
kind: SLO
metadata: { name: latency }
spec:
  service: shop
  indicator:
    metadata: { name: p95 }
    spec:
      thresholdMetric: { metricSource: { type: Prometheus, spec: { query: p95, target: oxn } } }
  budgetingMethod: Timeslices
  timeWindow: [{ duration: 28d, isRolling: true }]
  objectives: [{ op: lt, value: 0.2, targetPercent: 95, timeSliceTarget: 0.9, timeSliceWindow: 5m }]
"""


def slo_with(**spec_changes) -> str:
    document = yaml.safe_load(SLO)
    document["spec"].update(spec_changes)
    return yaml.safe_dump(document)


def load(*documents: str):
    return from_texts({"slos.yaml": "---\n".join(documents)})


class OpenSloTest(unittest.TestCase):
    def assertRejected(self, message: str, *documents: str):
        with self.assertRaises(OpenSloError) as raised:
            load(*documents)
        self.assertIn(message, str(raised.exception))

    def test_it_resolves_references_and_inline_indicators(self):
        slos = load(SLI, SLO, LATENCY)
        self.assertEqual(["availability", "latency"], list(slos.slos))
        self.assertEqual("success", slos.indicator(slos.slos["availability"]).metadata.name)
        self.assertEqual({"success", "p95"}, set(slos.indicators()))
        self.assertAlmostEqual(0.95, slos.slos["latency"].spec.objectives[0].fraction)
        source = slos.indicator(slos.slos["latency"]).spec.sources()[0][1]
        self.assertEqual("oxn", slos.target_of(source))

    def test_it_lists_the_queries_of_an_sli_by_role(self):
        sli = load(SLI, SLO).slis["success"]
        self.assertEqual(["good", "total"], [role for role, _ in sli.spec.sources()])

    def test_it_takes_the_target_from_a_data_source(self):
        source = """
apiVersion: openslo/v1
kind: DataSource
metadata: { name: oxn-prometheus }
spec: { type: Prometheus, connectionDetails: { target: oxn } }
"""
        sli = SLI.replace(
            "type: Prometheus, spec: { query: sum(good_total)",
            "metricSourceRef: oxn-prometheus, spec: { query: sum(good_total)",
        )
        slos = load(source, sli, SLO)
        good = dict(slos.slis["success"].spec.sources())["good"]
        self.assertEqual("oxn", slos.target_of(good))

    def test_it_rejects_both_indicator_and_ref(self):
        inline = yaml.safe_load(LATENCY)["spec"]["indicator"]
        self.assertRejected("exactly one of indicator and indicatorRef", SLI, slo_with(indicator=inline))

    def test_it_rejects_target_and_target_percent_together(self):
        self.assertRejected(
            "exactly one of target and targetPercent", SLI, slo_with(objectives=[{"target": 0.9, "targetPercent": 90}])
        )

    def test_it_rejects_a_target_of_one(self):
        self.assertRejected("objectives", SLI, slo_with(objectives=[{"target": 1}]))

    def test_it_needs_time_slices_for_timeslices(self):
        self.assertRejected("needs timeSliceTarget", SLI, slo_with(budgetingMethod="Timeslices"))

    def test_it_rejects_op_on_a_ratio_metric(self):
        self.assertRejected(
            "takes no op and value", SLI, slo_with(objectives=[{"op": "lt", "value": 1, "target": 0.9}])
        )

    def test_it_needs_op_on_a_threshold_metric(self):
        document = yaml.safe_load(LATENCY)
        del document["spec"]["objectives"][0]["op"], document["spec"]["objectives"][0]["value"]
        self.assertRejected("needs op and value", yaml.safe_dump(document))

    def test_it_rejects_unknown_references(self):
        self.assertRejected("names no SLI", SLO)

    def test_it_rejects_unsupported_kinds_and_composites(self):
        self.assertRejected("kind AlertPolicy is not supported", "apiVersion: openslo/v1\nkind: AlertPolicy\n")
        self.assertRejected("composite", SLI, slo_with(objectives=[{"target": 0.9, "indicatorRef": "success"}]))

    def test_it_rejects_other_api_versions_and_sources(self):
        self.assertRejected("apiVersion must be openslo/v1", SLO.replace("openslo/v1", "openslo.com/v2alpha"))
        self.assertRejected(
            "not supported, SLOF reads Prometheus",
            SLI.replace("type: Prometheus, spec: { query: sum(good", "type: Datadog, spec: { query: sum(good"),
            SLO,
        )

    def test_it_rejects_names_defined_twice(self):
        self.assertRejected("defined twice", SLI, SLI, SLO)

    def test_it_rejects_bad_names_and_durations(self):
        self.assertRejected("metadata.name", SLO.replace("name: availability", "name: Availability"), SLI)
        self.assertRejected("duration", SLO.replace("duration: 28d", "duration: 28 days"), SLI)

    def test_it_writes_an_slo_with_new_objectives_back(self):
        slo = load(SLI, SLO).slos["availability"]
        changed = with_objectives(slo, [Objective(target=0.995)], {"slof/variant": "a=1"})
        written = yaml.safe_load(dump([changed]))
        self.assertEqual("openslo/v1", written["apiVersion"])
        self.assertEqual("success", written["spec"]["indicatorRef"])
        self.assertEqual([{"target": 0.995}], written["spec"]["objectives"])
        self.assertEqual({"slof/variant": "a=1"}, written["metadata"]["annotations"])
        self.assertEqual("availability", load(SLI, dump([changed])).slos["availability"].metadata.name)

    def test_durations(self):
        self.assertEqual(300, duration_seconds("5m"))
        self.assertEqual(28 * 86400, duration_seconds("28d"))
        with self.assertRaises(ValueError):
            duration_seconds("5s")


if __name__ == "__main__":
    unittest.main()
