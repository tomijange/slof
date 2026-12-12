# Locust

Locust generates load on the SUE during an experiment.

| | Managed by `oxn` | Helm (manual alternative) |
|---|---|---|
| Source | Templates in `oxn/loadgen/kubernetes/` | `deliveryhero/locust` 0.31.6 |
| Locust version | `locustio/locust:2.37.9`, the version `requirements-dev.txt` pins, or the image in `loadgen.image` | 2.15.1, the chart's default |
| Lifetime | Created and removed in each run | Until you uninstall it |
| Namespace | `oxn-loadgen`, or `loadgen.namespace` of the spec, created if missing | `system-under-evaluation` |

## Managed by oxn

You do not install Locust for an experiment. Locust always runs in the cluster, against the service in `loadgen.target`, which every spec sets. `oxn` itself does not import Locust. `oxn` creates a ConfigMap, a `locust-master` deployment, two `locust-worker` replicas and a `locust-master` service when load generation starts. It removes them when load generation stops.

```yaml
loadgen:
  run_time: 70m
  max_users: 500
  spawn_rate: 50
  locust_files: [
    { path: ../locust/locust_basic_interaction.py },
    { path: ../locust/locust_otel_demo.py },
  ]
  data_files: [../locust/people.json]
  target:
    name: frontend-proxy
    namespace: system-under-evaluation
    port: 8080
```

`oxn` ships every file in `locust_files` and `data_files` to the cluster in one ConfigMap, mounted into `/home/locust`, and starts master and workers with all locust files. Locust splits the users evenly between their user classes unless a class sets `weight`, and stops if two classes share a name, so the classes are `BasicInteractionUser` and `OtelDemoUser`. A locust file finds its data files next to itself, as `locust_otel_demo.py` does with `people.json`. The paths are relative to the folder of the spec file, and two shipped files cannot have the same name. `oxn` compiles every locust file locally to check its syntax, but does not import it, as it may need packages that only the image has.

`oxn` also ships `oxn/loadgen/kubernetes/oxn_metrics.py`, which adds `/metrics` to the master's web UI, and a ServiceMonitor with the labels the Prometheus of target `oxn` selects by, read from its Prometheus resource. Prometheus then scrapes what the users saw every 15 s:

| Metric | Content |
|---|---|
| `locust_requests_total`, `locust_request_failures_total` | Requests and failures per request `name` and `method`, cumulative. Connection errors and status codes from 400 on are failures |
| `locust_request_duration_seconds` | Histogram per `name` and `method`, with the bucket edges of the frontend's `http_server_request_duration_seconds` |
| `locust_users` | Running users |

Query them with `job="locust-master"`. The counters start at zero in every run. After an error or ctrl-c, `oxn` removes the Locust pods, as they run outside the SUE's namespace and would otherwise outlive the run.

## Own image

`loadgen.image` replaces `locustio/locust:2.37.9` for master and workers, for locust files that need more than Locust, such as browser users with locust-plugins and Playwright. The image needs a tag other than `latest` and has to start `locust` as its entrypoint, like `locustio/locust`. An [`image` step](../deployments.md#images) builds it on every deploy:

```yaml
deployment:
  steps:
    - image:
        name: slof.local/locust-browser:0.1.0
        context: images/locust-browser
        delivery: import
loadgen:
  image: slof.local/locust-browser:0.1.0
```

Build it `FROM locustio/locust:2.37.9`, so `oxn_metrics.py` and the HTTP users run on the Locust version `oxn` pins. If the pods cannot start, for example because a package is missing, `oxn` does not notice and the run goes on without load. Check the pods with `kubectl get pods -n oxn-loadgen` when you change the image.

A browser task that locust-plugins reports through `event()` shows up in the `locust_*` metrics with the `method` the task passes as `request_type`. Leave it out of responses about single requests with a matcher such as `method!="BROWSER"`.

## Deploy with Helm

Use this to put load on the SUE by hand, for example while checking a dashboard. `oxn` does not use this chart and no reported experiment used it. The chart was checked with `helm template`, but it has not yet been run on a cluster.

The release name `manual-load` keeps these resources from clashing with the `locust-master` deployment that `oxn` creates. Remove the release before running an experiment, so that it does not add load.

```bash
kubectl create configmap slof-locustfile \
    --namespace system-under-evaluation \
    --from-file=main.py=locust/locust_basic_interaction.py

helm repo add deliveryhero https://charts.deliveryhero.io/
helm repo update

helm upgrade --install manual-load deliveryhero/locust \
    --namespace system-under-evaluation \
    --version 0.31.6 \
    --set loadtest.name=slof \
    --set loadtest.locust_locustfile_configmap=slof-locustfile \
    --set loadtest.locust_host=http://frontend-proxy:8080
```

## Check it

```bash
kubectl port-forward -n system-under-evaluation svc/manual-load-locust 8089:8089
```

Then start the test from the web interface at <http://localhost:8089>.

During an experiment, the `oxn` deployment can be checked with:

```bash
kubectl get pods -n system-under-evaluation -l role=locust-master
kubectl get pods -n system-under-evaluation -l role=locust-worker
```

## Remove it

```bash
helm uninstall manual-load --namespace system-under-evaluation
kubectl delete configmap slof-locustfile --namespace system-under-evaluation
```
