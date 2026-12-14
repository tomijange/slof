# Architecture

`oxn` is a Python package. This page follows one `oxn <spec>` run through its modules.

## Packages

| Package | Modules |
|---|---|
| `oxn/cli/` | `main.py` (entry point), `argparser.py`, `installer.py` (`oxn setup`), `plan.py` (`oxn plan`) |
| `oxn/core/` | `engine.py`, `runner.py`, `validation.py`, `matrix.py`, `schema.py` (`oxn schema`), `context.py` |
| `oxn/treatments/` | One module per treatment, grouped by what it changes: `fault/` (network faults, killed pods), `workload/` (replicas, resources, image, security context), `telemetry/` (sampling, export and scrape intervals) and `empty.py`. `registry.py` maps actions to treatment classes, and `kubernetes.py` is the base class of Kubernetes-only treatments. `carbon_autoscale_params.py` holds the params of `carbon_autoscale`, which are larger than the treatment itself |
| `oxn/orchestration/` | `kubernetes_orchestrator.py` (the orchestrator), and what it uses: `config_reloader.py` (reload a config file in running pods), `kubernetes_resources.py` (resource patches and in-place resizes), `kubernetes_autoscalers.py` (HorizontalPodAutoscalers), `kubernetes_manifests.py` (single objects from a manifest), `kubernetes_objects.py` (typed fields of API objects), `deployment.py`, `cluster_proxy.py` |
| `oxn/loadgen/` | `locust_kubernetes.py`, which runs Locust in the cluster, and `kubernetes/`, the templates and metrics module of its pods |
| `oxn/observability/` | `prometheus.py`, `jaeger.py`, `observer.py`, `responses.py`, `dashboard.py` for `--dashboard` |
| `oxn/storage/` | `database.py`, which writes every run to the results database |
| `slof/` | A second package next to `oxn`: `models.py` (SQLAlchemy models of the results database), `database.py` (`connect`), `openslo.py` (OpenSLO v1 models), `evaluation/` (`slof.load` and the evaluation), `views.py` (what the figures show: names and colors of the variants, the rows of the timelines and the trade-off frame, without a plotting library), `plot.py` (the figures, with matplotlib), `ui/` (`slof ui`, a Dash app that draws the same views with Plotly, with the `ui` extra: `layout.py` builds the page, `app.py` holds its callbacks, `data.py` and `figures.py` what they show) `cli.py` (the `slof` command) and `tests/`, its unit tests. The package and its tests do not import `oxn`, so evaluation code can use `slof` on its own, and it loads pandas and matplotlib only when used. `oxn` imports its OpenSLO and evaluation models to check a spec |
| `oxn/common/` | `errors.py`, `utils.py`, `settings.py`, `log.py` |
| `oxn/models/` | `experiment_spec.py` (typed model of an experiment spec, with `deployment_spec.py` for its `deployment` section, `treatment_spec.py` for a treatment and `spec_model.py` for the base of every section), `carbon.py` (the carbon intensity curve and its bands, `experiment.carbon`), `treatment_params.py` (base classes of treatment params), `orchestrator.py` (the orchestrator interface), `workload.py` (the workloads it acts on) and base classes for load generators, treatments and responses |
| `oxn/steering/` | Sidecar container and controller that apply network faults inside pods, Kubernetes only |

## Startup

1. `oxn/__main__.py` calls `cli/main.py`.
2. `main.py` parses the command line with `argparser.py` and sets up logging with `log.py`. `oxn setup`, `oxn plan`, `oxn deploy`, `oxn teardown` and `oxn schema` branch off here.
3. `main.py` creates an `Engine` from `engine.py`. `context.py` loads any treatments passed with `--extend`, and the engine puts them into a `TreatmentRegistry` from `treatments/registry.py`, next to the built-in ones.
4. The engine reads the spec with `validation.py`. `matrix.py` expands its `matrix` section into one raw spec per variant, with the placeholders filled in, and applies `--only`. `validation.py` parses every variant into the `ExperimentSpec` model from `models/experiment_spec.py`. The registry checks the action and params of every treatment while the spec is parsed, so a wrong treatment stops `oxn` before anything is deployed. A spec with `slos` loads its OpenSLO files with `slof/openslo.py` and gets a metric response for every query of their SLIs, so the observer records them like any other response. With `--time-factor`, `time_factor.py` then divides the times on the timeline of every variant. The orchestrators, load generator, runner and observer all read from that model.

## One experiment run

`Engine.schedule` orders the runs: `--times` rounds, each of which runs every variant once. `Engine.run` opens the `--db` database and records the call as an experiment, with the OpenSLO files of the spec. It repeats these steps for each run, after recording the run with the status `running`. If a step raises an `OxnException`, the engine logs it, stores the container logs of the spec's `logs` if the SUE may be deployed, tears the run down and starts the next one, unless `--fail-fast` is set. Logs that cannot be read or stored only cause a warning, so they never keep a run from completing or being torn down. At the end it raises an `OxnException` that lists the failed runs.

1. **Set up.** The engine creates a `KubernetesOrchestrator` from `kubernetes_orchestrator.py` and an `ExperimentRunner` from `runner.py` for the spec of the variant. The runner builds the treatments with the registry and knows the ids of its experiment and run.
2. **Deploy.** If the spec has a `deployment` section, `deployment.py` installs the stack.
3. **Setup treatments.** The runner checks the preconditions of the treatments with `stage: setup`, then injects them in the order of the spec. They change the deployed SUE before the load starts, for example its sampling rate or its replicas, and often restart its pods. The orchestrator then checks that the SUE is ready, and the runner checks the preconditions of the load treatments. A setup treatment is checked before it is applied, as its own change could fail its check: `carbon_autoscale` in mode `hpa` looks for autoscalers and creates them.
4. **Load.** The engine creates a `LocustKubernetesLoadgenerator` from `locust_kubernetes.py`, which starts Locust in the cluster. With `--dashboard`, `RunDashboard` from `observability/dashboard.py` then publishes the live dashboard of the run.
5. **Load treatments.** The runner waits for the longest left window, then runs the treatments with `stage: load` in the order of the spec. Each one waits for its `wait`, is injected, and is cleaned after its `duration`. The next one starts when the previous one is done. A treatment with steps gets each step applied at its offset after the injection before its `duration` counts on. The first treatment with `bands` starts the replay of `experiment.carbon`: the runner injects every treatment with bands with the params of the first band, calls `change_params` on each of them at every band change, and cleans them when `replay_over` is over. Without such a treatment, the replay is only recorded from the start of the load stage. A treatment without a `duration` stays in place and the next one starts right away. When the last one is done, the runner cleans the load treatments still in place, the last one injected first. The setup treatments stay until the load generator has stopped, see step 6. With `--dashboard`, it updates the dashboard after each load treatment starts and ends.
6. **Observe.** `observer.py` collects the response variables from `responses.py`, which query `prometheus.py` and `jaeger.py`. With `--dashboard`, the dashboard is then pinned to the observed window. The engine then stops Locust and cleans the setup treatments, the last one injected first.
7. **Store.** `storage/database.py` writes what the run measured to the database, as rows of the models in `slof/models.py`: when Locust started and stopped and its request statistics, every treatment with its params, start and end, the records of treatments, the evaluations of the carbon curve, and every response as metric samples or spans. The engine then reads the container logs of the spec's `logs` with the orchestrator's `get_logs` and stores them, while the SUE still runs. `oxn` does not evaluate the data. That is the job of a separate evaluation, which reads the database.
8. **Tear down.** `deployment.py` removes the stack, unless `--keep-sue` is set.

After every run, the engine records whether it completed, failed or was interrupted, and in which phase. See [Experiments: results](experiments.md#results) for the tables.

## Evaluation

`slof.load` reads a results database without `oxn` and returns an `ExperimentResults` from `slof/evaluation/results.py`. It reads everything lazily and keeps what it read:

1. `data.py` holds every query of the evaluation: the experiment, its completed runs with the window of each, the stored OpenSLO files, the samples of a response for all runs in one query, the carbon intensity a run replayed, and the treatments, records, spans, logs and load statistics of the runs. `config.py` reads the `evaluation` section from the stored spec.
2. `openslo.py` parses and resolves the SLOs, or the files given to `load`.
3. For every run and SLI, `indicators.py` turns the samples of its responses into events, ratios or values. `objectives.py` computes the attainment of one objective by its budgeting method, and `attainment.py` lists the objectives of the SLOs and gives the SLIs, the attainment and the attainment curves of every run. `costs.py` aggregates the costs of every run and gives them as a rate over time. `curves.py` tells which curve each run replayed.
4. `results.py` runs no query and computes no frame of its own. It reads through `data.py`, caches what it read, passes it to the modules above and puts the run, variant, repetition and factors in front of every frame they return. `with_curve` returns new results with a `Weighing`, the curve, the run that replayed it and the results it came from. `summary.py` aggregates the runs of every variant and marks the Pareto front, `refine.py` builds the refined objectives and SLOs, and `optimize.py` computes the front, targets and thresholds they use.
5. `plot.py` draws the figures. `report.py` writes the report, the CSV files, the figures and the refined SLOs, which is what `slof evaluate` in `cli.py` does.

## Orchestrators

The engine, load generators, observability clients and treatments use the SUE through the `Orchestrator` interface in `models/orchestrator.py`. Besides deploying the SUE and finding addresses, it covers everything the treatments do:

| Group | Methods |
|---|---|
| Lifecycle | `orchestrate`, `ready`, `teardown` |
| Addresses | `get_address_for_service`, `get_prometheus_url` and `get_jaeger_url`, external through the API server proxy or `internal=True` for the cluster DNS name, `http_session` for external urls |
| Workloads | `get_instances`, `kill_instance`, `get_replicas`, `scale`, `restart`, `is_ready`, `get_environment_variable`, `set_environment_variable`, `get_image`, `set_image`, `get_resources`, `set_resources`, `resize_instances`, `wait_for_resize`, `get_autoscaler`, `set_autoscaler`, `remove_autoscaler`, `wait_for_rollout`, `get_logs`. The methods that change a workload return right after the change, and a treatment that needs it in place calls `wait_for_rollout`, so it can also change several workloads before it waits |
| Configuration files | `get_config_file`, `set_config_file`, `watch_config_file`, which makes every copy of a workload reload a file in place when it changes, and `wait_for_config_reload` |
| Network faults | `prepare_network_faults`, `set_network_delay`, `set_network_loss`, `set_network_corruption`, `remove_network_faults` |
| Telemetry configuration | Get and set the global scrape values of the SUE's Prometheus and the collector's probabilistic sampler. Setting restarts the component |

Workloads are addressed with a `WorkloadSelector` from `models/workload.py`: a namespace and a label with its value, as in the `namespace`, `label_selector` and `label` params of a treatment. A `WorkloadInstance` is one running copy. `ContainerResources` holds the requests and limits of a container, by resource name.

`KubernetesOrchestrator` is the only implementation. A workload is a deployment and an instance is a pod. The scrape values and the sampler are written to the `prometheus` and `otel-collector` ConfigMaps in `system-under-evaluation`. A configuration file is a key of a ConfigMap in any namespace. `watch_config_file` adds the ephemeral container `slof-config-reloader` from `config_reloader.py` to every pod, which watches the file where the pod's volume mounts the key, by its `items` if it has them, sends SIGHUP to the main process of the pod's container when the file changes and prints the MD5 sum of every text it reloaded, or that it found no file. `wait_for_config_reload` reads that log. Network faults go through the steering sidecar: `prepare_network_faults` adds the container from `steering/steering_container.py` to the deployment with `SteeringController`, which then sends the pods `tc netem` commands through the API server proxy. Beyond the interface it has a few methods for Kubernetes-only code: `deployment_of` returns the `V1Deployment` of a workload, `set_security_context` adds capabilities to its containers, and `deploy_yaml` and `delete_yaml` create and delete the Locust manifests. Its other helpers are private.

Treatments built on `KubernetesTreatment` from `treatments/kubernetes.py` reject other orchestrators when the runner builds them. Of the built-in ones, these are `empty_kubernetes` and `security_context_kubernetes`. `LocustKubernetesLoadgenerator` needs a `KubernetesOrchestrator` too, and `Prometheus` and `Jaeger` use its API server proxy when they get one.

## Phases and cleanup

`Engine.phase` holds the step of the current run, as a value of the `Phase` enum in `engine.py`. Changes are logged at debug level.

| Phase | Steps above | SUE may be deployed | Load generator may be running |
|---|---|---|---|
| `initialization` | 1, in the first run | No | No |
| `orchestration` | 2 | Yes | No |
| `preparation` | 3, and creating the load generator | Yes | No |
| `load` | 4 to 6 | Yes | Yes |
| `storing` | 7 | Yes | No |
| `teardown` | 8, skipped with `--keep-sue` | Yes | No |
| `completed` | After each run, and 1 of the next run | No | No |

`Engine.teardown` cleans up based on the phase. It kills the load generator in the `load` phase and tears down the SUE in every phase from `orchestration` to `teardown`, unless `--keep-sue` is set. It ends every run, and `Engine.run` calls it after a failed run before the next one starts. When a run is interrupted with ctrl-c, fails with `--fail-fast` or cannot be torn down, `main.py` logs the phase it stopped in and calls it too.

## Files read at runtime

`oxn` reads these files while running, so they must stay in place:

- `oxn/loadgen/kubernetes/{configmap,master,worker,service}.yaml`: Jinja templates for the Locust pods, package data of `oxn`
- `locust/locust_*.py` and `locust/people.json`: Locust scenarios and their data, as `locust_files` and `data_files` of the specs
- `deployments/values/` and `k8s/elasticsearch/`: deployment inputs
