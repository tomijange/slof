# Changes

SLOF builds on [GOXN](https://github.com/JulianLegler/goxn) by Julian Legler. This section lists every change since then, one page per change, and compares each one to GOXN. Read them in order: later pages build on earlier ones.

```{toctree}
:hidden:

01-package-layout
02-typed-specs
03-deployment-section
04-api-server-proxy
05-oxn-setup
06-skip-missing-responses
07-logging
08-stack-versions
09-repository-layout
10-documentation-site
11-current-stack-specs
12-remove-docker-compose
13-rename-to-slof
14-remove-setup-scripts
15-material-theme
16-refactorings
17-lint-and-format
18-formatting-and-type-fixes
19-treatment-params
20-orchestrator-interface
21-experiment-matrix
22-matrix-specs
23-spec-schema
24-live-dashboard
25-in-cluster-locust
26-spec-relative-paths
27-deployment-image-treatment
28-image-deployment-step
29-locust-image
30-deployment-resources-treatment
31-treatment-stages
32-carbon-autoscale
33-time-factor
34-sqlite-results
35-in-cluster-locust-only
36-slo-evaluation
37-carbon-hpa
38-in-place-resize
39-setup-treatments-outlast-the-load
40-evaluation-api
41-hpa-pinned-limits
42-container-logs
43-slof-ui
44-carbon-curve
45-collector-config
46-gauge-costs
47-collector-config-path
48-sweet-spots-and-days
49-one-source-for-figures
50-evaluation-results
51-smaller-modules
52-current-results-only
53-kubernetes-api-and-errors
54-slof-tests
55-evaluation-functions
56-carbon-autoscale-params
57-setup-preconditions
```

## In order

| # | Change | Compared to GOXN |
|---|---|---|
| 1 | [Package layout](01-package-layout.md) | Modules in packages by responsibility, absolute imports, entry point `oxn.cli.main:main` |
| 2 | [Typed experiment specs](02-typed-specs.md) | A pydantic spec model instead of `schema` and nested dicts. Unknown keys stop the run |
| 3 | [A deployment section in the spec](03-deployment-section.md) | Specs deploy and remove their own stack, `oxn deploy`, `oxn teardown`, `--keep-sue`. Compile-time treatments run after the deploy on Kubernetes |
| 4 | [Reaching the cluster through the API server proxy](04-api-server-proxy.md) | `oxn` runs anywhere `kubectl` works. Failed `tc` commands are logged |
| 5 | [`oxn setup`](05-oxn-setup.md) | One command installs OpenEBS, Prometheus and Kepler in order, instead of `setup/*.sh` |
| 6 | [Missing response data no longer aborts the run](06-skip-missing-responses.md) | A response without data is skipped with a warning |
| 7 | [Logging](07-logging.md) | Module loggers, a coloured console format, timings for every phase |
| 8 | [Stack versions](08-stack-versions.md) | Current charts and images, and `test.yml` uses their metric names |
| 9 | [Repository layout](09-repository-layout.md) | Values and dashboard in `deployments/`, obsolete scripts removed, new Makefile targets |
| 10 | [Documentation site](10-documentation-site.md) | A Sphinx site with guides and tool pages instead of one README |
| 11 | [Specs for the current stack](11-current-stack-specs.md) | Every spec has a `deployment` section and uses the metric names of the current charts. New Experiment design page |
| 12 | [Removal of Docker Compose support](12-remove-docker-compose.md) | Kubernetes only. The Compose orchestrator, Docker-only treatments, `--accounting` and `sue.compose` are gone |
| 13 | [Rename to SLOF](13-rename-to-slof.md) | The project is called SLOF, with its own repository and docs site. The package and `oxn` command keep their names |
| 14 | [Removal of the setup scripts](14-remove-setup-scripts.md) | No `setup/` folder. `oxn setup` prepares the cluster, Getting started covers installing |
| 15 | [Material theme for the docs](15-material-theme.md) | The docs site uses `sphinx-immaterial`, with tabs, search, light and dark mode and the theme's Mermaid renderer |
| 16 | [Refactorings](16-refactorings.md) | One `phase` field and `Engine.teardown()` instead of `sue_running` and `loadgen_running`. Failed or interrupted deployments are torn down. One module per treatment in `oxn/treatments/runtime` and `compile_time`. `experiment_key` differs per spec. One `log_exception` helper in `oxn/common/log.py` |
| 17 | [Linting, formatting and type checking](17-lint-and-format.md) | Ruff for Python, yamllint for YAML, ty for type hints, `make lint`, `make format` and a Lint workflow. No `.vscode/` folder |
| 18 | [Formatting and type fixes](18-formatting-and-type-fixes.md) | `make lint` passes: code formatted with Ruff and free of Ruff, ty and yamllint findings. Base classes match their subclasses, `kubernetes_corrupt` works, two unused load generators removed. `make hooks` installs a pre-commit hook for `make lint` |
| 19 | [Typed treatment params](19-treatment-params.md) | Treatment params are pydantic models, checked while the spec is parsed and before the deploy. Unknown actions and params stop the run. `TreatmentRegistry` replaces `treatment_keys` |
| 20 | [Orchestrator interface](20-orchestrator-interface.md) | Treatments use a generic `Orchestrator` interface with `WorkloadSelector`s, so Compose can come back as another implementation. Only `empty_kubernetes` and `security_context_kubernetes` need Kubernetes. The steering sidecar lives in `oxn/steering/`. Treatment classes lose the `Kubernetes` prefix, actions stay. `KubernetesOrchestrator` loses its unused methods and asserts, `deploy_yaml` and `delete_yaml` replace six manifest methods |
| 21 | [Experiment matrix](21-experiment-matrix.md) | A `matrix` section runs one variant per combination of levels, with `${{ ... }}` placeholders. `--times` interleaves the variants, `--only` selects them, a failed run no longer stops the rest. Store keys carry the variant and its factors. `oxn plan` lists the runs |
| 22 | [Experiment specs as matrices](22-matrix-specs.md) | The 23 `recommendation_k8_*` specs are five specs with a matrix and 31 variants. Inside a spec, variants differ only in their levels. Store keys of new runs name the spec and variant |
| 23 | [JSON schema of experiment specs](23-spec-schema.md) | `schema.json`, generated by `oxn schema` from the spec model and the treatments, gives VS Code completion, field docs and checks for specs, including treatment params and the matrix |
| 24 | [Live dashboard](24-live-dashboard.md) | `--dashboard` shows the metric responses of every run live in Grafana, with a band per treatment, and pins the dashboard to the observed window when the run ends |
| 25 | [In-cluster Locust](25-in-cluster-locust.md) | Locust runs in `oxn-loadgen` with a pinned image and every locust file and data file of the spec, Prometheus scrapes its `locust_*` metrics, and its pods are removed after an error. Templates ship with `oxn` |
| 26 | [Paths relative to the spec](26-spec-relative-paths.md) | Relative paths of values files, manifests, locust files and data files are resolved against the folder of the spec file. The shipped specs use `../`, and only `oxn setup` has to run from the repository root |
| 27 | [Deployment image treatment](27-deployment-image-treatment.md) | `deployment_image` changes the image of a container of a deployment before the load and waits until every pod runs it. The `Orchestrator` interface gets `get_image` and `set_image` |
| 28 | [Image deployment step](28-image-deployment-step.md) | An `image` step builds an image with `docker buildx` for the platforms of the nodes and pushes it, or imports it into the containerd of every node without a registry |
| 29 | [Locust image of the spec](29-locust-image.md) | `loadgen.image` names the image of the in-cluster Locust, for example one with Playwright and a browser. `oxn` compiles the locust files of an in-cluster run instead of importing them |
| 30 | [Deployment resources treatment](30-deployment-resources-treatment.md) | `deployment_resources` changes the CPU and memory requests and limits of a container of a deployment before the load and changes them back. Quantities and requests within limits are checked while the spec is parsed. The `Orchestrator` interface gets `get_resources` and `set_resources` |
| 31 | [Treatment stages and packages](31-treatment-stages.md) | The spec says when a treatment runs, with `stage`, `wait` and `duration` per entry, and any treatment runs in either stage. The runner owns all timing and cleans the last treatment first. `duration` moves out of `params`. `scale_deployment` waits for its replicas, `kubernetes_kill` picks its pods on inject. No `--randomize`. No `RuntimeTreatment` and `CompileTimeTreatment`. Packages `fault/`, `workload/` and `telemetry/` |
| 32 | [Carbon-aware scaling treatment](32-carbon-autoscale.md) | `carbon_autoscale` replays a fixed carbon intensity curve and sets the replicas, requests and limits of several deployments at once by shared bands with overrides per deployment, the same in every run. Treatments can apply timed steps and store records under `treatment_<name>`. Orchestrator methods that change a workload return right away, and every treatment waits with `wait_for_rollout` |
| 33 | [Time factor](33-time-factor.md) | For development only, `--time-factor N` runs the timeline of every run N times faster: load time, treatment `wait` and `duration`, response windows and the replay of `carbon_autoscale`. Times of the SUE stay. The factor is recorded in the report and the store |
| 34 | [Results in SQLite](34-sqlite-results.md) | `oxn` only measures. It stores every run in a SQLite file with fixed tables, `oxn.sqlite` or `--db`, and numbers experiments and runs. The tables are SQLAlchemy models in a new `slof` package for evaluation code. No report, no t-test, no label columns, no `store.h5`, no experiment key or hash, no `oxn/reporting/` |
| 35 | [In-cluster Locust only](35-in-cluster-locust-only.md) | Locust always runs in the cluster and `loadgen.target` is required. `oxn` no longer imports Locust or gevent and does not patch the standard library. `file_load_generator.py` is removed |
| 36 | [SLOs and evaluation](36-slo-evaluation.md) | A spec names OpenSLO v1 files in `slos`. `oxn` records the queries of their SLIs and stores the files. `slof evaluate` evaluates every run against them and the costs of `evaluation`, and writes optimized SLOs for the variants on the Pareto front of objectives against costs |
| 37 | [Carbon-aware bounds of a load-based autoscaler](37-carbon-hpa.md) | `carbon_autoscale` in mode `hpa` gives every target a HorizontalPodAutoscaler by CPU utilization and sets only its `max_replicas` per band, as the carbon-aware KEDA operator does. The orchestrator can read, set and remove the autoscaler of a workload |
| 38 | [In-place resize in carbon-aware scaling](38-in-place-resize.md) | `carbon_autoscale` changes requests and limits in the running pods through their resize subresource, so no pod restarts, instead of in the pod template, which rolled out new pods. `set_resources` leaves a container alone if it has the same quantities |
| 39 | [Setup treatments outlast the load](39-setup-treatments-outlast-the-load.md) | Setup treatments stay in place until Locust has stopped, so reverting a variant's image no longer fails requests at the end of the load. Load treatments are still cleaned under load |
| 40 | [Evaluation API and figures](40-evaluation-api.md) | `slof.load` gives the results of an experiment as pandas frames keyed by run, variant, repetition and factors: measured data, SLIs over time, attainment, costs, the trade-off per variant and refined objectives. `slof.plot` draws timelines, trade-offs and attainment curves, and `slof evaluate` writes them with the report. Replaces `slof.evaluation.evaluate` |
| 41 | [Limits in pinned bands of mode hpa](41-hpa-pinned-limits.md) | `carbon_autoscale` in mode `hpa` accepts `limits` in a band whose `max_replicas` equals the target's `min_replicas` and resizes the running pods in place, so both modes can run below the fewest replicas with the static resources |
| 42 | [Container logs](42-container-logs.md) | `logs` in the spec stores the container logs of chosen pods with every run, completed or failed, including the log before a restart. `slof.logs` reads them |
| 43 | [slof ui](43-slof-ui.md) | `slof ui --db FILE` serves a local Dash app on the results: runs, timelines of variants side by side with objectives and treatment bands, attainment against a cost with the Pareto front linked to the timelines, refined SLOs to download, and container logs. Needs the `ui` extra |
| 44 | [Carbon curve of the spec](44-carbon-curve.md) | `experiment.carbon` replays a carbon intensity curve and sorts it into bands, in mode `follow` or `fixed`. Treatments follow it with `bands`, one merge patch of their params per band. Every evaluation is stored in `carbon_record`. `carbon_autoscale` takes one state as params |
| 45 | [Collector config reloaded in place](45-collector-config.md) | `collector_config` applies a JSON merge patch to the config of an OpenTelemetry collector and makes every pod reload it on SIGHUP through an ephemeral reloader container, without a restart, also per band of the carbon curve |
| 46 | [Costs from a gauge of power](46-gauge-costs.md) | `gauge: true` lets an `increase` or `carbon` cost integrate a gauge of a rate per second, such as watts, over time. So a cost can charge the SUE a share of the node's idle power by what it reserves |
| 47 | [Collector config at the mounted path](47-collector-config-path.md) | The reloader of `collector_config` watches the file at the path the volume mounts the key at, such as `relay.yaml` in the collector chart, and a pod it cannot watch fails the run instead of leaving the collector's config as it was |
| 48 | [Sweet spots and other days](48-sweet-spots-and-days.md) | The trade-off of `slof ui` shows what every variant saves against a chosen variant and marks the knee of the front and the cheapest variant that meets the target. `with_curve` weighs the carbon of runs that did not follow the bands with another replayed day, and the UI picks the day |
| 49 | [One source for the figures](49-one-source-for-figures.md) | `slof.views` holds the names, colors, timeline rows and trade-off frame of an experiment without a plotting library. `slof.plot` and `slof ui` both draw from it, so they show the same fronts, and `slof ui` no longer loads matplotlib |
| 50 | [Evaluation results without side effects](50-evaluation-results.md) | Every query of the evaluation is in `data.py`, `warnings` is the same whatever was read first, `with_curve` passes its curve to the new results, and an experiment without evaluated runs gives empty summaries instead of a `KeyError` |
| 51 | [Smaller modules](51-smaller-modules.md) | The config reloader, resources, autoscalers and manifests leave the Kubernetes orchestrator, the deployment and treatment sections leave the spec model, the summary and refinement leave the results of an evaluation, and the page of `slof ui` leaves its callbacks |
| 52 | [Current results files only](52-current-results-only.md) | `slof` drops the branches for results files of older `oxn` versions, reads the intensity from `carbon_record` only, and `slof ui` shades its timelines by the band of the carbon curve, which was empty since change 44 |
| 53 | [Kubernetes API and errors](53-kubernetes-api-and-errors.md) | `KubernetesOrchestrator` keeps `deployment_of`, `set_security_context` and the manifest methods next to the interface and makes the GOXN helpers private, `security_context_kubernetes` raises on errors, and runtime checks raise an `OxnException` instead of using `assert` |
| 54 | [Tests of slof](54-slof-tests.md) | The unit tests of `slof` move to `slof/tests/`, and a test checks that `slof` and its tests import without `oxn` |
| 55 | [Evaluation functions](55-evaluation-functions.md) | `attainment.py`, `costs.py` and `curves.py` compute the SLIs, attainment, costs and replayed curves, and `ExperimentResults` reads, caches and adds the keys |
| 56 | [Params of carbon_autoscale](56-carbon-autoscale-params.md) | The params models of `carbon_autoscale` move to `carbon_autoscale_params.py` |
| 57 | [Preconditions of setup treatments](57-setup-preconditions.md) | The engine checks the preconditions of a setup treatment before it applies it, so `carbon_autoscale` in mode `hpa` can run as a setup treatment. `ExperimentRunner.check_preconditions(stage)` |

## GOXN and now

What differs from GOXN today, by area. "Changed in" points to the change pages, "Documented in" to the pages that describe the current state.

| Area | GOXN | Now | Changed in | Documented in |
|---|---|---|---|---|
| Name and repository | GOXN, `JulianLegler/goxn` | SLOF, `tomijange/slof` | [13](13-rename-to-slof.md#name-and-links) | [Overview](../index.md) |
| Code layout | About 25 modules side by side in `oxn/` | Packages by responsibility, one module per treatment, the tests of each package in it | [1](01-package-layout.md#packages), [16](16-refactorings.md#treatment-modules), [51](51-smaller-modules.md#summary), [54](54-slof-tests.md#the-folder), [55](55-evaluation-functions.md#the-evaluation), [56](56-carbon-autoscale-params.md#the-params-module) | [Architecture](../architecture.md#packages) |
| Spec format | `schema` validation, unknown keys ignored, `sue.compose` required, paths relative to the working directory | Typed pydantic model, unknown keys rejected, no `compose`, paths relative to the spec file | [2](02-typed-specs.md#the-spec-model), [12](12-remove-docker-compose.md#spec), [26](26-spec-relative-paths.md#resolving-paths) | [Experiments](../experiments.md#spec-structure) |
| Treatment params | Checked by each treatment after the deploy, unknown params ignored | A pydantic model per treatment, checked while the spec is parsed | [19](19-treatment-params.md#checked-while-the-spec-is-parsed) | [Experiments](../experiments.md#parameters) |
| Editor support for specs | None | `schema.json` for completion and checks in VS Code, generated by `oxn schema` | [23](23-spec-schema.md#the-schema) | [Experiments](../experiments.md#editor-support) |
| Orchestrators | `kubernetes`, with no-op deploy and teardown, and `docker-compose` | `kubernetes`, which deploys and tears down the spec's stack, behind an `Orchestrator` interface that covers everything treatments do | [3](03-deployment-section.md#what-deploy-and-teardown-do), [12](12-remove-docker-compose.md#orchestrator), [20](20-orchestrator-interface.md#the-orchestrator-interface), [53](53-kubernetes-api-and-errors.md#the-kubernetes-only-api) | [Deployments](../deployments.md), [Architecture](../architecture.md#orchestrators) |
| SUE lifecycle | `run_experiment_suite.sh` runs `helm` by hand | A `deployment` section in every spec, `oxn deploy` and `oxn teardown` | [3](03-deployment-section.md#what-deploy-and-teardown-do), [11](11-current-stack-specs.md#deployment-sections) | [Deployments](../deployments.md#shipped-setups) |
| Images of the SUE | The images the charts name, local images built and delivered by hand | `image` deployment steps build and push or import them, `deployment_image` swaps the image of a container | [27](27-deployment-image-treatment.md#the-treatment), [28](28-image-deployment-step.md#the-image-step) | [Deployments](../deployments.md#images), [Experiments](../experiments.md#built-in-treatments) |
| Resources of the SUE | The requests and limits the charts set | `deployment_resources` changes the CPU and memory requests and limits of a container | [30](30-deployment-resources-treatment.md#the-treatment) | [Experiments](../experiments.md#parameters) |
| Run order on Kubernetes | Compile-time treatments, then deploy | Deploy, then the preconditions of the setup treatments, then the setup treatments | [3](03-deployment-section.md#changed-run-order-on-kubernetes), [31](31-treatment-stages.md#the-runner-owns-the-timing), [57](57-setup-preconditions.md#order-of-the-checks) | [Architecture](../architecture.md#one-experiment-run) |
| Treatment timing | Fixed by the class with `is_runtime()`. Runtime treatments one after another, each sleeping for its `duration` param | `stage`, `wait` and `duration` per spec entry, applied by the runner. Any treatment in either stage, sequences and stacked treatments, cleaned last one first, setup treatments after the load stopped | [31](31-treatment-stages.md#stage-wait-and-duration), [39](39-setup-treatments-outlast-the-load.md#cleaning-by-stage) | [Experiments](../experiments.md#when-treatments-run) |
| Carbon-aware scaling | Not possible | `experiment.carbon` replays a fixed intensity curve in bands, which any treatment with `bands` follows, also held fixed for static variants. `carbon_autoscale` scales the services of the application per band, with its records in the database: open loop in mode `replicas`, with resources resized in place, or as the `max_replicas` of a HorizontalPodAutoscaler per service in mode `hpa`, with limits in bands that pin it | [32](32-carbon-autoscale.md#the-treatment), [37](37-carbon-hpa.md#mode-hpa), [38](38-in-place-resize.md#resizing-in-place), [41](41-hpa-pinned-limits.md#pinned-bands), [44](44-carbon-curve.md#the-carbon-section) | [Experiments](../experiments.md#carbon-curve-and-bands) |
| Cluster access | Direct HTTP to pod and cluster IPs, `oxn` inside the cluster network | Kubernetes API server proxy | [4](04-api-server-proxy.md#the-cluster-proxy) | [Deployments](../deployments.md#reaching-the-cluster-network) |
| Cluster setup | `setup/*.sh` and README commands | `oxn setup`, no `setup/` folder | [5](05-oxn-setup.md#the-command), [14](14-remove-setup-scripts.md#setup-scripts) | [Getting started](../getting-started.md#prepare-the-cluster) |
| Treatments | Kubernetes and Docker-only treatments, `is_runtime()` per class, `treatment_keys`, Kubernetes objects in every Kubernetes treatment | No Docker-only treatments, one `Treatment` base class, packages by what a treatment changes, `TreatmentRegistry`. All but two use only the `Orchestrator` interface | [12](12-remove-docker-compose.md#treatments), [16](16-refactorings.md#treatment-modules), [19](19-treatment-params.md#treatment-registry), [20](20-orchestrator-interface.md#treatments), [31](31-treatment-stages.md#packages-by-what-a-treatment-changes) | [Experiments](../experiments.md#treatments) |
| Cleanup after an error or ctrl-c | Two flags, a failed or interrupted deployment is left behind | `Engine.phase`, every phase from deployment to teardown is cleaned up | [16](16-refactorings.md#engine-phases) | [Architecture](../architecture.md#phases-and-cleanup) |
| Results | `store.h5` under the spec path and a random run id, a YAML report with a t-test per treatment and response, `e3b0c442` as experiment key for every spec | A SQLite file with fixed tables, integer ids for experiments and runs, the variant, factors and status of every run, treatment times instead of label columns, the OpenSLO files of the spec, SQLAlchemy models in the `slof` package. Evaluation is not part of `oxn` | [16](16-refactorings.md#experiment-key), [21](21-experiment-matrix.md#results), [34](34-sqlite-results.md#the-database), [36](36-slo-evaluation.md#the-slos-section) | [Experiments](../experiments.md#results) |
| SLOs and evaluation | No SLOs, a Welch t-test per treatment and response | OpenSLO v1 files in the spec, SLIs recorded as responses, `slof.load` with frames of attainment by budgeting method, costs of counters or of gauges of power, the trade-off with sweet spots, carbon of other replayed days, and refined SLOs, figures, and `slof evaluate` | [36](36-slo-evaluation.md#slof-evaluate), [40](40-evaluation-api.md#loading-results), [46](46-gauge-costs.md#gauge-costs), [48](48-sweet-spots-and-days.md#weighing-with-another-day), [50](50-evaluation-results.md#warnings) | [Experiments](../experiments.md#evaluation) |
| Exploring results | A YAML report per run | `slof ui`, a local web app with the runs, their timelines side by side, the trade-off with the Pareto front, savings against a baseline and sweet spots, carbon of one replayed day for all runs, refined SLOs to download and container logs | [43](43-slof-ui.md#the-command), [48](48-sweet-spots-and-days.md#savings-and-sweet-spots), [49](49-one-source-for-figures.md#one-module-for-both) | [Experiments](../experiments.md#exploring-results-in-the-browser) |
| Experiment variants | One spec file per combination of values, 23 `recommendation_k8_*` specs | A `matrix` section in one spec, one variant per combination, 5 `recommendation_k8_*` specs with 31 variants | [21](21-experiment-matrix.md#the-matrix-section), [22](22-matrix-specs.md#the-specs) | [Experiments](../experiments.md#matrix), [Experiment design](../experiment-design.md#the-specs-and-what-to-compare) |
| Repetitions | `--times` repeats one spec in a row, a failed run stops the rest and `oxn` exits with 0 | Rounds that interleave the variants, a failed run is torn down and the next starts, exit status 1 | [21](21-experiment-matrix.md#running-the-variants) | [Experiments](../experiments.md#running-a-matrix) |
| Length of a run | The times of the spec | The times of the spec, or `--time-factor` times faster to try a spec during development | [33](33-time-factor.md#the-option) | [Experiments](../experiments.md#running-an-experiment) |
| Watching a run | Only the log, responses after the run | `--dashboard`, a live Grafana dashboard per run, kept pinned afterwards | [24](24-live-dashboard.md#the-dashboard) | [Experiments](../experiments.md#live-dashboard) |
| Load generator | In `system-under-evaluation` or in the `oxn` process with gevent, untagged image, only the first locust file, no metrics, pods outlive a failed run | Always in the cluster, in `oxn-loadgen`, `locustio/locust:2.37.9` or `loadgen.image`, every locust file and data file, `locust_*` metrics scraped by Prometheus, removed after an error. `oxn` does not import Locust or gevent | [25](25-in-cluster-locust.md#own-namespace), [29](29-locust-image.md#the-image-field), [35](35-in-cluster-locust-only.md#locust-in-the-cluster-only) | [Locust](../tools/locust.md#managed-by-oxn), [Experiment design](../experiment-design.md#what-gets-measured) |
| Logs of the SUE | Gone with the SUE | The container logs of the pods in `logs`, stored with every run, failed ones included, and read with `slof.logs` | [42](42-container-logs.md#the-logs-section) | [Experiments](../experiments.md#container-logs) |
| Collector config | `kube_probl` sets the sampling percentage and restarts the collector | `collector_config` patches any part of the config and reloads it in place, also along the carbon curve | [45](45-collector-config.md#the-treatment), [47](47-collector-config-path.md#the-mounted-path) | [Experiments](../experiments.md#collector-config) |
| Missing data | A response without data aborts the run | It is skipped with a warning | [6](06-skip-missing-responses.md#skipping-responses-without-data) | [Experiments](../experiments.md#results) |
| Resource accounting | `--accounting` with Docker container statistics | Removed, CPU and energy come from responses | [12](12-remove-docker-compose.md#resource-accounting) | [Experiment design](../experiment-design.md#responses) |
| Logging | One uncoloured format, some modules on the root logger | Module loggers, coloured console, timings | [7](07-logging.md#console-format) | [Experiments](../experiments.md#running-an-experiment) |
| Chart versions | kube-prometheus-stack 62.5.1, OpenTelemetry Demo 0.36.4, old Kepler chart | 92.16.1, 0.42.6, Kepler 0.12.0 | [8](08-stack-versions.md#summary) | [Tools](../tools/prometheus.md), [Kepler](../tools/kepler.md#metrics), [OpenTelemetry Demo](../tools/opentelemetry-demo.md) |
| Metric names in specs | `jaeger-query`, `kepler_container_*_joules_total`, demo 1.x names | Names of the current charts | [8](08-stack-versions.md#experimentstestyml), [11](11-current-stack-specs.md#metric-names) | [Kepler](../tools/kepler.md#metrics), [Experiment design](../experiment-design.md#responses) |
| Experiment specs | 30 s export specs leave `product-catalog` at 1 s, compared specs differ in more than their factor | Fixed, every spec starts with a comment, variants of a spec differ only in their levels | [11](11-current-stack-specs.md#fix-in-the-30-s-export-specs), [22](22-matrix-specs.md#changes-against-the-old-specs) | [Experiment design](../experiment-design.md#the-specs-and-what-to-compare) |
| Repository layout | Values and dashboard in the root, helper scripts, Locust templates in `locust/kubernetes/` | `deployments/`, no helper scripts, Locust templates in `oxn/loadgen/kubernetes/` | [9](09-repository-layout.md#deployments), [25](25-in-cluster-locust.md#templates-as-package-data), [3](03-deployment-section.md#removed-scripts), [4](04-api-server-proxy.md#the-cluster-proxy), [5](05-oxn-setup.md#the-command) | [Getting started](../getting-started.md) |
| Linting and formatting | None | Ruff and yamllint, pinned, checked in CI | [17](17-lint-and-format.md#ruff) | [Getting started](../getting-started.md#lint-and-format) |
| Type checking | None, an unused `[mypy]` section | ty on `oxn/`, `slof/` and `locust/`, pinned, checked in CI | [17](17-lint-and-format.md#ty) | [Getting started](../getting-started.md#type-check) |
| Documentation | One long README | Sphinx site with guides and tool pages, Material theme | [10](10-documentation-site.md#pages), [11](11-current-stack-specs.md#documentation), [15](15-material-theme.md#theme) | [Overview](../index.md) |

## Open limitations

What the changes so far leave open:

| Limitation | From |
|---|---|
| Ruff selects only a small set of rules, and `evaluation/` is not type checked. | [17](17-lint-and-format.md#known-limitations) |
| After an error or ctrl-c, treatments are only removed with the SUE, so they stay with `--keep-sue`. | [16](16-refactorings.md#known-limitations) |
| Treatment preconditions, such as whether the target deployment exists, are only checked after the deploy. | [19](19-treatment-params.md#known-limitations) |
| Setup treatments are checked before the readiness check, so a precondition that needs running pods can find none yet. | [57](57-setup-preconditions.md#known-limitations) |
| Kubernetes is the only implementation of the `Orchestrator` interface, and the SUE namespace and ConfigMap names are constants in it. | [20](20-orchestrator-interface.md#known-limitations) |
| `oxn plan` only adds up the load time. | [21](21-experiment-matrix.md#known-limitations) |
| The notebooks in `evaluation/` read the store keys of the specs before the matrix. | [22](22-matrix-specs.md#known-limitations) |
| The Lint workflow does not run the tests, so an outdated `schema.json` is only noticed locally. | [23](23-spec-schema.md#known-limitations) |
| `oxn` does not remove the dashboards of `--dashboard`, and trace responses are not plotted. | [24](24-live-dashboard.md#known-limitations) |
| A spec cannot set the share of users per locust file, and the Locust metrics only exist in the cluster. | [25](25-in-cluster-locust.md#known-limitations) |
| `oxn setup` still has to run from the repository root. | [26](26-spec-relative-paths.md#known-limitations) |
| The rollout timeout of `wait_for_rollout` is fixed at 300 seconds, and the restarts of Prometheus and the collector still only warn when they are not ready. | [27](27-deployment-image-treatment.md#known-limitations), [30](30-deployment-resources-treatment.md#known-limitations), [32](32-carbon-autoscale.md#treatments-wait-for-their-changes) |
| Image steps rebuild on every deploy, `push` has not run against a registry, and `import` is only tested on MicroK8s. | [28](28-image-deployment-step.md#known-limitations) |
| `oxn` does not notice Locust pods that fail to start, the pods have no resource requests or limits, and the Locust version of an image of the spec is not checked. | [29](29-locust-image.md#known-limitations) |
| `deployment_resources` only sets CPU and memory of one container, and requests no node has room for are only noticed when the rollout times out. | [30](30-deployment-resources-treatment.md#known-limitations) |
| Timed load treatments cannot overlap, the rollout timeout of `scale_deployment` is fixed, `kubernetes_kill` does not wait for replaced pods, and an old spec without `stage: setup` runs its former compile-time treatments during the load. | [31](31-treatment-stages.md#known-limitations) |
| `carbon_autoscale` sets absolute values, the replay holds the load stage until it ends, and `oxn plan` does not list the band changes. | [32](32-carbon-autoscale.md#known-limitations), [44](44-carbon-curve.md#known-limitations) |
| Mode `hpa` of `carbon_autoscale` needs metrics-server without checking for it, scales by CPU only, and does not record the replicas the autoscaler ran. | [37](37-carbon-hpa.md#known-limitations) |
| Resized pods drift from their pod template: a pod replaced during the replay starts with the template's resources, and a resize cannot change the QoS class. | [38](38-in-place-resize.md#known-limitations) |
| A pod replaced in a pinned band of mode `hpa` starts with the template's resources until the next step. | [41](41-hpa-pinned-limits.md#known-limitations) |
| `--time-factor` does not speed up the SUE and keeps the `step` of responses. | [33](33-time-factor.md#known-limitations) |
| There are no migrations of the database, a killed run stays `running`, and a failed run has no treatment rows. | [34](34-sqlite-results.md#known-limitations) |
| Composite SLOs and other metric sources are rejected, and refined objectives use the lowest attainment instead of a confidence interval. | [36](36-slo-evaluation.md#known-limitations) |
| `t` stays on the timeline of a sped-up run, and saving large figures is slow. | [40](40-evaluation-api.md#known-limitations) |
| One carbon curve per spec, and the treatments with bands change one after the other. | [44](44-carbon-curve.md#known-limitations) |
| A band change of `collector_config` waits for the kubelet to update the ConfigMap, and the patched config is not validated. | [45](45-collector-config.md#known-limitations) |
| A gauge cost is integrated at the `step` of the evaluation section, linearly between samples. | [46](46-gauge-costs.md#known-limitations) |
| `with_curve` assumes every run replays its window the same way and names a curve by its start, and the knee of a trade-off moves with the variants measured. | [48](48-sweet-spots-and-days.md#known-limitations) |
| A reload of `collector_config` that does not happen in time after a band change is a message, not a failed run. | [47](47-collector-config-path.md#known-limitations) |
| Logs of pods that are gone when a run ends, lines Kubernetes already rotated away, and the logs of interrupted runs are not stored. | [42](42-container-logs.md#known-limitations) |
| The figures of `slof.plot` do not mark the sweet spots or compare to a baseline, which `slof ui` does from the same frame. | [49](49-one-source-for-figures.md#known-limitations) |
| Reading `warnings` reads the samples of every SLI and cost of the experiment. | [50](50-evaluation-results.md#known-limitations) |
| `results.py` is still the largest module of `slof`, with one method per frame, and `with_curve` builds its `Weighing` in the class. | [55](55-evaluation-functions.md#known-limitations) |
| The tests of `oxn` import `slof` where `oxn` writes its models. | [54](54-slof-tests.md#known-limitations) |
| `restart` waits until the deployment is ready, unlike the other methods that change a workload, and the interface keeps the GOXN methods for the scrape values and the sampling. | [53](53-kubernetes-api-and-errors.md#known-limitations) |
| Results files from an older `oxn` cannot be evaluated by the current `slof`. | [52](52-current-results-only.md#known-limitations) |
| `slof ui` loads an experiment once per server, computes costs per request, cannot split the trade-off by a replayed day that is only part of a level's name, and serves without a login. | [43](43-slof-ui.md#known-limitations) |

## Writing a change page

Add a page to this folder with every change to the code, the specs, the deployments or the tooling:

- **Name.** Number it after the last page, for example `16-short-name.md`, and title it `# 16. Short name`.
- **Lists.** Add it at the bottom of the [In order](#in-order) table and of the toctree at the top of this file. Update the [GOXN and now](#goxn-and-now) table if the change touches one of its areas, or add a row. Update [Open limitations](#open-limitations).
- **Perspective.** Compare to GOXN, not to the previous change, so each page reads on its own. Commit hashes and dates are not needed, the order is the number.

Each page uses the same structure:

1. **Compared to GOXN.** One line under the title that says what is different from GOXN after the change.
2. **Summary.** What the change does in a few sentences, and a table with GOXN and the state after the change.
3. **One section per part of the change.** A **Now documented in** line that links to the main docs, then what changed, **Why.** and, where users have to act, **What this breaks.**
4. **Known limitations.** What the change leaves open on purpose, with a status.

When a later change makes part of an older page wrong, leave the old text, add a short note that links to the newer page, and update the status of its known limitations.
