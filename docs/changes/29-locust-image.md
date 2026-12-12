# 29. Locust image of the spec

**Compared to GOXN:** a spec can name the image of the in-cluster Locust with `loadgen.image`, for example one with Playwright and a browser, and build it with an `image` step. `oxn` no longer imports the locust files of an in-cluster run, it only compiles them.

## Summary

[Change 25](25-in-cluster-locust.md) pins the in-cluster Locust to `locustio/locust:2.37.9`. That image only has Locust and its dependencies, so a locust file cannot use locust-plugins, Playwright or a browser, as the load generator of the OpenTelemetry Demo does for its browser users. `oxn` also imported every locust file in its own process, so a locust file could only import packages that `oxn` has too.

| | GOXN | After this change |
|---|---|---|
| Image of master and workers | `locustio/locust`, untagged | `loadgen.image`, by default `locustio/locust:2.37.9` |
| Locust files in the `oxn` process, with `target` | Imported, their user classes logged | Compiled, not run |
| Locust files in the `oxn` process, without `target` | Imported and run | Unchanged |

```{note}
[Change 35](35-in-cluster-locust-only.md) removes Locust in the `oxn` process. Every spec needs `target`.
```

## The image field

**Now documented in:** [Locust](../tools/locust.md#own-image), [Experiments](../experiments.md#spec-structure)

`Loadgen.image` in `oxn/models/experiment_spec.py` names the image of master and workers. Like an `image` step, it needs a tag other than `latest`, so the spec fails before anything is deployed otherwise. Without it, the templates use `LOCUST_IMAGE` as before. The image has to start `locust` as its entrypoint, as `locustio/locust` does, because the templates only pass arguments. The pods start Locust with absolute paths under `/home/locust`, so the working directory of the image does not matter.

An `image` step in the `deployment` section builds such an image and imports it into the nodes, as for any other image of the run:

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

**Why.** The demo's load generator runs headless Chromium next to its HTTP users, so the frontend also serves page loads, static files and the browser's telemetry. That needs Playwright and a browser in the image of the pods.

## Locust files are compiled, not imported

**Now documented in:** [Locust](../tools/locust.md#managed-by-oxn)

With `loadgen.target` set, `LocustKubernetesLoadgenerator` compiles each locust file with `compile()` instead of importing it. A syntax error or a missing file still stops the run before anything is deployed, with a `LocustException`. Without a target, Locust runs in the `oxn` process, which imports the files and runs their user classes as before.

**Why.** The pods run the locust files in the image of the spec. Importing them in `oxn` fails for packages that only that image has, and runs module-level code, such as opening a data file, in a working directory where the file is not.

**What this breaks.** A locust file that imports a missing package, or fails when it is loaded, is no longer caught before the deploy. Locust in the pods stops with the error instead.

## Tests

`oxn/tests/unit/test_experiment_specification.py` checks that master and workers use the image of the spec, that the spec rejects an image without a tag or with `latest`, that an in-cluster run neither imports nor runs a locust file, and that it rejects one with a syntax error. `schema.json` has the new field. `python -m pytest oxn/tests/unit` reports 285 passing tests.

## Known limitations

| Limitation | Status |
|---|---|
| `oxn` does not notice when the Locust pods fail to start, for example because the image lacks a package. The run goes on without load. | Open |
| Master and workers have no resource requests or limits, and there are always two workers. Browser users need far more CPU and memory than HTTP users, on the same nodes as the SUE. | Open |
| The Locust version of an image of the spec is not checked against the one `oxn` pins. | Open |
