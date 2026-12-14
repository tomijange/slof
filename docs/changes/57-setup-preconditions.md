# 57. Preconditions of setup treatments

**Compared to GOXN:** the engine checks the preconditions of a setup treatment before it applies it, and those of a load treatment after the setup treatments, before the load. GOXN checked every treatment after its compile-time treatments were applied.

## Summary

The engine checked the preconditions of every treatment after the setup treatments were applied. A setup treatment whose own change fails its preconditions could never run. `carbon_autoscale` in mode `hpa` checks that no target has an autoscaler yet, then creates one per target. With `stage: setup`, it found its own autoscalers and the run failed before the load.

| | GOXN | After this change |
|---|---|---|
| Preconditions of setup treatments | Checked after they were applied | Checked before they are applied |
| Preconditions of load treatments | Checked after the setup treatments and the readiness check | The same |
| Where | A loop in the engine | `ExperimentRunner.check_preconditions(stage)`, called by the engine |

## Order of the checks

**Now documented in:** [Architecture: One experiment run](../architecture.md#one-experiment-run), [Experiments: When treatments run](../experiments.md#when-treatments-run)

A run now goes: deploy, preconditions of the setup treatments, setup treatments, readiness check, preconditions of the load treatments, load. `check_preconditions` raises the same `OxnException` with the messages of the treatment as the loop in the engine did.

**Why.** Preconditions check the SUE a treatment is about to change. A setup treatment changes it before the load treatments are checked, so the load treatments see the SUE they run on. Its own check has to come before its own change.

**What this breaks.** A setup treatment that relied on an earlier setup treatment in its preconditions now sees the SUE before that one. None of the built-in treatments does.

## Tests

`test_runner.py` checks that `check_preconditions` only checks the treatments of the stage it is given and raises with their messages. `test_deployment.py` checks that the engine checks the setup stage before `apply_setup_treatments` and the load stage after it.

## Known limitations

| Limitation | Status |
|---|---|
| The setup treatments are checked right after the deploy, before the readiness check, as they are applied. A precondition that needs running pods, such as the collector pods of `collector_config`, can find none yet. The treatment's inject would find none either. | Open |
