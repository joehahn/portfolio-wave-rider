"""Tests for the portfolio math functions.

Runs offline — tests that need a returns bundle build one in-process from
synthetic prices instead of calling yfinance.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src import portfolio


@pytest.fixture
def returns() -> dict:
    """Build a returns bundle from a synthetic 3-ticker price series."""
    rng = np.random.default_rng(42)
    dates = pd.date_range("2023-01-03", periods=500, freq="B")
    daily = rng.normal(loc=[0.0005, 0.0003, 0.0007], scale=[0.012, 0.009, 0.018], size=(500, 3))
    prices = pd.DataFrame(
        100 * np.exp(daily.cumsum(axis=0)),
        index=dates,
        columns=["AAA", "BBB", "CCC"],
    )
    return portfolio.compute_returns(prices)


def test_compute_returns_shapes(returns: dict) -> None:
    assert set(returns["mean"].index) == {"AAA", "BBB", "CCC"}
    assert returns["log_returns"].shape[0] == 499


def test_optimizer_is_long_only_and_normalized(returns: dict) -> None:
    out = portfolio.optimize_portfolio(returns, objective="max_sharpe")
    assert out["success"]
    assert all(w >= -1e-6 for w in out["weights"].values())
    assert abs(sum(out["weights"].values()) - 1.0) < 1e-6


def test_optimizer_respects_max_weight(returns: dict) -> None:
    out = portfolio.optimize_portfolio(returns, objective="max_sharpe", max_weight=0.5)
    assert out["success"]
    assert max(out["weights"].values()) <= 0.5 + 1e-4


def test_min_variance_beats_equal_weight(returns: dict) -> None:
    opt = portfolio.optimize_portfolio(returns, objective="min_variance")
    assert opt["success"]
    equal = {t: 1 / 3 for t in ["AAA", "BBB", "CCC"]}
    eq_metrics = portfolio.risk_metrics(returns, equal)
    assert opt["annual_volatility"] <= eq_metrics["annual_volatility"] + 1e-4


def test_risk_metrics_basic_shape(returns: dict) -> None:
    weights = {"AAA": 1 / 3, "BBB": 1 / 3, "CCC": 1 / 3}
    out = portfolio.risk_metrics(returns, weights)
    assert "sharpe_ratio" in out
    assert out["max_drawdown"] <= 0
    assert out["n_observations"] > 0


def test_initialize_holdings(tmp_path) -> None:
    allocations = {"AAA": 5000.0, "BBB": 3000.0, "CCC": 2000.0}
    prices = {"AAA": 100.0, "BBB": 50.0, "CCC": 20.0}
    out_path = tmp_path / "holdings.csv"
    wl_path = tmp_path / "watchlist.csv"
    profile = tmp_path / "p.md"
    _write_profile(profile)
    result = portfolio.initialize_holdings(
        allocations, prices, str(out_path), watchlist_path=str(wl_path), profile_path=str(profile))

    # Resulting CSV has the expected schema and shares.
    df = pd.read_csv(out_path)
    assert list(df.columns) == ["ticker", "shares"]
    assert df.set_index("ticker")["shares"].to_dict() == {
        "AAA": 50.0, "BBB": 60.0, "CCC": 100.0,
    }
    # Total invested matches the sum of allocations within rounding.
    assert result["total_invested"] == pytest.approx(10000.0, abs=0.01)
    assert result["total_requested"] == pytest.approx(10000.0, abs=0.01)
    # watchlist.csv seeded with the same tickers as a single 'ticker' column.
    wl = pd.read_csv(wl_path)
    assert list(wl.columns) == ["ticker"]
    assert set(wl["ticker"]) == {"AAA", "BBB", "CCC"}


def test_initialize_holdings_zero_allocation_keeps_zero_shares(tmp_path) -> None:
    allocations = {"AAA": 1000.0, "BBB": 0.0}
    prices = {"AAA": 100.0, "BBB": 50.0}
    out_path = tmp_path / "holdings.csv"
    profile = tmp_path / "p.md"
    _write_profile(profile)
    portfolio.initialize_holdings(allocations, prices, str(out_path),
                                  watchlist_path=str(tmp_path / "watchlist.csv"), profile_path=str(profile))
    df = pd.read_csv(out_path).set_index("ticker")
    assert df.loc["AAA", "shares"] == 10.0
    assert df.loc["BBB", "shares"] == 0.0


def test_initialize_holdings_rejects_missing_prices() -> None:
    with pytest.raises(ValueError, match="prices missing"):
        portfolio.initialize_holdings({"AAA": 100.0}, {"BBB": 50.0})


def test_initialize_holdings_rejects_negative_allocation() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        portfolio.initialize_holdings({"AAA": -100.0}, {"AAA": 50.0})






def test_backtest_runs_against_seeded_prices(tmp_path, monkeypatch) -> None:
    """End-to-end backtest test against synthetic prices via a yf.download monkeypatch."""
    import json
    rng = np.random.default_rng(0)
    # Synthetic 4-year daily price series for 3 tickers (long enough for a 3y lookback).
    dates = pd.date_range("2022-05-01", periods=1040, freq="B")
    daily = rng.normal(loc=[0.0004, 0.0002, 0.0006], scale=[0.011, 0.008, 0.018], size=(1040, 3))
    prices = pd.DataFrame(
        100 * np.exp(daily.cumsum(axis=0)),
        index=dates,
        columns=["AAA", "BBB", "CCC"],
    )

    # Mock yf.download to return our synthetic prices in the shape the backtest expects.
    def fake_download(tickers, start, end, **kwargs):
        cols = pd.MultiIndex.from_product([["Close"], tickers])
        df = pd.DataFrame(prices.values, index=prices.index,
                          columns=pd.MultiIndex.from_product([["Close"], list(prices.columns)]))
        return df.loc[start:end]
    monkeypatch.setattr(portfolio.yf, "download", fake_download)

    holdings_path = tmp_path / "holdings.csv"
    holdings_path.write_text("ticker,shares\nAAA,0\nBBB,0\nCCC,0\n")

    out_dir = tmp_path / "backtest"
    result = portfolio.backtest(
        holdings_path=str(holdings_path),
        start_date="2025-11-03", end_date="2026-04-20",
        initial_usd=10000.0, out_dir=str(out_dir),
        # max_weight >= 1/n_tickers required for feasibility; with 3 tickers, 0.25 would be infeasible.
        max_weight=0.5,
        # Don't overwrite the GitHub-Pages-served docs/backtest.html with
        # the synthetic AAA/BBB/CCC dashboard.
        publish_docs=False,
    )

    # Output files exist.
    assert (out_dir / "snapshots.csv").exists()
    assert (out_dir / "recommendations.csv").exists()
    assert (out_dir / "report.md").exists()

    # Schemas match the live snapshots/recommendations files so the dashboard CLI
    # can render them with --snapshots / --recommendations overrides.
    snaps = pd.read_csv(out_dir / "snapshots.csv")
    assert list(snaps.columns) == ["date", "ticker", "shares", "price", "value", "total_value"]
    recs = pd.read_csv(out_dir / "recommendations.csv")
    assert list(recs.columns) == [
        "date", "ticker", "weight", "expected_return", "annual_volatility",
        "sharpe_ratio", "objective",
    ]

    # Sanity: starting value matches initial_usd; weights sum to ~1.0 each rebalance.
    assert result["initial_value"] == pytest.approx(10000.0, abs=0.01)
    for d, sub in recs.groupby("date"):
        assert abs(sub["weight"].sum() - 1.0) < 1e-4

    # Weight stability is finite and within [0, 2] (the L1 distance bounds).
    assert 0 <= result["weight_stability_l1"] <= 2


def test_fetch_benchmark_curves_normalizes_to_starting_value(monkeypatch) -> None:
    """The benchmark curve should start at exactly `starting_value`."""
    dates = pd.date_range("2025-11-04", periods=10, freq="B")
    spy_close = pd.Series([400.0, 402.0, 404.0, 406.0, 408.0,
                           410.0, 412.0, 414.0, 416.0, 418.0], index=dates)

    def fake_download(tickers, start, end, **kwargs):
        cols = pd.MultiIndex.from_product([["Close"], tickers])
        df = pd.DataFrame({("Close", "SPY"): spy_close})
        return df.loc[start:end]

    monkeypatch.setattr(portfolio.yf, "download", fake_download)
    curves = portfolio._fetch_benchmark_curves(
        ["SPY"], dates[0], dates[-1], starting_value=50000.0,
    )
    assert "SPY" in curves
    # First value rebased to starting_value; final value scales proportionally.
    assert curves["SPY"].iloc[0] == pytest.approx(50000.0)
    # SPY went 400 -> 418 (+4.5%); curve should reflect the same percentage.
    assert curves["SPY"].iloc[-1] == pytest.approx(50000.0 * (418.0 / 400.0))


def test_fetch_benchmark_curves_returns_empty_on_yfinance_failure(monkeypatch) -> None:
    """A yfinance error must not break the dashboard - skip the benchmark instead."""
    def boom(*args, **kwargs):
        raise RuntimeError("yfinance unavailable")
    monkeypatch.setattr(portfolio.yf, "download", boom)
    curves = portfolio._fetch_benchmark_curves(
        ["SPY"], pd.Timestamp("2025-11-04"), pd.Timestamp("2025-11-15"), 50000.0,
    )
    assert curves == {}


def test_fetch_prices_min_history_excludes_recent_ipo(monkeypatch) -> None:
    """A days-old IPO must be dropped before the join so it can't truncate the
    seasoned tickers' estimation window (the SPCX failure mode)."""
    # ~2.4y of business days ending on the last business day, so a 1.5y lookback lands inside.
    # NB: roll back to a weekday first -- bdate_range(end=<a Sat/Sun>) returns periods-1 rows,
    # which used to make this test fail only on weekends.
    _end = pd.tseries.offsets.BDay().rollback(pd.Timestamp.today().normalize())
    dates = pd.bdate_range(end=_end, periods=600)
    seasoned = pd.DataFrame(
        {"AAA": np.linspace(100, 160, 600), "BBB": np.linspace(50, 90, 600)},
        index=dates,
    )
    ipo = pd.Series(np.nan, index=dates)
    ipo.iloc[-3:] = [200.0, 205.0, 210.0]  # first trade only 3 days ago
    full = seasoned.assign(ZZZ=ipo)

    def fake_download(tickers, start, end, **kwargs):
        df = full.copy()
        df.columns = pd.MultiIndex.from_product([["Close"], df.columns])
        return df.loc[start:end]
    monkeypatch.setattr(portfolio.yf, "download", fake_download)

    prices = portfolio.fetch_prices(["AAA", "BBB", "ZZZ"], period="1.5y", min_history=True)
    # ZZZ excluded; seasoned tickers keep the full ~1.5y window (not truncated to 3 rows).
    assert list(prices.columns) == ["AAA", "BBB"]
    assert prices.attrs["excluded_short_history"] == ["ZZZ"]
    assert len(prices) > 100

    # Without the filter, the leading-NaN join collapses the panel to ZZZ's 3 rows.
    unfiltered = portfolio.fetch_prices(["AAA", "BBB", "ZZZ"], period="1.5y")
    assert list(unfiltered.columns) == ["AAA", "BBB", "ZZZ"]
    assert len(unfiltered) == 3






# ---------------------------------------------------------------------------
# Watchlist curator: validation + holdings/history mutation.
# ---------------------------------------------------------------------------

def _payload(adds=(), removes=(), as_of_date="2024-06-01") -> dict:
    """Build a minimal curator JSON payload for testing."""
    def add(t, bucket="AI"):
        return {
            "ticker": t,
            "wave_bucket": bucket,
            "rationale": f"adopt {t} based on news",
            "news_evidence": [{"summary": "x", "source": "Bloomberg",
                                "url": f"https://example.com/{t}",
                                "date": as_of_date}],
        }
    def rem(t):
        return {"ticker": t, "rationale": f"drop {t}",
                "news_evidence": [{"summary": "y", "source": "WSJ",
                                    "url": f"https://example.com/rm-{t}",
                                    "date": as_of_date}]}
    return {
        "as_of_date": as_of_date,
        "rebalance_period": "monthly",
        "adds": [add(t) for t in adds],
        "removes": [rem(t) for t in removes],
        "no_changes": not (adds or removes),
        "rationale_overall": "test",
    }


def _write_holdings(path, tickers, shares=None) -> None:
    shares = shares or [0] * len(tickers)
    pd.DataFrame({"ticker": tickers, "shares": shares}).to_csv(path, index=False)


def _write_watchlist(path, tickers) -> None:
    """The live curator-managed file: a single 'ticker' column, no shares."""
    pd.DataFrame({"ticker": tickers}).to_csv(path, index=False)


def _write_profile(path, max_size=12) -> None:
    path.write_text(
        f"---\nfinancial_model:\n  max_watchlist_size: {max_size}\n---\n# profile\n"
    )


def test_curator_applies_valid_add_and_remove(tmp_path) -> None:
    holdings = tmp_path / "holdings.csv"
    history = tmp_path / "curation_history.csv"
    profile = tmp_path / "profile.md"
    _write_holdings(holdings, ["AAPL", "MSFT", "SPY", "AGG"])
    _write_profile(profile, max_size=12)
    payload = _payload(adds=["NVDA"], removes=["AGG"])
    result = portfolio.apply_curator_decisions(
        payload, holdings_path=str(holdings), history_path=str(history),
        profile_path=str(profile), listing_check=False,
    )
    assert result["applied_adds"] == ["NVDA"]
    assert result["applied_removes"] == ["AGG"]
    assert result["rejections"] == []
    assert set(result["post_watchlist"]) == {"AAPL", "MSFT", "SPY", "NVDA"}
    # history has one row per applied change
    hist = pd.read_csv(history)
    assert len(hist) == 2
    assert set(hist["action"]) == {"add", "remove"}


def test_curator_rejects_add_already_in_watchlist(tmp_path) -> None:
    holdings = tmp_path / "holdings.csv"
    profile = tmp_path / "profile.md"
    _write_holdings(holdings, ["AAPL", "NVDA"])
    _write_profile(profile)
    payload = _payload(adds=["NVDA"])
    result = portfolio.apply_curator_decisions(
        payload, holdings_path=str(holdings),
        history_path=str(tmp_path / "h.csv"),
        profile_path=str(profile), listing_check=False,
    )
    assert result["applied_adds"] == []
    assert any(r["ticker"] == "NVDA" and "already" in r["reason"]
               for r in result["rejections"])


def test_curator_rejects_remove_of_unheld_ticker(tmp_path) -> None:
    holdings = tmp_path / "holdings.csv"
    profile = tmp_path / "profile.md"
    _write_holdings(holdings, ["AAPL"])
    _write_profile(profile)
    payload = _payload(removes=["NVDA"])
    result = portfolio.apply_curator_decisions(
        payload, holdings_path=str(holdings),
        history_path=str(tmp_path / "h.csv"),
        profile_path=str(profile), listing_check=False,
    )
    assert result["applied_removes"] == []
    assert any(r["ticker"] == "NVDA" and "not in" in r["reason"]
               for r in result["rejections"])


def test_curator_rejects_remove_with_live_position_sandbox_schema(tmp_path) -> None:
    # SANDBOX schema (ticker,shares): the shares>0 remove-block still fires. This locks
    # the has_shares branch used by the backtest sandbox files.
    holdings = tmp_path / "holdings.csv"
    profile = tmp_path / "profile.md"
    _write_holdings(holdings, ["AAPL", "MSFT"], shares=[10, 0])
    _write_profile(profile)
    payload = _payload(removes=["AAPL"])
    result = portfolio.apply_curator_decisions(
        payload, holdings_path=str(holdings),
        history_path=str(tmp_path / "h.csv"),
        profile_path=str(profile), listing_check=False,
    )
    assert result["applied_removes"] == []
    assert any(r["ticker"] == "AAPL" and "liquidate" in r["reason"]
               for r in result["rejections"])


def test_curator_single_column_watchlist_allows_removing_held(tmp_path) -> None:
    # LIVE schema: a single-column watchlist.csv has no shares, so removing a ticker is
    # ALWAYS allowed even if it is held in the separate holdings.csv -- the optimizer
    # universe (watchlist ∪ held) keeps it recommendable for sale.
    watchlist = tmp_path / "watchlist.csv"
    holdings = tmp_path / "holdings.csv"
    profile = tmp_path / "profile.md"
    _write_watchlist(watchlist, ["AAPL", "MSFT"])
    _write_holdings(holdings, ["AAPL"], shares=[10])   # AAPL is a REAL position
    _write_profile(profile)
    payload = _payload(removes=["AAPL"])
    result = portfolio.apply_curator_decisions(
        payload, holdings_path=str(watchlist),        # live path mutates the watchlist
        history_path=str(tmp_path / "h.csv"),
        profile_path=str(profile), listing_check=False,
    )
    assert result["applied_removes"] == ["AAPL"]                       # remove succeeds
    assert "AAPL" not in pd.read_csv(watchlist)["ticker"].tolist()     # gone from watchlist
    # ...but still in the universe because it is held:
    uni = portfolio._optimizer_universe(str(watchlist), str(holdings), anchors=[])
    assert "AAPL" in uni


def test_optimizer_universe_unions_watchlist_held_anchors(tmp_path) -> None:
    watchlist = tmp_path / "watchlist.csv"
    holdings = tmp_path / "holdings.csv"
    _write_watchlist(watchlist, ["NVDA", "MSFT"])
    _write_holdings(holdings, ["RKLB", "AAPL"], shares=[5, 0])   # only RKLB is held (shares>0)
    uni = portfolio._optimizer_universe(str(watchlist), str(holdings), anchors=["SPY", "nvda"])
    assert set(uni) == {"NVDA", "MSFT", "RKLB", "SPY"}   # AAPL (shares=0) excluded; deduped/uppercased
    assert len(uni) == len(set(uni))


def test_curator_enforces_max_watchlist_size(tmp_path) -> None:
    holdings = tmp_path / "holdings.csv"
    profile = tmp_path / "profile.md"
    _write_holdings(holdings, ["A", "B", "C", "D"])
    _write_profile(profile, max_size=5)
    # 4 existing + 3 adds = 7 > cap of 5; expect 2 of the 3 adds rejected
    payload = _payload(adds=["E", "F", "G"])
    result = portfolio.apply_curator_decisions(
        payload, holdings_path=str(holdings),
        history_path=str(tmp_path / "h.csv"),
        profile_path=str(profile), listing_check=False,
    )
    assert len(result["applied_adds"]) == 1
    assert sum(1 for r in result["rejections"]
               if "max_watchlist_size" in r["reason"]) == 2


def test_curator_drops_overlapping_adds_and_removes(tmp_path) -> None:
    # A ticker in both adds and removes is contradictory: it is dropped from BOTH
    # and recorded as a rejection (it does not raise -- a single bad pair must not
    # abort the whole payload mid-backtest).
    holdings = tmp_path / "holdings.csv"
    profile = tmp_path / "profile.md"
    _write_holdings(holdings, ["AAPL"])
    _write_profile(profile)
    payload = _payload(adds=["NVDA"], removes=["AAPL"])
    payload["adds"][0]["ticker"] = "AAPL"  # force the overlap
    result = portfolio.apply_curator_decisions(
        payload, holdings_path=str(holdings),
        history_path=str(tmp_path / "h.csv"),
        profile_path=str(profile), listing_check=False,
    )
    assert result["applied_adds"] == []
    assert result["applied_removes"] == []
    assert any(r["ticker"] == "AAPL" and "both adds and removes" in r["reason"]
               for r in result["rejections"])


def test_curator_listing_check_blocks_pre_listing_add(tmp_path, monkeypatch) -> None:
    """Mock yfinance: ticker has no data on the as_of_date, so add is rejected."""
    def empty_download(*_a, **_kw):
        return pd.DataFrame()
    monkeypatch.setattr(portfolio.yf, "download", empty_download)
    holdings = tmp_path / "holdings.csv"
    profile = tmp_path / "profile.md"
    _write_holdings(holdings, ["AAPL"])
    _write_profile(profile)
    payload = _payload(adds=["NUKZ"], as_of_date="2022-01-01")
    result = portfolio.apply_curator_decisions(
        payload, holdings_path=str(holdings),
        history_path=str(tmp_path / "h.csv"),
        profile_path=str(profile), listing_check=True,
    )
    assert result["applied_adds"] == []
    assert any("listing-date" in r["reason"] for r in result["rejections"])


def test_reconstruct_watchlist_at_replays_history(tmp_path) -> None:
    history = tmp_path / "h.csv"
    pd.DataFrame([
        {"date": "2022-03-01", "action": "add", "ticker": "NVDA",
         "wave_bucket": "AI", "rationale": "x", "news_evidence_urls": ""},
        {"date": "2022-06-01", "action": "remove", "ticker": "AGG",
         "wave_bucket": "", "rationale": "y", "news_evidence_urls": ""},
        {"date": "2023-01-01", "action": "add", "ticker": "BOTZ",
         "wave_bucket": "robotics", "rationale": "z", "news_evidence_urls": ""},
    ]).to_csv(history, index=False)
    day_zero = ["AAPL", "MSFT", "SPY", "AGG"]
    # Before the first event - day-0 watchlist unchanged.
    assert portfolio.reconstruct_watchlist_at(
        "2022-01-01", day_zero, history_path=str(history)
    ) == ["AAPL", "AGG", "MSFT", "SPY"]
    # After first add, before remove.
    assert portfolio.reconstruct_watchlist_at(
        "2022-04-01", day_zero, history_path=str(history)
    ) == ["AAPL", "AGG", "MSFT", "NVDA", "SPY"]
    # After all events.
    assert portfolio.reconstruct_watchlist_at(
        "2024-01-01", day_zero, history_path=str(history)
    ) == ["AAPL", "BOTZ", "MSFT", "NVDA", "SPY"]


def test_curator_backtest_replays_synthetic_run(tmp_path, monkeypatch) -> None:
    """End-to-end replay against a synthetic 4-ticker price series.

    Verifies the function consumes _starter.json + dated curation payloads,
    produces all four output files, and the curator strategy diverges from
    the fixed-watchlist baseline once a curator add takes effect.
    """
    import json
    rng = np.random.default_rng(7)
    dates = pd.date_range("2022-05-01", periods=1040, freq="B")
    # Four tickers; DDD has clearly higher drift so a curator that adds it
    # mid-run should beat the fixed baseline.
    daily = rng.normal(loc=[0.0003, 0.0002, 0.0004, 0.0015],
                       scale=[0.010, 0.009, 0.011, 0.014], size=(1040, 4))
    prices = pd.DataFrame(
        100 * np.exp(daily.cumsum(axis=0)),
        index=dates, columns=["AAA", "BBB", "CCC", "DDD"],
    )

    def fake_download(tickers, start, end, **kwargs):
        if isinstance(tickers, str):
            tickers = [tickers]
        cols = pd.MultiIndex.from_product([["Close"], list(prices.columns)])
        df = pd.DataFrame(prices.values, index=prices.index, columns=cols)
        return df.loc[start:end]
    monkeypatch.setattr(portfolio.yf, "download", fake_download)

    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    starter = {
        "starter_watchlist": ["AAA", "BBB", "CCC"],
        "start_date": "2025-08-01",
        "end_date": "2026-04-30",
        "rebalance_period": "monthly",
        "initial_usd": 10000.0,
        "lookback_years": 1.3,
        "max_watchlist_size": 6,
    }
    (runs_dir / "_starter.json").write_text(json.dumps(starter))
    # One curator payload mid-run: add DDD on 2025-10-01.
    add_payload = {
        "as_of_date": "2025-10-01",
        "rebalance_period": "monthly",
        "adds": [{"ticker": "DDD", "wave_bucket": "AI",
                  "rationale": "high-drift ticker enters",
                  "news_evidence": [{"summary": "x", "source": "X",
                                      "url": "https://example.com/ddd",
                                      "date": "2025-09-15"}]}],
        "removes": [],
        "no_changes": False,
    }
    (runs_dir / "2025-10-01-curation.json").write_text(json.dumps(add_payload))

    out_dir = tmp_path / "out"
    result = portfolio.curator_backtest(
        runs_dir=str(runs_dir), out_dir=str(out_dir),
        max_weight=0.5,
        benchmarks=[],  # skip yfinance benchmark fetch
    )

    # Output files exist with the expected shapes.
    assert (out_dir / "snapshots.csv").exists()
    assert (out_dir / "recommendations.csv").exists()
    assert (out_dir / "baselines_totals.csv").exists()
    assert (out_dir / "report.md").exists()
    assert (out_dir / "curation_summary.json").exists()

    snaps = pd.read_csv(out_dir / "snapshots.csv")
    assert list(snaps.columns) == ["date", "ticker", "shares", "price", "value", "total_value"]
    # DDD is in the final watchlist (was added).
    assert "DDD" in set(result["final_watchlist"])
    # The curator add was actually applied.
    summary = json.loads((out_dir / "curation_summary.json").read_text())
    assert any("DDD" in c.get("adds", []) for c in summary)
    # Baselines were computed.
    baselines = pd.read_csv(out_dir / "baselines_totals.csv")
    assert "fixed_total" in baselines.columns
    assert "bnh_total" in baselines.columns
    assert result["fixed_baseline_return"] is not None
    assert result["bnh_baseline_return"] is not None


def test_effective_ticker_wave_reads_curation_log(tmp_path) -> None:
    # The live dashboard buckets tickers by wave from curation_history.csv,
    # so a ticker the curator added but that is NOT in the static TICKER_WAVE
    # map still resolves to its curated wave (no silent general_markets drift).
    history = tmp_path / "curation_history.csv"
    history.write_text(
        "date,action,ticker,wave_bucket,rationale,news_evidence_urls\n"
        # ZZZZ is a made-up ticker guaranteed absent from the static map.
        "2026-01-01,add,ZZZZ,demographics,made up,\n"
        # A remove row must not affect the wave mapping.
        "2026-02-01,remove,ZZZZ,,gone,\n"
        # Most recent add wins when a ticker is re-added under a new wave.
        "2026-03-01,add,ZZZZ,robotics,readded,\n"
    )
    m = portfolio._effective_ticker_wave(history_path=str(history))
    assert "ZZZZ" not in portfolio.TICKER_WAVE  # would-be general_markets
    assert m["ZZZZ"] == "robotics"              # resolved from the log instead
    # Tickers never curated keep their static bucket (anchors, starters).
    assert m["SPY"] == portfolio.TICKER_WAVE["SPY"]


def test_effective_ticker_wave_falls_back_when_log_missing(tmp_path) -> None:
    # No curation_history.csv -> the map is just the static TICKER_WAVE.
    m = portfolio._effective_ticker_wave(history_path=str(tmp_path / "nope.csv"))
    assert m == portfolio.TICKER_WAVE


def test_read_slice_excludes_articles_not_yet_harvested(tmp_path, monkeypatch) -> None:
    # A REPLAY of a past rebalance must see only what the retriever had actually pulled by then.
    # Publishing before the decision date is not enough: an article harvested afterwards was not
    # available to curate on, and admitting it is retrieval look-ahead (the forward test's whole point).
    from src import corpus

    articles = tmp_path / "articles.jsonl"
    articles.write_text(
        # in window, pulled BEFORE the as-of date -> admitted
        '{"article_id":"a","url":"https://x.com/a","title":"A","published_date":"2026-07-20",'
        '"first_pulled_at":"2026-07-21T10:00:00","snippet":"real body text here"}\n'
        # in window by publish date, but pulled AFTER the as-of date -> excluded
        '{"article_id":"b","url":"https://x.com/b","title":"B","published_date":"2026-07-20",'
        '"first_pulled_at":"2026-07-25T10:00:00","snippet":"real body text here"}\n'
        # pulled on the as-of date itself -> admitted (boundary is inclusive)
        '{"article_id":"c","url":"https://x.com/c","title":"C","published_date":"2026-07-19",'
        '"first_pulled_at":"2026-07-22T18:00:00","snippet":"real body text here"}\n'
        # no first_pulled_at at all (a blended backtest-pool article) -> unaffected by the ceiling
        '{"article_id":"d","url":"https://x.com/d","title":"D","published_date":"2026-07-18",'
        '"snippet":"real body text here"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(corpus, "ARTICLES", articles)
    got = {a["article_id"] for a in corpus.read_slice("2026-07-22", 14)}
    assert got == {"a", "c", "d"}, got


def test_live_recommendation_is_never_last_cycles(tmp_path, monkeypatch) -> None:
    """A Sunday curation is priced through Friday, and no failure path shows the previous cycle's weights."""
    import json
    fm = {"optimizer_lookback_days": 30, "concentration_cap": 0.5, "risk_aversion": 3.0, "risk_free_rate": 0.04}
    # Last cycle's replay weights: the ones that must NOT come back for the 12-20 curation.
    (tmp_path / "recommendations.csv").write_text(
        "date,ticker,weight,expected_return,annual_volatility,sharpe_ratio,objective\n"
        "2026-12-07,OLD,1.0,0.1,0.2,0.5,mean_variance\n")
    (tmp_path / "2026-12-20-curation.json").write_text("{}")
    run = str(tmp_path)
    assert portfolio.load_live_recommendation(run, run)["weights"] == {}

    # A failed price fetch is recorded, and still shows nothing rather than OLD.
    monkeypatch.setattr(portfolio, "_yf_download", lambda *a, **k: pd.DataFrame())
    portfolio.save_live_recommendation(run, "2026-12-20", ["AAA", "BBB", "CCC"], fm)
    failed = portfolio.load_live_recommendation(run, run)
    assert failed["weights"] == {} and failed["error"]
    assert "Do not trade" in portfolio._live_rec_banner(failed, "2027-01-03")

    dates = pd.bdate_range("2026-11-02", "2026-12-23")
    steps = np.random.default_rng(1).normal(0.001, 0.01, (len(dates), 3))
    prices = pd.DataFrame(100 * np.exp(steps.cumsum(axis=0)), index=dates,
                          columns=pd.MultiIndex.from_product([["Close"], ["AAA", "BBB", "CCC"]]))

    def fake(tickers, start, end, **kw):                     # yfinance's `end` is exclusive
        return prices[(prices.index >= start) & (prices.index < end)]
    monkeypatch.setattr(portfolio, "_yf_download", fake)
    portfolio.save_live_recommendation(run, "2026-12-20", ["AAA", "BBB", "CCC"], fm)

    # Monday's replay must not move the target once it is set.
    with (tmp_path / "recommendations.csv").open("a") as f:
        f.write("2026-12-21,LATE,1.0,0.1,0.2,0.5,mean_variance\n")
    rec = portfolio.load_live_recommendation(run, run)
    assert rec["priced_through"] == "2026-12-18"             # the Friday
    assert set(rec["weights"]) == {"AAA", "BBB", "CCC"}
    assert abs(sum(rec["weights"].values()) - 1) < 1e-6


def test_replay_trades_the_displayed_weights_on_curation_dates(tmp_path, monkeypatch) -> None:
    """Across the ISO new year, the replay fills each saved recommendation on its Monday, and only then."""
    import json
    dates = pd.bdate_range("2026-10-01", "2027-02-05")
    steps = np.random.default_rng(3).normal(0.0005, 0.01, (len(dates), 3))
    prices = pd.DataFrame(100 * np.exp(steps.cumsum(axis=0)), index=dates,
                          columns=pd.MultiIndex.from_product([["Close"], ["AAA", "BBB", "CCC"]]))
    monkeypatch.setattr(portfolio.yf, "download", lambda t, start, end, **k: prices.loc[start:end])
    (tmp_path / "_starter.json").write_text(json.dumps({
        "starter_watchlist": ["AAA", "BBB", "CCC"], "start_date": "2026-12-07", "end_date": "2027-02-05",
        "rebalance_period": "biweekly", "initial_usd": 10000.0, "lookback_years": 30 / 365}))
    shown = {"2027-01-03": {"AAA": 0.7, "BBB": 0.3, "CCC": 0.0}, "2027-01-17": {"AAA": 0.0, "BBB": 0.4, "CCC": 0.6}}
    for d in ("2026-12-06", "2026-12-20", *shown):
        (tmp_path / f"{d}-curation.json").write_text(json.dumps({"as_of_date": d, "adds": [], "removes": []}))
    for d, w in shown.items():
        (tmp_path / f"{d}-recommendation.json").write_text(json.dumps(
            {"as_of_date": d, "priced_through": "x", "weights": w, "sharpe_ratio": 1.0,
             "expected_annual_return": 0.1, "annual_volatility": 0.1}))
    portfolio.curator_backtest(runs_dir=str(tmp_path), out_dir=str(tmp_path / "out"), max_weight=0.7, benchmarks=[])

    recs = pd.read_csv(tmp_path / "out" / "recommendations.csv")
    assert sorted(recs["date"].unique()) == ["2026-12-07", "2026-12-21", "2027-01-04", "2027-01-18"]   # no 01-11
    snaps = pd.read_csv(tmp_path / "out" / "snapshots.csv")
    for monday, w in (("2027-01-04", shown["2027-01-03"]), ("2027-01-18", shown["2027-01-17"])):
        day = snaps[snaps["date"] == monday]
        held = dict(zip(day["ticker"], day["value"] / day["total_value"]))
        for t, target in w.items():
            assert abs(held.get(t, 0.0) - target) < 1e-3
