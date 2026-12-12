"""Open the SQLite file of SLOF results"""

import json
import math
import os
from typing import Any

import sqlalchemy
from sqlalchemy import event
from sqlalchemy.engine import Engine

from slof.models import Base

DEFAULT_DATABASE = "oxn.sqlite"
"""The SQLite file in the working directory that oxn stores runs in and slof reads, without --db"""


def _plain(value: Any) -> Any:
    """A value JSON can hold: numpy scalars become Python ones, NaN becomes None, unknown objects text"""
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if hasattr(value, "item") and callable(value.item):
        # numpy scalars
        value = value.item()
    if isinstance(value, float) and math.isnan(value):
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def dumps(value: Any) -> str:
    """JSON that SQLite's json functions can read: no NaN, numpy scalars as numbers"""
    return json.dumps(_plain(value), sort_keys=True)


def _enable_foreign_keys(connection, _record) -> None:
    connection.execute("PRAGMA foreign_keys = ON")


def connect(path: str = DEFAULT_DATABASE, read_only: bool = False) -> Engine:
    """
    An engine for the SQLite file at path, oxn.sqlite in the working directory by default

    Without read_only, creates the file and the tables that are missing. With read_only, the file has to exist and
    nothing can be written, which suits evaluation.
    """
    if read_only:
        if not os.path.exists(path):
            raise FileNotFoundError(path)
        url = f"sqlite:///file:{os.path.abspath(path)}?mode=ro&uri=true"
    else:
        url = f"sqlite:///{path}"
    engine = sqlalchemy.create_engine(url, json_serializer=dumps)
    event.listen(engine, "connect", _enable_foreign_keys)
    if not read_only:
        Base.metadata.create_all(engine)
    return engine
