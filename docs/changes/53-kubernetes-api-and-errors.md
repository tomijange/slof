# 53. Kubernetes API and errors

**Compared to GOXN:** `KubernetesOrchestrator` has a small, typed API for Kubernetes-only code next to the `Orchestrator` interface, and runtime checks raise an `OxnException` instead of using `assert`. GOXN exposed every Kubernetes helper with a mix of return codes and exceptions, and checked its input with `assert`.

## Summary

[Change 20](20-orchestrator-interface.md) kept the Kubernetes methods from GOXN public next to the interface. Some took a namespace, a label selector and a label, others a `V1Deployment` or `V1Pod`, and `apply_security_context_to_deployment` returned an exit code and a message instead of raising. `get_jaeger_service` and `get_prometheus_service`, added since, had no callers outside the class. Several modules still checked their input with `assert`, which Python skips with `-O` and which gives no readable message in the log of a run.

| | GOXN | After this change |
|---|---|---|
| Kubernetes-only methods | All public, among them `get_deployment`, `get_pods`, `kill_pod`, `scale_deployment`, `restart_pods_of_deployment`, `is_deployment_ready` and `apply_security_context_to_deployment` | `deployment_of(workload)`, `set_security_context(workload, capabilities)`, `deploy_yaml` and `delete_yaml`. The rest are private or removed |
| Errors of `security_context_kubernetes` | An exit code and a message, logged | An `OrchestratorException`, so the run fails |
| Scaling on an API error | `scale_deployment` let the `ApiException` through | `scale` raises an `OrchestratorException` with the response of the API server |
| Runtime checks | `assert`, also on the input of `scale_deployment` | An `OxnException` subclass with a readable message, or a typed parameter |
| Size of `kubernetes_orchestrator.py` | 1276 lines | 827 lines |

## The Kubernetes-only API

**Now documented in:** [Architecture: Orchestrators](../architecture.md#orchestrators), [Experiments: Own treatments](../experiments.md#own-treatments)

Every public method of `KubernetesOrchestrator` takes a `WorkloadSelector`, except `deploy_yaml` and `delete_yaml`, which take a manifest. `deployment_of(workload)` returns the one `V1Deployment` with the workload's label, and raises if there is none or more than one. `set_security_context(workload, capabilities)` adds the capabilities to every container of that deployment and returns; `security_context_kubernetes` then calls `wait_for_rollout`, as every other treatment does.

The helpers that the interface methods use, such as finding the pods of a deployment or deleting a pod, are private. `get_jaeger_service` is removed, and `get_prometheus_service` is private. `restart` keeps waiting until the deployment is ready, as the interface promises.

**Why.** One way to name a workload, and one way to fail, make the orchestrator easier to use from an own treatment and easier to read. Code that needs more of the Kubernetes API than this uses the clients of the orchestrator, `api_client` and `kube_client`, directly.

**What this breaks.** Own treatments that called the removed methods use `deployment_of` or the interface methods instead: `scale` for `scale_deployment`, `restart` for `restart_pods_of_deployment`, `get_instances` and `kill_instance` for `get_pods` and `kill_pod`, `is_ready` for `is_deployment_ready`.

## Errors instead of asserts

**Now documented in:** [Architecture: One experiment run](../architecture.md#one-experiment-run)

The checks that guard against wrong use raise an `OxnException` subclass:

- `LocustKubernetesLoadgenerator` raises a `LocustException` when the spec lists no locust files.
- `build_dashboard` raises an `OxnException` when the load has not started, or when `experiment.services` lists no Prometheus for its markers.
- `Engine.run` raises an `OxnException` when the spec was not loaded first.

Checks that only stood in for a type are now types. `Engine` takes `configuration_path` and `Engine.run` takes `runs` as required parameters. `LocustKubernetesLoadgenerator` keeps its orchestrator as `self.kubernetes`, typed as `KubernetesOrchestrator`, instead of checking it before every use. The response variables return their dataframe without checking it for `None`, as the methods that build it either return one or raise. The `assert`s that are left narrow an `Optional` after the code has already made sure it is set.

**Why.** An `OxnException` ends up in the log of the run and, for a failed run, in the database, with a message that says what to fix.

## Known limitations

- `restart` still waits until the deployment is ready, up to 90 seconds, while every other method that changes a workload returns right away. Changing it changes the `Orchestrator` interface.
- The interface still has the GOXN methods for the scrape values of Prometheus and the sampling of the collector, which only `kubernetes_prometheus_interval` and `kube_probl` use.
