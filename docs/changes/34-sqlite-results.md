# 34. Results in SQLite

**Compared to GOXN:** `oxn` only measures. It stores every run in a SQLite file with fixed tables and numbers experiments and runs. The tables are SQLAlchemy models in a new `slof` package, which evaluation code can import without `oxn`. GOXN writes responses to `store.h5` under a key built from the spec path and a random run id, and writes a YAML report with a t-test per treatment and response. The report, the labels in the response data and the `oxn/reporting/` package are gone.

## Summary

GOXN mixed measuring and evaluating. After each run it added a `NoTreatment` column per treatment to every response, ran a Welch t-test on it and wrote the result to `reports/report_<timestamp>.yaml`. The data itself went to `store.h5`, under `<experiment key>/<run id>/<response>`, with a pickled trie to find keys by prefix. A run had four identifiers: a random uuid shortened to 8 hex digits, the experiment key (the spec path as typed, plus the variant), the SHA-256 of that key, and the variant id. Nothing grouped the runs of one call of `oxn`, except the file name of the report.

Now `oxn` writes what a run measured to SQLite and leaves evaluation to a separate package. Experiments and runs have integer ids that SQLite assigns. The tables are SQLAlchemy models in `slof/models.py`, so `oxn` writes and the evaluation reads the same classes.

| | GOXN | After this change |
|---|---|---|
| Where results go | `store.h5` and `trie.pickle` in the working directory, `report_<timestamp>.yaml` in `--report` | One SQLite file, `oxn.sqlite` or `--db FILE` |
| Layout | One dataframe per response and run, with columns that depend on the Prometheus labels | Fixed tables: `experiment`, `run`, `treatment`, `treatment_record`, `response`, `metric_sample`, `span`, `loadgen_stat` |
| Identifiers | Random run id, experiment key, experiment hash | `experiment.id` for one call of `oxn`, `run.id` for one run, plus the `variant` of the run |
| One call of `oxn` | Not recorded | A row in `experiment` with the spec text, `--times`, `--only` and `time_factor` |
| Failed runs | Not recorded | A row in `run` with `status`, `phase` and `error` |
| Treatments | A label column in every response | A row per treatment with action, stage, params, start and end |
| Evaluation | Welch t-test per treatment and response in the report | Not part of `oxn`. It reads the database through the models of the `slof` package |
| Dependencies | `scipy`, `tables` | `SQLAlchemy` 2.0 instead |

## The database

**Now documented in:** [Experiments: results](../experiments.md#results), [Architecture](../architecture.md#one-experiment-run)

`Database` in `oxn/storage/database.py` opens the file with `slof.connect`, which creates the tables that are missing, and appends to them. Every write is its own transaction. `Engine.run` opens the file given with `--db`, default `oxn.sqlite`, and records the call in `experiment`. Before each run it adds a row to `run` with the status `running`, its place in the schedule, its round, its variant and its factors. In the new `storing` phase, which replaces `reporting`, `Engine._store` writes the load times and request statistics of Locust, the treatments, the records of treatments and every captured response. The run then ends as `completed`, `failed` with its phase and error, or `interrupted` after ctrl-c.

Metric responses become one row per value in `metric_sample`, with the Prometheus labels as JSON. Trace responses become one row per span in `span`. Records of treatments keep their `timestamp` as a column and store the other columns as JSON. Samples, spans and Locust statistics are inserted with one `insert(Model)` statement per response, about 3 s for 200 000 samples. `LocustKubernetesLoadgenerator.request_stats` returns the statistics of the local and the in-cluster Locust in one shape.

The duplicate column named after the response, which only the t-test used, is gone from the dataframes of metric responses.

**Why.** Evaluation changes more often than measuring, and is easier to change and rerun on stored data than inside a run of an hour. Fixed tables can be queried across runs and experiments with plain SQL, without knowing the labels of each metric. SQLite needs no server, and a file can be copied or merged.

## The slof package

**Now documented in:** [Experiments: reading results](../experiments.md#reading-results), [Architecture: packages](../architecture.md#packages)

`slof/` is a second package next to `oxn/`, installed by the same `setup.cfg`:

| Module | Contents |
|---|---|
| `slof/models.py` | One model per table: `Experiment`, `Run`, `Treatment`, `TreatmentRecord`, `Response`, `MetricSample`, `Span`, `LoadgenStat`. `RunStatus` and `ResponseType` are enums stored as their values. Relationships such as `Experiment.runs`, `Run.responses`, `Response.samples` and `Treatment.records` |
| `slof/database.py` | `connect(path, read_only=False)`, which turns on foreign keys, writes JSON without NaN and numpy types, and creates missing tables unless `read_only` |

[Change 36](36-slo-evaluation.md) adds `slof/openslo.py`, `slof/evaluation/`, the `slof` command and the table `slo_document`.

The columns that name a response or treatment are `response_name` and `treatment_name`, so the relationships can be called `response` and `treatment`. Every table has a primary key, as the ORM needs: `treatment` and `response` by run and name, the others an `id`.

**Why.** The evaluation should work with the same classes `oxn` writes, instead of repeating table and column names. Importing anything from `oxn` loads the engine, the treatments and the Kubernetes client, which a notebook does not need. Before [change 35](35-in-cluster-locust-only.md), it also patched the standard library with gevent. A package that does not import `oxn` avoids that. SQLAlchemy is typed, so `ty` checks the models, and `pandas.read_sql` takes its queries.

## Identifiers

**Now documented in:** [Experiments: results](../experiments.md#results)

`ExperimentRunner` loses `id`, `short_id`, `hash`, `short_hash` and `experiment_key`, and gets `experiment_id` and `run_id`, which the engine sets. `Variant.key` is gone. Responses and treatments lose their random `id` and `short_id`, which nothing read. The log names a run as `run 12 (2 of 6, variant a=2)`.

**Why.** The ids that matter are the ones a query joins on. The experiment key depended on the spec path as typed, so the same spec started from another folder got another key and hash. The random run id was unique, but did not say which call of `oxn` a run belonged to. The `experiment` row keeps the spec text, so the evaluation can compare specs by content.

## Labels and report

**Now documented in:** [Experiment design](../experiment-design.md#windows-and-treatment-times)

`ResponseVariable.label` and `ExperimentRunner._label` are removed, and so are `oxn/reporting/report.py`, `oxn/reporting/store.py` and `--report`. The start and end of every treatment are in the `treatment` table. An evaluation that wants the old labels compares the `timestamp` of a sample, or the `start_us` of a span, with them.

## Live dashboard

**Now documented in:** [Experiments: live dashboard](../experiments.md#live-dashboard)

The title and Run panel name the run as `experiment 3 run 12`. The uid and ConfigMap of a dashboard use a random key of 8 hex digits, because the ids of a run are only unique within one database file, and several files can write to the same Grafana.

## Tests

`oxn/tests/unit/test_database.py` writes to a SQLite file and reads it back through the models. It covers ids, runs in the order of the schedule, the status of runs and how it is stored, metric samples with labels and values that are not numbers, reading samples with pandas, spans, treatments and their records with numpy values and NaN, Locust statistics, reopening a file, both kinds of foreign keys, a read-only connection, and that `slof` imports neither `oxn` nor gevent. `test_matrix.py` checks the run numbers and rounds, and the status of failed and interrupted runs. `test_deployment.py` checks what the engine stores. `test_store.py` and the tests of the hash, the report and the labels are removed.

## Known limitations

| Limitation | Status |
|---|---|
| There is no evaluation package yet. The notebooks in `evaluation/` read `store.h5`. | Resolved by [change 36](36-slo-evaluation.md): `slof evaluate`. The notebooks still read `store.h5` |
| Runs in different database files can have the same ids. Merging files needs new ids. | By design |
| A run whose process is killed stays `running`. | Open |
| Treatments are only stored when a run reaches the `storing` phase, so a failed run has no rows in `treatment`. | Open |
| The `experiment` row keeps the spec, but not the treatments of `--extend` or the files the spec refers to. | Partly resolved by [change 36](36-slo-evaluation.md#the-slos-section): the OpenSLO files are stored in `slo_document` |
| There are no migrations. `connect` creates missing tables but does not change existing ones, so a changed model needs a new file or a migration by hand. | Open |
| In the folder that contains the SLOF repository, such as the root of `slof-evaluation`, `import slof` finds the repository folder before the installed package. | Open |
| The in-cluster Locust adds its total as an `Aggregated` row to `loadgen_stat`. | By design |
