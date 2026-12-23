"""The mid-week COT snapshot: the reports the weekly read leaves out.

Since the 2026-12-16 release the CFTC publishes two reports a week, Monday's positions
on Wednesday and Wednesday's on Friday. cotdata stores both and its default read stays
weekly (cotdata ADR-0004): the Monday-dated rows are dropped, so every index, z-score
and lookback here still counts one row a week and means what it did when it was
validated.

This module is the other half, and it is deliberately small. It hands back the
dropped rows as SEPARATE frames, for a consumer that wants to draw them beside the
weekly series. Two things, and they are not the same kind of thing:

* `midweek_levels`: raw levels. Net positions, open interest, and net position as
  a percent of open interest. This is what the report said, nothing more.
* `midweek_index`: the PROVISIONAL positioning index, a Monday position scored
  inside the weekly window. It is the index the weekly frame would print had the
  week ended on Monday, by the same function, so it reads on the same 0-100 scale.

The second is a derived number that nothing has validated. Every book and gate
was tested on one snapshot a week, so a provisional reading above a threshold is
not a setup two days early: it is a description of Monday, and it can be gone by
Friday. It exists to be DRAWN, marked provisional. It must not reach a setup mask,
a signal, a table of record or an email, and nothing here writes it into the
weekly frame, which is how it would get there by accident.

That paragraph is the WEEKLY cadence, where the weekly frame is one row a week on
row-count windows. A viewer on the LATEST cadence (`cotmetrics.cadence`) scores its
own rows on every report in the window, and reads a Monday snapshot back the same
way through `every_report_index`.

"Mid-week" is defined by cotdata, not here: a row is mid-week exactly when
`cotdata.cot.weekly_view` drops it. Deriving it as a set difference means the two
packages cannot disagree about which rows are weekly, including across the dated
cutover and the historical Monday-dated holiday reports, which stay weekly.

Store-free: every function takes a frame, so the tests build their own.
"""

import numpy as np
import pandas as pd

import cotmetrics.constants as const
from cotmetrics.indicators import calendar_range_pct, rolling_cot_index

#: The three Legacy groups, as (net column, long column, short column). The same
#: subtraction `CotIndexer._derive_metrics` makes for the weekly frame, named once
#: here so the mid-week ticks and the weekly bars are the same quantity.
LEGS = (
    (const.COMM_NET, const.COMM_LONG_POS_XLS, const.COMM_SHORT_POS_XLS),
    (const.LARGE_NET, const.LARGE_LONG_POS_XLS, const.LARGE_SHORT_POS_XLS),
    (const.SMALL_NET, const.SMALL_LONG_POS_XLS, const.SMALL_SHORT_POS_XLS),
)

NET_COLUMNS = tuple(net for net, _, _ in LEGS)

#: The same three as a share of open interest, the OI-normalized basis.
NORM_COLUMNS = (const.COMM_NET_NORM, const.LARGE_NET_NORM, const.SMALL_NET_NORM)

#: Net position as a percent of open interest, the weekly frame's own columns.
PCT_COLUMNS = (const.COMM_PCT_OI, const.LARGE_PCT_OI, const.SMALL_PCT_OI)

#: Everything `midweek_levels` carries: quantities the report states or that are
#: one division away from it. Nothing here is rolled, ranked or scored.
LEVEL_COLUMNS = NET_COLUMNS + (const.OPEN_INTEREST,) + PCT_COLUMNS

#: The provisional index lands on the weekly frame's own alias names, so a consumer
#: reads `frame[const.COMMS_IDX]` on either frame.
INDEX_COLUMNS = (const.COMMS_IDX, const.LRG_IDX, const.SML_IDX)


def empty():
    """The no-mid-week answer: the three net columns on an empty date index."""
    return pd.DataFrame({c: pd.Series(dtype="float64") for c in NET_COLUMNS},
                        index=pd.DatetimeIndex([], name=const.DATE))


def empty_levels():
    """The no-mid-week answer for `midweek_levels`: `LEVEL_COLUMNS`, no rows."""
    return pd.DataFrame({c: pd.Series(dtype="float64") for c in LEVEL_COLUMNS},
                        index=pd.DatetimeIndex([], name=const.DATE))


def empty_index():
    """The no-mid-week answer for `midweek_index`: the three index aliases, no rows."""
    return pd.DataFrame({c: pd.Series(dtype="float64") for c in INDEX_COLUMNS},
                        index=pd.DatetimeIndex([], name=const.DATE))


def midweek_rows(every):
    """The rows of an every-report frame that the weekly read drops.

    `every` is `cotdata.get_cot(..., cadence="all")`. Returns the same columns on
    the dropped rows only, oldest first and on a tz-naive index, and an empty frame
    before the cutover.
    """
    from cotdata.cot import weekly_view

    if every is None or every.empty:
        return every if every is not None else pd.DataFrame()
    # The gate compares against a naive cutover date, so ask it on a naive index.
    idx = pd.DatetimeIndex(every.index)
    if idx.tz is not None:
        every = every.set_axis(idx.tz_localize(None))
    kept = weekly_view(every).index
    return every.loc[every.index.difference(kept)].sort_index()


def net_positions(raw):
    """Long minus short for each Legacy group, on `raw`'s own index."""
    out = pd.DataFrame(index=raw.index)
    for net, long_col, short_col in LEGS:
        out[net] = (pd.to_numeric(raw[long_col], errors="coerce")
                    - pd.to_numeric(raw[short_col], errors="coerce"))
    return out


def midweek_net(every):
    """Net positions of the mid-week reports in an every-report Legacy frame.

    Indexed by snapshot date (tz-naive, named like the weekly frame's index) with
    `NET_COLUMNS`. Empty, with those columns, when there is no mid-week report.
    """
    rows = midweek_rows(every)
    if rows is None or rows.empty:
        return empty()
    out = net_positions(rows)
    out.index = pd.DatetimeIndex(out.index).rename(const.DATE)
    return out


def normalized_positions(raw):
    """Net position over open interest for each group, on `raw`'s own index.

    The same division `CotIndexer._derive_metrics` makes for the weekly frame,
    epsilon included, so a Monday share and a weekly share are the same quantity.
    """
    net = net_positions(raw)
    oi = pd.to_numeric(raw[const.OPEN_INTEREST_XLS], errors="coerce")
    out = pd.DataFrame(index=raw.index)
    for norm, col in zip(NORM_COLUMNS, NET_COLUMNS):
        out[norm] = net[col] / (oi + 1e-9)
    return out


def percent_of_oi(raw):
    """Net position as a percent of open interest for each group, on `raw`'s index.

    The weekly frame's own arithmetic (`CotIndexer._derive_metrics`): the same
    epsilon and the same rounding to two places, so a Monday percent and the weekly
    bar it is drawn on are the same quantity to the last digit.
    """
    net = net_positions(raw)
    oi = pd.to_numeric(raw[const.OPEN_INTEREST_XLS], errors="coerce")
    out = pd.DataFrame(index=raw.index)
    for pct, col in zip(PCT_COLUMNS, NET_COLUMNS):
        out[pct] = ((net[col] / (oi + 1e-9)) * 100).round(2)
    return out


def midweek_levels(every):
    """The raw levels of the mid-week reports in an every-report Legacy frame.

    `LEVEL_COLUMNS` by snapshot date (tz-naive, named like the weekly frame's
    index): the three net positions in contracts, open interest in contracts under
    the weekly frame's own name, and the three net positions as a percent of open
    interest. Empty, with those columns, when there is no mid-week report.

    The net columns are `midweek_net`'s, value for value.
    """
    rows = midweek_rows(every)
    if rows is None or rows.empty:
        return empty_levels()
    out = net_positions(rows)
    out[const.OPEN_INTEREST] = pd.to_numeric(rows[const.OPEN_INTEREST_XLS], errors="coerce")
    out = out.join(percent_of_oi(rows))
    out.index = pd.DatetimeIndex(out.index).rename(const.DATE)
    return out[list(LEVEL_COLUMNS)]


def provisional_index(weekly, snapshots, weeks):
    """Each snapshot scored 0-100 inside the weekly window that precedes it.

    `weekly` is the weekly series by report date and `snapshots` the mid-week
    values by snapshot date. A snapshot's window is the `weeks` weekly rows before
    its date plus the snapshot itself: `weeks + 1` observations, the window
    `rolling_cot_index` scores a weekly row on, with the snapshot standing where
    that week's own row would. It is scored BY that function, so the rounding and
    the flat-window behaviour are the weekly index's, not a second implementation
    of them. A snapshot equal to its week's row therefore scores that row's index
    exactly (pinned in tests/test_midweek.py).

    NaN where the weekly history is shorter than the window, as the weekly index
    is, and where the snapshot itself is missing.
    """
    weeks = int(weeks)
    weekly = weekly.sort_index()
    dates = pd.DatetimeIndex(weekly.index)
    out = pd.Series(np.nan, index=snapshots.index, dtype="float64")
    if weeks <= 0:
        return out
    for date, value in snapshots.items():
        before = dates.searchsorted(date, side="left")
        if before < weeks or pd.isna(value):
            continue
        window = np.append(weekly.to_numpy(dtype=float)[before - weeks:before], float(value))
        out[date] = rolling_cot_index(pd.Series(window), weeks).iloc[-1]
    return out


def midweek_index(every, weekly, weeks, normalized=False):
    """The provisional positioning index of every mid-week report.

    `every` is the every-report Legacy frame and `weekly` the weekly frame's net
    columns by report date (`NET_COLUMNS`, or `NORM_COLUMNS` when `normalized`).
    Returns `INDEX_COLUMNS` by snapshot date; empty, with those columns, when
    there is no mid-week report. See the module docstring for what this number is
    and is not.
    """
    rows = midweek_rows(every)
    if rows is None or rows.empty:
        return empty_index()
    snaps = normalized_positions(rows) if normalized else net_positions(rows)
    out = pd.DataFrame(index=pd.DatetimeIndex(snaps.index).rename(const.DATE))
    for alias, col in zip(INDEX_COLUMNS, NORM_COLUMNS if normalized else NET_COLUMNS):
        out[alias] = provisional_index(weekly[col], snaps[col], weeks).to_numpy()
    return out


def every_report_index(every, weeks, normalized=False):
    """The positioning index of every mid-week report, scored on EVERY report.

    The LATEST cadence's form of `midweek_index`. There the weekly frame's own rows
    are scored against every report in the lookback's calendar span
    (`indicators.calendar_range_pct`), so a Monday snapshot is too: its window is the
    `weeks * 7` days ending on it, earlier Monday snapshots included. It is the number
    a one-row-a-week frame printed while that Monday was its newest row.

    Same shape as `midweek_index`: `INDEX_COLUMNS` by snapshot date, empty when there
    is no mid-week report.
    """
    rows = midweek_rows(every)
    if rows is None or rows.empty:
        return empty_index()
    idx = pd.DatetimeIndex(every.index)
    if idx.tz is not None:
        every = every.set_axis(idx.tz_localize(None))
    every = every.sort_index()
    every = every[~every.index.duplicated(keep="last")]
    series = normalized_positions(every) if normalized else net_positions(every)
    out = pd.DataFrame(index=pd.DatetimeIndex(rows.index).rename(const.DATE))
    for alias, col in zip(INDEX_COLUMNS, NORM_COLUMNS if normalized else NET_COLUMNS):
        out[alias] = calendar_range_pct(series[col], weeks).reindex(rows.index).to_numpy()
    return out
