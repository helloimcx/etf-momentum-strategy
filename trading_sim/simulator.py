#!/usr/bin/env python3
"""
ETF动量轮动策略 — 模拟交易引擎
每天14:50检查近1月涨幅，买最强ETF，都不行时空仓逆回购。
基于历史数据回放，加速模拟。
"""

from data_provider import get_merged_data
import pandas as pd
import numpy as np
import sqlite3
import time
import os
import threading
from datetime import datetime, timedelta

# ============ 配置 ============
DB_PATH = os.path.join(os.path.dirname(__file__), 'trade_log.db')
INITIAL_CAPITAL = 10000.0
LOOKBACK = 21  # 近1月 ≈ 21交易日
CASH_RETURN_DAILY = 0.0000785  # 年化2%逆回购日收益
COMMISSION_RATE = 0.0005  # 万0.5
SIM_SPEED = 20  # 每秒模拟多少个交易日（可调节）
DEFAULT_START_DATE = "20140101"
DEFAULT_END_DATE = datetime.now().strftime("%Y%m%d")
CY_CODE = "159915"
NQ_CODE = "513100"

# 当前模拟使用的日期范围（可动态修改）
START_DATE = DEFAULT_START_DATE
END_DATE = DEFAULT_END_DATE

# 全局状态
sim_state = {
    'running': False,
    'paused': False,
    'current_day_idx': 0,
    'total_days': 0,
    'speed': SIM_SPEED,
    'progress': 0.0,
    'error': None,
    'start_date': START_DATE,
    'end_date': END_DATE,
}


def set_date_range(start_date=None, end_date=None):
    """动态设置模拟的日期范围"""
    global START_DATE, END_DATE
    START_DATE = start_date or DEFAULT_START_DATE
    END_DATE = end_date or datetime.now().strftime("%Y%m%d")
    sim_state['start_date'] = START_DATE
    sim_state['end_date'] = END_DATE


def init_db():
    """初始化SQLite数据库"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS portfolio_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            day_number INTEGER NOT NULL,
            cash REAL NOT NULL,
            position TEXT NOT NULL,
            shares REAL NOT NULL,
            close_price REAL,
            holdings_value REAL NOT NULL,
            total_equity REAL NOT NULL,
            daily_return REAL,
            cumulative_return REAL,
            UNIQUE(date)
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            day_number INTEGER NOT NULL,
            action TEXT NOT NULL,
            price REAL,
            shares REAL,
            amount REAL,
            cash_after REAL,
            reason TEXT
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_snap_date ON portfolio_snapshots(date)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_trades_date ON trades(date)')

    # 检查是否已有数据
    c.execute('SELECT COUNT(*) FROM portfolio_snapshots')
    count = c.fetchone()[0]
    conn.close()
    return count


def load_data():
    """加载并准备ETF数据（通过本地缓存层）"""
    print("📥 加载ETF数据...")
    df = get_merged_data([CY_CODE, NQ_CODE], START_DATE, END_DATE)

    if df.empty:
        raise RuntimeError("无法获取ETF数据，请检查网络连接")

    # 计算信号
    df['cy_ret_1m'] = df['close_cy'].pct_change(LOOKBACK)
    df['nq_ret_1m'] = df['close_nq'].pct_change(LOOKBACK)

    conditions = [
        (df['cy_ret_1m'] > df['nq_ret_1m']) & (df['cy_ret_1m'] > 0.001),
        (df['nq_ret_1m'] > df['cy_ret_1m']) & (df['nq_ret_1m'] > 0.001)
    ]
    df['signal'] = np.select(conditions, ['cy', 'nq'], default='cash')

    # 每日收益率
    df['ret_cy'] = df['close_cy'].pct_change()
    df['ret_nq'] = df['close_nq'].pct_change()

    print(f"  加载完成: {len(df)} 个交易日, {df['date'].min().date()} ~ {df['date'].max().date()}")
    return df


def run_simulation(df, start_idx=LOOKBACK):
    """运行模拟交易引擎"""
    global sim_state

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    # 初始化组合状态
    cash = INITIAL_CAPITAL
    position = 'cash'  # 'cy', 'nq', or 'cash'
    shares = 0.0
    prev_equity = INITIAL_CAPITAL

    total_days = len(df)
    sim_state['total_days'] = total_days
    sim_state['running'] = True
    sim_state['paused'] = False
    sim_state['current_day_idx'] = start_idx

    # 如果数据库已有数据，从最后一条继续
    c.execute('SELECT MAX(day_number) FROM portfolio_snapshots')
    max_day = c.fetchone()[0]
    if max_day is not None and max_day >= start_idx:
        start_idx = max_day + 1
        # 恢复最后状态
        c.execute('''SELECT cash, position, shares FROM portfolio_snapshots
                     WHERE day_number = ?''', (max_day,))
        row = c.fetchone()
        if row:
            cash, position, shares = row
            prev_equity = cash + (shares * df.loc[max_day, 'close_cy'] if position == 'cy'
                                  else shares * df.loc[max_day, 'close_nq'] if position == 'nq'
                                  else 0)
        print(f"  从第 {start_idx} 天恢复模拟...")
    else:
        # 清空旧数据重新开始
        c.execute('DELETE FROM portfolio_snapshots')
        c.execute('DELETE FROM trades')
        conn.commit()
        # 写入初始状态
        c.execute('''INSERT OR IGNORE INTO portfolio_snapshots
                     (date, day_number, cash, position, shares, close_price,
                      holdings_value, total_equity, daily_return, cumulative_return)
                     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                  (str(df.loc[start_idx - 1, 'date'].date()),
                   start_idx - 1, cash, position, shares, None,
                   0.0, cash, 0.0, 0.0))
        conn.commit()
        print("  从头开始模拟...")

    print(f"💰 初始资金: ¥{INITIAL_CAPITAL:.2f}")
    print(f"▶️  模拟开始...")

    try:
        for i in range(start_idx, total_days):
            # 暂停检查
            while sim_state['paused'] and sim_state['running']:
                time.sleep(0.1)

            if not sim_state['running']:
                break

            row = df.iloc[i]
            prev_row = df.iloc[i - 1]
            new_signal = row['signal']

            date_str = str(row['date'].date())
            close_price = None
            daily_ret = 0.0

            # === 执行交易逻辑（14:50信号 → 收盘执行）===
            action = 'hold'
            reason = ''

            # 计算当前持仓市值
            current_holdings = 0.0
            if position == 'cy':
                current_holdings = shares * row['close_cy']
                close_price = row['close_cy']
                daily_ret = row['ret_cy'] if not pd.isna(row['ret_cy']) else 0
            elif position == 'nq':
                current_holdings = shares * row['close_nq']
                close_price = row['close_nq']
                daily_ret = row['ret_nq'] if not pd.isna(row['ret_nq']) else 0
            else:
                # 空仓：逆回购收益
                daily_ret = CASH_RETURN_DAILY

            # 计算当日总权益（卖出前）
            total_before = cash + current_holdings
            # 当日收益
            if prev_equity > 0:
                daily_ret_actual = (total_before - prev_equity) / prev_equity
            else:
                daily_ret_actual = 0

            # 检查是否需要调仓
            if new_signal != position:
                # 先卖出当前持仓
                if position == 'cy':
                    sell_amount = shares * row['close_cy']
                    commission = sell_amount * COMMISSION_RATE
                    cash += sell_amount - commission
                    c.execute('''INSERT INTO trades (date, day_number, action, price, shares, amount, cash_after, reason)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                              (date_str, i, 'sell_cy', row['close_cy'], shares,
                               sell_amount, cash, f'信号从cy→{new_signal}'))
                    shares = 0
                    action = 'sell_cy'
                    reason = f'信号变更: cy→{new_signal}'
                elif position == 'nq':
                    sell_amount = shares * row['close_nq']
                    commission = sell_amount * COMMISSION_RATE
                    cash += sell_amount - commission
                    c.execute('''INSERT INTO trades (date, day_number, action, price, shares, amount, cash_after, reason)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                              (date_str, i, 'sell_nq', row['close_nq'], shares,
                               sell_amount, cash, f'信号从nq→{new_signal}'))
                    shares = 0
                    action = 'sell_nq'
                    reason = f'信号变更: nq→{new_signal}'

                # 买入新标的
                if new_signal == 'cy':
                    buy_price = row['close_cy']
                    commission = cash * COMMISSION_RATE
                    available = cash - commission
                    shares = available / buy_price
                    amount = shares * buy_price
                    cash = 0.0
                    c.execute('''INSERT INTO trades (date, day_number, action, price, shares, amount, cash_after, reason)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                              (date_str, i, 'buy_cy', buy_price, shares,
                               amount, cash, reason or f'信号→cy'))
                    position = 'cy'
                    close_price = buy_price
                    action = 'buy_cy'
                elif new_signal == 'nq':
                    buy_price = row['close_nq']
                    commission = cash * COMMISSION_RATE
                    available = cash - commission
                    shares = available / buy_price
                    amount = shares * buy_price
                    cash = 0.0
                    c.execute('''INSERT INTO trades (date, day_number, action, price, shares, amount, cash_after, reason)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                              (date_str, i, 'buy_nq', buy_price, shares,
                               amount, cash, reason or f'信号→nq'))
                    position = 'nq'
                    close_price = buy_price
                    action = 'buy_nq'
                elif new_signal == 'cash':
                    # 已清仓，进入空仓状态
                    position = 'cash'
                    close_price = None
                    action = 'to_cash'
                    c.execute('''INSERT INTO trades (date, day_number, action, price, shares, amount, cash_after, reason)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                              (date_str, i, 'to_cash', None, 0.0,
                               0.0, cash, '信号→cash'))

            # 计算最终当日权益
            final_holdings = 0.0
            if position == 'cy':
                final_holdings = shares * row['close_cy']
                close_price = row['close_cy']
            elif position == 'nq':
                final_holdings = shares * row['close_nq']
                close_price = row['close_nq']
            total_equity = cash + final_holdings

            # 累计收益
            cum_return = (total_equity / INITIAL_CAPITAL) - 1

            # 保存快照
            daily_return_val = daily_ret_actual if action == 'hold' else (
                (total_equity - prev_equity) / prev_equity if prev_equity > 0 else 0
            )

            c.execute('''INSERT OR REPLACE INTO portfolio_snapshots
                         (date, day_number, cash, position, shares, close_price,
                          holdings_value, total_equity, daily_return, cumulative_return)
                         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                      (date_str, i, cash, position, shares, close_price,
                       final_holdings, total_equity, daily_return_val, cum_return))

            prev_equity = total_equity

            # 每10天提交一次
            if i % 10 == 0:
                conn.commit()

            # 更新状态
            sim_state['current_day_idx'] = i
            sim_state['progress'] = (i - start_idx) / (total_days - start_idx)

            # 控制速度
            time.sleep(1.0 / sim_state['speed'])

        # 最终提交
        conn.commit()
        sim_state['running'] = False
        sim_state['progress'] = 1.0
        print(f"\n✅ 模拟完成！")
        print(f"  最终权益: ¥{total_equity:.2f}")
        print(f"  总收益: {cum_return*100:.2f}%")

    except Exception as e:
        sim_state['running'] = False
        sim_state['error'] = str(e)
        print(f"\n❌ 模拟出错: {e}")
        import traceback
        traceback.print_exc()
    finally:
        conn.close()


def get_latest_state():
    """获取最新状态（供Web UI调用）"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    # 最新快照
    c.execute('''SELECT date, day_number, cash, position, shares, close_price,
                        holdings_value, total_equity, daily_return, cumulative_return
                 FROM portfolio_snapshots ORDER BY day_number DESC LIMIT 1''')
    row = c.fetchone()
    latest = None
    if row:
        latest = {
            'date': row[0],
            'day_number': row[1],
            'cash': round(row[2], 2),
            'position': row[3],
            'shares': round(row[4], 2) if row[4] else 0,
            'close_price': round(row[5], 4) if row[5] else None,
            'holdings_value': round(row[6], 2),
            'total_equity': round(row[7], 2),
            'daily_return': round(row[8] * 100, 4) if row[8] else 0,
            'cumulative_return': round(row[9] * 100, 2) if row[9] else 0,
        }

    # 快照总数
    c.execute('SELECT COUNT(*) FROM portfolio_snapshots')
    snap_count = c.fetchone()[0]

    # 交易次数
    c.execute('SELECT COUNT(*) FROM trades')
    trade_count = c.fetchone()[0]

    # 最近交易
    c.execute('''SELECT date, action, price, shares, amount, reason
                 FROM trades ORDER BY id DESC LIMIT 10''')
    recent_trades = []
    for r in c.fetchall():
        recent_trades.append({
            'date': r[0],
            'action': r[1],
            'price': round(r[2], 4) if r[2] else None,
            'shares': round(r[3], 2) if r[3] else 0,
            'amount': round(r[4], 2) if r[4] else 0,
            'reason': r[5] or ''
        })

    conn.close()

    return {
        'latest': latest,
        'snap_count': snap_count,
        'trade_count': trade_count,
        'recent_trades': recent_trades,
        'initial_capital': INITIAL_CAPITAL,
        'state': sim_state
    }


def get_equity_series():
    """获取权益曲线数据"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''SELECT date, total_equity, cumulative_return
                 FROM portfolio_snapshots
                 WHERE day_number >= 21
                 ORDER BY day_number''')
    rows = c.fetchall()
    conn.close()
    return [{'date': r[0], 'equity': round(r[1], 2), 'return': round(r[2], 2)} for r in rows]


def get_trade_history(page=0, page_size=50):
    """获取交易历史（分页）"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    offset = page * page_size
    c.execute('''SELECT date, action, price, shares, amount, cash_after, reason
                 FROM trades ORDER BY id DESC LIMIT ? OFFSET ?''', (page_size, offset))
    trades = []
    for r in c.fetchall():
        trades.append({
            'date': r[0],
            'action': r[1],
            'price': round(r[2], 4) if r[2] else None,
            'shares': round(r[3], 2) if r[3] else 0,
            'amount': round(r[4], 2) if r[4] else 0,
            'cash_after': round(r[5], 2) if r[5] else 0,
            'reason': r[6] or ''
        })
    c.execute('SELECT COUNT(*) FROM trades')
    total = c.fetchone()[0]
    conn.close()
    return {'trades': trades, 'total': total, 'page': page, 'page_size': page_size}


def start_simulation(start_date=None, end_date=None):
    """启动模拟（在后台线程中运行）"""
    set_date_range(start_date, end_date)
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('SELECT COUNT(*) FROM portfolio_snapshots')
    count = c.fetchone()[0]
    c.execute('SELECT MAX(day_number) FROM portfolio_snapshots')
    max_day = c.fetchone()[0] or 0
    conn.close()

    # 查询数据量判断是否已完成
    total_expected = 0
    try:
        test_df = get_merged_data([CY_CODE, NQ_CODE], START_DATE, END_DATE)
        total_expected = len(test_df)
    except Exception:
        pass

    if count > 20 and total_expected > 0 and max_day >= total_expected - 1:
        print(f"✅ 模拟已完成（{count}条快照），直接展示结果")
        sim_state['total_days'] = total_expected
        sim_state['current_day_idx'] = max_day
        sim_state['progress'] = 1.0
        sim_state['running'] = False
        return None

    if count > 20:
        # 部分完成或数据已更新，需要重新加载
        print(f"📦 数据库已有 {count} 条快照（到第{max_day}天），重新加载数据...")
        try:
            data = load_data()
        except Exception as e:
            print(f"❌ 数据加载失败: {e}")
            sim_state['running'] = False
            sim_state['error'] = f'数据加载失败: {e}'
            return None
        # 清空旧快照，用新数据重新模拟
        conn2 = sqlite3.connect(DB_PATH)
        conn2.execute('DELETE FROM portfolio_snapshots')
        conn2.execute('DELETE FROM trades')
        conn2.commit()
        conn2.close()
        t = threading.Thread(target=run_simulation, args=(data,), daemon=True)
        t.start()
        return t

    # 全新模拟，需要在线加载数据
    try:
        data = load_data()
    except Exception as e:
        print(f"❌ 数据加载失败: {e}")
        sim_state['running'] = False
        sim_state['error'] = f'数据加载失败: {e}'
        return None
    t = threading.Thread(target=run_simulation, args=(data,), daemon=True)
    t.start()
    return t


def get_metrics():
    """获取绩效指标"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    c.execute('''SELECT total_equity, cumulative_return
                 FROM portfolio_snapshots ORDER BY day_number DESC LIMIT 1''')
    latest = c.fetchone()
    if not latest:
        conn.close()
        return {}

    total_equity = latest[0]
    cum_ret = latest[1]  # cumulative_return 已为实际倍数(如13.84表示1384%)

    c.execute('SELECT COUNT(*) FROM portfolio_snapshots WHERE day_number >= 21')
    days = c.fetchone()[0]

    # 年化收益
    years = days / 252 if days > 0 else 1
    annual_ret = (1 + cum_ret) ** (1 / years) - 1 if years > 0 else 0

    # 最大回撤
    c.execute('''SELECT total_equity FROM portfolio_snapshots
                 WHERE day_number >= 21 ORDER BY day_number''')
    equities = [r[0] for r in c.fetchall()]
    max_dd = 0
    if equities:
        peak = equities[0]
        for eq in equities:
            if eq > peak:
                peak = eq
            dd = (peak - eq) / peak
            if dd > max_dd:
                max_dd = dd

    # 夏普（daily_return已存为小数，如0.025表示2.5%）
    c.execute('''SELECT daily_return FROM portfolio_snapshots
                 WHERE day_number >= 21 AND daily_return IS NOT NULL ORDER BY day_number''')
    daily_rets = [r[0] for r in c.fetchall()]
    sharpe = 0
    if daily_rets and np.std(daily_rets) > 0:
        excess = np.mean(daily_rets) * 252 - 0.02
        sharpe = excess / (np.std(daily_rets) * np.sqrt(252))

    # 胜率
    positive_days = sum(1 for r in daily_rets if r > 0)
    win_rate = positive_days / len(daily_rets) if daily_rets else 0

    # 持仓分布
    c.execute('''SELECT position, COUNT(*) as cnt FROM portfolio_snapshots
                 WHERE day_number >= 21 GROUP BY position ORDER BY cnt DESC''')
    positions = {r[0]: r[1] for r in c.fetchall()}

    conn.close()

    return {
        'total_equity': round(total_equity, 2),
        'cum_return': round(cum_ret * 100, 2),
        'annual_return': round(annual_ret * 100, 2),
        'max_drawdown': round(max_dd * 100, 2),
        'sharpe': round(sharpe, 2),
        'win_rate': round(win_rate * 100, 2),
        'trading_days': days,
        'positions': positions
    }


if __name__ == '__main__':
    init_db()
    print("🚀 ETF动量轮动策略 — 模拟交易引擎")
    print("=" * 50)
    start_simulation()
    # 主线程等待
    try:
        while sim_state['running']:
            idx = sim_state['current_day_idx']
            pct = sim_state['progress'] * 100
            state = get_latest_state()
            if state['latest']:
                l = state['latest']
                print(f"\r  第{l['day_number']}天 | {l['date']} | "
                      f"持仓: {l['position']} | 权益: ¥{l['total_equity']:>8.2f} | "
                      f"收益: {l['cumulative_return']:>7.2f}% | "
                      f"进度: {pct:.1f}%", end='', flush=True)
            time.sleep(0.5)
    except KeyboardInterrupt:
        sim_state['running'] = False
        print("\n\n⏹ 模拟已停止")
