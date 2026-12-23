"""Which reports the index is read on: the weekly series, or the latest report.

The CFTC publishes two reports a week since 2026-12-16: Monday's positions on Wednesday
and Wednesday's on Friday. Two kinds of reader want two different things from that:

- ``WEEKLY`` (the package default): the Friday reports only, cotdata's own default read
  (cotdata ADR-0004). Every book, gate and frozen study was measured on it. A process
  that never touches this module sees nothing else, which is what keeps npf and livebook
  on their validated inputs.
- ``LATEST``: the newest report of each week. From Wednesday to Friday that is Monday's
  snapshot, and on Friday the Wednesday snapshot takes its place. For a viewer, whose job
  is to show what has been published.

Both are ONE ROW A WEEK, and that is why LATEST is not simply every report as rows:
lookbacks here are row counts, so two rows a week would halve the calendar span of every
window while still calling it 52 weeks.

What LATEST does NOT do is forget the report a row replaced. Its 0-100 range indexes (the
positioning index on both bases, WILLCO, the 3-year and sentiment indexes) are scored on
every report inside the lookback's CALENDAR span, ``weeks * 7`` days back from the row's
own date, the replaced Monday snapshots included. A high or low set on a Monday stays in
the range until it ages out, whether or not Friday's report confirmed it. That is the
published CMR workbook's rule, and on one report a week it is the row-count window to the
row. The z-scores and correlations stay on one row a week. WEEKLY is untouched by any of
this: one row a week, row-count windows, the inputs every book was measured on. See
``CotIndexer.process_lookback`` and ``indicators.every_report_range_pct``.

The price of LATEST is that its newest row can be REPLACED: a reading seen on Wednesday
is gone on Friday as a row (it is still read back by ``get_midweek_index``, on the same
window). Nothing that logs a decision may read it.

A week whose Wednesday report is never published (late December) keeps its Monday row in
LATEST and has no row in WEEKLY.

Resolution order for a call: the context set by ``use_cadence`` or ``set_current``, then
WEEKLY. LATEST costs a second index, held from the first Monday snapshot on (the windows
differ even in a week whose rows do not), so it is built only in a process that called
``enable_latest`` before the indexer was constructed.
"""
from __future__ import annotations

import contextvars
import functools
from contextlib import contextmanager

import pandas as pd

WEEKLY = "weekly"
LATEST = "latest"
CHOICES = (WEEKLY, LATEST)

_latest_enabled = False
_current: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "cotmetrics_cadence", default=None)


def _check(value):
    if value not in CHOICES:
        raise ValueError(f"unknown cadence {value!r}, expected one of {CHOICES}")
    return value


def enable_latest(on: bool = True) -> None:
    """Build the LATEST index too. Set before the indexer is built; cot-analyzer does,
    npf never does."""
    global _latest_enabled
    _latest_enabled = bool(on)


def latest_enabled() -> bool:
    return _latest_enabled


def current_cadence() -> str:
    return _current.get() or WEEKLY


def set_current(value: str | None) -> None:
    """Set the cadence for the rest of this context. For a web app's per-request hook,
    where the request is not a ``with`` block. None goes back to WEEKLY."""
    _current.set(_check(value) if value is not None else None)


@contextmanager
def use_cadence(value: str):
    token = _current.set(_check(value))
    try:
        yield
    finally:
        _current.reset(token)


def cadence_cached(maxsize):
    """lru_cache keyed on the current cadence as well as the arguments.

    For a consumer memoizing something it derived from the index. Without the cadence in
    the key, whichever view filled the entry first would be served to both.
    """
    def deco(fn):
        @functools.lru_cache(maxsize=maxsize)
        def cached(_cadence, *args, **kwargs):
            return fn(*args, **kwargs)

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            return cached(current_cadence(), *args, **kwargs)

        wrapper.cache_clear = cached.cache_clear
        wrapper.cache_info = cached.cache_info
        return wrapper
    return deco


def latest_rows(every: pd.DataFrame) -> pd.DataFrame:
    """The newest report of each Monday-to-Sunday week, from an every-report frame.

    ``every`` is ``cotdata.get_cot(..., cadence="all")``. Rows before the first Monday
    snapshot are returned untouched, holiday Mondays included: there was one report a
    week, so there is nothing to choose between.
    """
    from cotdata.cot import SEMIWEEKLY_FROM

    if every is None or every.empty or not isinstance(every.index, pd.DatetimeIndex):
        return every
    every = every.sort_index()
    days = every.index.tz_localize(None) if every.index.tz is not None else every.index
    superseded = ((days >= SEMIWEEKLY_FROM)
                  & days.to_period("W-SUN").duplicated(keep="last"))
    return every[~superseded] if superseded.any() else every


def read_cot(name, **kwargs):
    """``cotdata.get_cot`` on the current cadence.

    WEEKLY passes the arguments through untouched, so that path is the call it always was.
    """
    import cotdata

    if current_cadence() == WEEKLY:
        return cotdata.get_cot(name, **kwargs)
    return latest_rows(cotdata.get_cot(name, cadence="all", **kwargs))
