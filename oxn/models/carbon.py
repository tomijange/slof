"""
Purpose: The carbon intensity curve of an experiment and the bands a run replays it by.
Functionality: CarbonIntensityCurve reads a trace of the grid's carbon intensity, inline or from a CSV file, and the
    window of it to replay. CarbonSchedule is the carbon section of a spec: it replays that window over the run, sorts
    the intensity into bands, and plans when the band changes, from its params alone. In mode follow, the band follows
    the intensity. In mode fixed, one band holds all run, while the intensity is still replayed and recorded, so a
    static variant has the same curve as a carbon-aware one for its carbon.
Connection: experiment.carbon in oxn.models.experiment_spec. The runner applies the band changes to every treatment
    with bands, see oxn.core.runner, and the engine stores the evaluations of every run, which the evaluation weighs
    energy with.
"""

import bisect
import csv
import dataclasses
import datetime
import math
from typing import Annotated, Any, List, Literal, Optional, Tuple

from pydantic import BeforeValidator, Field, PrivateAttr, ValidationInfo, field_validator, model_validator

from oxn.common.utils import scale_time_string, time_string_to_seconds, validate_time_string
from oxn.models.treatment_params import TimeString, TreatmentParams, resolve_spec_path


def _datetime_to_string(value: Any) -> Any:
    """YAML reads an unquoted date and time as a datetime"""
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    return value


TraceTime = Annotated[
    str,
    BeforeValidator(_datetime_to_string),
    Field(examples=["6h", "2024-06-12T00:00:00Z"]),
]
"""A time of a carbon intensity trace: an offset like 6h, or a date and time in ISO 8601"""


def parse_trace_time(value: str) -> Tuple[str, float]:
    """
    The kind of a trace time and its seconds

    An offset like 90m gives ("offset", 5400.0), a date and time gives ("datetime", its Unix time). A date and time
    without time zone, as Electricity Maps exports them, is read as UTC.
    """
    text = value.strip()
    if validate_time_string(text):
        return "offset", time_string_to_seconds(text)
    try:
        moment = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"{value!r} is neither an offset like 90m nor a date and time like 2024-06-12T00:00:00Z")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return "datetime", moment.timestamp()


def read_trace(path: str, time_column: Optional[str], value_column: Optional[str]) -> List[Tuple[str, float]]:
    """The (time, gCO2/kWh) rows of a CSV file with a header row"""
    try:
        with open(path, newline="", encoding="utf-8-sig") as file:
            reader = csv.DictReader(file)
            columns = list(reader.fieldnames or [])
            if len(columns) < 2:
                raise ValueError(f"{path} needs a header row and at least two columns")
            time_column = time_column or columns[0]
            value_column = value_column or columns[1]
            for column in (time_column, value_column):
                if column not in columns:
                    raise ValueError(f"{path} has no column {column!r}, its columns are {', '.join(columns)}")
            rows = []
            for line, row in enumerate(reader, start=2):
                text = (row[value_column] or "").strip()
                try:
                    value = float(text)
                except ValueError:
                    raise ValueError(f"{path} line {line}: {value_column} is {text!r}, not a number")
                rows.append(((row[time_column] or "").strip(), value))
    except OSError as e:
        raise ValueError(f"Cannot read {path}: {e.strerror}")
    return rows


class CarbonIntensityCurve(TreatmentParams):
    """The carbon intensity of the grid over time, inline or from a CSV file, and the window of it to replay"""

    points: Optional[List[Tuple[TraceTime, float]]] = Field(default=None, min_length=2)
    """[time, gCO2/kWh] pairs, ordered by time, with times as offsets like 6h or as dates and times"""
    file: Optional[str] = Field(default=None, min_length=1)
    """A CSV file with a header row and one row per time, relative to the spec, for example an Electricity Maps
    export"""
    time_column: Optional[str] = Field(default=None, min_length=1)
    """The column of the file with the times, by default the first one"""
    value_column: Optional[str] = Field(default=None, min_length=1)
    """The column of the file with the intensities in gCO2/kWh, by default the second one"""
    start: Optional[TraceTime] = None
    """Where the replayed window starts, as an offset or a date and time like the times. By default the first time"""
    length: Optional[TimeString] = None
    """How much of the trace the window covers, in trace time. By default until the last time"""
    interpolation: Literal["step", "linear"] = "step"
    """step: each value holds until the next time, as for hourly averages. linear: values in between are
    interpolated"""

    _times: List[float] = PrivateAttr(default_factory=list)
    _values: List[float] = PrivateAttr(default_factory=list)
    _length: float = PrivateAttr(default=0.0)

    @field_validator("file")
    @classmethod
    def _relative_to_the_spec(cls, path: Optional[str], info: ValidationInfo) -> Optional[str]:
        return None if path is None else resolve_spec_path(path, info)

    @model_validator(mode="after")
    def _read_the_window(self) -> "CarbonIntensityCurve":
        """Read the trace once, while the spec is parsed, so a bad file stops the run before the deploy"""
        if (self.points is None) == (self.file is None):
            raise ValueError("Set either points or file")
        if self.file is None and (self.time_column is not None or self.value_column is not None):
            raise ValueError("time_column and value_column only apply to a file")
        if self.points is not None:
            rows = [(time, value) for time, value in self.points]
        else:
            rows = read_trace(self.file or "", self.time_column, self.value_column)
        if len(rows) < 2:
            raise ValueError("The trace needs at least two times")
        parsed = [parse_trace_time(time) for time, _ in rows]
        kinds = {kind for kind, _ in parsed}
        if len(kinds) > 1:
            raise ValueError("Use either offsets or dates and times for the trace, not both")
        times = [seconds for _, seconds in parsed]
        values = [value for _, value in rows]
        for i in range(1, len(times)):
            if times[i] <= times[i - 1]:
                raise ValueError(f"The times of the trace have to increase, {rows[i][0]} comes after {rows[i - 1][0]}")
        if any(value < 0 for value in values):
            raise ValueError("Carbon intensities cannot be negative")

        start = times[0]
        if self.start is not None:
            kind, start = parse_trace_time(self.start)
            if kind not in kinds:
                raise ValueError(f"start {self.start} has to be of the same kind as the times of the trace")
            if not times[0] <= start <= times[-1]:
                raise ValueError(f"start {self.start} is outside of the trace")
        end = times[-1] if self.length is None else start + time_string_to_seconds(self.length)
        if end <= start:
            raise ValueError("The window is empty, it has to end after its start")
        if self.interpolation == "linear" and end > times[-1]:
            raise ValueError("The window ends after the last time of the trace, which linear cannot interpolate")

        self._times = [time - start for time in times]
        self._values = values
        self._length = end - start
        return self

    @property
    def length_seconds(self) -> float:
        """How much of the trace the window covers, in seconds"""
        return self._length

    def intensity_at(self, seconds: float) -> float:
        """The carbon intensity in gCO2/kWh, seconds into the window"""
        i = bisect.bisect_right(self._times, seconds) - 1
        if i < 0:
            # the window starts at or after the first time, so only rounding gets here
            return self._values[0]
        if self.interpolation == "step" or i == len(self._times) - 1:
            return self._values[i]
        share = (seconds - self._times[i]) / (self._times[i + 1] - self._times[i])
        return self._values[i] + share * (self._values[i + 1] - self._values[i])


@dataclasses.dataclass(frozen=True)
class CarbonEvaluation:
    """One evaluation of the bands during the replay"""

    offset: float
    """Real seconds after the replay started"""
    trace_time: float
    """Seconds into the window of the trace"""
    intensity: float
    """gCO2/kWh at trace_time"""
    wanted: int
    """The index of the band that holds the intensity"""
    band: int
    """The index of the band in place after the evaluation: wanted, unless min_hold keeps the band before or the mode
    is fixed"""
    change: bool
    """True if the band in place changes here, the first evaluation included"""


CarbonMode = Literal["follow", "fixed"]
"""follow: the band follows the intensity. fixed: band holds all run, the intensity is only recorded"""


class CarbonSchedule(TreatmentParams):
    """
    The carbon section of a spec: a carbon intensity curve, replayed over the run, and the bands it is sorted into

    Treatments with bands in the spec follow it: they get the params of the band in place, and new ones when the band
    changes. The evaluation weighs the energy of the run with the replayed intensity, in either mode.
    """

    intensity: CarbonIntensityCurve
    """The carbon intensity curve and the window of it to replay"""
    replay_over: TimeString
    """The real time the window is replayed over. A window of 24h replayed over 24m runs 60 times faster"""
    evaluate_every: TimeString
    """The real time between two evaluations of the bands, the first one right when the replay starts"""
    min_hold: Optional[TimeString] = None
    """The real time a band stays in place at least before the next change, by default none"""
    bands: List[float] = Field(default_factory=list)
    """The upper bounds of the bands in gCO2/kWh, increasing. n bounds make n + 1 bands: band 0 holds intensities
    below the first bound, the last band those from the last bound on. None make one band"""
    mode: CarbonMode = "follow"
    """follow: the band follows the intensity. fixed: band holds all run, as in a static variant"""
    band: Optional[int] = Field(default=None, ge=0)
    """Mode fixed only: the index of the band that holds all run"""

    @model_validator(mode="after")
    def _check(self) -> "CarbonSchedule":
        replay = time_string_to_seconds(self.replay_over)
        every = time_string_to_seconds(self.evaluate_every)
        if replay <= 0 or every <= 0:
            raise ValueError("replay_over and evaluate_every have to be longer than 0s")
        if every > replay:
            raise ValueError("evaluate_every has to be at most replay_over")
        if any(lower >= upper for lower, upper in zip(self.bands, self.bands[1:])):
            raise ValueError("The bounds of the bands have to increase")
        if self.mode == "fixed":
            if self.band is None:
                raise ValueError("Mode fixed needs band, the index of the band that holds all run")
            if self.band >= self.band_count:
                raise ValueError(
                    f"band {self.band} does not exist, the {self.band_count} bands go from 0 to {self.band_count - 1}"
                )
        elif self.band is not None:
            raise ValueError("band only applies to mode fixed")
        return self

    @property
    def band_count(self) -> int:
        return len(self.bands) + 1

    @property
    def replay_seconds(self) -> float:
        return time_string_to_seconds(self.replay_over)

    def band_for(self, intensity: float) -> int:
        """The index of the band that holds an intensity"""
        return bisect.bisect_right(self.bands, intensity)

    def describe_band(self, band: int) -> str:
        """The intensities of a band, like 229 to 340 gCO2/kWh"""
        if not self.bands:
            return "every intensity"
        if band == 0:
            return f"below {self.bands[0]:g} gCO2/kWh"
        if band == len(self.bands):
            return f"{self.bands[-1]:g} gCO2/kWh and above"
        return f"{self.bands[band - 1]:g} to {self.bands[band]:g} gCO2/kWh"

    def evaluations(self) -> List[CarbonEvaluation]:
        """Every evaluation of the bands during the replay. They only depend on the params"""
        replay = self.replay_seconds
        every = time_string_to_seconds(self.evaluate_every)
        hold = time_string_to_seconds(self.min_hold) if self.min_hold is not None else 0.0
        speed = self.intensity.length_seconds / replay
        result: List[CarbonEvaluation] = []
        band = -1
        """The band in place, none before the first evaluation"""
        changed_at = 0.0
        for i in range(math.ceil(replay / every)):
            offset = i * every
            trace_time = offset * speed
            intensity = self.intensity.intensity_at(trace_time)
            wanted = self.band_for(intensity)
            target = self.band if self.mode == "fixed" and self.band is not None else wanted
            change = band < 0 or (target != band and offset - changed_at >= hold)
            if change:
                band, changed_at = target, offset
            result.append(CarbonEvaluation(offset, trace_time, intensity, wanted, band, change))
        return result

    def sped_up(self, factor: float) -> "CarbonSchedule":
        """The same window of the trace, replayed and evaluated factor times faster"""
        return self.model_copy(
            update={
                "replay_over": scale_time_string(self.replay_over, factor),
                "evaluate_every": scale_time_string(self.evaluate_every, factor),
                "min_hold": None if self.min_hold is None else scale_time_string(self.min_hold, factor),
            }
        )


def clock(seconds: float) -> str:
    """Seconds into the window of a trace as hours and minutes, like 06:30"""
    hours, minutes = divmod(int(seconds // 60), 60)
    return f"{hours:02d}:{minutes:02d}"
