# 39. Setup treatments outlast the load

**Compared to GOXN:** the treatments that define a variant before the load, such as a different image, stay in place until Locust has stopped. GOXN had no setup stage. Its compile-time treatments were reverted together with the runtime ones, while the load still ran.

## Summary

[Change 31](31-treatment-stages.md) gave treatments a stage. When the last load treatment ended, the runner cleaned every treatment still in place, setup treatments included, and the response windows went on for `right_window` under load. A setup treatment that replaces pods, such as `deployment_image`, so rolled back while Locust still sent requests. In a run with the Rust recommendation service, 92 requests failed in the last 30 seconds of the load while the pod with the Python image started, failures that belong to neither variant.

| | GOXN | After this change |
|---|---|---|
| Load treatments still in place | Reverted after the runtime treatments, under load | Cleaned when the last load treatment is done, under load, as before |
| Setup treatments | Compile-time treatments were reverted with the others, under load | Cleaned after Locust stopped, the last one injected first |

## Cleaning by stage

**Now documented in:** [Architecture](../architecture.md), [Experiments: When treatments run](../experiments.md#when-treatments-run), [Experiment design](../experiment-design.md)

`ExperimentRunner.clean_treatments(stage=None)` cleans the treatments still in place, the last one injected first, and with a stage only those of that stage. The engine calls it with `load` when the load treatments are done, and with `setup` after it stopped Locust. If a run fails before the load, the engine still cleans everything at once, as before.

**Why.** A setup treatment is the configuration a variant is measured with, not a change during the load. Reverting it while the load runs measures a rollout of the other variant at the end of every run. A load treatment is still cleaned under load, because how the SUE recovers from it is part of what the right window shows.

**What this breaks.** Treatment end times of setup treatments are now after the load ends. Responses no longer see the SUE return to its state before a setup treatment.

## Tests

`test_runner.py` checks that cleaning the load stage leaves the setup treatments in place and cleaning the setup stage afterwards removes them.

## Known limitations

| Limitation | Status |
|---|---|
| The SUE is torn down after every run anyway, unless `--keep-sue` is set, so cleaning the setup treatments only matters for a SUE that stays. | By design, a treatment cleans up what it changed |
