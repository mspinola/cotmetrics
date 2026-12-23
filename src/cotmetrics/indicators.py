import math

import numpy as np
import pandas as pd

import cotmetrics.constants as const


def atr(df, n=14):
    high_low = df[const.HIGH_PRICE] - df[const.LOW_PRICE]
    high_close = np.abs(df[const.HIGH_PRICE] - df[const.CLOSING_PRICE].shift())
    low_close = np.abs(df[const.LOW_PRICE] - df[const.CLOSING_PRICE].shift())

    ranges = pd.concat([high_low, high_close, low_close], axis=1)
    true_range = np.max(ranges, axis=1)
    atr = true_range.rolling(window=n).mean()
    return atr


def calculate_z_score(col_to_search, lb_weeks):
    roll_mean = col_to_search.rolling(window=lb_weeks).mean()
    roll_std = col_to_search.rolling(window=lb_weeks).std()
    z_score = (col_to_search - roll_mean) / (roll_std + 1e-9)
    # infer_objects before fillna: coerce object-but-numeric to a numeric dtype
    # first, so fillna(0) doesn't trigger the deprecated silent-downcast path.
    z_score = z_score.infer_objects(copy=False).fillna(0)
    return z_score


def calculate_cot_index(col_to_search, lb_idx, cur_idx):
    range_to_search = col_to_search[lb_idx:cur_idx+1]
    min_net = range_to_search.min()
    max_net = range_to_search.max()
    cur_net = col_to_search[cur_idx]
    result = (cur_net - min_net) / (max_net - min_net + 1e-9) * 100
    result = 0 if math.isnan(result) else round(result, 0)
    return result


def rolling_cot_index(col_to_search, lb_weeks):
    """``calculate_cot_index`` at every row, in one rolling pass.

    Row i is ``calculate_cot_index(col, i - lb_weeks, i)``, a window of lb_weeks + 1
    rows, and NaN for the first lb_weeks rows (everywhere when lb_weeks < 0), which is
    where process_lookback used to write None. The per-row call this replaces did a
    pandas slice plus min and max per cell, about 2 million of them per rebuild, and
    was ~95% of the time a new COT week took to reach the site. Rolling min and max do
    no arithmetic, so the result is identical to the per-row call, not approximately
    equal; pinned in tests/test_indicators.py.

    Rounding is np.round, half-to-even, the same as the builtin round on a numpy float
    that the per-row call uses.
    """
    return _rolling_range_pct(col_to_search, lb_weeks, zero_nan=True)


def _rolling_range_pct(col_to_search, lb_weeks, zero_nan):
    if lb_weeks < 0:
        return pd.Series(np.nan, index=col_to_search.index)
    s = pd.Series(col_to_search.to_numpy(dtype=float))
    # min_periods=1 counts non-NaN observations, so an all-NaN window gives NaN and a
    # partly-NaN one skips the gaps: pandas' Series.min/max on the slice, exactly.
    roll = s.rolling(window=lb_weeks + 1, min_periods=1)
    lo = roll.min()
    hi = roll.max()
    result = (s - lo) / (hi - lo + 1e-9) * 100
    if zero_nan:
        result = result.fillna(0)
    result = np.round(result, 0)
    result.iloc[:lb_weeks] = np.nan
    result.index = col_to_search.index
    return result


def calculate_spearman_correlation(closing_price_col, pos_col, lb_weeks, nan_val=0.0):
    corrs = []
    for i in range(len(closing_price_col)):
        if i < lb_weeks - 1:
            corrs.append(nan_val)
        else:
            w_price = closing_price_col.iloc[i - lb_weeks + 1 : i + 1]
            w_pos = pos_col.iloc[i - lb_weeks + 1 : i + 1]

            # Extract valid overlapping pairs
            valid_mask = w_price.notna() & w_pos.notna()
            w_price_valid = w_price[valid_mask]
            w_pos_valid = w_pos[valid_mask]

            # Avoid covariance and zero-variance warnings by validating the slice
            if len(w_price_valid) < 2 or w_price_valid.nunique() <= 1 or w_pos_valid.nunique() <= 1:
                corr = 0.0
            else:
                corr = w_price_valid.rank().corr(w_pos_valid.rank())

            corrs.append(nan_val if pd.isna(corr) else corr)
    return pd.Series(corrs, index=closing_price_col.index)


def _pure_numpy_rank_2d(A):
    """Average-method ranks along axis 1, by sorting each row.

    Replaces a broadcast compare (every value against every other in its row), which
    was O(L^2) per row in time and in memory: at the 216-week custom lookbacks some
    markets carry, one call built two ~75M-cell arrays, and the rolling Spearman was
    most of a rebuild on the VPS. Sorting is O(L log L).

    Same ranks exactly, not approximately. A run of equal values occupying sorted
    positions first..last (0-based) gets 1 + (first + last) / 2, which is the old
    formula's 1 + less + (equal - 1) / 2 with less = first and equal = last - first + 1.
    Both are half-integers, so there is no rounding either way. Rows must not contain
    NaN (the caller only passes clean windows); _pure_numpy_rank_1d keeps the
    broadcast form for the few NaN-bearing windows and is the reference in the tests.
    """
    m, L = A.shape
    order = np.argsort(A, axis=1, kind="stable")
    s = np.take_along_axis(A, order, axis=1)
    # starts[:, j]: position j opens a new run of equal values; ends[:, j]: closes one.
    starts = np.ones((m, L), dtype=bool)
    starts[:, 1:] = s[:, 1:] != s[:, :-1]
    ends = np.ones((m, L), dtype=bool)
    ends[:, :-1] = starts[:, 1:]
    pos = np.arange(L)
    first = np.maximum.accumulate(np.where(starts, pos, 0), axis=1)
    last = np.minimum.accumulate(np.where(ends, pos, L - 1)[:, ::-1], axis=1)[:, ::-1]
    ranks = np.empty((m, L), dtype=float)
    np.put_along_axis(ranks, order, 1.0 + (first + last) / 2.0, axis=1)
    return ranks


def _pure_numpy_rank_1d(x):
    # Broadcast compare to rank 1D array (handling ties via average method)
    less_matrix = x[:, None] > x
    equal_matrix = x[:, None] == x
    less_count = less_matrix.sum(axis=-1)
    equal_count = equal_matrix.sum(axis=-1)
    return 1.0 + less_count + 0.5 * (equal_count - 1)


def calculate_spearman_correlation_vectorized(df, price_col, pos_col, lb_weeks, fallback_val=np.nan):
    """
    Vectorized, high-performance rolling Spearman Rank Correlation using pure NumPy.
    Every window with no NaN in it goes through sliding window strides in one pass;
    only the windows that hold a NaN take the per-row loop, which drops the gaps to
    match pandas NaN handling. Does not require scipy or external rank packages.

    The split is per WINDOW, not per series. It used to be per series, so a single NaN
    anywhere sent every row down the loop, and a COT history that predates its price
    bars always has leading NaN prices: every market took the loop, and this was most
    of a rebuild once the index loop was vectorized. The two paths give identical
    values, not merely close ones: tie-averaged ranks of a full window always average
    exactly (L + 1) / 2, so every centered term is a multiple of 0.5 and every sum is
    exact whichever path adds it up.
    """
    prices = df[price_col].to_numpy(dtype=float)
    positions = df[pos_col].to_numpy(dtype=float)
    n = len(prices)

    if n < lb_weeks:
        return pd.Series(np.full(n, fallback_val), index=df.index)

    corrs = np.full(n, fallback_val, dtype=float)

    # Window w covers rows w .. w + lb_weeks - 1 and lands on row w + lb_weeks - 1.
    valid = ~np.isnan(prices) & ~np.isnan(positions)
    shape = (n - lb_weeks + 1, lb_weeks)
    valid_2d = np.lib.stride_tricks.sliding_window_view(valid, lb_weeks)
    clean = valid_2d.all(axis=-1)

    if clean.any():
        prices_2d = np.lib.stride_tricks.as_strided(
            prices, shape=shape, strides=(prices.strides[0], prices.strides[0]))[clean]
        pos_2d = np.lib.stride_tricks.as_strided(
            positions, shape=shape, strides=(positions.strides[0], positions.strides[0]))[clean]

        ranks_price = _pure_numpy_rank_2d(prices_2d)
        ranks_pos = _pure_numpy_rank_2d(pos_2d)

        mean_price = ranks_price.mean(axis=-1, keepdims=True)
        mean_pos = ranks_pos.mean(axis=-1, keepdims=True)

        p_centered = ranks_price - mean_price
        pos_centered = ranks_pos - mean_pos

        cov = (p_centered * pos_centered).sum(axis=-1)
        var_p = (p_centered ** 2).sum(axis=-1)
        var_pos = (pos_centered ** 2).sum(axis=-1)

        den = np.sqrt(var_p * var_pos)
        with np.errstate(divide='ignore', invalid='ignore'):
            # Zero-variance (degenerate) windows have an undefined correlation ->
            # fallback (NaN by default so the plot draws a gap rather than a flat 0).
            corr = np.where(den > 0, cov / den, fallback_val)

        corrs[np.flatnonzero(clean) + lb_weeks - 1] = corr

    # Optimized NumPy loop over only the windows that hold a NaN (drops the gaps
    # dynamically, matching pandas).
    for w in np.flatnonzero(~clean):
        i = w + lb_weeks - 1
        w_price = prices[w : i + 1]
        w_pos = positions[w : i + 1]

        mask = ~np.isnan(w_price) & ~np.isnan(w_pos)
        wp = w_price[mask]
        wpos = w_pos[mask]

        if len(wp) < 2 or wp.min() == wp.max() or wpos.min() == wpos.max():
            continue

        r_price = _pure_numpy_rank_1d(wp)
        r_pos = _pure_numpy_rank_1d(wpos)

        mx = r_price.mean()
        my = r_pos.mean()
        xm, ym = r_price - mx, r_pos - my
        r_num = np.dot(xm, ym)
        r_den = np.sqrt(np.dot(xm, xm) * np.dot(ym, ym))

        corrs[i] = fallback_val if r_den == 0 else r_num / r_den

    return pd.Series(corrs, index=df.index)


def calculate_liquidity_strain_ratio_index(comm_net_col, large_net_col, lb_weeks):
    """
    Calculates the Liquidity Strain Ratio (LSR) Index to quantify structural crowding.

    This metric measures the physical contract leverage of speculative trend-followers
    against the baseline absorption capacity of commercial hedgers. By evaluating the
    ratio of Non-Commercial net positions to the absolute mass of Commercial net
    positions, it identifies regimes where speculative liquidity demand is severely
    straining or outgrowing institutional liquidity supply.

    The resulting raw ratio is normalized into a rolling Z-score to create a
    bounded, cross-asset indicator.

    Mathematical Mechanics:
        - High Positive Z-Score: Speculators are heavily net long while commercial
          capacity is relatively flat or shrinking (Extreme Long Crowding).
        - High Negative Z-Score: Speculators are heavily net short while commercial
          capacity is relatively flat or shrinking (Extreme Short Crowding).
        - Near Zero: Speculative positioning is flowing safely within normal historical
          limits, or commercials have scaled up open interest to absorb the momentum.

    Args:
        comm_net_col (pd.Series): The net position column for Commercial traders.
        large_net_col (pd.Series): The net position column for Non-Commercials.
        lb_weeks (int): The lookback window in weeks for the rolling Z-score normalization.

    Returns:
        pd.Series: A rolling Z-score representing the directional Liquidity Strain Ratio Index.
    """
    # Add 1.0 contract instead of 1e-9 to prevent mathematically exploding floats
    # when commercial positioning is exactly 0 (e.g. in some Crypto or soft markets).
    # Since normal positioning is in the tens of thousands, a 1.0 offset is statistically invisible.
    liquidty_strain = large_net_col / (comm_net_col.abs() + 1.0)
    return calculate_z_score(liquidty_strain, lb_weeks)


def calculate_price_hedging_divergence(df: pd.DataFrame, close_col: str, comm_net_col: str, velocity_window: int = 3, macro_window: int = 26) -> pd.Series:
    """
    Calculates PRICE_HEDGING_DIVERGENCE: The kinetic friction between immediate price momentum
    and commercial accumulation/distribution rates.

    Args:
        df (pd.DataFrame): DataFrame containing price and COT data.
        close_col (str): The column name for the asset's closing price.
        comm_net_col (str): The column name for the Commercial Net position.
        velocity_window (int): Lookback period for immediate rate-of-change (default 3 weeks).
        macro_window (int): The rolling window to normalize the Z-scores (default 26 or 52 weeks).

    Returns:
        pd.Series: The TENSION_VELOCITY metric as a bounded Z-Score.
    """

    # Helper function to generate safe rolling Z-scores, preventing division by zero
    def safe_zscore(series: pd.Series, window: int) -> pd.Series:
        rolling_mean = series.rolling(window=window, min_periods=4).mean()
        rolling_std = series.rolling(window=window, min_periods=4).std()
        # Fallback to a small number (0.05) if std is 0 to avoid NaNs during flatlines
        safe_std = np.where((rolling_std > 0) & (rolling_std.notna()), rolling_std, 0.05)
        return (series - rolling_mean) / safe_std

    # Step 1: Standardized Price Velocity
    # Measures the immediate directional momentum of the asset
    price_roc = df[close_col] - df[close_col].shift(velocity_window)
    price_vel_z = safe_zscore(price_roc, macro_window)

    # Step 2: Standardized Commercial Velocity
    # Measures the immediate accumulation/distribution rate of the smart money
    comm_roc = df[comm_net_col] - df[comm_net_col].shift(velocity_window)
    comm_vel_z = safe_zscore(comm_roc, macro_window)

    # Step 3: Raw Tension (The Kinetic Mismatch)
    # E.g., If price drops (-2.0 Z) but commercials violently buy (+2.0 Z),
    # the mismatch is (+2.0) - (-2.0) = +4.0 (A massive Bull Coil)
    price_hedging_divergence_raw = comm_vel_z - price_vel_z

    # Step 4: Final Macro Normalization
    # Converts the raw divergence back into a clean -2.0 to +2.0 scale for the ML model
    price_hedging_divergence_z = safe_zscore(price_hedging_divergence_raw, macro_window)

    return pd.Series(price_hedging_divergence_z, index=df.index).fillna(0.0)


def calculate_momentum_index(col_to_search, periods=None):
    """Point change on a 0-100 index over `periods` weekly reports.

    Not a rate of change: a percentage move on a bounded index is distorted at the
    ends, where 5 -> 10 is +100% but only +5 points. Defaults to MOMENTUM_PERIOD;
    pass 1 for the week-over-week delta the movers leaderboard ranks on.
    """
    result = col_to_search - col_to_search.shift(
        const.MOMENTUM_PERIOD if periods is None else periods
    )
    # infer_objects before fillna: coerce object-but-numeric to a numeric dtype
    # first, so fillna(0) doesn't trigger the deprecated silent-downcast path.
    result = result.infer_objects(copy=False).fillna(0)
    return result


def calculate_range_index(series, window=52, min_periods=None):
    """Vectorised rolling min-max range index, 0-100 (Keenan's OBOS Positioning-Component
    transform): 100 * (x - rolling_min) / (rolling_max - rolling_min).

    Same math as ``calculate_cot_index``/``calculate_willco`` but computed over the whole
    series in one pass (rolling window) instead of a single (lb_idx, cur_idx) slice, so it
    is cheap to build at cache time. Early rows with insufficient history stay NaN, which
    downstream boolean thresholds (``>= 75``) treat as False (no signal) — the safe default.

    Args:
        series (pd.Series): the metric to normalise (e.g. gross Concentration %).
        window (int): rolling lookback in weeks (Keenan default 52 = one year).
        min_periods (int|None): min observations before emitting a value; defaults to window.

    Returns:
        pd.Series: range index in [0, 100], NaN until ``min_periods`` history exists.
    """
    if min_periods is None:
        min_periods = window
    roll = series.rolling(window=window, min_periods=min_periods)
    lo = roll.min()
    hi = roll.max()
    span = (hi - lo)
    # Where span == 0 (flat window) the metric is degenerate; return NaN (→ no signal).
    idx = (series - lo) / span.where(span > 0) * 100
    return idx


def calculate_willco(col_to_search, lb_idx, cur_idx):
    # We find the rolling min and max of the Commercial Normalized Net position
    oi_min = col_to_search.iloc[lb_idx:cur_idx+1].min()
    oi_max = col_to_search.iloc[lb_idx:cur_idx+1].max()
    cur_normalized_net = col_to_search.iloc[cur_idx]
    willco = round((cur_normalized_net - oi_min) / (oi_max - oi_min + 1e-9) * 100)
    return int(willco)


def rolling_willco(col_to_search, lb_weeks):
    """``calculate_willco`` at every row, in one rolling pass; see rolling_cot_index.

    Differs from the COT index only in not zeroing a NaN: the per-row call raises on
    one (int(nan)), so a NaN here is a row the old loop could never have produced.
    """
    return _rolling_range_pct(col_to_search, lb_weeks, zero_nan=False)


def calendar_range_pct(values, lb_weeks, zero_nan=True):
    """``_rolling_range_pct`` on a CALENDAR window, over a date-indexed series.

    Each observation is scored against every observation in the ``lb_weeks * 7`` days
    ending on its own date, both ends included, however many that is. On one report a
    week, seven days apart, that is the same ``lb_weeks + 1`` rows the row-count window
    holds and the result is identical (pinned in tests/test_every_report.py). They part
    when reports come twice a week: this window keeps its span and gains rows, where a
    row count keeps its rows and loses half its span.

    The cutoff is exact to the day, and that has a consequence worth knowing. A report
    dated Wednesday counts back to a Wednesday, so the Tuesday report ``lb_weeks`` weeks
    and a day earlier is out, although the Monday report two days before still held it.
    It is the published CMR workbook's rule (``startD = end - weeks * 7``), and matching
    that is why it is not padded here.

    NaN where the series does not reach back to the window's start, the calendar form of
    the row-count rule's "first ``lb_weeks`` rows".

    ``values`` must be indexed by a sorted, tz-naive DatetimeIndex. Returns a Series on
    that index.
    """
    s = pd.Series(np.asarray(values, dtype=float), index=pd.DatetimeIndex(values.index))
    if lb_weeks < 0 or s.empty:
        return pd.Series(np.nan, index=s.index)
    span = pd.Timedelta(days=7 * int(lb_weeks))
    roll = s.rolling(span, closed="both", min_periods=1)
    lo = roll.min()
    hi = roll.max()
    result = (s - lo) / (hi - lo + 1e-9) * 100
    if zero_nan:
        result = result.fillna(0)
    result = np.round(result, 0)
    result[s.index - span < s.index[0]] = np.nan
    return result


def every_report_range_pct(base, dates, values, superseded, lb_weeks, since, zero_nan=True):
    """A one-row-a-week index column with its recent rows rescored on every report.

    ``base`` is the column the row-count window produced for a frame holding one report
    a week (``rolling_cot_index`` or ``rolling_willco``), ``dates`` and ``values`` that
    frame's report dates and the quantity being scored, and ``superseded`` the same
    quantity for the reports the frame's rows REPLACED (a Monday snapshot once Friday's
    report is in), by date. Rows dated on or after ``since`` are rescored by
    ``calendar_range_pct`` over the union of the two; earlier rows are returned as they
    came.

    Only from ``since`` on purpose. Before the first twice-weekly report the two windows
    hold the same rows except around a holiday-shifted report date, and a view that is
    meant to add the mid-week reports should not also restate a decade of history by a
    point here and there.
    """
    when = pd.DatetimeIndex(pd.to_datetime(dates))
    if when.tz is not None:
        when = when.tz_localize(None)
    late = np.asarray(when >= since)
    if not late.any():
        return base
    own = pd.Series(np.asarray(values, dtype=float), index=when)
    parts = [own]
    if superseded is not None and len(superseded):
        extra = pd.Series(np.asarray(superseded, dtype=float),
                          index=pd.DatetimeIndex(superseded.index))
        parts.append(extra[~extra.index.isin(when)])
    union = pd.concat(parts)
    union = union[~union.index.duplicated(keep="first")].sort_index()
    scored = calendar_range_pct(union, lb_weeks, zero_nan=zero_nan)
    out = base.to_numpy(dtype=float, copy=True)
    out[late] = scored.reindex(when[late]).to_numpy()
    return pd.Series(out, index=base.index)


def every_report_range(values, superseded, weeks, since=None, min_periods=None):
    """The low and high each row of a one-report-a-week series is ranged against.

    The window behind the frame's own 0-100 indexes, in the units of the series, for
    anything that has to agree with them: a band drawn behind the positions, or a
    second index over a window the frame does not carry. Same rule as
    ``every_report_range_pct``, stated once more because that one returns the score and
    this one the range.

    ``values`` is the series by report date. ``weeks`` is the lookback; None is the whole
    history up to each row. ``superseded`` is the same quantity for the reports the
    series' rows replaced, by date (``CotIndexer.get_superseded_levels``).

    With ``superseded`` None or empty this is the row-count window, ``weeks + 1`` rows
    and as many required (``min_periods`` overrides the requirement, and is the floor
    of the whole-history form). Given, rows dated on or after ``since`` (the first
    twice-weekly report when None) are ranged over every report in the ``weeks * 7``
    days ending on their own date, the superseded ones included, and are NaN where the
    reports do not reach back that far. Earlier rows are the row-count window either
    way, so history is not restated.

    Returns ``(low, high)``, two Series on ``values``' index.
    """
    when = pd.DatetimeIndex(values.index)
    if when.tz is not None:
        when = when.tz_localize(None)
    s = pd.Series(np.asarray(values, dtype=float), index=when)
    if weeks is None:
        need = 1 if min_periods is None else int(min_periods)
        roll = s.expanding(min_periods=need)
    else:
        window = int(weeks) + 1
        need = window if min_periods is None else int(min_periods)
        roll = s.rolling(window=window, min_periods=need)
    lo, hi = roll.min(), roll.max()

    if superseded is not None and len(superseded):
        if since is None:
            from cotdata.cot import SEMIWEEKLY_FROM as since
        late = np.asarray(when >= since)
        if late.any():
            extra = pd.Series(np.asarray(superseded, dtype=float),
                              index=pd.DatetimeIndex(superseded.index))
            union = pd.concat([s, extra[~extra.index.isin(when)]])
            union = union[~union.index.duplicated(keep="first")].sort_index()
            if weeks is None:
                every = union.expanding(min_periods=1)
                enough = np.asarray(s.notna().cumsum() >= need)
            else:
                span = pd.Timedelta(days=7 * int(weeks))
                every = union.rolling(span, closed="both", min_periods=1)
                enough = np.asarray(when - span >= union.index[0])
            for edge, scored in ((lo, every.min()), (hi, every.max())):
                wide = scored.reindex(when).to_numpy()
                edge[late] = np.where(enough, wide, np.nan)[late]

    return lo.set_axis(values.index), hi.set_axis(values.index)


def every_report_range_index(values, superseded, weeks, since=None, min_periods=None):
    """``calculate_range_index`` on the window ``every_report_range`` describes.

    Unrounded, and NaN on a flat window, as ``calculate_range_index`` is. With no
    superseded reports it IS ``calculate_range_index(values, weeks + 1, min_periods)``.
    With them, a row from the first twice-weekly report on rounds to the frame's own
    index column for the same lookback (``process_lookback``), which is the point: a
    page that builds its own multi-window table reads the same number the frame prints.
    """
    lo, hi = every_report_range(values, superseded, weeks, since=since,
                                min_periods=min_periods)
    span = hi - lo
    return (values.astype(float) - lo) / span.where(span > 0) * 100


# ── Breadth zones and regimes (vendor-published series, published cutoffs) ─────────────
#
# These classify daily breadth series that marketdata's ``series`` domain carries from
# TradingView (cot-analyzer docs/design/tradingview-breadth-scoping.md). They are NOT
# range indices: the zone edges are absolute, calibrated by the source on the vendor's
# own scale, and re-normalising them against a trailing window would replace the
# published cutoffs with ones the window happened to produce. Nothing here has been
# through the evaluation ladder or crucible; a zone label is a published cutoff
# restated, not a verdict. The AGI rulebook (agi/docs/02-RULES.md, M-01 and M-07) and
# the June 2026 Swing Trading Guide (SWG) are the sources, quoted where the numbers
# come from. A reference implementation in fractions lives in that private repo
# (agi/metrics.py); this one is in the vendor's PERCENT units, 0 to 100, because that
# is what the store carries and what every other 0-100 quantity in this module uses.

# M-07, SWG: "% of Nasdaq stocks above their 5-day MA", TradingView INDEX:NCFD. The
# guide gives the zones in deliberately approximate terms ("roughly the 35-60 area",
# "below roughly 20-25"). They are reproduced at the stated edges and NOT tightened
# into a partition: 20-35 and 60-80 are genuinely unnamed in the source, and naming
# them would invent a position at exactly the boundaries where the call is hardest.
#
# The fear edge is 20 since 2026-11-18. The guide's "roughly 20-25" was first read at
# its upper end (25). Caruso's own member dashboard ("Market Conditions", 2026-11-17)
# draws the FEAR extreme at 20, and the author's own chart outranks a reading of his
# approximate prose, so the edge follows it. Readings from 20 up to 25 were fear and
# are now the unnamed gap; a print rising out of fear is "recovery" from 20, not 25.
FOMO_EXHAUSTION_MIN = 80.0        # "A. FOMO > 80: buying exhaustion"
FOMO_NEUTRAL = (35.0, 60.0)       # "B. 35-60 neutral: constructive backdrop"
FOMO_FEAR_MAX = 20.0              # "C. Fear": the dashboard's FEAR extreme, under 20
FOMO_ZONES = ("exhaustion", "neutral", "fear", "recovery")


def _check_percent(values, what):
    """Refuse a breadth reading outside 0-100. The published series is a percent; a
    fraction (0.48 for 48%) is the easy silent mistake, and it cannot be detected
    from the value alone (0.48% is a real, if rare, reading), so the guard is the
    range and the docstrings carry the unit."""
    arr = np.asarray(values, dtype=float)
    finite = arr[~np.isnan(arr)]
    if finite.size and (finite.min() < 0 or finite.max() > 100):
        raise ValueError(
            f"{what} must be a percent in 0-100, got values in "
            f"[{finite.min():g}, {finite.max():g}]. The published series is a percent; "
            f"do not divide it by 100.")


def fomo_zone(value, previous=None):
    """M-07: the SWG zone of one FOMO reading, in PERCENT (48.05, not 0.4805).

    ``previous`` is the prior session's reading and is needed for the fourth zone:
    "positive recovery" is a DIRECTION, not a level ("fear beginning to reverse"), so
    it cannot be read off a single value. Without ``previous`` a reading climbing out
    of fear is reported as the unnamed gap it sits in, never guessed at.

    Returns ``"exhaustion"``, ``"neutral"``, ``"fear"``, ``"recovery"``, or ``None``
    for a reading the source does not name (the 20-35 and 60-80 gaps) or a missing
    reading. Order of tests matters and follows the source: a reading still below the
    fear edge is fear even when rising, so recovery starts on the first close at or
    above it.
    """
    if value is None or value != value:
        return None
    _check_percent([value], "FOMO")
    if value >= FOMO_EXHAUSTION_MIN:
        return "exhaustion"
    if value < FOMO_FEAR_MAX:
        return "fear"
    if (previous is not None and previous == previous
            and previous < FOMO_FEAR_MAX and value > previous):
        return "recovery"
    if FOMO_NEUTRAL[0] <= value <= FOMO_NEUTRAL[1]:
        return "neutral"
    return None


def fomo_zones(series):
    """``fomo_zone`` over a daily series, each reading's ``previous`` being the prior
    row. Returns an object Series of zone labels and ``None``, same index. The series
    must be daily and in session order: the recovery test compares consecutive rows,
    and a weekly collapse would compare readings a week apart, which is not the
    source's "beginning to reverse".
    """
    s = pd.Series(series, dtype=float)
    _check_percent(s.values, "FOMO")
    prev = s.shift(1)
    exhaustion = s >= FOMO_EXHAUSTION_MIN
    fear = s < FOMO_FEAR_MAX
    named = exhaustion | fear
    recovery = ~named & prev.notna() & (prev < FOMO_FEAR_MAX) & (s > prev)
    neutral = ~named & ~recovery & (s >= FOMO_NEUTRAL[0]) & (s <= FOMO_NEUTRAL[1])
    out = pd.Series([None] * len(s), index=s.index, dtype=object)
    out[exhaustion.values] = "exhaustion"
    out[fear.values] = "fear"
    out[recovery.values] = "recovery"
    out[neutral.values] = "neutral"
    return out


# M-01: "Net Highs/Lows = daily count of new 52-week highs minus new 52-week lows.
# Trend confirmed by 3 consecutive days in one direction; neither => neutral."
# Canonical implementation is Caruso's own Pine script (agi/indicators/
# nasdaq_net_highs.pine): net = HIGQ - LOWQ; threeUp = net>0 and net[1]>0 and
# net[2]>0; threeDown symmetric. A ROLLING condition, not a latching state machine:
# the regime is "up" on exactly the sessions where the last three nets were all
# positive, and lapses the session one of them is not.
NET_HIGHS_CONFIRM_DAYS = 3


def net_highs_regime(net, days=NET_HIGHS_CONFIRM_DAYS):
    """M-01: ``"up"`` where the last ``days`` nets are all positive, ``"down"`` where
    all negative, ``None`` otherwise (mixed, a zero, or too little history). ``net``
    is the daily new-highs-minus-new-lows count in session order. Object Series,
    same index.
    """
    s = pd.Series(net, dtype=float)
    ups = (s > 0).astype(int).rolling(days, min_periods=days).sum() == days
    downs = (s < 0).astype(int).rolling(days, min_periods=days).sum() == days
    out = pd.Series([None] * len(s), index=s.index, dtype=object)
    out[ups.values] = "up"
    out[downs.values] = "down"
    return out


# ── Credit (removed 2026-11-20) ────────────────────────────────────────────────────────
#
# The Python side of npf's credit_xray.pine lived here from 0.16.0: the 0-100 credit
# appetite gauge (removed in 0.17.0, a genuine null in agi docs/96-98), then
# ``credit_gap``, ``credit_divergence`` and Pine's ``percent_rank`` (removed in 0.18.0,
# with no caller left once cot-analyzer dropped its card). The Pine pane is the live
# implementation. One finding worth keeping if this comes back: TradingView's
# ``ta.percentile_linear_interpolation`` is numpy's HAZEN rule, not its default
# ``linear`` (measured 2026-11-15, threshold 0.83171 against TradingView's 0.83170, where
# ``linear`` gave 0.78684). The code and its tests are in cotmetrics #58 and #61.
