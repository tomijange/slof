# Experiments

An experiment is a YAML file that defines what to measure (responses), what to change (treatments) and how much load to apply. Specs live in `experiments/`. [Experiment design](experiment-design.md) explains what the shipped specs measure and which ones to compare.

## Running an experiment

```bash
mkdir -p reports
oxn experiments/test.yml --report reports/
```

| Option | Purpose |
|---|---|
| `--report DIR` | Directory for `report_<timestamp>.yaml`. It must exist. The engine needs this option even though `--help` lists it as optional. |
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

`--time-factor N` is meant for development only. It tries a spec in a fraction of its time, to check a new spec, treatment or cluster. After the spec is parsed, `oxn` divides every time on the timeline of a run by N: `loadgen.run_time`, `wait` and `duration` of treatments, `left_window` and `right_window` of responses, and the times treatments plan their steps by, such as `replay_over`, `evaluate_every` and `min_hold` of [`carbon_autoscale`](#carbon-aware-scaling). A run of 1 h with `--time-factor 10` takes 6 min of load. The times of the SUE stay, such as `delay_time` or a metrics export interval, and so do the `step` of responses, deployment timeouts and `--timeout`. The SUE itself does not run faster: rollouts and restarts take as long as before, so they fill a larger share of a short run. So the results of a sped-up run are not comparable to those of a full run. Use it to find errors, never for results you evaluate. The factor is recorded in the report and the store, see [Results](#results).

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
Live dashboard of run 3f9a1c2e: kubectl port-forward -n oxn-external-monitoring svc/kube-prometheus-grafana 3000:80, then open http://localhost:3000/d/oxn-run-3f9a1c2e...
```

| Part | Content |
|---|---|
| Run panel | Spec, run, variant, start and the treatments with their start and end |
| One panel per metric response | Its `metric_name` and `labels`, on the Prometheus of its `target`, at its `step` |
| Treatment markers | A band per treatment from its start to its end, which grows while it runs |
| Title and tags | `<spec> · <variant> · <run>`, tagged `oxn`, the spec name and every `axis=level`, so Grafana's search filters by variant |

The dashboard starts at the longest `left_window` before the load. While the run lasts, it refreshes every 10 s and ends at now, and once the load ended, at the end of the longest `right_window`. When the responses are observed, it is pinned to that window, the one `oxn` stores, and stops refreshing. A failed or interrupted run is pinned when it is torn down. Trace responses are listed in the Run panel, not plotted.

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
- **`responses`** are the values to record. `left_window` and `right_window` set how far the observation extends before and after a treatment.
- **`treatments`** run in the listed order. Each one has a name, an `action`, `params` and when it runs, see [Treatments](#treatments).
- **`loadgen`** configures [Locust](tools/locust.md). With `target` set, `oxn` runs Locust inside the cluster, in `locustio/locust:2.37.9` or the image in `image`, see [Own image](tools/locust.md#own-image).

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

Setup treatments are applied in the order of the spec. The orchestrator then checks that the SUE is ready, so their restarts are over before the load starts. Use this stage for what the whole run should see, such as a sampling rate or a scrape interval.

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

When the last load treatment is done, `oxn` cleans every treatment still in place, the last one injected first: here `more_cpu`, then `scale_to_2`, then `sampling`. Two treatments that change the same deployment therefore restore it step by step to its state before the first one. The response windows end `right_window` after this cleanup.

`wait` and `duration` count from when `inject` returns. `scale_deployment`, `deployment_image`, `deployment_resources`, `kubernetes_otel_metrics_interval` and `security_context_kubernetes` return when the rollout is done: every replica runs the new state and is available. They fail after 300 seconds and add a message to the run. `kubernetes_kill` picks the pods it kills when it is injected, from the ones running then, so it sees the replicas of an earlier scale step.

Each treatment gets a column in the response data that marks the time from its injection until it is cleaned, see [Experiment design](experiment-design.md#windows-and-labels).

### Built-in treatments

The first five are used by the shipped specs.

The package says what a treatment changes. The shipped specs run the `telemetry` treatments in the setup stage and `empty` and `delay` in the load stage.

| Action | Package | Effect |
|---|---|---|
| `empty` | `empty.py` | Changes nothing. With a `duration`, it marks that time in the data, as a baseline |
| `kube_probl` | `telemetry/` | Sets the collector's probabilistic sampling rate and restarts the collector. Clean keeps the rate |
| `kubernetes_otel_metrics_interval` | `telemetry/` | Sets `OTEL_METRIC_EXPORT_INTERVAL` of a deployment. Clean keeps the interval |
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
| `carbon_autoscale` | `workload/` | Changes the replicas, requests and limits of several deployments along a carbon intensity curve, by the bands of a policy, and changes them back. Load stage only, see [Carbon-aware scaling](#carbon-aware-scaling) |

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
| `targets`, `intensity`, `replay_over`, `evaluate_every`, `min_hold`, `policy` | `carbon_autoscale` | See [Carbon-aware scaling](#carbon-aware-scaling). It takes `namespace` and `label_selector`, and the `label` of each target | |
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

### Carbon-aware scaling

`carbon_autoscale` emulates an autoscaler that follows the carbon intensity of the grid. It replays a fixed intensity curve and sets the replicas, requests and limits of the services of an application by the bands of a policy. A band applies to every target at once, as an autoscaler of the whole application would, and a target can override what a band sets for it. It is open loop: it decides from the curve, the policy and the time since its injection, never from what the SUE does. So every run of a spec scales at the same times to the same states, and differences between runs come from the SUE, not from the scaler. Carbon-aware scalers in practice are closed loop and read a live intensity API, so they cannot be repeated.

The example replays one day of hourly intensities over 24 minutes and scales three services, of which the frontend proxy keeps at least 2 replicas. Its CSV file stands for an export of your own, `oxn` ships no intensity data:

```yaml
treatments:
  - carbon_scaling:
      action: carbon_autoscale
      duration: 24m
      params:
        namespace: system-under-evaluation
        label_selector: app.kubernetes.io/name
        targets:
          - { label: frontend }
          - { label: recommendation }
          - { label: frontend-proxy, overrides: [{}, {}, { replicas: 2 }] }
        intensity:
          file: ../data/carbon/DE-2025-hourly.csv
          value_column: "Carbon intensity gCO₂eq/kWh (Life cycle)"
          start: "2025-04-04T00:00:00Z"
          length: 24h
        replay_over: 24m
        evaluate_every: 1m
        min_hold: 2m
        policy:
          - { below: 150, replicas: 3, limits: { cpu: "1" } }
          - { below: 300, replicas: 2, limits: { cpu: 500m } }
          - { replicas: 1, limits: { cpu: 250m } }
```

| Parameter | Format | Default |
|---|---|---|
| `namespace`, `label_selector` | Where the targets are and the label key that selects them | |
| `targets` | The deployments to scale, at least one, each with the value of the label as `label` | |
| `targets[].namespace`, `targets[].label_selector` | For a target elsewhere | Those of the treatment |
| `targets[].container` | The container whose resources change | The first container of the pod template |
| `targets[].overrides` | One entry per band, in its order, with the `replicas`, `requests` and `limits` this target runs with instead. `{}` keeps the band. Resources merge per name, so `{ limits: { memory: 1Gi } }` keeps the band's CPU limit | None |
| `intensity.points` | `[time, gCO2/kWh]` pairs, ordered by time, at least two. Times are offsets like `6h`, or dates and times like `2024-06-12T00:00:00Z` | |
| `intensity.file` | Instead of `points`: a CSV file with a header row and one row per time, relative to the spec, for example an Electricity Maps export. Times without time zone are read as UTC. Name the column exactly as in the header, Electricity Maps writes `gCO₂eq` with a subscript | |
| `intensity.time_column`, `intensity.value_column` | Columns of the file | The first and the second column |
| `intensity.start` | Where the replayed window starts, of the same kind as the times | The first time |
| `intensity.length` | How much of the trace the window covers, as a time string | Until the last time |
| `intensity.interpolation` | `step`: each value holds until the next time, as for hourly averages. `linear`: values in between are interpolated | `step` |
| `replay_over` | The real time the window is replayed over. 24 h of trace over `24m` runs 60 times faster | |
| `evaluate_every` | The real time between two evaluations of the policy, the first one at the injection | |
| `min_hold` | The real time a band stays in place at least before the next change | None |
| `policy` | Bands ordered by `below`, each with `replicas`, `requests` and `limits`. The first band whose `below` is above the intensity applies to every target, the last band has no `below`. A band leaves out what the targets keep from before the treatment | |

`oxn` reads the curve while it parses the spec, so a missing file, a wrong column, times out of order or a window outside the trace stop the run before the deploy. It then plans every evaluation: at each `evaluate_every`, it maps the real time to the trace time, looks up the intensity and picks the band. `oxn` also rejects a target listed twice, overrides that are not one per band, and a band or override that gives a target a request above its limit. A band change becomes a step of the treatment. The runner applies each step at its offset after the injection. A step changes the targets in up to three waves: the ones that scale down, then the ones whose resources change, then the ones that scale up, so fewer pods restart with new resources. Each wave changes all its targets first and then waits for their rollouts, so a step takes as long as its slowest rollouts, not their sum. A failing target adds a message to the run and does not stop the others. A slow rollout shortens the time until the next step, it does not shift the later steps.

The treatment runs in the load stage only. Set `duration` to `replay_over` to give every target its replicas and resources from before when the replay ends. If `inject` cannot read the state of every target, the treatment changes nothing. Without `duration`, the last band stays until the load ends. A `duration` shorter than the last step stops the run before the deploy.

The treatment writes one row per evaluation and target to the store, under `treatment_<name>`, see [Results](#results): the planned `timestamp`, the `target` label, `trace_time` in seconds into the window, `intensity`, the `wanted_band` of the policy and the `band` in place after `min_hold`, whether it `change`d, the `replicas`, `cpu_request`, `cpu_limit`, `memory_request` and `memory_limit` the target runs with in the band, and for a change `applied_at`, when the step started, and `ready_at`, when the target was in place. To estimate emissions, multiply the energy responses of [Kepler](tools/kepler.md) by the `intensity` at their time. With a replay faster than real time, these are relative numbers to compare policies, not the emissions of a real day.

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
        deployment = self.kubernetes.get_workload_deployment(self.params.workload)
        ...
```

### Steps and records of own treatments

A treatment can change the SUE more than once. `steps()` returns `TreatmentStep`s from `oxn/models/treatment.py`, each with an `offset` in seconds after the injection and a `target`. The runner calls `apply_step(step)` at each offset in the load stage, and `oxn` rejects such a treatment in the setup stage or with a `duration` shorter than its last step before the deploy. `steps()` should depend on the params alone, so that every run of a spec applies the same steps. `records()` returns a dataframe with a `timestamp` column in seconds, which the engine writes to the store under `treatment_<name>`.

If the params of a treatment hold times on the timeline of the run, such as the times its steps are planned by, override `sped_up(factor)` in its params model and return a copy with those times divided by `factor`, with `scale_time_string` from `oxn/common/utils.py`. `--time-factor` calls it. By default params stay as they are, which is right for times of the SUE such as a delay.

## Results

- **Report:** `reports/report_<timestamp>.yaml` holds, for each run, how every treatment and response interact, including the statistical test results, along with the load generation statistics. For a variant of a matrix, the run also lists its `variant` id and its `factors`, the level of every axis, for example `{sampling: 10.0, storage: elasticsearch}`. With `--time-factor`, the report has `time_factor` at the top. `oxn` writes the report after every run, so an interrupted series keeps the finished runs.
- **Response data:** `store.h5` in the working directory holds the recorded data as dataframes, under `<experiment key>/<run id>/<response>`. The experiment key is the spec path as given to `oxn`, followed by the variant id in brackets for a spec with a matrix: `experiments/x.yml[sampling=10.0,storage=memory]`. Each dataframe carries the spec, variant, factors, run id and `time_factor` in `store.get_storer(key).attrs.metadata`, so the evaluation can group runs by factor instead of by file name. Treatments that record what they did, such as `carbon_autoscale`, are stored next to the responses under `<experiment key>/<run id>/treatment_<name>`.
- **Experiment hash:** the first eight hex digits of the SHA-256 of the experiment key. All runs of one spec, or of one variant, share it.

Both are ignored by git.
