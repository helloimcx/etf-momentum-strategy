#!/usr/bin/env python3
"""
ETF 数据缓存层 — 本地 SQLite 缓存 + AkShare 增量拉取
优先东方财富（前复权），失败时降级到新浪（不复权）
"""

import akshare as ak
import pandas as pd
import sqlite3
import time
import os

DB_PATH = os.path.join(os.path.dirname(__file__), 'data_cache.db')

MAX_RETRIES = 3
RETRY_DELAY = 2  # 秒


def _get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.execute('PRAGMA journal_mode=WAL')
    return conn


def _init_table(conn):
    conn.execute('''
        CREATE TABLE IF NOT EXISTS etf_daily_cache (
            date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            open REAL,
            close REAL,
            high REAL,
            low REAL,
            source TEXT,
            PRIMARY KEY (date, symbol)
        )
    ''')
    conn.execute(
        'CREATE INDEX IF NOT EXISTS idx_cache_sym_date ON etf_daily_cache(symbol, date)'
    )
    conn.commit()


def _fetch_eastmoney(symbol, start_date, end_date):
    """东方财富接口（前复权）"""
    df = ak.fund_etf_hist_em(
        symbol=symbol, period="daily",
        start_date=start_date, end_date=end_date, adjust="qfq"
    )
    if df.empty:
        return df
    df = df[['日期', '开盘', '收盘', '最高', '最低']].rename(
        columns={'日期': 'date', '开盘': 'open', '收盘': 'close',
                 '最高': 'high', '最低': 'low'}
    )
    df['date'] = pd.to_datetime(df['date']).dt.strftime('%Y-%m-%d')
    df['symbol'] = symbol
    df['source'] = 'eastmoney'
    return df


def _fetch_sina(symbol, start_date, end_date):
    """新浪接口（不复权，全量拉取后本地过滤）"""
    # 新浪接口需要带市场前缀: sz159915, sh513100
    if symbol.startswith('1'):
        sina_sym = f'sz{symbol}'
    else:
        sina_sym = f'sh{symbol}'

    df = ak.fund_etf_hist_sina(symbol=sina_sym)
    if df.empty:
        return df

    df = df.rename(columns={
        'date': 'date', 'open': 'open', 'close': 'close',
        'high': 'high', 'low': 'low'
    })
    df = df[['date', 'open', 'close', 'high', 'low']]
    df['date'] = pd.to_datetime(df['date']).dt.strftime('%Y-%m-%d')

    # 本地过滤日期范围
    start_fmt = f"{start_date[:4]}-{start_date[4:6]}-{start_date[6:8]}"
    end_fmt = f"{end_date[:4]}-{end_date[4:6]}-{end_date[6:8]}"
    df = df[(df['date'] >= start_fmt) & (df['date'] <= end_fmt)]

    df = df.reset_index(drop=True)
    df['symbol'] = symbol
    df['source'] = 'sina'
    return df


def _fetch_with_retry(symbol, start_date, end_date):
    """带重试 + 降级的数据拉取"""
    # 先试东方财富
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            df = _fetch_eastmoney(symbol, start_date, end_date)
            if not df.empty:
                return df
        except Exception as e:
            print(f"  ⚠️ 东方财富拉取失败 (第{attempt}次): {e}")
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_DELAY)

    # 降级到新浪
    print(f"  🔄 东方财富不可用，尝试新浪接口...")
    try:
        df = _fetch_sina(symbol, start_date, end_date)
        if not df.empty:
            return df
    except Exception as e:
        print(f"  ⚠️ 新浪接口也失败: {e}")

    return pd.DataFrame()


def _cache_df(conn, df):
    """写入缓存表"""
    if df.empty:
        return
    records = df[['date', 'symbol', 'open', 'close', 'high', 'low', 'source']].values.tolist()
    conn.executemany(
        'INSERT OR REPLACE INTO etf_daily_cache (date, symbol, open, close, high, low, source) '
        'VALUES (?, ?, ?, ?, ?, ?, ?)',
        records
    )
    conn.commit()


def _read_cache(conn, symbol, start_date, end_date):
    """从缓存读取"""
    sql = ('SELECT date, open, close, high, low FROM etf_daily_cache '
           'WHERE symbol = ? AND date >= ? AND date <= ? ORDER BY date')
    df = pd.read_sql(sql, conn, params=(symbol, start_date, end_date))
    df['date'] = pd.to_datetime(df['date'])
    return df


def _get_cached_latest(conn, symbol):
    """获取缓存中某 symbol 的最新日期，无数据返回 None"""
    row = conn.execute(
        'SELECT MAX(date) FROM etf_daily_cache WHERE symbol = ?', (symbol,)
    ).fetchone()
    return row[0] if row and row[0] else None


def _has_any_cache(conn, symbol):
    row = conn.execute(
        'SELECT COUNT(*) FROM etf_daily_cache WHERE symbol = ?', (symbol,)
    ).fetchone()
    return row[0] > 0


def _next_trade_day(date_str):
    """近似计算下一交易日（跳过周末），格式 YYYYMMDD"""
    dt = pd.Timestamp(date_str)
    dt = dt + pd.Timedelta(days=1)
    while dt.weekday() >= 5:
        dt = dt + pd.Timedelta(days=1)
    return dt.strftime('%Y%m%d')


def get_etf_data(symbol, start_date, end_date):
    """获取 ETF 日线数据（自动增量更新缓存）

    Args:
        symbol: ETF 代码，如 "159915"
        start_date: 起始日期 "YYYYMMDD" 或 "YYYY-MM-DD"
        end_date: 结束日期 "YYYYMMDD" 或 "YYYY-MM-DD"

    Returns:
        DataFrame with columns: date(datetime), open, close, high, low
    """
    # 统一日期格式
    start = start_date.replace('-', '')
    end = end_date.replace('-', '')
    start_fmt = f"{start[:4]}-{start[4:6]}-{start[6:8]}"
    end_fmt = f"{end[:4]}-{end[4:6]}-{end[6:8]}"

    conn = _get_conn()
    _init_table(conn)

    latest_cached = _get_cached_latest(conn, symbol)

    if latest_cached is None:
        # 全量拉取
        print(f"  📥 全量拉取 {symbol} ({start} ~ {end})...")
        df = _fetch_with_retry(symbol, start, end)
        if not df.empty:
            _cache_df(conn, df)
            print(f"  ✅ 拉取并缓存 {len(df)} 条")
        elif _has_any_cache(conn, symbol):
            print(f"  ⚠️ 拉取失败，使用已有缓存")
        else:
            print(f"  ❌ 无数据可用")
    elif latest_cached < end_fmt:
        # 增量拉取
        inc_start = _next_trade_day(latest_cached)
        if inc_start > end:
            # 下一个交易日已超过请求范围，无需拉取
            print(f"  ✅ {symbol} 缓存已是最新 (到 {latest_cached})")
        else:
            print(f"  📥 增量拉取 {symbol} ({inc_start} ~ {end})...")
            df = _fetch_with_retry(symbol, inc_start, end)
            if not df.empty:
                _cache_df(conn, df)
                print(f"  ✅ 增量缓存 {len(df)} 条")
            else:
                print(f"  ⚠️ 增量拉取失败，使用缓存 (到 {latest_cached})")
    else:
        print(f"  ✅ {symbol} 缓存已是最新 (到 {latest_cached})")

    result = _read_cache(conn, symbol, start_fmt, end_fmt)
    conn.close()
    return result


def get_merged_data(symbols, start_date, end_date):
    """获取多个 ETF 的合并数据

    Args:
        symbols: ETF 代码列表，如 ["159915", "513100"]
        start_date / end_date: 同 get_etf_data

    Returns:
        DataFrame，多 ETF 列用 suffixes 区分，如 close_cy, close_nq
    """
    frames = {}
    for sym in symbols:
        df = get_etf_data(sym, start_date, end_date)
        if not df.empty:
            frames[sym] = df

    if not frames:
        return pd.DataFrame()

    names = {'159915': 'cy', '513100': 'nq'}
    merged = None
    for sym, df in frames.items():
        suffix = names.get(sym, sym)
        df = df.rename(columns={
            'open': f'open_{suffix}',
            'close': f'close_{suffix}',
            'high': f'high_{suffix}',
            'low': f'low_{suffix}',
        })
        if merged is None:
            merged = df
        else:
            merged = pd.merge(merged, df, on='date', how='inner')

    merged = merged.sort_values('date').reset_index(drop=True)
    return merged
