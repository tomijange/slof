"""
The results of SLOF experiments: SQLAlchemy models of the SQLite database oxn writes, and how to open it

This package does not import oxn, so evaluation code can use it without the engine, its treatments or the Kubernetes
client.

    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from slof import connect
    from slof.models import Run

    engine = connect("oxn.sqlite", read_only=True)
    with Session(engine) as session:
        runs = session.scalars(select(Run).where(Run.experiment_id == 3)).all()
"""

from slof.database import DEFAULT_DATABASE, connect

__all__ = ["DEFAULT_DATABASE", "connect"]
