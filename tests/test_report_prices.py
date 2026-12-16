"""Each report's price bar ends on the report's own day, and no old bar moves."""
import pandas as pd
import pytest

from cotmetrics import report_prices as rp


def daily(start, end):
    days = pd.bdate_range(start, end).astype("datetime64[ns]")
    close = pd.Series(range(100, 100 + len(days)), index=days, dtype="float64")
    return pd.DataFrame({"Open": close - 0.5, "High": close + 1, "Low": close - 1,
                         "Close": close})


def w_tue(px):
    return px.resample("W-TUE").agg(
        {"Open": "first", "High": "max", "Low": "min", "Close": "last"})


TUESDAYS = list(pd.date_range("2026-01-06", "2026-12-08", freq="W-TUE"))


def test_bars_through_the_last_tuesday_report_are_unchanged():
    px = daily("2026-01-01", "2026-12-31")
    bars = rp.weekly_bars(px, TUESDAYS + [pd.Timestamp("2026-12-16")])
    old = w_tue(px).loc[:"2026-12-08"]
    pd.testing.assert_frame_equal(bars.loc[:"2026-12-08"], old, check_freq=False)


def test_a_wednesday_report_gets_wednesdays_close():
    px = daily("2026-01-01", "2026-12-31")
    bars = rp.weekly_bars(px, TUESDAYS + [pd.Timestamp("2026-12-16"), pd.Timestamp("2026-12-23")])
    assert bars.loc["2026-12-16", "Close"] == px.loc["2026-12-16", "Close"]
    assert bars.loc["2026-12-23", "Close"] == px.loc["2026-12-23", "Close"]


def test_the_first_wednesday_bar_is_the_eight_days_since_the_last_tuesday():
    px = daily("2026-11-30", "2026-12-18")
    bar = rp.weekly_bars(px, [pd.Timestamp("2026-12-16")]).loc["2026-12-16"]
    week = px.loc["2026-12-09":"2026-12-16"]
    assert (bar["Open"], bar["High"], bar["Low"]) == (
        week["Open"].iloc[0], week["High"].max(), week["Low"].min())


def test_sessions_after_the_newest_report_wait_for_the_next_one():
    """Never ahead of the report: the bar cannot hold a price from after its date."""
    px = daily("2026-11-30", "2026-12-18")
    bars = rp.weekly_bars(px, TUESDAYS)
    assert bars.index[-1] == pd.Timestamp("2026-12-08")
    bars = rp.weekly_bars(px, TUESDAYS + [pd.Timestamp("2026-12-16")])
    assert bars.index[-1] == pd.Timestamp("2026-12-16")


def test_a_missing_or_shifted_report_still_prices_on_its_own_date():
    px = daily("2026-11-30", "2027-01-29")
    reports = [pd.Timestamp(d) for d in ("2026-12-16", "2026-12-30", "2027-01-19")]
    bars = rp.weekly_bars(px, reports)
    for day in reports:
        assert bars.loc[day, "Close"] == px.loc[day, "Close"]
    assert bars.loc["2026-12-30", "Open"] == px.loc["2026-12-17", "Open"]


def test_a_holiday_report_takes_the_last_close_before_it():
    px = daily("2026-11-30", "2026-12-18").drop(pd.Timestamp("2026-12-16"))
    bars = rp.weekly_bars(px, [pd.Timestamp("2026-12-16")])
    assert bars.loc["2026-12-16", "Close"] == px.loc["2026-12-15", "Close"]


def test_a_market_whose_bars_stop_or_start_at_the_change():
    assert rp.weekly_bars(daily("2026-11-02", "2026-11-20"), TUESDAYS).index[-1] == (
        pd.Timestamp("2026-11-24"))
    late = rp.weekly_bars(daily("2026-12-10", "2026-12-18"), [pd.Timestamp("2026-12-16")])
    assert list(late.index) == [pd.Timestamp("2026-12-16")]


@pytest.mark.parametrize("day, end", [
    ("2026-12-02", "2026-12-08"), ("2026-12-08", "2026-12-08"),
    ("2026-12-09", "2026-12-16"), ("2026-12-10", "2026-12-16"),
    ("2026-12-16", "2026-12-16"), ("2026-12-17", "2026-12-23"),
    ("2026-12-21", "2026-12-23")])
def test_week_ends(day, end):
    assert rp.week_ends([pd.Timestamp(day)])[0] == pd.Timestamp(end)


@pytest.mark.parametrize("unit", ["ns", "us", "ms"])
def test_week_ends_matches_the_tuesday_resample_on_history(unit):
    px = daily("2020-01-01", "2026-12-08")["Close"]
    px.index = px.index.as_unit(unit)
    by_label = px.groupby(rp.week_ends(px.index)).last()
    pd.testing.assert_series_equal(by_label, px.resample("W-TUE").last().dropna(),
                                   check_freq=False)
