import os
import sys
import math
from datetime import datetime, timedelta
from dataclasses import dataclass
from typing import List, Dict, Tuple

import numpy as np
import pandas as pd
import yfinance as yf
import matplotlib.pyplot as plt
import seaborn as sns
import mplfinance as mpf
from mplfinance.original_flavor import candlestick_ohlc
import matplotlib.dates as mdates
from statsmodels.stats.diagnostic import acorr_ljungbox

from docx import Document
from docx.shared import Inches


# -----------------------------
# Config
# -----------------------------
OUTPUT_DIR = "/workspace/outputs"
CHARTS_DIR = os.path.join(OUTPUT_DIR, "charts")
PLOTS_DIR = os.path.join(OUTPUT_DIR, "plots")
EXCEL_PATH = os.path.join(OUTPUT_DIR, "analysis.xlsx")
DOCX_PATH = os.path.join(OUTPUT_DIR, "Investment_Strategy_Report.docx")

# Five NSE stocks (Yahoo tickers use .NS)
TICKERS = [
    "RELIANCE.NS",  # Reliance Industries
    "TCS.NS",       # Tata Consultancy Services
    "HDFCBANK.NS",  # HDFC Bank
    "INFY.NS",      # Infosys
    "LT.NS",        # Larsen & Toubro
]

BENCHMARK = "^NSEI"  # NIFTY 50 index ticker on Yahoo Finance

# For technical charts: pick any two
TECH_TICKERS = ["RELIANCE.NS", "TCS.NS"]

np.random.seed(42)


# -----------------------------
# Helpers
# -----------------------------

def ensure_dirs():
    os.makedirs(CHARTS_DIR, exist_ok=True)
    os.makedirs(PLOTS_DIR, exist_ok=True)


def fetch_prices(tickers: List[str], start: datetime, end: datetime) -> pd.DataFrame:
    # Use threads=False to avoid sqlite cache lock in yfinance
    data = yf.download(
        tickers,
        start=start,
        end=end,
        auto_adjust=True,
        progress=False,
        threads=False,
    )["Close"]
    if isinstance(data, pd.Series):
        data = data.to_frame()
    data = data.dropna(how="all")
    return data


def compute_returns(prices: pd.DataFrame) -> pd.DataFrame:
    # Explicitly disable forward-fill to avoid deprecation warning
    returns = prices.pct_change(fill_method=None).dropna(how="all")
    return returns


def ljung_box_test(returns: pd.Series, lags: int = 10) -> Tuple[float, float]:
    returns = returns.dropna()
    if returns.shape[0] < lags + 2:
        return (np.nan, np.nan)
    res = acorr_ljungbox(returns, lags=[lags], return_df=True)
    stat = float(res["lb_stat"].iloc[0])
    pval = float(res["lb_pvalue"].iloc[0])
    return stat, pval


def compute_beta(stock_returns: pd.Series, benchmark_returns: pd.Series) -> float:
    df = pd.concat([stock_returns, benchmark_returns], axis=1).dropna()
    if df.shape[0] < 3:
        return np.nan
    cov = np.cov(df.iloc[:, 0], df.iloc[:, 1])[0, 1]
    var_m = np.var(df.iloc[:, 1])
    return float(cov / var_m) if var_m != 0 else np.nan


def annualize_mean_std(daily_returns: pd.Series) -> Tuple[float, float]:
    mu = daily_returns.mean() * 252
    sigma = daily_returns.std(ddof=0) * math.sqrt(252)
    return float(mu), float(sigma)


def compute_technical_indicators(df: pd.DataFrame) -> pd.DataFrame:
    # Expect columns: Open, High, Low, Close, Volume
    out = df.copy()
    # Ensure numeric dtypes for mplfinance
    base_cols = ["Open", "High", "Low", "Close", "Volume"]
    numeric_cols = [c for c in base_cols if c in out.columns]
    if numeric_cols:
        out[numeric_cols] = out[numeric_cols].apply(pd.to_numeric, errors="coerce")
        for c in numeric_cols:
            out[c] = out[c].astype(float)
    # Ensure datetime index
    if not isinstance(out.index, pd.DatetimeIndex):
        out.index = pd.to_datetime(out.index)
    out["MA20"] = out["Close"].rolling(window=20).mean()
    out["MA50"] = out["Close"].rolling(window=50).mean()

    # RSI
    delta = out["Close"].diff()
    gain = delta.where(delta > 0, 0.0)
    loss = -delta.where(delta < 0, 0.0)
    roll_up = gain.rolling(14).mean()
    roll_down = loss.rolling(14).mean()
    rs = roll_up / roll_down
    out["RSI14"] = 100.0 - (100.0 / (1.0 + rs))

    # MACD
    ema12 = out["Close"].ewm(span=12, adjust=False).mean()
    ema26 = out["Close"].ewm(span=26, adjust=False).mean()
    out["MACD"] = ema12 - ema26
    out["MACDSignal"] = out["MACD"].ewm(span=9, adjust=False).mean()
    out["MACDHist"] = out["MACD"] - out["MACDSignal"]

    return out


def plot_technical_chart(ticker: str, df: pd.DataFrame, path_prefix: str) -> None:
    # Prepare strict OHLCV for plotting
    df = df.copy()
    if not isinstance(df.index, pd.DatetimeIndex):
        df.index = pd.to_datetime(df.index)
    ohlc = df[["Open", "High", "Low", "Close", "Volume"]].apply(pd.to_numeric, errors="coerce").dropna()
    if ohlc.empty:
        return
    ohlc_plot = ohlc.copy()
    ohlc_plot.reset_index(inplace=True)
    ohlc_plot["DateNum"] = mdates.date2num(ohlc_plot[ohlc_plot.columns[0]])
    ohlc_values = ohlc_plot[["DateNum", "Open", "High", "Low", "Close", "Volume"]].astype(float).values

    fig, (ax_price, ax_vol) = plt.subplots(2, 1, figsize=(12, 7), sharex=True, gridspec_kw={"height_ratios": [3, 1]})
    candlestick_ohlc(ax_price, ohlc_values[:, :5], width=0.6, colorup="g", colordown="r")
    ax_price.plot(ohlc.index, df.loc[ohlc.index, "MA20"], color="blue", label="MA20")
    ax_price.plot(ohlc.index, df.loc[ohlc.index, "MA50"], color="orange", label="MA50")
    ax_price.legend()
    ax_price.set_title(f"{ticker} Candlestick with MAs")
    ax_price.grid(True, alpha=0.3)
    # Volume as area to avoid bar linewidth issues
    vol_vals = np.asarray(ohlc["Volume"].values, dtype="float64").reshape(-1)
    dates_vals = np.asarray(ohlc_plot["DateNum"].values, dtype="float64").reshape(-1)
    ax_vol.fill_between(dates_vals, np.zeros_like(vol_vals), vol_vals, step="pre", color="gray", alpha=0.4)
    ax_vol.set_title("Volume")
    ax_vol.grid(True, alpha=0.3)
    ax_vol.xaxis.set_major_formatter(mdates.DateFormatter('%Y-%m'))
    fig.autofmt_xdate()
    fig.tight_layout()
    figfile = f"{path_prefix}_{ticker.replace('.','_')}_candles.png"
    fig.savefig(figfile, dpi=150, bbox_inches="tight")
    plt.close(fig)

    rsi_file = f"{path_prefix}_{ticker.replace('.','_')}_rsi.png"
    macd_file = f"{path_prefix}_{ticker.replace('.','_')}_macd.png"

    # RSI plot
    plt.figure(figsize=(12, 3))
    plt.plot(df.index, df["RSI14"], label="RSI14", color="purple")
    plt.axhline(70, color="red", linestyle="--", linewidth=1)
    plt.axhline(30, color="green", linestyle="--", linewidth=1)
    plt.title(f"{ticker} RSI14")
    plt.legend()
    plt.tight_layout()
    plt.savefig(rsi_file, dpi=150)
    plt.close()

    # MACD plot
    plt.figure(figsize=(12, 3))
    plt.plot(df.index, df["MACD"], label="MACD", color="black")
    plt.plot(df.index, df["MACDSignal"], label="Signal", color="red")
    plt.bar(df.index, df["MACDHist"], label="Hist", color="gray")
    plt.title(f"{ticker} MACD")
    plt.legend()
    plt.tight_layout()
    plt.savefig(macd_file, dpi=150)
    plt.close()


def mean_variance_optimization(returns_df: pd.DataFrame) -> Tuple[pd.DataFrame, pd.Series, float]:
    # Estimate inputs
    mu = returns_df.mean() * 252
    cov = returns_df.cov() * 252
    tickers = list(returns_df.columns)

    # Frontier via random sampling (robust and simple)
    num_portfolios = 5000
    results = []
    for _ in range(num_portfolios):
        w = np.random.random(len(tickers))
        w = w / w.sum()
        ret = float(np.dot(w, mu))
        vol = float(np.sqrt(np.dot(w, np.dot(cov, w))))
        sharpe = ret / vol if vol > 0 else np.nan
        results.append((ret, vol, sharpe, *w))

    cols = ["return", "volatility", "sharpe"] + tickers
    frontier = pd.DataFrame(results, columns=cols)

    # Max Sharpe
    max_sharpe_idx = frontier["sharpe"].idxmax()
    opt_weights = frontier.loc[max_sharpe_idx, tickers]
    opt_sharpe = float(frontier.loc[max_sharpe_idx, "sharpe"])

    return frontier, opt_weights, opt_sharpe


def plot_efficient_frontier(frontier: pd.DataFrame, weights: pd.Series, filename: str) -> None:
    plt.figure(figsize=(10, 6))
    plt.scatter(frontier["volatility"], frontier["return"], c=frontier["sharpe"], cmap="viridis", s=8)
    plt.colorbar(label="Sharpe Ratio")
    opt_vol = frontier.loc[frontier["sharpe"].idxmax(), "volatility"]
    opt_ret = frontier.loc[frontier["sharpe"].idxmax(), "return"]
    plt.scatter([opt_vol], [opt_ret], c="red", s=60, label="Max Sharpe")
    plt.xlabel("Annualized Volatility")
    plt.ylabel("Annualized Return")
    plt.title("Efficient Frontier (Random Sampling)")
    plt.legend()
    plt.tight_layout()
    plt.savefig(filename, dpi=150)
    plt.close()


def historical_var(portfolio_returns: pd.Series, alpha: float = 0.95, investment: float = 10_00_000.0) -> Tuple[float, float]:
    # alpha=0.95 => 5% left tail loss quantile
    pr = portfolio_returns.dropna()
    if pr.empty:
        return (np.nan, np.nan)
    q = pr.quantile(1 - alpha)
    var_amount = -float(q) * investment
    return float(q), float(var_amount)


def export_excel(prices: pd.DataFrame,
                 returns: pd.DataFrame,
                 metrics: pd.DataFrame,
                 betas: pd.Series,
                 weights: pd.Series,
                 var_quantile: float,
                 var_amount: float,
                 path: str) -> None:
    with pd.ExcelWriter(path, engine="xlsxwriter") as writer:
        prices.to_excel(writer, sheet_name="Prices")
        returns.to_excel(writer, sheet_name="Returns")
        metrics.to_excel(writer, sheet_name="Metrics")
        betas.to_frame("Beta").to_excel(writer, sheet_name="Betas")
        weights.to_frame("Weight").to_excel(writer, sheet_name="Weights")
        pd.DataFrame({"VaR_q": [var_quantile], "VaR_amount": [var_amount]}).to_excel(writer, sheet_name="VaR")


@dataclass
class WeakFormResult:
    ticker: str
    lb_stat: float
    lb_pvalue: float
    conclusion: str


def build_docx(prices: pd.DataFrame,
               returns: pd.DataFrame,
               weak_results: List[WeakFormResult],
               metrics: pd.DataFrame,
               betas: pd.Series,
               weights: pd.Series,
               opt_sharpe: float,
               var_quantile: float,
               var_amount: float) -> None:
    doc = Document()
    doc.add_heading("Investment Strategy Report – Indian Equities", level=1)
    doc.add_paragraph(f"Date: {datetime.now().strftime('%Y-%m-%d')}")

    doc.add_heading("Universe & Data", level=2)
    doc.add_paragraph(
        "Selected NSE stocks: RELIANCE, TCS, HDFCBANK, INFY, LT. Benchmark: NIFTY 50. "
        "Daily data (1Y) via Yahoo Finance with adjusted close."
    )

    doc.add_heading("Weak-form Market Efficiency Assessment", level=2)
    table = doc.add_table(rows=1, cols=4)
    hdr_cells = table.rows[0].cells
    hdr_cells[0].text = "Ticker"
    hdr_cells[1].text = "Ljung-Box stat (lag 10)"
    hdr_cells[2].text = "p-value"
    hdr_cells[3].text = "Interpretation"
    for r in weak_results:
        row_cells = table.add_row().cells
        row_cells[0].text = r.ticker
        row_cells[1].text = f"{r.lb_stat:.3f}" if not math.isnan(r.lb_stat) else "NA"
        row_cells[2].text = f"{r.lb_pvalue:.3f}" if not math.isnan(r.lb_pvalue) else "NA"
        row_cells[3].text = r.conclusion

    doc.add_heading("Technical Analysis", level=2)
    for t in TECH_TICKERS:
        cand = os.path.join(CHARTS_DIR, f"tech_{t.replace('.','_')}_candles.png")
        rsi = os.path.join(CHARTS_DIR, f"tech_{t.replace('.','_')}_rsi.png")
        macd = os.path.join(CHARTS_DIR, f"tech_{t.replace('.','_')}_macd.png")
        if os.path.exists(cand):
            doc.add_picture(cand, width=Inches(6.5))
        if os.path.exists(rsi):
            doc.add_picture(rsi, width=Inches(6.5))
        if os.path.exists(macd):
            doc.add_picture(macd, width=Inches(6.5))

    doc.add_heading("Risk & Return Metrics", level=2)
    doc.add_paragraph("Annualized returns, volatility, and betas vs NIFTY 50")
    # Export metrics as a simple table
    mcols = ["AnnualReturn", "AnnualVolatility"]
    mtable = doc.add_table(rows=1, cols=1 + len(mcols))
    hdr = mtable.rows[0].cells
    hdr[0].text = "Ticker"
    for i, c in enumerate(mcols):
        hdr[i+1].text = c
    for t in TICKERS:
        row = mtable.add_row().cells
        row[0].text = t
        row[1].text = f"{metrics.loc[t, 'AnnualReturn']:.2%}"
        row[2].text = f"{metrics.loc[t, 'AnnualVolatility']:.2%}"
    # Betas
    btable = doc.add_table(rows=1, cols=2)
    btable.rows[0].cells[0].text = "Ticker"
    btable.rows[0].cells[1].text = "Beta"
    for t in TICKERS:
        row = btable.add_row().cells
        row[0].text = t
        row[1].text = f"{betas.get(t, np.nan):.3f}"

    doc.add_heading("Modern Portfolio Theory (MPT)", level=2)
    ef_png = os.path.join(PLOTS_DIR, "efficient_frontier.png")
    if os.path.exists(ef_png):
        doc.add_picture(ef_png, width=Inches(6.5))
    doc.add_paragraph(f"Max Sharpe Ratio portfolio Sharpe ≈ {opt_sharpe:.2f}")

    doc.add_heading("VaR (Historical Simulation, 95% Daily)", level=2)
    doc.add_paragraph(f"Daily VaR quantile: {var_quantile:.3%}; Investment VaR amount: ₹{var_amount:,.0f}")

    doc.add_heading("Final Strategy Recommendation", level=2)
    doc.add_paragraph(
        "Construct a diversified, long-only allocation across the five stocks based on the max-Sharpe weights. "
        "Use technical signals (MA crossovers, RSI overbought/oversold, MACD signal cross) for staged entries/exits. "
        "Set initial stop-loss 10-15% below entry, tighten with trailing stops on breakouts."
    )

    doc.save(DOCX_PATH)


# -----------------------------
# Main
# -----------------------------

def main():
    ensure_dirs()

    end = datetime.today()
    start = end - timedelta(days=365)

    # Prices
    prices = fetch_prices(TICKERS, start, end)
    bench = fetch_prices([BENCHMARK], start, end)
    bench = bench.squeeze()

    # Returns
    rets = compute_returns(prices)
    bench_rets = compute_returns(bench.to_frame()).squeeze()

    # Weak-form tests
    weak_results: List[WeakFormResult] = []
    for t in TICKERS:
        lb_stat, lb_p = ljung_box_test(rets[t].dropna(), lags=10)
        conclusion = (
            "Some serial correlation (reject weak-form)" if (not math.isnan(lb_p) and lb_p < 0.05)
            else "No strong evidence against weak-form"
        )
        weak_results.append(WeakFormResult(t, lb_stat, lb_p, conclusion))

    # Technicals for selected tickers
    for t in TECH_TICKERS:
        ohlc = yf.download(
            t,
            start=start,
            end=end,
            auto_adjust=True,
            progress=False,
            threads=False,
        )[["Open", "High", "Low", "Close", "Volume"]]
        ohlc = ohlc.dropna()
        tech = compute_technical_indicators(ohlc)
        plot_technical_chart(t, tech, os.path.join(CHARTS_DIR, "tech"))

    # Metrics & betas
    metrics_rows = []
    betas = {}
    for t in TICKERS:
        mu, sigma = annualize_mean_std(rets[t].dropna())
        metrics_rows.append({"Ticker": t, "AnnualReturn": mu, "AnnualVolatility": sigma})
        betas[t] = compute_beta(rets[t], bench_rets)
    metrics_df = pd.DataFrame(metrics_rows).set_index("Ticker")
    betas_ser = pd.Series(betas)

    # MPT frontier and optimal weights
    frontier, opt_weights, opt_sharpe = mean_variance_optimization(rets.dropna())
    # Plot EF
    ef_path = os.path.join(PLOTS_DIR, "efficient_frontier.png")
    plot_efficient_frontier(frontier, opt_weights, ef_path)

    # Portfolio daily returns using max-Sharpe weights
    aligned = rets.dropna()
    wvec = opt_weights.reindex(aligned.columns).fillna(0.0).values
    port_daily = aligned.dot(wvec)

    # VaR 95% (daily) for ₹10,00,000
    q, var_amt = historical_var(port_daily, alpha=0.95, investment=10_00_000.0)

    # Excel export
    export_excel(prices, rets, metrics_df, betas_ser, opt_weights, q, var_amt, EXCEL_PATH)

    # DOCX report
    build_docx(prices, rets, weak_results, metrics_df, betas_ser, opt_weights, opt_sharpe, q, var_amt)

    print("Analysis complete.")
    print(f"Excel: {EXCEL_PATH}")
    print(f"Report: {DOCX_PATH}")


if __name__ == "__main__":
    main()
