# 54. Tests of slof

**Compared to GOXN:** the unit tests of the `slof` package are in `slof/tests/` and do not import `oxn`. GOXN had no `slof` package, and its tests were all in `oxn/tests/`.

## Summary

The tests of `slof` were in `oxn/tests/unit/`, next to those of the engine. `slof` must not import `oxn`, but only `slof ui` was checked for it, and its tests took their fixtures from `oxn.tests.unit`.

| | GOXN | After this change |
|---|---|---|
| Tests of `slof` | None | `slof/tests/`: `test_openslo.py`, `test_slo_evaluation.py` and `test_slof_ui.py` |
| Checked to import without `oxn` | None | `slof.cli`, `slof.plot`, `slof.ui.app` and every test module in `slof/tests/` |
| Running all unit tests | `make coverage` | `python -m pytest oxn/tests/unit slof/tests`. `make coverage` runs both folders |

## The folder

**Now documented in:** [Architecture: Packages](../architecture.md#packages), [Getting started: Run the tests](../getting-started.md#run-the-tests)

`slof/tests/` mirrors `oxn/tests/`, so the tests of each package live in it and `ty` checks them with it. `test_slof_ui.py` takes its fixtures from `slof.tests.test_slo_evaluation`. A test imports `slof.cli`, `slof.plot`, `slof.ui.app` and every test module in a fresh interpreter and fails if `oxn` or gevent is loaded.

`test_database.py` stays in `oxn/tests/unit/`. It tests how `oxn.storage` writes the results database, and reads it back with `slof`.

**Why.** The rule that `slof` does not import `oxn` lets evaluation code run without the engine. A test of `slof` that imports `oxn` hides a break of that rule, and the check now covers the tests as well.

**What this breaks.** Run `python -m pytest oxn/tests/unit slof/tests` instead of `python -m pytest oxn/tests/unit` to run every unit test.

## Known limitations

- The tests of `oxn` still import `slof` where `oxn` writes its models, as the engine does.
