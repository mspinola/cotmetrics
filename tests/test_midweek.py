"""The mid-week net-position frame: what cotdata's weekly read drops, and nothing else.

Store-free: every test builds its own Legacy-shaped frame.
"""

import numpy as np
import pandas as pd
import pytest

import cotmetrics.constants as const
import cotmetrics.indicators as indicators
import cotmetrics.midweek as midweek

cot = pytest.importorskip("cotdata.cot")
if not hasattr(cot, "weekly_view"):
    pytest.skip("cotdata predates the weekly gate (ADR-0004)", allow_module_level=True)


def _legacy(dates, start=0):
    """Legacy long/short columns whose nets are easy to read back: the Commercial
    net on row i is -(start + i) * 10, the others follow from it."""
    n = len(dates)
    i = pd.Series(range(start, start + n), index=pd.DatetimeIndex(dates), dtype="int64")
    return pd.DataFrame({
        const.COMM_LONG_POS_XLS: 100 + i,
        const.COMM_SHORT_POS_XLS: 100 + i * 11,
        const.LARGE_LONG_POS_XLS: 50 + i * 8,
        const.LARGE_SHORT_POS_XLS: 50 + i,
        const.SMALL_LONG_POS_XLS: 20 + i * 3,
        const.SMALL_SHORT_POS_XLS: 20 + i * 0,
        const.OPEN_INTEREST_XLS: 1000 + i,
    })


# Two weeks before the cutover (Tuesdays), then three semiweekly weeks (Mon + Wed).
TUESDAYS = ["2026-12-01", "2026-12-08"]
MONDAYS = ["2026-12-14", "2026-12-21", "2026-12-28"]
WEDNESDAYS = ["2026-12-16", "2026-12-23", "2026-12-30"]


@pytest.fixture
def every():
    return _legacy(sorted(TUESDAYS + MONDAYS + WEDNESDAYS))


def test_midweek_rows_are_exactly_what_the_weekly_read_drops(every):
    rows = midweek.midweek_rows(every)
    assert list(rows.index) == list(pd.DatetimeIndex(MONDAYS))
    # The two answers partition the frame: nothing dropped twice, nothing lost.
    weekly = cot.weekly_view(every)
    assert len(rows) + len(weekly) == len(every)
    assert rows.index.intersection(weekly.index).empty


def test_midweek_net_is_long_minus_short_on_the_dropped_rows(every):
    net = midweek.midweek_net(every)
    assert tuple(net.columns) == midweek.NET_COLUMNS
    assert list(net.index) == list(pd.DatetimeIndex(MONDAYS))
    assert net.index.name == const.DATE
    for date in MONDAYS:
        raw = every.loc[date]
        assert net.loc[date, const.COMM_NET] == (
            raw[const.COMM_LONG_POS_XLS] - raw[const.COMM_SHORT_POS_XLS])
        assert net.loc[date, const.LARGE_NET] == (
            raw[const.LARGE_LONG_POS_XLS] - raw[const.LARGE_SHORT_POS_XLS])
        assert net.loc[date, const.SMALL_NET] == (
            raw[const.SMALL_LONG_POS_XLS] - raw[const.SMALL_SHORT_POS_XLS])


def test_the_three_nets_are_the_ones_the_weekly_frame_carries():
    """Drift alarm: the columns here must be the weekly frame's net columns, so a
    tick and the bar it sits on are the same quantity."""
    assert midweek.NET_COLUMNS == (const.COMM_NET, const.LARGE_NET, const.SMALL_NET)


def test_before_the_cutover_there_is_no_midweek():
    weekly_only = _legacy(pd.date_range("2026-09-01", periods=12, freq="7D"))
    net = midweek.midweek_net(weekly_only)
    assert net.empty
    assert tuple(net.columns) == midweek.NET_COLUMNS


def test_a_historical_monday_report_is_weekly_not_midweek():
    """Holiday weeks before the cutover were dated Monday and were the week's only
    report. They are bars, never ticks."""
    dates = ["2018-12-18", "2018-12-24", "2019-01-01", "2026-12-07"]
    assert midweek.midweek_net(_legacy(dates)).empty


def test_empty_and_missing_frames_answer_empty():
    for frame in (None, pd.DataFrame()):
        net = midweek.midweek_net(frame)
        assert net.empty
        assert tuple(net.columns) == midweek.NET_COLUMNS


def test_a_tz_aware_index_comes_back_naive(every):
    aware = every.copy()
    aware.index = aware.index.tz_localize("UTC")
    net = midweek.midweek_net(aware)
    assert net.index.tz is None
    assert list(net.index) == list(pd.DatetimeIndex(MONDAYS))


def test_string_positions_are_coerced_not_concatenated(every):
    as_text = every.astype({const.COMM_LONG_POS_XLS: str, const.COMM_SHORT_POS_XLS: str})
    assert midweek.midweek_net(as_text)[const.COMM_NET].tolist() == (
        midweek.midweek_net(every)[const.COMM_NET].tolist())


# --- the provisional index ---------------------------------------------------------

WEEKS = 26


def _weekly_series(n=80, seed=4):
    rng = np.random.default_rng(seed)
    idx = pd.date_range(end="2026-12-08", periods=n - 3, freq="7D").append(
        pd.DatetimeIndex(WEDNESDAYS))
    return pd.Series(rng.uniform(-50_000, 50_000, n).round(), index=idx)


def test_a_snapshot_equal_to_its_weeks_row_scores_that_rows_index():
    """The definition, stated as an identity: put the week's own value where the
    snapshot goes and the provisional index IS the weekly index."""
    weekly = _weekly_series()
    scored = indicators.rolling_cot_index(weekly, WEEKS)
    scored.index = weekly.index
    snaps = pd.Series([weekly[w] for w in WEDNESDAYS], index=pd.DatetimeIndex(MONDAYS))
    got = midweek.provisional_index(weekly, snaps, WEEKS)
    assert got.tolist() == [scored[w] for w in WEDNESDAYS]


def test_the_window_is_the_weeks_before_the_snapshot_and_nothing_after():
    weekly = _weekly_series()
    monday = pd.Timestamp(MONDAYS[1])
    before = weekly[weekly.index < monday].iloc[-WEEKS:]
    lo, hi = before.min(), before.max()
    snaps = pd.Series([lo - 1, hi + 1, (lo + hi) / 2], index=[monday] * 3)
    # Outside the prior range a snapshot sets the range itself: pinned at 0 or 100.
    assert midweek.provisional_index(weekly, snaps.iloc[[0]], WEEKS).iloc[0] == 0
    assert midweek.provisional_index(weekly, snaps.iloc[[1]], WEEKS).iloc[0] == 100
    assert midweek.provisional_index(weekly, snaps.iloc[[2]], WEEKS).iloc[0] == 50
    # Rewriting every LATER weekly row changes nothing: no look-ahead.
    later = weekly.copy()
    later[later.index >= monday] = 9e9
    assert midweek.provisional_index(later, snaps.iloc[[2]], WEEKS).iloc[0] == 50


def test_short_history_and_missing_snapshots_are_nan_not_zero():
    weekly = _weekly_series(n=WEEKS + 2)          # only WEEKS - 1 rows before the first Monday
    snaps = pd.Series([1.0, np.nan], index=pd.DatetimeIndex(MONDAYS[:2]))
    got = midweek.provisional_index(weekly, snaps, WEEKS)
    assert got.isna().all()
    assert midweek.provisional_index(_weekly_series(), snaps, 0).isna().all()


def test_midweek_index_scores_each_group_on_the_requested_basis(every):
    weekly_rows = cot.weekly_view(every)
    history = _legacy(pd.date_range(end="2026-11-24", periods=60, freq="7D"), start=100)
    weekly_raw = pd.concat([history, weekly_rows]).sort_index()
    full = pd.concat([history, every]).sort_index()

    for normalized, cols, derive in (
            (False, midweek.NET_COLUMNS, midweek.net_positions),
            (True, midweek.NORM_COLUMNS, midweek.normalized_positions)):
        weekly = derive(weekly_raw)
        got = midweek.midweek_index(full, weekly, WEEKS, normalized=normalized)
        assert tuple(got.columns) == midweek.INDEX_COLUMNS
        assert list(got.index) == list(pd.DatetimeIndex(MONDAYS))
        snaps = derive(midweek.midweek_rows(full))
        for alias, col in zip(midweek.INDEX_COLUMNS, cols):
            want = midweek.provisional_index(weekly[col], snaps[col], WEEKS)
            assert got[alias].tolist() == want.tolist()
            assert got[alias].between(0, 100).all()


def test_normalized_positions_is_net_over_open_interest(every):
    norm = midweek.normalized_positions(every)
    net = midweek.net_positions(every)
    for n_col, col in zip(midweek.NORM_COLUMNS, midweek.NET_COLUMNS):
        np.testing.assert_allclose(norm[n_col], net[col] / (every[const.OPEN_INTEREST_XLS] + 1e-9))


def test_midweek_index_is_empty_with_its_columns_before_the_cutover():
    weekly_only = _legacy(pd.date_range("2026-09-01", periods=12, freq="7D"))
    got = midweek.midweek_index(weekly_only, midweek.net_positions(weekly_only), WEEKS)
    assert got.empty
    assert tuple(got.columns) == midweek.INDEX_COLUMNS


def test_midweek_levels_carries_net_open_interest_and_percent(every):
    levels = midweek.midweek_levels(every)
    assert list(levels.columns) == list(midweek.LEVEL_COLUMNS)
    assert list(levels.index) == list(pd.DatetimeIndex(MONDAYS))
    assert levels.index.name == const.DATE
    rows = every.loc[pd.DatetimeIndex(MONDAYS)]
    # Net is midweek_net's, value for value: one subtraction, not two.
    pd.testing.assert_frame_equal(levels[list(midweek.NET_COLUMNS)],
                                  midweek.midweek_net(every))
    # Open interest is the report's own figure, under the weekly frame's name.
    assert levels[const.OPEN_INTEREST].tolist() == rows[const.OPEN_INTEREST_XLS].tolist()


def test_midweek_percent_of_oi_is_the_weekly_frames_arithmetic(every):
    """CotIndexer._derive_metrics, to the digit: epsilon in the denominator and two
    decimal places. A Monday percent drawn on a weekly bar must be the same quantity."""
    levels = midweek.midweek_levels(every)
    rows = every.loc[pd.DatetimeIndex(MONDAYS)]
    for pct, net in zip(midweek.PCT_COLUMNS, midweek.NET_COLUMNS):
        expected = round((levels[net] / (rows[const.OPEN_INTEREST_XLS] + 1e-9)) * 100, 2)
        assert levels[pct].tolist() == expected.tolist()
    # Commercials on the first Monday: net -20 of 1,002 contracts.
    assert levels[const.COMM_PCT_OI].iloc[0] == -2.0


def test_midweek_levels_is_empty_with_its_columns_before_the_cutover():
    weekly_only = _legacy(TUESDAYS)
    for frame in (weekly_only, weekly_only.iloc[0:0], None):
        levels = midweek.midweek_levels(frame)
        assert levels.empty
        assert list(levels.columns) == list(midweek.LEVEL_COLUMNS)


def test_zero_open_interest_does_not_raise(every):
    broken = every.copy()
    broken[const.OPEN_INTEREST_XLS] = 0
    levels = midweek.midweek_levels(broken)
    assert len(levels) == len(MONDAYS)
