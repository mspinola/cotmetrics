"""The calendar window: an index scored on every report in its lookback, however many.

Store-free. The indexer-level half (which cadence gets it, what Friday does to Monday)
is in tests/test_cadence.py, on that file's fake store.
"""

import numpy as np
import pandas as pd
import pytest

import cotmetrics.constants as const
import cotmetrics.indicators as indicators
import cotmetrics.midweek as midweek
from cotmetrics.CotIndexer import CotIndexer

cot = pytest.importorskip("cotdata.cot")
if not hasattr(cot, "weekly_view"):
    pytest.skip("cotdata predates the weekly gate (ADR-0004)", allow_module_level=True)

D = pd.Timestamp
SINCE = cot.SEMIWEEKLY_FROM
TUESDAYS = pd.date_range(end="2026-12-08", periods=60, freq="7D")


def series(dates, values):
    return pd.Series(np.asarray(values, dtype=float), index=pd.DatetimeIndex(dates))


# ── the window ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("weeks", [1, 8, 26, 52])
def test_one_report_a_week_is_the_row_count_window_to_the_row(weeks):
    rng = np.random.default_rng(7)
    s = series(TUESDAYS, rng.integers(-5000, 5000, len(TUESDAYS)))
    by_days = indicators.calendar_range_pct(s, weeks)
    by_rows = indicators.rolling_cot_index(s.reset_index(drop=True), weeks)
    np.testing.assert_array_equal(by_days.to_numpy(), by_rows.to_numpy())
    assert by_days.iloc[:weeks].isna().all() and by_days.iloc[weeks:].notna().all()


def test_the_window_keeps_its_span_and_gains_rows():
    """Two reports a week: 8 weeks is still 56 days back, now 17 reports, not 9."""
    days = sorted(list(pd.date_range("2027-01-04", periods=12, freq="7D"))
                  + list(pd.date_range("2027-01-06", periods=12, freq="7D")))
    values = np.arange(len(days), dtype=float)
    values[2] = -100.0                    # Mon 2027-01-11: the low, 8 weeks before 03-08
    s = series(days, values)
    got = indicators.calendar_range_pct(s, 8)
    # Mon 03-08 reaches back to Mon 01-11 exactly, so the low is still in its window.
    assert got[D("2027-03-08")] == round((s[D("2027-03-08")] + 100) / (s[D("2027-03-08")] + 100) * 100)
    lo = s[D("2027-01-13"):D("2027-03-10")].min()
    # Wed 03-10 reaches back to Wed 01-13: the Monday low is two days out.
    assert got[D("2027-03-10")] == 100
    assert lo == s[D("2027-01-13")]
    # A row count of 9 would have spanned four weeks here.
    by_rows = indicators.rolling_cot_index(s.reset_index(drop=True), 8)
    assert (s.index[-1] - s.index[-9]).days == 28
    assert by_rows.iloc[-1] == 100


def test_the_cutoff_is_exact_to_the_day():
    """The CMR workbook's rule, startD = end - weeks * 7. A Wednesday report counts back
    to a Wednesday, so the Tuesday a day earlier is out; Monday's window still held it."""
    days = list(TUESDAYS) + [D("2026-12-14"), D("2026-12-16")]
    values = np.full(len(days), 50.0)
    values[list(TUESDAYS).index(D("2026-10-20"))] = 0.0      # the low, 8 weeks back
    values[-2:] = 40.0
    got = indicators.calendar_range_pct(series(days, values), 8)
    assert got[D("2026-12-14")] == 80        # 10-19 cutoff: 10-20 is in, range 0..50
    assert got[D("2026-12-16")] == 0         # 10-21 cutoff: 10-20 is out, range 40..50


def test_a_flat_window_scores_zero_like_the_row_count_index():
    s = series(TUESDAYS, np.full(len(TUESDAYS), 12.0))
    assert (indicators.calendar_range_pct(s, 8).dropna() == 0).all()


# ── a one-row-a-week column, rescored ─────────────────────────────────────────

def one_a_week():
    """The LATEST frame after Friday: Tuesdays, then Wed 12-16 in Monday 12-14's place."""
    dates = list(TUESDAYS) + [D("2026-12-16")]
    values = np.linspace(1000.0, 2000.0, len(dates))
    values[-1] = 1500.0
    return pd.DatetimeIndex(dates), pd.Series(values)


def test_a_replaced_monday_stays_in_the_range():
    dates, values = one_a_week()
    base = indicators.rolling_cot_index(values, 8)
    monday = series([D("2026-12-14")], [100.0])              # a low Friday did not keep
    got = indicators.every_report_range_pct(base, dates, values, monday, 8, SINCE)
    window = values.iloc[-8:]                                # 10-27 .. 12-08 and 12-16
    assert got.iloc[-1] == round((1500 - 100) / (window.max() - 100) * 100)
    assert got.iloc[-1] != base.iloc[-1]


def test_rows_before_the_first_twice_weekly_report_are_returned_as_they_came():
    dates, values = one_a_week()
    base = indicators.rolling_cot_index(values, 8)
    got = indicators.every_report_range_pct(
        base, dates, values, series([D("2026-12-14")], [100.0]), 8, SINCE)
    pd.testing.assert_series_equal(got.iloc[:-1], base.iloc[:-1])
    assert got.index.equals(base.index)


def test_a_frame_with_nothing_recent_is_the_same_object():
    values = pd.Series(np.arange(len(TUESDAYS), dtype=float))
    base = indicators.rolling_cot_index(values, 8)
    assert indicators.every_report_range_pct(base, TUESDAYS, values, None, 8, SINCE) is base


def test_a_report_that_is_also_a_row_is_counted_once():
    dates, values = one_a_week()
    base = indicators.rolling_cot_index(values, 8)
    twice = series([D("2026-12-16")], [-9999.0])             # the frame's own row wins
    got = indicators.every_report_range_pct(base, dates, values, twice, 8, SINCE)
    alone = indicators.every_report_range_pct(base, dates, values, None, 8, SINCE)
    pd.testing.assert_series_equal(got, alone)


# ── process_lookback ──────────────────────────────────────────────────────────

def weekly_frame():
    dates, values = one_a_week()
    rng = np.random.default_rng(3)
    net = values.to_numpy()
    oi = 20000.0 + rng.integers(0, 500, len(dates))
    return pd.DataFrame({
        const.REPORT_DATE_XLS: dates,
        const.COMM_NET: net, const.LARGE_NET: -net * 0.7, const.SMALL_NET: -net * 0.3,
        const.COMM_NET_NORM: net / oi, const.LARGE_NET_NORM: -net * 0.7 / oi,
        const.SMALL_NET_NORM: -net * 0.3 / oi,
        const.COMM_PCT_OI: (net / oi * 100).round(2),
        const.OPEN_INTEREST_XLS: oi,
        const.CLOSING_PRICE: 100.0 + np.arange(len(dates)),
    })


def monday_inputs():
    idx = pd.DatetimeIndex([D("2026-12-14")])
    return pd.DataFrame({
        const.COMM_NET: [100.0], const.LARGE_NET: [-70.0], const.SMALL_NET: [-30.0],
        const.COMM_NET_NORM: [0.005], const.LARGE_NET_NORM: [-0.0035],
        const.SMALL_NET_NORM: [-0.0015], const.COMM_PCT_OI: [0.5]}, index=idx)


def test_without_superseded_reports_process_lookback_is_what_it_was():
    plain = CotIndexer.process_lookback(["8 weeks", 8], "XX", weekly_frame())
    named = CotIndexer.process_lookback(["8 weeks", 8], "XX", weekly_frame(), None)
    pd.testing.assert_frame_equal(plain, named)


def test_only_the_range_indexes_of_the_recent_rows_move():
    plain = CotIndexer.process_lookback(["8 weeks", 8], "XX", weekly_frame())
    every = CotIndexer.process_lookback(["8 weeks", 8], "XX", weekly_frame(), monday_inputs())
    assert list(plain.columns) == list(every.columns)
    pd.testing.assert_frame_equal(plain.iloc[:-1], every.iloc[:-1])
    moved = {c for c in plain.columns
             if not (plain[c].iloc[-1] == every[c].iloc[-1]
                     or (pd.isna(plain[c].iloc[-1]) and pd.isna(every[c].iloc[-1])))}
    head = const.get_lookback_header_str(["8 weeks", 8])
    assert const.COMM + head + const.IDX in moved
    assert const.COMM + head + const.IDX + const.NORMALIZED in moved
    assert const.WILLCO + head in moved
    # Means, deviations and rank correlations weight their rows: they stay weekly.
    assert not {c for c in moved if const.ZSCORE in c or const.SPEARMAN in c}
    assert every[const.COMM + head + const.IDX].iloc[-1] == round(
        (1500 - 100) / (weekly_frame()[const.COMM_NET].iloc[-8:].max() - 100) * 100)


# ── a Monday read back ────────────────────────────────────────────────────────

def legacy(dates, comm_net):
    idx = pd.DatetimeIndex(dates)
    net = np.asarray(comm_net, dtype=float)
    return pd.DataFrame({
        const.COMM_LONG_POS_XLS: 50000 + net, const.COMM_SHORT_POS_XLS: 50000.0,
        const.LARGE_LONG_POS_XLS: 30000.0, const.LARGE_SHORT_POS_XLS: 30000 + net * 0.7,
        const.SMALL_LONG_POS_XLS: 9000.0, const.SMALL_SHORT_POS_XLS: 9000 + net * 0.3,
        const.OPEN_INTEREST_XLS: 200000.0}, index=idx)


@pytest.mark.parametrize("normalized", [False, True])
def test_a_monday_reads_back_as_the_row_it_was(normalized):
    """While Monday is the newest report it is the frame's last row. Once Wednesday's
    report replaces it, `every_report_index` must return the number that row printed."""
    rng = np.random.default_rng(11)
    days = list(TUESDAYS) + [D("2026-12-14"), D("2026-12-16"), D("2026-12-21"), D("2026-12-23")]
    every = legacy(days, rng.integers(-9000, 9000, len(days)))
    back = midweek.every_report_index(every, 26, normalized=normalized)
    assert list(back.index) == [D("2026-12-14"), D("2026-12-21")]
    assert tuple(back.columns) == midweek.INDEX_COLUMNS
    cols = midweek.NORM_COLUMNS if normalized else midweek.NET_COLUMNS
    for monday in back.index:
        then = every[:monday]                         # the store as it stood that Wednesday
        values = (midweek.normalized_positions(then) if normalized
                  else midweek.net_positions(then))
        for alias, col in zip(midweek.INDEX_COLUMNS, cols):
            assert back.at[monday, alias] == indicators.calendar_range_pct(values[col], 26).iloc[-1]


def test_no_mid_week_report_is_an_empty_index():
    every = legacy(TUESDAYS, np.arange(len(TUESDAYS)))
    got = midweek.every_report_index(every, 26)
    assert got.empty and tuple(got.columns) == midweek.INDEX_COLUMNS


# ── the range itself, for a caller that has to agree with the index ───────────

@pytest.mark.parametrize("weeks", [8, 26, 52])
def test_with_nothing_superseded_the_range_is_the_row_count_window(weeks):
    dates, values = one_a_week()
    s = series(dates, values)
    lo, hi = indicators.every_report_range(s, None, weeks)
    roll = s.rolling(weeks + 1, min_periods=weeks + 1)
    pd.testing.assert_series_equal(lo, roll.min())
    pd.testing.assert_series_equal(hi, roll.max())
    pd.testing.assert_series_equal(
        indicators.every_report_range_index(s, None, weeks),
        indicators.calculate_range_index(s, window=weeks + 1))
    # An empty frame's column is "nothing superseded" too, not "score by the calendar".
    again, _ = indicators.every_report_range(s, series([], []), weeks)
    pd.testing.assert_series_equal(again, lo)


def test_the_range_takes_in_a_replaced_monday_and_only_from_the_cutover():
    dates, values = one_a_week()
    s = series(dates, values)
    monday = series([D("2026-12-14")], [100.0])
    lo, hi = indicators.every_report_range(s, monday, 8)
    plain_lo, plain_hi = indicators.every_report_range(s, None, 8)
    assert lo.iloc[-1] == 100.0 and plain_lo.iloc[-1] > 100.0
    pd.testing.assert_series_equal(lo.iloc[:-1], plain_lo.iloc[:-1])
    # The high is the calendar window's, 10-21 on: the Tuesday 8 weeks and a day back is out.
    assert hi.iloc[-1] == s[D("2026-10-27"):].max()


@pytest.mark.parametrize("weeks", [8, 26, 52])
def test_the_range_index_rounds_to_the_frames_own_index(weeks):
    """One window, two spellings: `every_report_range_pct` fills the frame's column and
    `every_report_range_index` serves a page building its own table."""
    rng = np.random.default_rng(5)
    dates = pd.DatetimeIndex(list(TUESDAYS) + [D("2026-12-16"), D("2026-12-23")])
    values = pd.Series(rng.integers(-9000, 9000, len(dates)).astype(float))
    mondays = series([D("2026-12-14"), D("2026-12-21")], [-20000.0, 20000.0])
    column = indicators.every_report_range_pct(
        indicators.rolling_cot_index(values, weeks), dates, values, mondays, weeks, SINCE)
    table = indicators.every_report_range_index(series(dates, values), mondays, weeks)
    np.testing.assert_array_equal(table.round().to_numpy()[weeks:], column.to_numpy()[weeks:])
    assert table.iloc[:weeks].isna().all()


def test_whole_history_counts_the_replaced_reports_and_keeps_its_floor():
    dates, values = one_a_week()
    s = series(dates, values)
    monday = series([D("2026-12-14")], [100.0])
    lo, hi = indicators.every_report_range(s, monday, None, min_periods=20)
    assert lo.iloc[:19].isna().all() and lo.iloc[19] == s.iloc[:20].min()
    assert lo.iloc[-1] == 100.0 and hi.iloc[-1] == s.max()
    assert lo.iloc[-2] == s.iloc[:-1].min()
    plain = indicators.calculate_range_index(s, window=len(s), min_periods=20)
    pd.testing.assert_series_equal(
        indicators.every_report_range_index(s, None, None, min_periods=20), plain)


def test_a_range_that_does_not_reach_back_is_missing_not_short():
    dates = pd.DatetimeIndex(list(TUESDAYS[-5:]) + [D("2026-12-16")])
    s = series(dates, np.arange(6.0))
    lo, _ = indicators.every_report_range(s, series([D("2026-12-14")], [-1.0]), 8)
    assert lo.isna().all()
