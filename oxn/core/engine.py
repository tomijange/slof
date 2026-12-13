"""
Purpose: Core logic for executing experiments.
Functionality: Manages the orchestration, execution, and observation of experiments.
Connection: Central component that coordinates between treatments, load generation, and response observation.

"""

import logging
import os
import random
import time
from enum import Enum
from typing import List, Optional, Sequence

from oxn.common.errors import OrchestrationException, OxnException
from oxn.common.log import log_exception
from oxn.common.utils import utc_timestamp
from oxn.core.context import Context
from oxn.core.runner import ExperimentRunner
from oxn.core.validation import ExperimentVariant, load_variants
from oxn.loadgen.locust_kubernetes import LocustKubernetesLoadgenerator
from oxn.models.experiment_spec import ExperimentSpec
from oxn.models.workload import WorkloadSelector
from oxn.observability.dashboard import RunDashboard
from oxn.orchestration.kubernetes_orchestrator import KubernetesOrchestrator
from oxn.storage import Database
from oxn.treatments.registry import TreatmentRegistry
from slof.database import DEFAULT_DATABASE
from slof.models import RunStatus

logger = logging.getLogger(__name__)


class Phase(Enum):
    """
    The step of an experiment run the engine is in

    main() reads the phase after the run ends or fails to decide what to clean up.
    """

    INITIALIZATION = "initialization"
    """Nothing is deployed yet"""
    ORCHESTRATION = "orchestration"
    """The SUE is being deployed"""
    PREPARATION = "preparation"
    """Setup treatments, readiness and precondition checks on the deployed SUE"""
    LOAD = "load"
    """The load generator is starting or running, load treatments run and responses are observed"""
    STORING = "storing"
    """The load generator has stopped, responses, treatments and load statistics are stored"""
    TEARDOWN = "teardown"
    """The SUE is being removed"""
    COMPLETED = "completed"
    """The run is done, the SUE is removed unless --keep-sue is set"""

    @property
    def sue_deployed(self) -> bool:
        """Whether the SUE may be deployed, fully or in part, in this phase"""
        return self not in (Phase.INITIALIZATION, Phase.COMPLETED)

    @property
    def loadgen_running(self) -> bool:
        """Whether the load generator may be running in this phase"""
        return self is Phase.LOAD


class Engine:
    """
    Observability experiments engine

    This class encapsulates all behavior needed to execute observability experiments.
    """

    def __init__(
        self,
        configuration_path=None,
        database_path: str = DEFAULT_DATABASE,
        treatment_file=None,
        keep_sue=False,
        only: Sequence[str] = (),
        fail_fast=False,
        dashboard=False,
        time_factor: float = 1.0,
    ):
        assert configuration_path is not None, "Configuration path must be specified"
        self.config = configuration_path
        """The path to the configuration file for this engine"""
        self.only = list(only)
        """Selections like sampling=10.0 that pick the variants of the spec's matrix to run"""
        self.variants: List[ExperimentVariant] = []
        """The selected variants of the spec, a single one without levels for a spec without a matrix"""
        self.spec: Optional[ExperimentSpec] = None
        """The specification of the variant that runs now"""
        self.spec_yaml = ""
        """The text of the spec file, stored with the experiment"""
        self.fail_fast = fail_fast
        """Whether a failed run stops all others. Otherwise it is torn down and the next run starts"""
        self.database_path = database_path
        """The SQLite file every run is stored in, created if it does not exist"""
        self.database: Optional[Database] = None
        """The open database while run() runs"""
        self.experiment_id: Optional[int] = None
        """The id of the experiment in the database, one per call of run()"""
        self.time_factor = time_factor
        """How many times faster the timeline of every run goes than the spec says, see time_factor.speed_up"""
        self.context = Context(treatment_file_path=treatment_file)
        """A reference to a treatment context"""
        self.treatment_registry = TreatmentRegistry(self.context.load_treatment_file())
        """The built-in treatments and those defined by the user"""
        self.orchestrator = None
        """A reference to an orchestrator instance"""
        self.generator = None
        """A reference to a load generator instance"""
        self.runner = None
        """A reference to a runner instance"""
        self.phase = Phase.INITIALIZATION
        """The step of the current run, see Phase"""
        self.keep_sue = keep_sue
        """Whether teardown() leaves the SUE deployed"""
        self.dashboard = dashboard
        """Whether every run shows its responses live in a Grafana dashboard"""
        self.run_dashboard: Optional[RunDashboard] = None
        """The live dashboard of the current run, while it is not pinned yet"""

    def _enter(self, phase: Phase):
        logger.debug(f"Entering phase {phase.value}")
        self.phase = phase

    def load_experiment_specification(self):
        """
        Read the experiment specification file, expand its matrix and validate the selected variants syntactically,
        including the treatment params
        """
        self.variants = load_variants(
            self.config, treatments=self.treatment_registry, only=self.only, time_factor=self.time_factor
        )
        with open(self.config) as fp:
            self.spec_yaml = fp.read()
        if self.time_factor != 1:
            logger.warning(
                f"Running the timeline of every run {self.time_factor:g} times faster than {self.config} says. "
                "--time-factor is meant for development, the results are not comparable to full runs"
            )
        if self.variants[0].variant.levels:
            logger.info(
                f"Experiment specification {self.config} is valid, running {len(self.variants)} variants: "
                + "; ".join(experiment.variant.id for experiment in self.variants)
            )
        else:
            logger.debug(f"Experiment specification {self.config} is valid")

    def schedule(self, runs: int, randomize_variants=False) -> List[ExperimentVariant]:
        """
        The order of all runs: every variant once per round, for runs rounds

        Interleaving the variants spreads drift of the cluster over all of them, instead of giving it to the
        variants that run last. With randomize_variants, each round runs the variants in a new random order.
        """
        order = []
        for _ in range(runs):
            variants = list(self.variants)
            if randomize_variants:
                random.shuffle(variants)
            order += variants
        return order

    def run(
        self,
        runs=None,
        orchestration_timeout: float = 60,
        randomize_variants=False,
    ):
        """
        Run every variant of the experiment n times and store each run in the database

        The call is one experiment in the database, each run a row of it with its status. A failed run is torn down
        and the next one starts, unless fail_fast is set. Then the exception is raised as is, and main() tears down
        what it left. Raises an OxnException that lists the failed runs at the end.
        """
        assert runs is not None, "Number of runs must be specified"
        assert self.variants, "Load the experiment specification first"
        schedule = self.schedule(runs, randomize_variants=randomize_variants)
        self.database = Database(self.database_path)
        self.experiment_id = self.database.start_experiment(
            spec_path=os.path.abspath(self.config),
            spec_yaml=self.spec_yaml,
            runs_per_variant=runs,
            only=self.only,
            time_factor=self.time_factor,
            slo_texts={
                path: text for variant in self.variants for path, text in variant.spec.experiment.slo_texts.items()
            },
        )
        logger.info(
            f"Experiment {self.experiment_id} in {self.database_path}: {self.config}, "
            f"{len(self.variants)} variants x {runs} runs"
        )
        failed = []
        try:
            for idx, experiment in enumerate(schedule):
                failed += self._run_and_record(experiment, idx, len(schedule), orchestration_timeout)
        finally:
            self.database.end_experiment(self.experiment_id)
            self.database.close()
            self.database = None
        if failed:
            raise OxnException(
                message=f"{len(failed)} of {len(schedule)} runs failed",
                explanation="; ".join(failed),
            )

    def _run_and_record(
        self, experiment: ExperimentVariant, idx: int, total: int, orchestration_timeout: float
    ) -> List[str]:
        """Run one entry of the schedule and record how it ended. Returns its name if it failed"""
        assert self.database is not None and self.experiment_id is not None
        run_id = self.database.start_run(
            experiment_id=self.experiment_id,
            number=idx + 1,
            repetition=idx // len(self.variants) + 1,
            variant=experiment.variant.id,
            factors=experiment.variant.factors,
        )
        name = f"run {run_id} ({idx + 1} of {total}"
        name += f", variant {experiment.variant.id})" if experiment.variant.levels else ")"
        logger.info(f"Experiment {self.experiment_id}, {name}")
        run_start = time.monotonic()
        try:
            self._run_once(experiment, run_id=run_id, orchestration_timeout=orchestration_timeout)
        except OxnException as e:
            self.database.end_run(run_id, RunStatus.FAILED, phase=self.phase.value, error=str(e))
            if self.phase.sue_deployed:
                # the logs tell why it failed, and go with the SUE
                self._store_logs(run_id)
            if self.fail_fast:
                raise
            log_exception(logger, e)
            logger.error(f"Experiment {self.experiment_id}, {name} failed in phase {self.phase.value}, tearing it down")
            # a failed teardown raises, and main() retries it instead of starting the next run on a broken SUE
            self.teardown()
            return [name]
        except BaseException as e:
            # ctrl-c or an error oxn did not expect. main() tears down
            self.database.end_run(run_id, RunStatus.INTERRUPTED, phase=self.phase.value, error=repr(e))
            raise
        self.database.end_run(run_id, RunStatus.COMPLETED)
        logger.info(f"Experiment {self.experiment_id}, {name} completed after {time.monotonic() - run_start:.0f}s")
        return []

    def _run_once(self, experiment: ExperimentVariant, run_id: int, orchestration_timeout: float):
        """Deploy, prepare, load, observe, store and tear down one run of one variant"""
        run_start = time.monotonic()
        self.spec = experiment.spec
        self.orchestrator = KubernetesOrchestrator(
            experiment_config=self.spec,
        )
        self.runner = ExperimentRunner(
            config=self.spec,
            config_filename=self.config,
            treatment_registry=self.treatment_registry,
            orchestrator=self.orchestrator,
            variant=experiment.variant,
        )
        self.runner.experiment_id = self.experiment_id
        self.runner.run_id = run_id
        # from here on the SUE is torn down if anything goes wrong, even a partial deploy
        self._enter(Phase.ORCHESTRATION)
        self.orchestrator.orchestrate()
        self._enter(Phase.PREPARATION)
        # setup treatments patch the deployed SUE, so they run after orchestration
        self.runner.apply_setup_treatments()
        if not self.orchestrator.ready(expected_services=None, timeout=orchestration_timeout):
            self.runner.clean_treatments()
            raise OrchestrationException(
                message="Error while building the sue",
                explanation=f"Could not build the sue within {orchestration_timeout}",
            )
        logger.info(f"Started sue after {time.monotonic() - run_start:.0f}s")
        # resolves the address of the load target, so the SUE has to exist already
        self.generator = LocustKubernetesLoadgenerator(orchestrator=self.orchestrator, config=self.spec)
        for treatment in self.runner.treatments.values():
            logger.debug(f"Checking preconditions of treatment {treatment.name}")
            if not treatment.preconditions():
                raise OxnException(
                    message=f"Error while checking preconditions for treatment {treatment.name} which is class {treatment.__class__}",
                    explanation="\n".join(treatment.messages),
                )
        # entered before start(), so teardown() also kills a generator that fails or is interrupted while starting
        self._enter(Phase.LOAD)
        self.generator.start()
        logger.info("Started load generation")
        experiment_start = utc_timestamp()
        self.runner.experiment_start = experiment_start
        self.runner.observer.experiment_start = experiment_start
        if self.dashboard:
            self.run_dashboard = RunDashboard(orchestrator=self.orchestrator, runner=self.runner)
            self.run_dashboard.start()
        on_change = self.run_dashboard.update if self.run_dashboard is not None else None
        self.runner.run_load_treatments(on_change=on_change)
        self.runner.clean_treatments(stage="load")
        self.runner.experiment_end = utc_timestamp()
        self.runner.observer.experiment_end = self.runner.experiment_end
        if self.run_dashboard is not None:
            # shows the end of the treatments cleaned with the load, and stays live while the right window passes
            self.run_dashboard.update()
        self.runner.observe_response_variables()
        self._finish_dashboard()
        self.generator.stop()
        logger.info("Stopped load generation")
        # the setup treatments define the variant, so they stay until no request reaches the SUE any more
        self.runner.clean_treatments(stage="setup")
        self._enter(Phase.STORING)
        self._store(run_id)
        self._store_logs(run_id)
        self.teardown()

    def _store(self, run_id: int):
        """Write what the run measured to the database: load times and statistics, treatments, responses"""
        assert self.database is not None and self.runner is not None and self.generator is not None
        self.database.set_load(run_id, self.generator.loadgen_start_time, self.generator.loadgen_stop_time)
        stats = self.database.write_loadgen_stats(run_id, self.generator.request_stats())
        logger.debug(f"Stored {stats} rows of load generation statistics")
        self.database.write_treatments(
            run_id,
            [
                {
                    "name": treatment.name,
                    "action": treatment.action,
                    "stage": self.runner.descriptions[name].stage,
                    "params": treatment.params.model_dump(mode="json"),
                    "started_at": treatment.start,
                    "ended_at": treatment.end,
                }
                for name, treatment in self.runner.treatments.items()
            ],
        )
        carbon = self.runner.carbon_records()
        if carbon is not None and not carbon.empty:
            rows = self.database.write_carbon_records(run_id, carbon)
            logger.info(f"Stored the {rows} evaluations of the carbon curve")
        for treatment in self.runner.treatments.values():
            records = treatment.records()
            if records is None or records.empty:
                continue
            rows = self.database.write_treatment_records(run_id, treatment.name, records)
            logger.info(f"Stored the {rows} records of treatment {treatment.name}")
        for response in self.runner.observer.variables().values():
            if response.data is None:
                logger.warning(f"Skipping {response.name}, no data was captured")
                continue
            rows = self.database.write_response(run_id, response)
            logger.info(f"Stored {response.name} with {rows} rows")

    def _store_logs(self, run_id: int):
        """
        Store the container logs the spec asks for, while the SUE still runs

        Logs only help to find out what happened, so one that cannot be read or stored is skipped with a warning.
        Failing here would lose the run, or keep a failed one from being torn down.
        """
        assert self.database is not None
        if self.spec is None or self.orchestrator is None:
            return
        for source in self.spec.experiment.logs:
            workload = WorkloadSelector(source.namespace, source.label_selector, source.label)
            what = f"container {source.container} of the pods" if source.container else "the pods"
            try:
                logs = self.orchestrator.get_logs(workload, container=source.container, tail_lines=source.tail_lines)
                rows = self.database.write_logs(run_id, logs)
            except Exception as e:
                logger.warning(f"Skipping the logs of {what} with {workload}: {e}")
                continue
            logger.info(f"Stored {rows} logs of {what} with {workload}")

    def _finish_dashboard(self):
        """Pin the live dashboard of the run, if it has one"""
        if self.run_dashboard is not None:
            self.run_dashboard.finish()
            self.run_dashboard = None

    def teardown(self):
        """
        Clean up what the current phase left running

        Ends every run, and main() calls it after an error or ctrl-c. Kills the load generator if it may
        still run and removes the SUE if it may be deployed, unless keep_sue is set. If removing the SUE
        fails, the phase stays at teardown, so calling this again retries it.
        """
        # a failed or interrupted run ends now, its dashboard stops refreshing
        self._finish_dashboard()
        if self.phase.loadgen_running:
            assert self.generator is not None
            self.generator.kill()
            logger.info("Shut down load generation")
        if self.phase.sue_deployed and not self.keep_sue:
            # TODO: clean up treatments here, they only go away with the SUE
            assert self.orchestrator is not None
            self._enter(Phase.TEARDOWN)
            self.orchestrator.teardown()
            logger.info("Shut down sue")
        self._enter(Phase.COMPLETED)
