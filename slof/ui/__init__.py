"""
slof ui: explore the results of an experiment in the browser

    slof ui                                  # oxn.sqlite in the working directory, the latest experiment
    slof ui --db results.sqlite --experiment 3 --port 8050

A local web app on the frames of slof.load: the runs, their timelines side by side, attainment against costs with
the Pareto front, and the refined SLOs to run the next experiment with. It needs the ui extra, Dash and Plotly,
installed with pip install -e '.[ui]' in the SLOF repository. Only serve() and the modules below import Dash.
"""

from typing import Optional

INSTALL = "pip install -e '.[ui]' in the SLOF repository, or pip install 'oxn[ui]'"
"""How to install what slof ui needs. The distribution of SLOF is still called oxn"""


def serve(database: str, experiment: Optional[int] = None, host: str = "127.0.0.1", port: int = 8050) -> None:
    """Serve the app on the results in database, read-only, until interrupted"""
    from slof.database import connect
    from slof.ui.app import create

    engine = connect(database, read_only=True)
    app = create(engine, experiment, title=database)
    app.run(host=host, port=port, debug=False)
