"""
Purpose: Implements the treatments that can be applied during experiments.
Functionality: One module per treatment, grouped by what it changes: fault/ injects faults, workload/ changes the
    deployments of the SUE, telemetry/ changes how the SUE is observed, and empty.py changes nothing. The package says
    nothing about when a treatment runs, the stage, wait and duration in the spec do.
Connection: The registry maps the action keys of the experiment spec to these classes, the runner applies them.
"""
