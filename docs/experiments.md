# Experiments

An experiment is a YAML file that defines what to measure (responses), what to change (treatments) and how much load to apply. Specs live in `experiments/`. [Experiment design](experiment-design.md) explains what the shipped specs measure and which ones to compare.

## Running an experiment

```bash
oxn experiments/test.yml
```

| Option | Purpose |
|---|---|
| `--db FILE` | SQLite file to store the experiment and its runs in, default `oxn.sqlite`. Created if it does not exist, appended to otherwise. See [Results](#results) |
| `--times N` | Run every variant of the experiment N times, default 1. See [Running a matrix](#running-a-matrix) |
| `--only AXIS=LEVEL` | Only run the variants of the [matrix](#matrix) with this level. Repeatable |
| `--randomize-variants` | Run the variants in a new random order in every round |
| `--fail-fast` | Stop at the first failed run instead of tearing it down and starting the next one |
| `--extend FILE` | Load additional treatments from a Python file |
| `--timeout T` | How long to wait for the SUE to become ready, default `1m` |
| `--keep-sue` | Skip teardown after the experiment |
| `--dashboard` | Show the metric responses of every run live in Grafana. See [Live dashboard](#live-dashboard) |
| `--time-factor N` | For development only: run the timeline of every run N times faster, default 1. See below |
| `--loglevel LEVEL` | `debug`, `info`, `warning`, `error` or `critical`, default `info` |
| `--logfile FILE` | Also write logs to a file |

`oxn` exits with status 1 if a run failed or was interrupted.

`--time-factor N` is meant for development only. It tries a spec in a fraction of its time, to check a new spec, treatment or cluster. After the spec is parsed, `oxn` divides every time on the timeline of a run by N: `loadgen.run_time`, `wait` and `duration` of treatments, `left_window` and `right_window` of responses, the times treatments plan their steps by, and `replay_over`, `evaluate_every` and `min_hold` of [`experiment.carbon`](#carbon-curve-and-bands). The trace times of the curve stay, so the same window is replayed faster. A run of 1 h with `--time-factor 10` takes 6 min of load. The times of the SUE stay, such as `delay_time` or a metrics export interval, and so do the `step` of responses, deployment timeouts and `--timeout`. The SUE itself does not run faster: rollouts and restarts take as long as before, so they fill a larger share of a short run. So the results of a sped-up run are not comparable to those of a full run. Use it to find errors, never for results you evaluate. The factor is recorded with the experiment in the database, see [Results](#results).

`oxn plan <spec>` reads and checks a spec like a run would, without touching the cluster, and lists its runs with the load time:

```text
$ oxn plan experiments/recommendation_k8_sampling.yml --times 2
experiments/recommendation_k8_sampling.yml: 8 variants x 2 runs = 16 runs, 18h40m of load plus deployment and teardown
  sampling=0.0,storage=memory          1h10m
  sampling=0.0,storage=elasticsearch   1h10m
  ...
Every round runs each variant once, in this order, 2 rounds
```

It takes `--only`, `--times`, `--time-factor` and `--extend` like a run. `--print` also prints the spec of every variant with its placeholders filled in, as written, without `--time-factor`.

### Live dashboard

With `--dashboard`, every run gets its own dashboard in the Grafana that the spec names in `services.grafana`, for `oxn setup` the [Grafana](tools/grafana.md) of kube-prometheus-stack. Without that entry, `oxn` warns and runs without a dashboard. When the load starts, `oxn` logs how to open it:

```text
Live dashboard of experiment 3 run 12: kubectl port-forward -n oxn-external-monitoring svc/kube-prometheus-grafana 3000:80, then open http://localhost:3000/d/oxn-run-3f9a1c2e
```

| Part | Content |
|---|---|
| Run panel | Spec, run, variant, start and the treatments with their start and end |
| One panel per metric response | Its `metric_name` and `labels`, on the Prometheus of its `target`, at its `step` |
| Treatment markers | A band per treatment from its start to its end, which grows while it runs |
| Title and tags | `<spec> · <variant> · experiment <id> run <id>`, tagged `oxn`, the spec name and every `axis=level`, so Grafana's search filters by variant |

The dashboard starts at the longest `left_window` before the load. While the run lasts, it refreshes every 10 s and ends at now, and once the load ended, at the end of the longest `right_window`. When the responses are observed, it is pinned to that window, the one `oxn` stores, and stops refreshing. A failed or interrupted run is pinned when it is torn down. Trace responses are listed in the Run panel, not plotted. The uid of a dashboard is random, `oxn-run-` and 8 hex digits, because the ids of a run are only unique within one database file.

The dashboards stay after the run. Remove them with:

```bash
kubectl delete configmap -n oxn-external-monitoring -l app.kubernetes.io/managed-by=oxn,oxn/kind=dashboard
```

The panels of a Prometheus inside the SUE, such as target `sue` in the shipped specs, are empty once the SUE is torn down, because its data goes with it. Responses of target `oxn` stay. If Grafana is missing or a ConfigMap cannot be written, `oxn` logs a warning and the run goes on.

## Spec structure

```yaml
experiment:
  version: 0.0.1
  orchestrator: kubernetes
  deployment:                               # optional, see Deployments
    namespaces:
      - name: system-under-evaluation
    steps:
      - helm:
          release: astronomy-shop
          chart: opentelemetry-demo
          repo: https://open-telemetry.github.io/opentelemetry-helm-charts
          version: 0.42.6
          namespace: system-under-evaluation
          values: [../deployments/values/values_opentelemetry_demo.yaml]
  services:
    jaeger:
      name: jaeger
      namespace: system-under-evaluation
    grafana:
      name: kube-prometheus-grafana
      namespace: oxn-external-monitoring
    prometheus: [
      { name: prometheus, namespace: system-under-evaluation, target: sue },
      { name: kube-prometheus-kube-prome-prometheus, namespace: oxn-external-monitoring, target: oxn },
    ]
  responses:
    - system_CPU:
        type: metric
        metric_name: sum(rate(container_cpu_usage_seconds_total{namespace="system-under-evaluation"}[1m]))
        left_window: 420s
        right_window: 120s
        step: 30
        target: oxn
  treatments:
    - empty_treatment:
        action: empty
        duration: 60m
  sue:
    required: [{namespace: system-under-evaluation, name: prometheus}]
  loadgen:
    run_time: 70m
    max_users: 500
    spawn_rate: 50
    locust_files: [
      { path: ../locust/locust_basic_interaction.py },
    ]
    target:
      name: frontend-proxy
      namespace: system-under-evaluation
      port: 8080
```

- **`deployment`** lists what `oxn` installs before the run and removes afterwards. See [Deployments](deployments.md).
- Paths of values files, manifests and locust files are relative to the folder of the spec file, `../` from `experiments/` to the repository root. A folder can therefore hold a spec together with copies of the files it uses.
- **`services`** names the Jaeger and Prometheus services. `target` picks the Prometheus a response reads from: `oxn` for the external stack, `sue` for the one inside the SUE.
- **`responses`** are the values to record. `left_window` and `right_window` set how far the observation extends before and after a treatment. `oxn` adds a response for every query of an SLI in `slos` and of a cost in `evaluation`, so the section can be left out when those carry all the queries.
- **`treatments`** run in the listed order. Each one has a name, an `action`, `params` and when it runs, see [Treatments](#treatments).
- **`slos`** names OpenSLO files. `oxn` records the queries of their SLIs and stores the files with the experiment, see [SLOs](#slos).
- **`evaluation`** sets the window and the costs `slof evaluate` uses, see [Evaluation](#evaluation).
- **`logs`** names the pods whose container logs `oxn` stores with every run, also a failed one, see [Container logs](#container-logs).
- **`loadgen`** configures [Locust](tools/locust.md). `target` is required: the service the load goes to. `oxn` runs Locust inside the cluster, in `locustio/locust:2.37.9` or the image in `image`, see [Own image](tools/locust.md#own-image).

## Matrix

A spec can describe several experiments that differ in a few values. The optional `matrix` section, next to `experiment`, lists the values to compare as axes and their levels. `oxn` runs one variant for every combination of levels, with the `${{ ... }}` placeholders in the `experiment` section filled in. This is the matrix of `experiments/recommendation_k8_sampling.yml`, [Experiment design](experiment-design.md#the-specs-and-what-to-compare) describes the others:

```yaml
matrix:
  # a list: the values themselves are the levels
  sampling: [0.0, 5.0, 10.0, 50.0]
  # a mapping: the keys name the levels, the values can be any YAML
  storage:
    memory:
      values: ../deployments/values/values_opentelemetry_demo.yaml
      steps: []
    elasticsearch:
      values: ../deployments/values/values_opentelemetry_demo_persistence.yaml
      steps:
        - manifests:
            paths: [../k8s/elasticsearch/]
            namespace: system-under-evaluation
            wait_for: [deployment/elasticsearch]
experiment:
  deployment:
    steps:
      - ${{ storage.steps }}
      - helm:
          release: astronomy-shop
          ...
          values: ["${{ storage.values }}"]
  treatments:
    - probabilistic_head_sampling_rate:
        action: kube_probl
        params:
          sampling_percentage: ${{ sampling }}
          hash_seed: 22
```

This spec has 4 x 2 combinations, so 8 variants.

### Axes and levels

- **List.** The items are the levels: numbers, strings or booleans. `${{ sampling }}` is the item, with its type, so `sampling_percentage` gets the number `10.0`.
- **Mapping.** The keys name the levels, and the values can be anything, also lists and mappings. `${{ storage }}` is the whole value of the level, `${{ storage.values }}` one key of it.
- **Names.** Axis names are letters, digits and `_`. Level names, and the text of list levels, may only contain letters, digits and `_ . + -`, because they become part of the variant id. For other values, such as `5 %`, use a mapping.

`oxn` validates the section with pydantic. Every axis has to be used by a placeholder. Variants run in the order of the axes and their levels. Every combination runs: for a partial grid, split the spec or select variants with `--only`.

### Placeholders

- **A whole value** is replaced by the value of the level, with its type: `sampling_percentage: ${{ sampling }}`.
- **A list item** that resolves to a list is spliced into the surrounding list: `- ${{ storage.steps }}` adds no step for `memory` and one for `elasticsearch`.
- **Part of a string** is replaced by the text of the value, which then has to be a number, string or boolean: `metric_name: rate(...{pod=~"${{ service }}.*"}[90s])`.
- **Inside `{...}` or `[...]`** a placeholder needs quotes, otherwise YAML reads its braces as a mapping and the spec is invalid. The quotes do not change the type: `values: ["${{ storage.values }}"]` and `{sampling_percentage: "${{ sampling }}"}` work.
- Placeholders are not filled in keys, which is an error, comments or the `matrix` section itself.

`oxn` expands the matrix and checks every selected variant before it deploys anything. An error names the variant, for example `Can't validate variant sampling=10.0,storage=memory of experiments/x.yml`, and an unknown axis or key names the place of the placeholder.

### Running a matrix

`--times N` runs N rounds. Each round runs every variant once, in the order of the matrix, or in a new random order with `--randomize-variants`. Interleaving the variants spreads slow changes of the cluster, such as other tenants or a filling disk, over all variants, instead of adding them to the variants that run last. Every run deploys and tears down its own SUE.

`--only AXIS=LEVEL` picks variants, for example to repeat a failed one. The level is written as in the variant id, so `sampling=10.0`, not `sampling=10`. Levels of the same axis are alternatives and different axes must all match: `--only sampling=5.0 --only sampling=10.0 --only storage=memory` runs two variants.

A failed run is torn down, and the next run starts. At the end, `oxn` lists the failed runs. With `--fail-fast` it stops at the first one. If tearing down a failed run fails, `oxn` stops, so the next run does not start on a broken cluster.

`oxn deploy` and `oxn teardown` take `--only` too. They need it when the selected variants deploy different things, as `memory` and `elasticsearch` above do.

A spec without `matrix` is a single variant, and runs as before.

## Editor support

`schema.json` in the root of the repository is a JSON schema of experiment specs. With the [YAML extension](https://marketplace.visualstudio.com/items?itemName=redhat.vscode-yaml) by Red Hat, VS Code uses it for completion, hover text and checks while you type. Every spec in `experiments/` names it in its first line:

```yaml
# yaml-language-server: $schema=../schema.json
```

Add the same line to a new spec, with the path relative to the spec. The schema covers:

- **Sections and fields** of the spec model, with the docstrings of the fields as hover text, and the `- name: {...}` form of responses, treatments and deployment steps.
- **Treatments.** `action` completes to the registered actions, and `params` to the params of the chosen action.
- **The matrix.** The `matrix` section, and a `${{ ... }}` placeholder in place of any value or list item.

`oxn schema` writes the file again, and `make schema` does the same. Run it after changing the spec model or a treatment, a unit test fails while the file is out of date. `oxn schema --extend FILE` adds own treatments, and `--output PATH` writes somewhere else, `-` to stdout.

`oxn` itself checks specs with the spec model, not with the schema. The schema is a little more lenient: it accepts a placeholder in every field, also where the matrix later fills in a wrong type, and checks time strings and percentages only by their form.

## Treatments

Each entry of `treatments` names the treatment, picks it with `action`, configures it with `params`, and says when it runs with `stage`, `wait` and `duration`:

```yaml
treatments:
  - delay_treatment:
      action: delay
      duration: 60m
      params:
        namespace: system-under-evaluation
        label_selector: app.kubernetes.io/name
        label: recommendation
        interface: eth0
        delay_time: 45ms
        delay_jitter: 45ms
```

`oxn` checks the `action`, the timing and every parameter when it reads the spec, before it deploys anything. An unknown action, a missing or unknown parameter and a value of the wrong type or format stop the run with an error that names the treatment and the parameter, for example `experiment.treatments.0.params: interface: Field required`. `oxn deploy` and `oxn teardown` only read the `deployment` section and skip this check.

### When treatments run

Any treatment can run in either stage. A treatment only applies its change and reverts it, the spec says when:

| Field | Values | Default | Meaning |
|---|---|---|---|
| `stage` | `setup` or `load` | `load` | `setup`: applied after the deploy and before the load starts, and kept until the load ends. `load`: applied while the load runs |
| `wait` | Time string, like `90s` or `1m30s` | none | Load stage only. How long to wait before the treatment, after the previous load treatment is done |
| `duration` | Time string | none | Load stage only. How long the treatment stays in place before it is cleaned and the next one starts. Without it, the next one starts right away and the treatment stays until the load ends |

Setup treatments are applied in the order of the spec, each after its preconditions are checked. The orchestrator then checks that the SUE is ready, so their restarts are over before the load starts, and the preconditions of the load treatments are checked. Use this stage for what the whole run should see, such as a sampling rate or a scrape interval.

Load treatments run in the order of the spec, after the longest `left_window` of the responses. Each one waits for its `wait`, is injected, and, with a `duration`, is cleaned when the duration is over. Then the next one starts. A load treatment without a `duration` stays in place, so later ones run on top of it. This builds sequences, for example scaling a service step by step to emulate an autoscaler, with a fault on top:

```yaml
treatments:
  - sampling:
      action: kube_probl
      stage: setup
      params: { sampling_percentage: 10.0, hash_seed: 22 }
  - baseline:
      action: empty
      duration: 10m
  - scale_to_2:
      action: scale_deployment
      params: { namespace: system-under-evaluation, label_selector: app.kubernetes.io/name, label: recommendation, scale_to: 2 }
  - more_cpu:
      action: deployment_resources
      wait: 5m
      params: { namespace: system-under-evaluation, label_selector: app.kubernetes.io/name, label: recommendation, limits: { cpu: "1" } }
  - delay:
      action: delay
      wait: 5m
      duration: 10m
      params: { namespace: system-under-evaluation, label_selector: app.kubernetes.io/name, label: recommendation, interface: eth0, delay_time: 45ms }
```

When the last load treatment is done, `oxn` cleans the load treatments still in place, the last one injected first: here `more_cpu`, then `scale_to_2`. Two treatments that change the same deployment therefore restore it step by step to its state before the first one. The response windows end `right_window` after this cleanup. The setup treatments, here `sampling`, stay until Locust has stopped. They are part of the variant, and reverting one while the load runs, such as rolling back an image, would fail requests that belong to no variant.

`wait` and `duration` count from when `inject` returns. `scale_deployment`, `deployment_image`, `deployment_resources`, `kubernetes_otel_metrics_interval` and `security_context_kubernetes` return when the rollout is done: every replica runs the new state and is available. They fail after 300 seconds and add a message to the run. `kubernetes_kill` picks the pods it kills when it is injected, from the ones running then, so it sees the replicas of an earlier scale step.

`oxn` stores when each treatment was injected and when it was cleaned, see [Experiment design](experiment-design.md#windows-and-treatment-times).

### Built-in treatments

The first five are used by the shipped specs.

The package says what a treatment changes. The shipped specs run the `telemetry` treatments in the setup stage and `empty` and `delay` in the load stage.

| Action | Package | Effect |
|---|---|---|
| `empty` | `empty.py` | Changes nothing. With a `duration`, it marks that time in the data, as a baseline |
| `kube_probl` | `telemetry/` | Sets the collector's probabilistic sampling rate and restarts the collector. Clean keeps the rate |
| `kubernetes_otel_metrics_interval` | `telemetry/` | Sets `OTEL_METRIC_EXPORT_INTERVAL` of a deployment. Clean keeps the interval. Only takes effect where the service's SDK reads the variable, see [Metric export interval](#metric-export-interval) |
| `collector_config` | `telemetry/` | Patches the config of an OpenTelemetry collector and makes it reload in place, without a restart, and writes the config from before back. Follows the [carbon curve](#carbon-curve-and-bands) with `bands`, see [Collector config](#collector-config) |
| `kubernetes_prometheus_interval` | `telemetry/` | Sets the global scrape interval, evaluation interval and scrape timeout of the SUE's Prometheus. Clean keeps them |
| `delay` | `fault/` | Adds network latency to the pods of a deployment |
| `empty_kubernetes` | `empty.py` | Like `empty`, but fails with orchestrators other than Kubernetes |
| `kubernetes_loss` | `fault/` | Drops a share of the packets of the pods of a deployment |
| `kubernetes_corrupt` | `fault/` | Corrupts a share of the packets of the pods of a deployment |
| `kubernetes_kill` | `fault/` | Kills running pods of a deployment, picked when it is injected. With fewer running than `amount_to_kill`, it kills none and adds a message to the run |
| `scale_deployment` | `workload/` | Scales a deployment, waits until the replicas are available, and scales back to its replicas before |
| `deployment_image` | `workload/` | Changes the image of a container of a deployment, waits for the rollout, and changes it back |
| `deployment_resources` | `workload/` | Changes the CPU and memory requests and limits of a container of a deployment, waits for the rollout, and changes them back |
| `security_context_kubernetes` | `workload/` | Adds Linux capabilities to every container of a deployment. Clean keeps them |
| `carbon_autoscale` | `workload/` | Changes the replicas, requests and limits of several deployments, or in mode `hpa` the most replicas of a HorizontalPodAutoscaler per deployment, and changes them back. Follows the [carbon curve](#carbon-curve-and-bands) with `bands`, see [Carbon-aware scaling](#carbon-aware-scaling) |

All of them except `empty_kubernetes` and `security_context_kubernetes` only use the [orchestrator interface](architecture.md#orchestrators), so they would also run with another orchestrator. The `kubernetes` in the other action names is historical.

### Parameters

Parameters without a default are required.

| Parameter | Used by | Format | Default |
|---|---|---|---|
| `namespace`, `label_selector`, `label` | All treatments that target a deployment | The deployment whose `label_selector` label has the value `label`, like `app.kubernetes.io/name` and `recommendation` | |
| `interface` | `delay`, `kubernetes_loss`, `kubernetes_corrupt` | Network interface inside the pods, usually `eth0` | |
| `delay_time` | `delay` | Time string: numbers with the units `us`, `ms`, `s`, `m`, `h` or `d`, like `90s` or `45ms` | |
| `delay_jitter` | `delay` | Time string | `0ms` |
| `delay_correlation` | `delay` | Percentage, like `25%` | `0%` |
| `loss_percentage` | `kubernetes_loss` | Number from 0 to 100 | |
| `corrupt_percentage` | `kubernetes_corrupt` | Percentage, like `10%` | |
| `corrupt_correlation` | `kubernetes_corrupt` | Percentage | `0%` |
| `amount_to_kill` | `kubernetes_kill` | Integer, at least 1 | |
| `scale_to` | `scale_deployment` | Integer, at least 0 | |
| `image` | `deployment_image` | Image reference, like `ghcr.io/open-telemetry/demo:2.0.2-recommendation` | |
| `container` | `deployment_image`, `deployment_resources` | Name of a container of the deployment | The first container of the pod template |
| `targets`, `intensity`, `replay_over`, `evaluate_every`, `min_hold`, `policy`, `mode`, `hpa` | `carbon_autoscale` | See [Carbon-aware scaling](#carbon-aware-scaling). It takes `namespace` and `label_selector`, and the `label` of each target | |
| `requests`, `limits` | `deployment_resources` | `{cpu: 500m, memory: 256Mi}`, at least one of the two. CPU in cores or millicores like `2`, `0.5` or `500m`, memory in bytes like `256Mi` or `1Gi`. `256m` is rejected, it means 0.256 bytes. At least one of `requests` and `limits`, and no request above its limit | Resources left out keep the values of the chart |
| `sampling_percentage` | `kube_probl` | Number from 0 to 100. Above 20, `oxn` warns | |
| `hash_seed` | `kube_probl` | Integer | |
| `interval` | `kubernetes_otel_metrics_interval` | Time string | |
| `interval`, `evaluation_interval`, `scrape_timeout` | `kubernetes_prometheus_interval` | Prometheus duration, like `15s` or `1m30s` | |
| `capabilities` | `security_context_kubernetes` | `{add: [NET_ADMIN], drop: [...]}`, `add` with at least one entry | `drop: []` |

`deployment_resources` only changes the requests and limits it names. The others keep the values the chart sets, and `clean` puts back exactly the values from before. A spec with a request above its limit fails before the deploy. If the request is above a limit that only the chart sets, the treatment changes nothing and adds a message to the run. A matrix can compare allocations:

```yaml
matrix:
  size:
    small: { cpu: 250m, memory: 128Mi }
    large: { cpu: 2, memory: 1Gi }
experiment:
  treatments:
    - recommendation_resources:
        action: deployment_resources
        params:
          namespace: system-under-evaluation
          label_selector: app.kubernetes.io/name
          label: recommendation
          requests: { cpu: "${{ size.cpu }}", memory: "${{ size.memory }}" }
          limits: { cpu: "${{ size.cpu }}", memory: "${{ size.memory }}" }
```

`duration` is not a parameter, it belongs to the entry, see [When treatments run](#when-treatments-run). A `duration` in `params` stops the run with `duration moved from params to the treatment, next to action`.

Each treatment module in `oxn/treatments/fault/`, `workload/` and `telemetry/` defines its parameters as a pydantic model next to the treatment class. The shared parts, such as the time string and the deployment selector, are in `oxn/models/treatment_params.py`.

### Metric export interval

`kubernetes_otel_metrics_interval` sets `OTEL_METRIC_EXPORT_INTERVAL` on a deployment and waits for the rollout. Whether the interval changes depends on the service's SDK. A service that builds its metric reader in code without an interval ignores the variable, and the treatment only restarts it. `oxn` does not notice this.

The frontend of the OpenTelemetry Demo is one, in 3.1.0 and on the demo's main branch. Its `Instrumentation.js` passes its own `PeriodicExportingMetricReader` to `NodeSDK`. The reader's constructor has a fixed default of 60 s and does not read the environment, and `NodeSDK` reads the variable only for readers it builds itself. In a test of the demo's frontend image, each run against its own collector for 150 s:

| Image | `OTEL_METRIC_EXPORT_INTERVAL` | Exports | Spacing |
|---|---|---:|---|
| Demo 3.1.0 frontend | not set | 2 | 60 s |
| Demo 3.1.0 frontend | `5000` | 2 | 60 s |
| `NodeSDK` from the same image, reader built from the environment | `5000` | 31 | 5 s |

The demo's other Node service, `payment`, starts with `@opentelemetry/auto-instrumentations-node/register`, so `NodeSDK` builds its reader and the variable works. The services in other languages were not tested.

To change the frontend's interval, rebuild its image with an `Instrumentation.js` that passes the variable on, and run it in every variant: build it in an `image` deployment step and set it with the chart's `imageOverride`, or swap it in with `deployment_image`. Without the variable, such an image exports every 60 s like the demo's, so the baseline does not change. Check the interval of a service in the samples its series get in the SUE's Prometheus, or with `rate(otelcol_exporter_sent_metric_points[30s])`.

### Collector config

`collector_config` changes the config of an OpenTelemetry collector while it runs, without a restart. Its `config` is a JSON merge patch of the collector's config file, as `bands` are of params: mappings merge, `null` removes a key, anything else replaces it, lists too. With `bands`, how much telemetry the SUE keeps follows the [carbon curve](#carbon-curve-and-bands), for example fewer sampled traces and only warnings and errors in the logs when the grid is dirty:

```yaml
treatments:
  - telemetry:
      action: collector_config
      params:
        namespace: system-under-evaluation
        label_selector: app.kubernetes.io/name
        label: opentelemetry-collector
        configmap: otel-collector-agent
        key: relay
      bands:
        - {}
        - config:
            processors:
              tail_sampling: { policies: [{ name: errors, type: status_code, status_code: { status_codes: [ERROR] } }, { name: share, type: probabilistic, probabilistic: { sampling_percentage: 20 } }] }
        - config:
            processors:
              tail_sampling: { policies: [{ name: errors, type: status_code, status_code: { status_codes: [ERROR] } }, { name: share, type: probabilistic, probabilistic: { sampling_percentage: 5 } }] }
              filter/severity: { logs: { log_record: ["severity_number > 0 and severity_number < SEVERITY_NUMBER_WARN"] } }
```

The patch can only change what the config has, so the chart's values need the processors and pipelines the bands tune, here a `tail_sampling` processor on the traces to Jaeger and a `filter/severity` processor on the logs that keeps everything with `log_record: ["false"]`.

| Parameter | Format | Default |
|---|---|---|
| `namespace`, `label_selector`, `label` | The pods of the collector. Any pod with the label counts, so a DaemonSet such as the demo's collector works | |
| `container` | The collector container | The first container of the pod |
| `configmap`, `key` | The ConfigMap the collector reads its config from and the key of the file, `otel-collector-agent` and `relay` in the OpenTelemetry Demo 0.42 | |
| `config` | A JSON merge patch of the config. `{}` keeps it as it is | `{}` |
| `reload_timeout` | How long to wait for every pod to reload, real time | `3m` |

`inject` reads the config, which `clean` writes back, and adds a reloader to every pod of the collector: an ephemeral `busybox:1.37` container named `slof-config-reloader`, which mounts the collector's ConfigMap volume and shares the PID namespace of the collector container. Every second, it compares the MD5 sum of the file with the last one, and on a change sends SIGHUP to the collector, which reloads its config in place in milliseconds. The reloader watches the file where the volume mounts the key: a file of the key's name, or the `path` of the key in the volume's `items`, as the collector chart mounts `relay` as `relay.yaml`. `inject` then writes the patched config to the ConfigMap and waits until the reloader of every pod has printed the MD5 sum of the new text, and 5 seconds more to see that the collector still runs. If `inject` cannot add a reloader to every pod, because a pod does not mount the key, its reloader finds no file, or it does not start within 120 seconds, the run fails, as the collector would keep its config. A change of band writes the config from before with the patch of the new band, and writes nothing if the text stays the same.

- Kubernetes updates the files of a mounted ConfigMap after the sync period of the kubelet and its cache, up to a minute and more. A band change therefore takes effect late, which `ready_at` in the records shows.
- The collector container has to mount the ConfigMap as a folder. Kubernetes does not update files mounted with `subPath`, and `inject` rejects such pods. A volume with `items` has to list the key.
- The collector stops on a config it cannot load. `oxn` cannot check the patched config before it writes it. Run `otelcol-contrib validate` with the config of every band first. A collector that stops after a reload fails the change with a message.
- Ephemeral containers cannot be removed. The reloader stays until the pod is deleted, at the latest with the SUE. A pod started after `inject` reads the config of the ConfigMap at its start, without a reloader.
- The cluster needs to pull `busybox:1.37`.

The treatment writes one record per config to the `treatment_record` table: the `timestamp` it was written, the `config` patch as JSON, the MD5 sum of the text as `digest`, and `ready_at`, when every pod had reloaded it, empty if they did not in time.

### Carbon curve and bands

`experiment.carbon` replays a fixed carbon intensity curve during the load and sorts it into bands. Treatments with `bands` next to their `params` follow it: they run with the params of the band in place and get the params of the next band when it changes. A treatment does not read the curve itself, so every treatment that can change its params in place can follow it, and several can follow it together. It is open loop: the band changes come from the curve and the time since the replay started, never from what the SUE does. So every run of a spec changes at the same times to the same states, and differences between runs come from the SUE, not from the policy. Carbon-aware systems in practice read a live intensity API, so they cannot be repeated.

The example replays one day of hourly intensities over 24 minutes, with three bands. Its CSV file stands for an export of your own, `oxn` ships no intensity data:

```yaml
experiment:
  carbon:
    intensity:
      file: ../data/carbon/DE-2025-hourly.csv
      value_column: "Carbon intensity gCO₂eq/kWh (Life cycle)"
      start: "2025-04-04T00:00:00Z"
      length: 24h
    replay_over: 24m
    evaluate_every: 1m
    min_hold: 2m
    bands: [150, 300]
  treatments:
    - carbon_scaling:
        action: carbon_autoscale
        params:
          namespace: system-under-evaluation
          label_selector: app.kubernetes.io/name
          targets: { frontend: {}, recommendation: {}, frontend-proxy: { replicas: 2 } }
          settings: { replicas: 3, limits: { cpu: "1" } }
        bands:
          - {}
          - { settings: { replicas: 2, limits: { cpu: 500m } } }
          - { settings: { replicas: 1, limits: { cpu: 250m } }, targets: { frontend-proxy: { replicas: null } } }
```

| Field of `carbon` | Format | Default |
|---|---|---|
| `intensity.points` | `[time, gCO2/kWh]` pairs, ordered by time, at least two. Times are offsets like `6h`, or dates and times like `2024-06-12T00:00:00Z` | |
| `intensity.file` | Instead of `points`: a CSV file with a header row and one row per time, relative to the spec, for example an Electricity Maps export. Times without time zone are read as UTC. Name the column exactly as in the header, Electricity Maps writes `gCO₂eq` with a subscript | |
| `intensity.time_column`, `intensity.value_column` | Columns of the file | The first and the second column |
| `intensity.start` | Where the replayed window starts, of the same kind as the times | The first time |
| `intensity.length` | How much of the trace the window covers, as a time string | Until the last time |
| `intensity.interpolation` | `step`: each value holds until the next time, as for hourly averages. `linear`: values in between are interpolated | `step` |
| `replay_over` | The real time the window is replayed over. 24 h of trace over `24m` runs 60 times faster | |
| `evaluate_every` | The real time between two evaluations of the bands, the first one when the replay starts | |
| `min_hold` | The real time a band stays in place at least before the next change | None |
| `bands` | The upper bounds of the bands in gCO2/kWh, increasing. n bounds make n + 1 bands: band 0 holds the intensities below the first bound, the last band those from the last bound on | None, one band |
| `mode` | `follow`: the band follows the intensity. `fixed`: `band` holds all run | `follow` |
| `band` | Mode `fixed` only: the index of the band that holds all run | |

`oxn` reads the curve while it parses the spec, so a missing file, a wrong column, times out of order or a window outside the trace stop the run before the deploy. It then plans every evaluation: at each `evaluate_every`, it maps the real time to the trace time, looks up the intensity and picks the band.

`bands` of a treatment has one entry per band of `carbon`, in their order. Each entry is a [JSON merge patch](https://www.rfc-editor.org/rfc/rfc7386) of the treatment's `params`: mappings merge key by key, `null` removes a key, and anything else, lists included, replaces what was there. `{}` runs the band with the params as they are. `oxn` checks the params of every band like `params`, and names the band in its error, for example `band 2: settings.replicas: Input should be greater than or equal to 0`. A treatment with bands needs `stage: load` and no `wait` or `duration`, because the replay decides when it starts and ends. Bands need `carbon`, and their number must match its bands. Only treatments that can change their params in place take bands, of the built-in ones `carbon_autoscale` and `collector_config`. A treatment can also reject bands that do not fit together, `carbon_autoscale` for example bands with other targets.

The replay starts when the runner reaches the first treatment with bands in the order of the spec. It injects every treatment with bands with the params of the first band, in the order of the spec, and at each band change gives each of them the params of the new band, one after the other. A change that takes long shortens the time until the next one, it does not shift the later ones. When the replay ends after `replay_over`, it cleans them, the last one first, and the next load treatment starts. Load treatments before the first one with bands run before the replay, the others after it.

Mode `fixed` holds one band all run, as a static variant does, and still replays and records the curve. A matrix axis over `mode` and `band` thus compares a carbon-aware policy with static ones under the same intensity, and the evaluation weighs every variant's energy with the same curve:

```yaml
matrix:
  policy:
    follow: { mode: follow, band: null }
    clean: { mode: fixed, band: 0 }
    dirty: { mode: fixed, band: 2 }
experiment:
  carbon:
    ...
    mode: ${{ policy.mode }}
    band: ${{ policy.band }}
```

A spec with `carbon` and no treatment with bands records the curve from the start of the load stage.

`oxn` writes every evaluation until the end of the load treatments to the `carbon_record` table, see [Results](#results): the planned `timestamp`, `trace_time` in seconds into the window, `intensity`, the `wanted_band` the intensity falls in, the `band` in place after `min_hold` or of mode `fixed`, whether it `change`d, and for a change `applied_at`, when every treatment with bands had the new params. To estimate emissions, multiply the energy responses of [Kepler](tools/kepler.md) by the `intensity` at their time, which `slof evaluate` does. With a replay faster than real time, these are relative numbers to compare policies, not the emissions of a real day.

### Carbon-aware scaling

`carbon_autoscale` emulates an autoscaler that follows the carbon intensity of the grid. Its params set the replicas, requests and limits of the services of an application, and with `bands` it follows the [carbon curve](#carbon-curve-and-bands). A band applies to every target at once, as an autoscaler of the whole application would. In [mode `hpa`](#mode-hpa), the params only cap a load-based autoscaler, which is closer to carbon-aware scalers in practice.

| Parameter | Format | Default |
|---|---|---|
| `namespace`, `label_selector` | Where the targets are and the label key that selects them | |
| `targets` | The deployments to scale, at least one, as a mapping from the value of the label to what the target runs with on top of `settings`. `{}` runs a target with `settings`. A band patches a single target by its label | |
| `targets.<label>.namespace`, `targets.<label>.label_selector` | For a target elsewhere | Those of the treatment |
| `targets.<label>.container` | The container whose resources change | The first container of the pod template |
| `targets.<label>.min_replicas` | Mode `hpa` only: the fewest replicas of this target | `hpa.min_replicas` |
| `targets.<label>.replicas`, `max_replicas`, `requests`, `limits` | What this target runs with instead of `settings`. Resources merge per name, so `{ limits: { memory: 1Gi } }` keeps the CPU limit of `settings` | Those of `settings` |
| `settings.replicas` | The replicas of every target | Those before the treatment |
| `settings.requests`, `settings.limits` | `cpu` and `memory` of every target. Resources left out keep their value from before the treatment | Those before the treatment |
| `settings.max_replicas` | Mode `hpa` only: the most replicas the autoscaler of every target may set | |
| `mode` | `replicas`: the params set replicas, requests and limits. `hpa`: see [Mode hpa](#mode-hpa) | `replicas` |
| `hpa` | Mode `hpa` only: `cpu_utilization`, `min_replicas` and `scale_down_stabilization` of the autoscaler of every target | |

`oxn` rejects params that give a target a request above its limit, and bands with other targets or another `mode` than the first band. `inject` reads the replicas and resources of every target and applies the params. If it cannot read every target, the treatment changes nothing. A change of params, at injection or at a band change, changes the targets in up to three waves: the ones that scale down, then the ones that scale up, then the resources of the running pods of every target. Resources change in place, through the resize of running pods, so no pod restarts and the deployment's pod template keeps its resources. The last wave also resizes the pods the scaling up started with the resources of the template. Pods that run with the resources already are left alone. Each wave changes all its targets first and then waits for them, for the rollout of a scaling or for the resize, so a change takes as long as its slowest target, not their sum. A pod that Kubernetes replaces during the replay, for example after its node fails, starts with the resources of the template until the next change. A resize must not change the QoS class of a pod, so params cannot turn a pod with requests below its limits into one with equal requests and limits, or back. Kubernetes 1.33 or newer is needed, where in-place resize is on by default. A failing target adds a message to the run and does not stop the others. `clean` gives every target its replicas and resources from before the injection.

Without `bands`, the treatment applies its params like any treatment, in either stage, and `wait` and `duration` say when.

The treatment writes one record per change and target to the `treatment_record` table, see [Results](#results): the `timestamp` the change started, the `target` label, the `replicas`, `cpu_request`, `cpu_limit`, `memory_request` and `memory_limit` the target runs with, in mode `hpa` its `min_replicas` and `max_replicas` instead of `replicas`, and `ready_at`, when the target was in place. The band and the intensity are in the `carbon_record` table.

### Mode hpa

With `mode: hpa`, every target of [`carbon_autoscale`](#carbon-aware-scaling) gets a HorizontalPodAutoscaler that scales by CPU utilization, and the params only set its `max_replicas`, the most replicas it may run. This follows Azure's [carbon-aware KEDA operator](https://github.com/Azure/carbon-aware-keda-operator), which sets the `maxReplicaCount` of a KEDA `ScaledObject` by the intensity. SLOF creates plain HorizontalPodAutoscalers and needs neither KEDA nor the operator. The bounds change at the planned times, but the replicas between them follow the load, so they differ between runs.

```yaml
params:
  namespace: system-under-evaluation
  label_selector: app.kubernetes.io/name
  mode: hpa
  hpa: { cpu_utilization: 70, min_replicas: 1, scale_down_stabilization: 5m }
  targets: { frontend: {}, recommendation: {}, frontend-proxy: { min_replicas: 2 } }
  settings: { max_replicas: 3 }
bands:
  - {}
  - { settings: { max_replicas: 2 } }
  - { settings: { max_replicas: 2 } }
```

| Parameter | Format | Default |
|---|---|---|
| `hpa.cpu_utilization` | The mean CPU use the autoscaler keeps the pods of a target at, in percent of their CPU request. Above 100 is allowed, as pods may use more than their request up to their limit | |
| `hpa.min_replicas` | The fewest replicas of every target | 1 |
| `hpa.scale_down_stabilization` | How far back the autoscaler looks before it removes replicas, real time. `--time-factor` divides it | `5m`, the default of Kubernetes |

In mode `hpa`, every target needs `max_replicas`, at least its `min_replicas`. `replicas` and `requests` are rejected, because the autoscaler owns the replicas and measures the CPU use against the request. Params may set `limits` only for a target whose `max_replicas` equals its `min_replicas`. The autoscaler then starts no pod, and the change resizes the running ones in place. This lets the dirtiest band run below the fewest replicas with the static resources, as mode `replicas` can:

```yaml
  bands:
    - { settings: { max_replicas: 3 } }
    - { settings: { max_replicas: 2 } }
    - { settings: { max_replicas: 1 } }
    - { settings: { max_replicas: 1, limits: { cpu: 200m } } }
```

- The run stops before the load if a target already has an autoscaler, or its container has neither a CPU request nor a CPU limit to measure the utilization against.
- A change sets the bounds of every autoscaler and does not wait for the autoscaler. It then resizes the pods of every target to the limits of the params, or back to the resources from before, and waits for that. The autoscaler removes replicas above a lower cap at its next decision, about every 15 seconds, and adds replicas up to a higher cap only when the load asks for them.
- When the treatment is cleaned, it removes the autoscalers and scales every target back to its replicas from before.
- The cluster needs the resource metrics API, usually metrics-server. Without it the autoscalers never scale, and `oxn` does not check for it.
- The records hold the bounds, not the replicas the autoscaler ran. Add a response for those, for example `sum by (horizontalpodautoscaler) (kube_horizontalpodautoscaler_status_current_replicas{namespace="system-under-evaluation"})` from kube-state-metrics.

### Own treatments

`--extend FILE` loads the treatment classes from a Python file. A treatment subclasses `Treatment` from `oxn/models/treatment.py`, sets `action` to the key it is selected with and `Params` to its params model. `oxn` checks its params like those of the built-in treatments, and an own treatment with the action of a built-in one replaces it.

`inject` applies the change and returns, `clean` reverts it. Neither waits for the treatment's time, the runner does that with the `wait` and `duration` of the spec, so the treatment works in both stages. The orchestrator methods that change a workload, such as `scale`, `set_image` or `set_resources`, return right after the change. A treatment that needs the change in place calls `self.orchestrator.wait_for_rollout(workload, reason)` after it, as the built-in ones do.

```python
from oxn.models.treatment import Treatment
from oxn.models.treatment_params import PodSelectorParams


class PauseParams(PodSelectorParams):
    pass


class PauseTreatment(Treatment[PauseParams]):
    """Scale a deployment to 0 and back"""

    action = "pause"
    Params = PauseParams

    def inject(self) -> None:
        workload = self.params.workload
        self.replicas_before = self.orchestrator.get_replicas(workload)
        self.orchestrator.scale(workload, 0)
        self.orchestrator.wait_for_rollout(workload, "pausing it")

    def clean(self) -> None:
        self.orchestrator.scale(self.params.workload, self.replicas_before)
        self.orchestrator.wait_for_rollout(self.params.workload, "resuming it")

    def preconditions(self) -> bool:
        return True
```

A treatment changes the SUE through `self.orchestrator`, using the methods of the `Orchestrator` interface in `oxn/models/orchestrator.py`, such as `scale`, `restart` or `set_network_delay`. They take a `WorkloadSelector`, which a params model that extends `PodSelectorParams` builds as `self.params.workload`. A treatment that only uses these methods works with any orchestrator.

A treatment that needs Kubernetes objects subclasses `KubernetesTreatment` from `oxn/treatments/kubernetes.py` instead. `oxn` then rejects it with other orchestrators, and `self.kubernetes` is the `KubernetesOrchestrator`:

```python
from oxn.models.treatment_params import PodSelectorParams
from oxn.treatments.kubernetes import KubernetesTreatment


class RevisionParams(PodSelectorParams):
    limit: int


class RevisionHistoryTreatment(KubernetesTreatment[RevisionParams]):
    action = "revision_history"
    Params = RevisionParams

    def inject(self) -> None:
        deployment = self.kubernetes.deployment_of(self.params.workload)
        ...
```

### Steps and records of own treatments

A treatment can change the SUE more than once. `steps()` returns `TreatmentStep`s from `oxn/models/treatment.py`, each with an `offset` in seconds after the injection and a `target`. The runner calls `apply_step(step)` at each offset in the load stage, and `oxn` rejects such a treatment in the setup stage or with a `duration` shorter than its last step before the deploy. `steps()` should depend on the params alone, so that every run of a spec applies the same steps. `records()` returns a dataframe with a `timestamp` column in seconds, which the engine writes to the `treatment_record` table, see [Results](#results).

A treatment follows the [carbon curve](#carbon-curve-and-bands) if it sets the class attribute `follows_carbon = True` and implements `apply_params(params)`. The runner calls `change_params` at a band change, which validates the params of the new band, calls `apply_params` with them while `self.params` still holds the old ones, and then stores them. `apply_params` changes the SUE from what it runs to the new params and returns when they are in place. `clean` still restores what was there before `inject`. To reject bands that cannot follow each other, override the class method `check_bands(bands)` and raise `ValueError`. `oxn` calls it with the params of every band when it reads the spec.

If the params of a treatment hold times on the timeline of the run, such as the times its steps are planned by, override `sped_up(factor)` in its params model and return a copy with those times divided by `factor`, with `scale_time_string` from `oxn/common/utils.py`. `--time-factor` calls it. By default params stay as they are, which is right for times of the SUE such as a delay.

## SLOs

A spec names its SLOs as [OpenSLO v1](https://openslo.com/schema/v1/) files in `slos`. `oxn` reads them while it parses the spec, so an invalid SLO stops `oxn` before anything is deployed. During every run it records each query of their SLIs as a metric response. It stores the files with the experiment, so `slof evaluate` can evaluate the runs after the SUE is gone. `experiments/recommendation_k8_slos.yml` with `experiments/slos/shop.yaml` is an example.

```yaml
experiment:
  slos:
    files: [slos/shop.yaml]   # relative to the folder of the spec
    step: 30                  # seconds between samples, default 30
    left_window: 60s          # default 60s, so counters have a sample before the load
    right_window: 0s          # default 0s
```

The files hold `SLO`, `SLI`, `DataSource` and `Service` documents, separated by `---`. An SLO names its SLI with `indicatorRef` or holds it as `indicator`. For every query of an SLI, `oxn` adds a metric response named `sli:<sli>:<role>`, at the step and windows of `slos`:

| SLI | Roles |
|---|---|
| `thresholdMetric` | `value` |
| `ratioMetric` with `good` or `bad` and `total` | `good` or `bad`, and `total` |
| `ratioMetric` with `raw` | `raw` |

A `metricSource` has the type `Prometheus`, directly or through a `DataSource` named by `metricSourceRef`. Its `spec` holds:

| Key | Meaning |
|---|---|
| `query` | The PromQL query `oxn` records |
| `response` | Instead of `query`: the name of a metric response of the spec that records it already. `oxn` then adds no response. Used to evaluate runs recorded without SLOs, see [Evaluation](#evaluation) |
| `target` | The Prometheus of `services` to query, `sue` or `oxn`. Without it, a `DataSource` can give it as `connectionDetails.target`, and otherwise the spec's only Prometheus is used |

`query`, `response` and `target` are what SLOF reads from a Prometheus metric source. Other OpenSLO tools ignore `response` and `target` or reject them.

```yaml
apiVersion: openslo/v1
kind: SLI
metadata: { name: users-success }
spec:
  ratioMetric:
    counter: true
    bad:
      metricSource:
        type: Prometheus
        spec: { query: 'sum(locust_request_failures_total{job="locust-master"})', target: oxn }
    total:
      metricSource:
        type: Prometheus
        spec: { query: 'sum(locust_requests_total{job="locust-master"})', target: oxn }
---
apiVersion: openslo/v1
kind: SLO
metadata: { name: shop-availability }
spec:
  service: astronomy-shop
  indicatorRef: users-success
  budgetingMethod: Occurrences
  timeWindow:
    - { duration: 28d, isRolling: true }
  objectives:
    - { displayName: requests succeed, target: 0.999 }
```

`oxn` checks the rules of OpenSLO v1: exactly one of `indicator` and `indicatorRef`, of `thresholdMetric` and `ratioMetric`, and of `target` and `targetPercent`. `op` and `value` go with a `thresholdMetric` only. `Timeslices` needs `timeSliceTarget` and `timeSliceWindow`, and `RatioTimeslices` needs `timeSliceWindow`. Names follow RFC 1123, and references must name a document of the files. Composite SLOs, alert policies, other kinds and other metric sources are rejected. A response of the spec named like a derived one is an error.

With `--time-factor`, the windows of the derived responses are sped up like those of the other responses.

## Results

`oxn` only measures. It writes what a run measured to a SQLite file, `oxn.sqlite` in the working directory or the file given with `--db`, and leaves the evaluation to other tools. The file is created on the first run and appended to afterwards, so one file can hold many experiments. Files ending in `.sqlite` are ignored by git.

An **experiment** is one call of `oxn <spec>`. A **run** is one execution of one variant in it. SQLite numbers both, so `experiment 3 run 12` names a run in one file. The log and the [live dashboard](#live-dashboard) show these ids. Every table of measured data has a `run_id`.

The tables are SQLAlchemy models in the `slof` package, `slof/models.py`, which installs with `oxn`. Evaluation code reads them through these models, see [Reading results](#reading-results). The model names are in brackets.

| Table | One row per | Columns |
|---|---|---|
| `experiment` (`Experiment`) | Call of `oxn <spec>` | `id`, `spec_path` (absolute), `spec_yaml` (the text of the spec file), `runs_per_variant` (`--times`), `only` (JSON list of `--only`), `time_factor`, `started_at`, `ended_at` |
| `run` (`Run`) | Run of a variant | `id`, `experiment_id`, `number` (place in the schedule, from 1), `repetition` (round, from 1), `variant` (like `sampling=10.0,storage=memory`, empty without a matrix), `factors` (JSON, the level of every axis), `status`, `phase` and `error` of a failed run, `started_at`, `ended_at`, `load_start` and `load_end` (when Locust started and stopped) |
| `treatment` (`Treatment`) | Treatment of a run | `run_id`, `name`, `action`, `stage`, `params` (JSON), `started_at` (injected), `ended_at` (cleaned, empty if it was not) |
| `treatment_record` (`TreatmentRecord`) | Record of a treatment, such as one change of `carbon_autoscale` | `id`, `run_id`, `treatment_name`, `timestamp`, `data` (JSON of the other columns of `records()`) |
| `response` (`Response`) | Captured response of a run | `run_id`, `name`, `type` (`metric` or `trace`), `observed_from` and `observed_to` (the window), `rows` |
| `metric_sample` (`MetricSample`) | Value of a metric response | `id`, `run_id`, `response_name`, `timestamp`, `value`, `labels` (JSON of the Prometheus labels) |
| `span` (`Span`) | Span of a trace response | `id`, `run_id`, `response_name`, `trace_id`, `span_id`, `operation`, `service`, `start_us`, `duration_us` |
| `slo_document` (`SloDocument`) | OpenSLO file of `slos` | `experiment_id`, `path` (as the spec resolved it), `yaml` (the text of the file). Files written before this table existed lack it, `connect` adds it |
| `carbon_record` (`CarbonRecord`) | Evaluation of the bands of `experiment.carbon` | `id`, `run_id`, `timestamp`, `trace_time`, `intensity`, `wanted_band`, `band`, `change`, `applied_at` (null without a change or treatment with bands) |
| `container_log` (`Log`) | Container of a pod in `logs`, and its run before a restart | `id`, `run_id`, `namespace`, `pod`, `container`, `previous` (the log before the container restarted), `captured_at`, `text` (the last lines, each starting with an RFC 3339 timestamp) |
| `loadgen_stat` (`LoadgenStat`) | Endpoint and method of the load | `id`, `run_id`, `method`, `name`, `requests`, `failures`, `avg_response_time`, `min_response_time`, `max_response_time`, `median_response_time` in milliseconds. The in-cluster Locust adds its total as `Aggregated` |

Times are UTC unix timestamps in seconds, except the microseconds of spans. `status` is `running` while a run runs, then `completed`, `failed` or `interrupted` (ctrl-c or an error `oxn` did not expect). A run that `oxn` could not end, for example because the process was killed, stays `running`. A response without data has no row in `response`. The engine writes each table as soon as it has the data, so an interrupted series keeps the runs it finished.

`metric_sample` and `span` refer to their row in `response` by `run_id` and `response_name`, and `treatment_record` to its row in `treatment` by `run_id` and `treatment_name`. SQLite checks these foreign keys.

### Container logs

Metrics show that something went wrong in a run, logs often say why. The SUE is torn down after every run, and its logs go with it. `logs` keeps the logs of chosen pods in the database:

```yaml
experiment:
  logs:
    - { namespace: system-under-evaluation, label_selector: app.kubernetes.io/name, label: opentelemetry-collector }
    - namespace: system-under-evaluation
      label_selector: app.kubernetes.io/name
      label: jaeger
      container: jaeger                     # optional, every container of the pod by default
      tail_lines: 50000                     # optional, 10000 by default, null for all that Kubernetes keeps
```

Every pod with the label counts, whatever created it, so a DaemonSet such as the collector works like a deployment. `oxn` reads the logs while the SUE still runs: in the storing phase of a completed run, and before a failed run is torn down, which is when they matter most. A container that restarted also gets the log of its previous run, which holds why it stopped. Each line starts with the time Kubernetes received it, so it lines up with the samples of the run.

Logs are for finding out what happened, not for the evaluation. A log that cannot be read or stored is skipped with a warning, and the run goes on.

### Reading results

`slof.load` reads one experiment of a database and gives everything it measured as pandas frames, for notebooks and scripts. It needs no cluster and does not import `oxn`.

```python
import slof

slof.experiments("oxn.sqlite")  # one row per experiment of the file
exp = slof.load("oxn.sqlite")  # the latest experiment, or slof.load("oxn.sqlite", 3)
exp.runs  # one row per evaluated run, with its window
exp.samples("energy")  # the samples of a response of the spec
exp.records("carbon_scaling")  # what a treatment recorded, one column per field
```

Every frame starts with the same **key columns**: `run`, `variant`, `repetition` and one column per factor of the [matrix](#matrix), such as `recommendation` and `scaling`. Frames can therefore be grouped by a factor, merged on `run` and plotted with any library. A time series also has `timestamp`, the unix time, and `t`, the seconds since the start of the run's [evaluation window](#the-evaluation-section), so the runs of an experiment line up.

| Method | One row per | Columns besides the keys |
|---|---|---|
| `runs` | Evaluated run | `number`, `start` and `end` of the window, `seconds`, `treatments` the window covers |
| `responses()` | Response | `response`, `type`, `runs` that have it, `rows` |
| `samples(response, window=False)` | Sample of a metric response | `t`, `timestamp`, `value`, `labels` (a dict). With `window`, only those inside the window |
| `spans(response)` | Span of a trace response | `t`, `trace_id`, `span_id`, `operation`, `service`, `start_us`, `duration_us` |
| `treatments()` | Treatment | `treatment`, `action`, `stage`, `params`, `started_at` and `ended_at` relative to the window |
| `records(treatment=None)` | Treatment record | `t`, `timestamp`, `treatment` and one column per field, such as `replicas` and `ready_at` |
| `carbon()` | Evaluation of `experiment.carbon` | `t`, `timestamp`, `trace_time`, `intensity`, `band`, the band in place, and `applied` |
| `intensity()` | Evaluation of `experiment.carbon` | `t`, `timestamp`, `intensity` in gCO₂eq/kWh, the one the run's carbon is weighed with |
| `replayed()` | Run with a [carbon curve](#carbon-curve-and-bands) | `curve`, the day or start of the window it replayed, and `follows`, whether its treatments followed the bands |
| `loadgen()` | Endpoint of the load | `method`, `name`, `requests`, `failures` and response times |

Runs that failed or have no load window are left out and listed in `exp.warnings`. `slof.logs` covers them as well: it gives the [container logs](#container-logs) of every run of an experiment, with the run's `variant` and `status`:

```python
logs = slof.logs("oxn.sqlite", 3)  # run, variant, status, namespace, pod, container, previous, captured_at, text
failed = logs[logs.status == "failed"]
lines = logs.assign(line=logs.text.str.splitlines()).explode("line")  # one row per line
```

The frames of `load` are read when first asked for and kept, so calling a method again is cheap. For queries of your own, the tables are SQLAlchemy models in `slof.models`:

```python
from sqlalchemy import select
from sqlalchemy.orm import Session

from slof import connect
from slof.models import Run, RunStatus

engine = connect("oxn.sqlite", read_only=True)
with Session(engine) as session:
    runs = session.scalars(select(Run).where(Run.experiment_id == 3, Run.status == RunStatus.COMPLETED)).all()
```

`connect` with `read_only=True` needs the file to exist and cannot change it. The relationships of the models load lazily, which suits a few runs. Plain SQL works too, with `json_extract` for the JSON columns. Run code that imports `slof` outside the folder that contains the SLOF repository: there, `slof` names the repository folder, not the package.

## Evaluation

The evaluation judges every run against the [SLOs](#slos) of the experiment and puts the attainment next to the costs of its `evaluation` section, such as energy and carbon. The SLOs as written are a starting point, not the truth: the trade-off shows which configurations keep them for how much, and the refined objectives propose tighter or looser ones to run the next experiment with.

The same `slof.load` gives the evaluation as frames, and `slof.plot` draws it:

```python
exp = slof.load("oxn.sqlite", 3)
exp.objectives  # every objective of the SLOs, with the column it gets
exp.sli("users-latency-p95")  # an SLI of every run over time: t, value
exp.attainment()  # every run against every objective: attained, target, met, budget_used
exp.costs()  # every run: one column per cost
exp.cost_series("energy")  # a cost over time, as a rate, such as watts
exp.summary()  # one row per run: the attainment of every objective and every cost
exp.summary(by="variant")  # one row per variant: lowest attainment, mean costs, on_front
exp.attainment_curve("users-latency-p95")  # attainment at every threshold of a thresholdMetric
exp.refine()  # the tightest objectives every variant met
exp.refined_slos("recommendation=rust,scaling=static")  # them as OpenSLO SLOs

slof.plot.timelines(exp)  # every SLI and cost over time, against the objectives
slof.plot.tradeoff(exp, x="carbon", y="users-latency")
slof.plot.attainment_curve(exp, "users-latency-p95")
slof.pareto(frame, maximize=[...], minimize=[...])  # the Pareto front of any frame
```

`slof.load(..., slos=[...])` judges the runs against other OpenSLO files than the stored ones, such as refined SLOs or SLIs that name the responses of runs recorded without SLOs. `config` replaces the `evaluation` section, `window` only its window.

`slof evaluate` writes the same as files:

```bash
slof experiments                                  # list experiments and runs
slof evaluate                                     # the latest experiment
slof evaluate --db results.sqlite --experiment 3 --require-met --out reports/sampling
```

| Option | Meaning |
|---|---|
| `--db FILE` | The database, as `--db` of `oxn`. Default `oxn.sqlite` in the working directory, where `oxn` writes it |
| `--experiment N` | The experiment, default the latest |
| `--slos FILE...` | OpenSLO files instead of those stored with the experiment. Their SLIs can name stored responses with `response`, so runs recorded without SLOs can be evaluated |
| `--config FILE` | A YAML file with an `evaluation` section, or a spec with one, instead of the stored spec's |
| `--window treatment\|load` | Overrides the window of the config |
| `--margin M` | Attainment a refined target leaves below the lowest attainment of the runs, default 0.001 |
| `--require-met` | Only variants that met every objective as written can be on the front |
| `--no-figures` | Write the report and the CSV files only |
| `--out FOLDER` | Default `reports/experiment-<id>` |

| File | Contents |
|---|---|
| `report.md` | The SLOs as written, attainment against costs per variant with the front, the figures, the refined objectives |
| `runs.csv`, `variants.csv` | `summary()` and `summary(by="variant")` |
| `attainment.csv`, `refined.csv` | `attainment()` and `refine()` |
| `timelines.png`, `tradeoff.png`, `curve-<objective>.png` | The figures of `slof.plot`, the curve for every objective of a `thresholdMetric` |
| `refined/<variant>/slos.yaml` | `refined_slos()` of every variant on the front |

### The evaluation section

```yaml
experiment:
  evaluation:
    window: treatment    # or load
    step: 30             # for the responses of the costs' queries, default 30
    left_window: 60s     # default 60s, so counters have a sample before the window
    right_window: 0s     # default 0s
    costs:
      - name: energy
        query: sum(kepler_pod_cpu_joules_total{zone=~"package|dram", pod_namespace="system-under-evaluation"})
        target: oxn
        aggregate: increase
        unit: J
      - name: carbon
        query: sum(kepler_pod_cpu_joules_total{zone=~"package|dram", pod_namespace="system-under-evaluation"})
        target: oxn
        aggregate: carbon
        unit: g
      - { name: cpu, response: cpu_utilization_sue_ratio, aggregate: mean }
```

- **`window`**: `treatment` evaluates every run from the start of its first to the end of its last load-stage treatment, so a static variant and a treated one cover the same part of the load. A run without a load treatment uses its load. `load` uses the load of every run.
- **`costs`**: lower is better for every cost. A cost carries its PromQL `query`, which `oxn` records during every run as the response `cost:<name>`, at the `step` and windows of the section. `target` names the Prometheus of `services`, and can be left out if the spec has only one. Costs with the same query and target share the response of the first of them, so energy and carbon above record Kepler once. Instead of `query`, a cost can name a metric `response` of the spec. `increase` is what a counter grew by in the window, summed over its series. A step in which a series dropped, because the pod that counted went away, gets the rate of the steps around it. `mean` is the mean of a gauge, summed over its series per sample. `carbon` is the increase of a joules counter times the intensity of the run's evaluations of [`experiment.carbon`](#carbon-curve-and-bands), in gCO₂eq. A run of a spec without a carbon section uses the `intensity` of the cost in gCO₂eq/kWh, or has no carbon. With `gauge: true`, `increase` and `carbon` take a gauge of a rate per second instead of a counter, such as watts, and integrate it over time: each step between two samples counts with the mean of the two.

Kepler splits only the active power of a node among its pods, by CPU time, so the energy of the SUE follows the work it does, and treatments that only change what it reserves cannot lower it. A gauge cost can charge the SUE a share of the node's idle power by its reservation, here its CPU limits against the node's allocatable CPU, at most all of it:

```yaml
      - name: carbon_reserved
        query: >-
          sum(rate(kepler_node_cpu_idle_joules_total{zone=~"package|dram"}[1m]))
          * clamp_max(sum(kube_pod_container_resource_limits{namespace="system-under-evaluation", resource="cpu"})
          / sum(kube_node_status_allocatable{resource="cpu"}), 1)
        target: oxn
        aggregate: carbon
        gauge: true
        unit: g
```

Without the section, runs are evaluated over the treatment window without costs. A response of the spec named like a derived one, `cost:<name>`, is an error. With `--time-factor`, the windows of the derived responses are sped up like those of the other responses. A spec whose SLIs and costs carry all its queries needs no `responses`.

### Attainment

Each objective is evaluated per run over its window, by the budgeting method of its SLO:

| SLI | `Occurrences` | `Timeslices` | `RatioTimeslices` |
|---|---|---|---|
| `ratioMetric` with `good` or `bad` | Good events over all events | Share of slices whose ratio reaches `timeSliceTarget` | Mean of the ratios of the slices |
| `ratioMetric` with `raw` | Mean of the success ratio | As above, with the mean per slice | As above |
| `thresholdMetric` | Share of samples that meet `op value` | As above, with the share per slice | As above |

With `counter: true`, the events are what the counters grew by, handled like `increase`. Without it, the queries return rates per second and the events are the rate times the step. Slices of `timeSliceWindow` start at the beginning of the window, and the last one may be shorter. `--time-factor` divides `timeSliceWindow` by the factor. An objective is met if the attainment reaches its `target`. The `timeWindow` of an SLO, such as 28 days, is not used: a run is far shorter.

### Trade-off

`summary(by="variant")` puts the variants side by side. Per objective it has the mean attainment of the variant's runs, `<objective>.min` and `<objective>.max`. Per cost it has the mean over the runs, `<cost>.min` and `<cost>.max`. `met` says whether every run met every objective as written. A run without data for an objective counts as attaining nothing, so its `.min` is empty.

`on_front` marks the **Pareto front**: the variants that no other variant beats on every objective and every cost at once, with a higher lowest attainment and lower mean costs. Variants that tie on all of them are all kept. The lowest attainment is used because an SLO has to hold in every run, not on average. With `require_met`, only variants that met every objective can be on the front. With many objectives and costs, most variants end up on the front, because each is best at something. `slof.pareto` computes the front of any columns of any frame, such as one objective against one cost.

### Weighing with another day

Carbon weighs a run's energy with the intensity of the curve it replayed. A run whose treatments only record the curve, or hold one band in mode `fixed`, does the same on any day, so its energy can be weighed with another day afterwards, without running it again. Only runs that follow the bands need a run per day.

```python
exp.curves  # ['2025-04-04', '2025-03-21']: the days the runs replayed
day = exp.with_curve("2025-03-21")  # the results of that day
day.summary(by="variant")
```

`with_curve(curve)` returns the results of one curve. Every run that did not follow the bands gets, at each of its evaluations, the intensity the curve has at the same `trace_time`, the seconds into the replayed window. Runs that followed the bands of another curve acted on that day, so they are left out, and a warning says how many. Runs that followed this curve keep their own. `with_curve(None)` goes back to each run's own curve. A curve is named by `intensity.start` of the spec, the date alone for a start at midnight, with placeholders of the matrix resolved from the run's factors, so a spec can give every carbon-following variant a day of its own:

```yaml
matrix:
  setup:
    static: { day: "2025-04-04T00:00:00Z" }
    carbon-2025-03-21: { day: "2025-03-21T00:00:00Z" }
experiment:
  carbon:
    intensity:
      start: ${{ setup.day }}
```

Whether a run followed the bands comes from the database and the spec: a band was applied in it, and its `carbon.mode` is `follow`.

### Figures

`slof.plot` draws with matplotlib and returns the figure, to show in a notebook or save with `savefig`. Functions that draw one panel take `ax`, to draw into a figure of your own.

- **`timelines(exp, rows=None, columns=None, hue=None)`**: every SLI and cost over the window of every run, with the objectives as dashed lines. A cost is drawn as a rate, such as watts for an energy in joules, and the intensity of `experiment.carbon` as its own row. Every run is a line.
- **`tradeoff(exp, x=None, y=None, hue=None, labels=None)`**: one panel per objective (`y`) and cost (`x`), by default all of them. A point is a variant at its mean cost and lowest attainment. The bars span the runs. Filled points are on the front of that panel, joined by a gray line. The dashed line is the target.
- **`attainment_curve(exp, objective, thresholds=None, hue=None, xmax=None)`**: for an objective of a `thresholdMetric`, the attainment of every run at every threshold. Where a variant's lowest line crosses the target is the tightest threshold it meets. The thresholds sit at quantiles of the measured values, and the axis ends at their 95th percentile or 1.5 times the threshold as written, so outliers do not hide the thresholds that matter.

Colors and columns follow the factors of the matrix. `hue` is what gets a color: `"variant"`, a factor or a list of factors. With up to eight variants, every variant gets its own color, and the tradeoff names every point. With more, the factor with the fewest levels gets the colors, and only the points on the front are named. `columns` of `timelines` splits the runs the same way: by variant up to six variants, else by the factor with the most levels, and `""` puts all runs into one column. Both also take a level per variant, `{variant: level}`, for groups the matrix does not name, such as the policy part of a level like `carbon_limits_2025-04-04`. `variants` makes `timelines` draw only those. Eight colors are the most that stay apart, also for color-blind readers. Levels past the eighth are gray.

`slof.plot.style_axes(ax)` and `slof.plot.reference_line(ax, value, text)` give figures of your own the same look and dashed objective lines.

What the figures show comes from `slof.views`, which `slof ui` draws as well: `colors(exp, hue)` and `variant_label`, `series(exp, row)` with a row of the timelines as a frame and its reference lines, and `tradeoff(exp, objective, cost)` with one row per variant, its front in that panel and the sweet spots. Use them for figures in another library with the same colors and fronts.

### Refined objectives

`refine()` gives, for every variant over all its runs, the tightest objective it met:

- **`ratioMetric`**: the `target` becomes the lowest attainment of the runs minus the margin, 0.001 by default, rounded down to steps of 0.0005 and below 1.
- **`thresholdMetric`**: the `target` stays, and the `value` becomes the tightest threshold at which every run still reaches it. It is rounded to two significant digits away from tight: up for `lt` and `lte`, down for `gt` and `gte`. For a `ratioMetric`, the threshold is part of the query, such as the `le` bucket of a histogram, so only its target can be refined.

`refined_slos(variant)` returns the SLOs with these objectives. They keep everything of the SLOs as written except the objectives, and carry annotations: `slof/experiment`, `slof/variant`, `slof/factor.<axis>`, `slof/runs`, `slof/margin`, `slof/attained.<objective>` (the lowest attainment), `slof/cost.<name>` (the mean over the runs) and `slof/time-factor` for a sped-up experiment. `slof.openslo.dump` writes them as YAML. They are candidates: run the next experiment with them, or judge an experiment against them with `slof.load(..., slos=[...])`.

`exp.warnings` and the report list a time factor other than 1, runs that were not evaluated, a single run per variant, which says nothing about the spread between runs, the curve of `with_curve`, and SLIs and costs a run has no samples for. It reads the SLIs and costs of every run to find those, as `summary` does, so the list is the same whatever was read before.

### Exploring results in the browser

`slof ui` serves a local web app on the results of a database, to explore an experiment instead of reading the report. It reads the same frames as `slof.load`, opens the file read-only and changes nothing. It needs Dash and Plotly, the `ui` extra:

```bash
pip install -e '.[ui]'                         # in the SLOF repository, the package is still called oxn
slof ui                                        # oxn.sqlite in the working directory, the latest experiment
slof ui --db results/sampling.sqlite --experiment 3 --port 8050
```

Then open `http://127.0.0.1:8050`. It serves on `127.0.0.1` by default, so only this machine reaches it. `--host 0.0.0.0` serves it to the network, without any login. The experiment can be switched in the page, and so can the curve its carbon is weighed with: each run's own, or one day for all, see [Weighing with another day](#weighing-with-another-day). Its tabs follow the loop of an experiment, compare runs, trade off, refine and rerun:

| Tab | Shows |
|---|---|
| Runs | The warnings of the experiment, the runs evaluated over its window, and every run with its status, failed ones with their phase and error |
| Timelines | The chosen variants side by side, one row per SLI, cost and the carbon intensity, every run a line over the minutes of its window. Dashed lines are the objectives. The band of the carbon curve in place shades the columns, darker for a higher band |
| Trade-off | The lowest attainment of an objective against the mean of a cost, one point per variant, optionally one panel per level of a factor. Compared to a variant, by default the first that ran, the x axis is the cost each variant saves against it in percent, further right is cheaper, and the hover gives the change in attainment in points. Bars span the cost of the variant's runs. Filled points are on the Pareto front of every objective and cost, the line joins the front of the pair shown, diamonds missed an objective. Stars mark the sweet spots: the knee of the front, the point that keeps the largest share of the front's attainment for the smallest share of its cost, and the cheapest variant that meets the target. Clicking a point shows its variant in the timelines |
| Refine | The refined objectives of the variants on the front, or of every variant, at a chosen margin, and a download of the refined SLOs of a variant, the file `slof evaluate` writes, to run the next experiment with |
| Logs | The [container logs](#container-logs) of every run, failed ones included, filtered by a regular expression |

The colors, rows and fronts come from `slof.views`, as those of `slof.plot` do, so a variant looks the same as in the report. An experiment is loaded when first opened and kept while the server runs, so a database that oxn is still writing to shows new runs only after a restart of `slof ui`.
