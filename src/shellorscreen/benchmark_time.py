"""The shared opening time of the Shell or Screen benchmark."""

from datetime import datetime

BENCHMARK_NOW = "2026-10-21T04:00:00+08:00"


class FixtureDateTime(datetime):
    """Host-side fixture dates describe the same time as the guest opening."""

    @classmethod
    def now(cls, tz=None):
        value = datetime.fromisoformat(BENCHMARK_NOW)
        return value.astimezone(tz) if tz is not None else value.replace(tzinfo=None)
