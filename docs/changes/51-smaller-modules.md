# 51. Smaller modules

**Compared to GOXN:** the Kubernetes orchestrator, the spec model, the results of an evaluation and the page of `slof ui` are split into modules by what they do. GOXN kept the orchestrator in one module as well, and had no spec model, evaluation or UI.

## Summary

Four modules had grown past 500 lines, each with several jobs: `kubernetes_orchestrator.py` (1317 lines), `slof/evaluation/results.py` (864), `oxn/models/experiment_spec.py` (728) and `slof/ui/app.py` (490). This change moves the parts that stand on their own into modules of their own. Nothing changes in what they do, and the schema of the spec stays the same.

| Module | GOXN | After this change |
|---|---|---|
| `kubernetes_orchestrator.py` | 1276 lines in `oxn/kubernetes_orchestrator.py` | 933 lines. The config reloader, resource patches and resizes, HorizontalPodAutoscalers and manifests are in `config_reloader.py`, `kubernetes_resources.py`, `kubernetes_autoscalers.py` and `kubernetes_manifests.py` |
| `experiment_spec.py` | A dict-based spec | 329 lines. The deployment section is in `deployment_spec.py`, a treatment in `treatment_spec.py`, the base of every section in `spec_model.py` |
| `results.py` | None | 727 lines. The summary per variant is in `summary.py`, the refined objectives and SLOs in `refine.py`, a cost over time in `costs.py` |
| `slof/ui/app.py` | None | 308 lines of callbacks. The page and its styles are in `layout.py`, one function per tab |

## The orchestrator

**Now documented in:** [Architecture](../architecture.md)

The new modules hold functions that take the API client they use, such as `config_reloader.watch(core, pods, ...)`. `KubernetesOrchestrator` keeps every method of the `Orchestrator` interface and passes its own clients, so tests that replace the clients of an orchestrator still reach the functions.

- `config_reloader.py`: the reloader container and its script, `config_digest`, `reloader_state`, `watch` and `wait_for_reload`.
- `kubernetes_resources.py`: `resources_patch`, `same_quantities` and `resize_state`.
- `kubernetes_autoscalers.py`: `MANAGED_BY`, `autoscalers_of`, `settings_of` and `autoscaler_body`.
- `kubernetes_manifests.py`: `deploy` and `delete` of a single manifest.

**What this breaks.** `RELOADER_CONTAINER`, `config_digest`, `reloader_state` and `MANAGED_BY` are no longer importable from `kubernetes_orchestrator`. Tests that patch `time` for the reloader patch `oxn.orchestration.config_reloader.time`.

## The spec model

**Now documented in:** [Architecture](../architecture.md), [Deployments](../deployments.md)

`deployment_spec.py` holds `HelmRelease`, `Manifests`, `ImageBuild`, `DeploymentStep`, `Namespace`, `DeploymentDescription` and `has_pinned_tag`, which the Locust image uses as well. `treatment_spec.py` holds `TreatmentDescription`, `TreatmentStage`, `TreatmentCatalog` and `TREATMENTS_CONTEXT_KEY`. `spec_model.py` holds `SpecModel` and `flatten_entry`, which turns `- key: {...}` list entries into models. `schema.json` is unchanged.

**What this breaks.** Import these names from their new modules. `ExperimentSpec` and the responses stay in `experiment_spec.py`.

## The evaluation

**Now documented in:** [Architecture](../architecture.md)

`summary.by_run` and `summary.by_variant` work on frames alone, and so do `refine.refine_rows`, `refine.annotations` and `refine.refined_slos`, which get the thresholds of a variant from `ExperimentResults`. `costs.series` gives a cost of one run as a rate over time, next to `costs.aggregate`. `ObjectiveInfo` moved to `objectives.py` and is still exported by `slof.evaluation`.

## slof ui

**Now documented in:** [Architecture](../architecture.md)

`layout.py` builds the page with one function per tab, and holds `table`, `error_div` and the styles. `app.py` keeps the results cache, the callbacks and `pick`.

## Known limitations

- `results.py` is still the largest module of `slof`, as `ExperimentResults` is the facade of every frame. [Change 55](55-evaluation-functions.md) moves what it computes into modules of functions.
- Most of what is left in `kubernetes_orchestrator.py` beyond the interface is the API from GOXN that treatments built on `KubernetesTreatment` use, such as `get_deployment` and `restart_pods_of_deployment`. [Change 53](53-kubernetes-api-and-errors.md) makes them private.
