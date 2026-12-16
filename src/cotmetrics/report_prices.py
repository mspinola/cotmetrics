"""Weekly price bars that end on the day the COT report describes.

A weekly report described a Tuesday through 2026-12-08, so its price bar ended on
Tuesday. From 2026-12-16 the weekly report describes a Wednesday (cotdata ADR-0004),
and a Tuesday bar would price each report one session before its positions.

Bars through the last Tuesday report are exactly what they always were, so no
historical reading moves. Later bars end on the report dates themselves, which makes
the first one eight days long (2026-12-09 to 2026-12-16).
"""
import pandas as pd

#: The last weekly report as of a Tuesday. Everything after it is priced on its own date.
LAST_TUESDAY_REPORT = pd.Timestamp("2026-12-08")

_OHLC = {"Open": "first", "High": "max", "Low": "min", "Close": "last"}


def week_ends(index):
    """The report day each daily bar's week ends on, from the calendar alone.

    For a weekly series that is not joined to a list of reports. Tuesdays through
    `LAST_TUESDAY_REPORT`, then Wednesdays, with 2026-12-09 in the long first week.
    """
    days = pd.DatetimeIndex(index)
    # Days to the next Tuesday (1) or Wednesday (2), zero when already on it.
    tuesday = days.normalize() + pd.to_timedelta((1 - days.dayofweek) % 7, unit="D")
    wednesday = days.normalize() + pd.to_timedelta((2 - days.dayofweek) % 7, unit="D")
    first = LAST_TUESDAY_REPORT + pd.Timedelta(days=8)
    later = wednesday.where(wednesday >= first, first)
    # The caller's own timestamp unit: timedelta arithmetic widens to ns, and an index
    # that changed unit compares unequal to the one it came from.
    return tuesday.where(days.normalize() <= LAST_TUESDAY_REPORT, later).as_unit(days.unit)


def weekly_bars(daily, report_dates):
    """Daily OHLC as one bar per report week, labelled by the day the week ends.

    ``daily`` has Open, High, Low and Close on a naive DatetimeIndex. Through
    `LAST_TUESDAY_REPORT` this is the ``W-TUE`` resample. After it, each bar covers the
    sessions since the previous report up to and including this report's own date, so a
    skipped or shifted report cannot leave its row on an older price. Sessions after
    the newest report belong to no report yet and are left out.
    """
    old = daily[daily.index.normalize() <= LAST_TUESDAY_REPORT]
    bars = [old.resample("W-TUE").agg(_OHLC)]

    new = daily[daily.index.normalize() > LAST_TUESDAY_REPORT]
    ends = pd.DatetimeIndex(pd.to_datetime(report_dates)).normalize().unique().sort_values()
    ends = ends[ends > LAST_TUESDAY_REPORT].astype(daily.index.dtype)
    if len(new) and len(ends):
        slot = ends.searchsorted(new.index.normalize(), side="left")
        inside = slot < len(ends)
        bars.append(new[inside].groupby(ends[slot[inside]]).agg(_OHLC))
    out = pd.concat([b for b in bars if len(b)]) if any(len(b) for b in bars) else bars[0]
    out.index.name = daily.index.name
    return out
