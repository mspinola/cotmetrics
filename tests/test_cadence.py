"""The LATEST cadence: newest report of each week as its rows, every report in its
index windows, weekly untouched."""

import numpy as np
import pandas as pd
import pytest

import cotmetrics.cadence as cadence
import cotmetrics.constants as const
import cotmetrics.indicators as indicators
import cotmetrics.midweek as midweek
from cotmetrics.CotIndexer import CotIndexer

cot = pytest.importorskip("cotdata.cot")
if not hasattr(cot, "weekly_view"):
    pytest.skip("cotdata predates the weekly gate (ADR-0004)", allow_module_level=True)

TUESDAYS = list(pd.date_range(end="2026-12-08", periods=120, freq="7D"))
D = pd.Timestamp
PARAMS = """
years: [2020]
lookbacks: [["26 weeks", 26], ["1-years", 52]]
AssetClasses:
  - Metals:
      - {Symbol: GC, Name: Gold, NpfLookbackWeeks: 40, CmrLookbackWeeks: 30}
"""


def frame(dates):
    """A Legacy-shaped frame whose values depend on the date alone."""
    idx = pd.DatetimeIndex(sorted(dates), name=const.REPORT_DATE_XLS)
    wave = np.sin(idx.dayofyear.to_numpy() * 1.7) * 1000
    base = 5000 + wave.round()
    out = pd.DataFrame({
        const.COMM_LONG_POS_XLS: base, const.COMM_SHORT_POS_XLS: 9000 - wave.round() * 2,
        const.LARGE_LONG_POS_XLS: 4000 - wave.round(), const.LARGE_SHORT_POS_XLS: base / 2,
        const.SMALL_LONG_POS_XLS: base / 4, const.SMALL_SHORT_POS_XLS: 900.0 + wave.round() / 3,
        const.OPEN_INTEREST_XLS: 20000 + wave.round(),
        const.CONTRACT_CODE_XLS: "088691"}, index=idx)
    return out


# ── the rule ──────────────────────────────────────────────────────────────────

def kept(*dates):
    return [str(d.date()) for d in cadence.latest_rows(frame([D(x) for x in dates])).index]


def test_monday_is_the_latest_until_the_wednesday_report_replaces_it():
    assert kept("2026-12-08", "2026-12-14") == ["2026-12-08", "2026-12-14"]
    assert kept("2026-12-08", "2026-12-14", "2026-12-16") == ["2026-12-08", "2026-12-16"]


def test_a_week_with_no_wednesday_report_keeps_its_monday():
    assert kept("2026-12-16", "2026-12-21", "2026-12-28", "2026-12-30") == [
        "2026-12-16", "2026-12-21", "2026-12-30"]


def test_history_before_the_change_is_untouched():
    """Holiday Mondays were the only report of their week and stay."""
    dates = ["2024-12-30", "2025-01-07", "2025-12-29"]
    assert kept(*dates) == dates


def test_an_aware_index_is_read_the_same_way():
    every = frame([D("2026-12-14"), D("2026-12-16")]).tz_localize("UTC")
    assert len(cadence.latest_rows(every)) == 1


def test_weekly_passes_the_read_through_untouched(monkeypatch):
    calls = []
    monkeypatch.setattr("cotdata.get_cot", lambda *a, **k: calls.append((a, k)) or "frame")
    assert cadence.read_cot("GC", report="disagg") == "frame"
    assert calls == [(("GC",), {"report": "disagg"})]


def test_unknown_cadence_is_refused():
    with pytest.raises(ValueError):
        cadence.set_current("daily")


def test_cadence_cached_keeps_the_two_apart():
    @cadence.cadence_cached(8)
    def read(x):
        return f"{cadence.current_cadence()}{x}"

    with cadence.use_cadence(cadence.LATEST):
        assert read(1) == "latest1"
    assert read(1) == "weekly1"


# ── a real index over a fake store ────────────────────────────────────────────

@pytest.fixture
def store(tmp_path, monkeypatch):
    """`dates` is the store; change it to deliver a report."""
    class Store:
        dates = TUESDAYS + [D("2026-12-14")]

    def get_cot(name, report="legacy", combined=None, listing=None, *, cadence="weekly"):
        if report != "legacy":
            return pd.DataFrame()
        every = frame(Store.dates)
        return every if cadence == "all" else cot.weekly_view(every)

    days = pd.bdate_range("2024-01-01", "2026-12-31")
    close = pd.Series(np.arange(len(days), dtype=float) + 100, index=days)
    bars = pd.DataFrame({c: close for c in ("Open", "High", "Low", "Close")})
    params = tmp_path / "params.yaml"
    params.write_text(PARAMS)
    cache = tmp_path / "cache"
    monkeypatch.setattr(const, "CACHE_DIR", str(cache))
    monkeypatch.setattr("cotdata.get_cot", get_cot)
    monkeypatch.setattr("marketdata.get_bars", lambda *a, **k: bars.copy())
    monkeypatch.setattr(CotIndexer, "is_commodity_code", lambda *a: False)
    monkeypatch.setattr(CotIndexer, "has_tff_code", lambda *a: False)
    for export in ("export_cot_data_to_csv", "export_weekly_summary_results_to_csv",
                   "export_real_test_data_to_csv"):
        monkeypatch.setattr(CotIndexer, export, lambda self: None)
    monkeypatch.setattr("cotmetrics.CotIndexer.cotDatabase.latest_update_timestamp",
                        lambda: str(max(Store.dates).date()))
    monkeypatch.setattr(cadence, "_latest_enabled", True)
    Store.bars, Store.cache = bars, cache
    Store.build = staticmethod(lambda: CotIndexer(real_test_data_dir=str(tmp_path),
                                                  params_dir=str(params)))
    return Store


def newest(ix, which, lookback="52"):
    with cadence.use_cadence(which):
        return ix.get_symbols_data("Gold", lookback)


def test_latest_ends_on_monday_and_weekly_does_not(store):
    ix = store.build()
    assert newest(ix, cadence.LATEST).index[-1] == D("2026-12-14")
    assert newest(ix, cadence.WEEKLY).index[-1] == D("2026-12-08")
    with cadence.use_cadence(cadence.LATEST):
        assert ix.get_available_dates()[:2] == ["2026-12-14", "2026-12-08"]
    assert ix.get_available_dates()[0] == "2026-12-08"


@pytest.mark.parametrize("basis", const.BASIS_CHOICES)
@pytest.mark.parametrize("lookback", ["26", "52", "CMR", "NPF"])
def test_the_latest_index_is_the_provisional_one(store, lookback, basis):
    """Two routes to one number: the whole frame rebuilt with Monday as its last row, and
    `midweek_index` scoring Monday inside the weekly window."""
    ix = store.build()
    mid = ix.get_midweek_index("Gold", lookback, basis).iloc[-1]
    with cadence.use_cadence(cadence.LATEST):
        row = ix.get_symbols_data("Gold", lookback, basis).iloc[-1]
    for col in (const.COMMS_IDX, const.LRG_IDX, const.SML_IDX):
        assert row[col] == mid[col]


def test_the_latest_row_is_priced_on_its_own_day(store):
    ix = store.build()
    assert newest(ix, cadence.LATEST)[const.CLOSING_PRICE].iloc[-1] == (
        store.bars.loc["2026-12-14", "Close"])


def test_enabling_latest_changes_no_weekly_value_and_no_cache_byte(store, monkeypatch):
    both = newest(store.build(), cadence.WEEKLY)
    written = {p.name: p.read_bytes() for p in store.cache.glob("*.parquet")}
    for p in store.cache.iterdir():
        p.unlink()
    monkeypatch.setattr(cadence, "_latest_enabled", False)
    alone = newest(store.build(), cadence.WEEKLY)
    pd.testing.assert_frame_equal(both, alone)
    assert written == {p.name: p.read_bytes() for p in store.cache.glob("*.parquet")}


def test_an_index_first_built_from_a_latest_request_still_caches_weekly(store):
    """The first get_indexer() can come from a page. The cache directory is livebook's too."""
    with cadence.use_cadence(cadence.LATEST):
        store.build()
    cached = pd.read_parquet(store.cache / "GC.parquet")
    assert pd.to_datetime(cached[const.REPORT_DATE_XLS]).max() == D("2026-12-08")


def test_friday_replaces_monday_as_a_row_and_keeps_it_in_the_window(store):
    """Both views end on Wednesday's report. They are no longer one index: LATEST scores
    that row against every report in its window, the Monday it replaced included."""
    ix = store.build()
    with cadence.use_cadence(cadence.LATEST):
        wednesday_board = {(lb, basis): ix.get_symbols_data("Gold", lb, basis).iloc[-1]
                           for lb in ("26", "52", "CMR", "NPF") for basis in const.BASIS_CHOICES}
    store.dates = TUESDAYS + [D("2026-12-14"), D("2026-12-16")]
    assert ix.refresh_if_stale()
    assert ix._latest is not None
    for which in cadence.CHOICES:
        assert newest(ix, which).index[-1] == D("2026-12-16")
        assert D("2026-12-14") not in newest(ix, which).index

    # The Monday the board showed on Wednesday reads back as the same numbers.
    with cadence.use_cadence(cadence.LATEST):
        for (lb, basis), row in wednesday_board.items():
            back = ix.get_midweek_index("Gold", lb, basis).loc[D("2026-12-14")]
            for col in (const.COMMS_IDX, const.LRG_IDX, const.SML_IDX):
                assert back[col] == row[col], (lb, basis, col)


@pytest.mark.parametrize("lookback, weeks", [("26", 26), ("52", 52), ("CMR", 30), ("NPF", 40)])
def test_latest_scores_fridays_row_on_every_report_in_the_window(store, lookback, weeks):
    store.dates = TUESDAYS + [D("2026-12-14"), D("2026-12-16")]
    ix = store.build()
    every = frame(store.dates)
    net = every[const.COMM_LONG_POS_XLS] - every[const.COMM_SHORT_POS_XLS]
    window = net[D("2026-12-16") - pd.Timedelta(days=7 * weeks):]
    assert D("2026-12-14") in window.index and len(window) == weeks + 1
    want = round((net.iloc[-1] - window.min()) / (window.max() - window.min()) * 100)
    with cadence.use_cadence(cadence.LATEST):
        assert ix.get_symbols_data("Gold", lookback)[const.COMMS_IDX].iloc[-1] == want
    # WEEKLY is the row-count window on one report a week, as it always was.
    one_a_week = net.drop(D("2026-12-14")).iloc[-(weeks + 1):]
    assert newest(ix, cadence.WEEKLY, lookback)[const.COMMS_IDX].iloc[-1] == round(
        (net.iloc[-1] - one_a_week.min()) / (one_a_week.max() - one_a_week.min()) * 100)


def test_history_reads_the_same_on_both_views(store):
    store.dates = TUESDAYS + [D("2026-12-14"), D("2026-12-16")]
    ix = store.build()
    for lookback in ("26", "52", "CMR", "NPF"):
        latest, weekly = newest(ix, cadence.LATEST, lookback), newest(ix, cadence.WEEKLY, lookback)
        pd.testing.assert_frame_equal(latest.iloc[:-1], weekly.iloc[:-1])


def test_a_failed_read_of_the_replaced_reports_scores_the_rows_alone(store, monkeypatch):
    store.dates = TUESDAYS + [D("2026-12-14"), D("2026-12-16")]
    monkeypatch.setattr(CotIndexer, "_superseded_inputs", lambda *a, **k: None)
    ix = store.build()
    pd.testing.assert_frame_equal(newest(ix, cadence.LATEST), newest(ix, cadence.WEEKLY))


def test_the_replaced_reports_are_served_only_where_the_index_counted_them(store):
    ix = store.build()
    # Monday is the newest row and nothing has been replaced: the frame scored its rows alone.
    with cadence.use_cadence(cadence.LATEST):
        assert ix.get_superseded_levels("Gold") is None
    store.dates = TUESDAYS + [D("2026-12-14"), D("2026-12-16")]
    assert ix.refresh_if_stale()
    assert ix.get_superseded_levels("Gold") is None, "WEEKLY is one report a week"
    with cadence.use_cadence(cadence.LATEST):
        extra = ix.get_superseded_levels("Gold")
        assert ix.get_superseded_levels("No Such Market") is None
    assert list(extra.index) == [D("2026-12-14")]
    for cols in (midweek.NET_COLUMNS, midweek.NORM_COLUMNS, midweek.PCT_COLUMNS):
        assert set(cols) <= set(extra.columns)


@pytest.mark.parametrize("basis, column, alias", [
    (const.BASIS_RAW, const.COMM_NET, const.COMMS_IDX),
    (const.BASIS_RAW, const.SMALL_NET, const.SML_IDX),
    (const.BASIS_OI_NORM, const.COMM_NET_NORM, const.COMMS_IDX),
])
@pytest.mark.parametrize("lookback, weeks", [("26", 26), ("52", 52)])
@pytest.mark.parametrize("which", cadence.CHOICES)
def test_a_table_built_from_the_served_window_reads_what_the_frame_prints(
        store, which, lookback, weeks, basis, column, alias):
    """What a page does that carries more windows than the frame: the frame's own net
    column, the replaced reports, and `every_report_range_index`."""
    store.dates = TUESDAYS + [D("2026-12-14"), D("2026-12-16")]
    ix = store.build()
    with cadence.use_cadence(which):
        df = ix.get_symbols_data("Gold", lookback, basis)
        extra = ix.get_superseded_levels("Gold")
    table = indicators.every_report_range_index(
        df[column], None if extra is None else extra[column], weeks)
    assert table.round().iloc[-1] == df[alias].iloc[-1]
    np.testing.assert_array_equal(table.round().to_numpy()[weeks:],
                                  df[alias].to_numpy()[weeks:])


def test_no_mid_week_mark_beside_a_row_that_is_already_the_snapshot(store):
    ix = store.build()
    assert list(ix.get_midweek_levels("Gold").index) == [D("2026-12-14")]
    with cadence.use_cadence(cadence.LATEST):
        assert ix.get_midweek_levels("Gold").empty
        assert ix.get_midweek_index("Gold", "52").empty


def test_a_failed_latest_build_serves_the_weekly_index(store, monkeypatch):
    monkeypatch.setattr(CotIndexer, "_latest_differs",
                        lambda self: (_ for _ in ()).throw(OSError("mid-sync")))
    ix = store.build()
    assert newest(ix, cadence.LATEST).index[-1] == D("2026-12-08")


def test_a_process_that_never_asked_builds_one_index(store, monkeypatch):
    monkeypatch.setattr(cadence, "_latest_enabled", False)
    ix = store.build()
    assert ix._latest is None
    assert newest(ix, cadence.LATEST).index[-1] == D("2026-12-08")


def test_the_two_views_share_one_cached_frame_when_the_reports_are_the_same(store):
    store.dates = TUESDAYS
    ix = store.build()
    assert newest(ix, cadence.LATEST) is newest(ix, cadence.WEEKLY)
