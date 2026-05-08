#!/usr/bin/env python3
"""
动量轮动策略回测：创业板ETF(159915) vs 纳指ETF(513100)
核心逻辑：每天14:50，看近1月涨幅，谁强买谁，都不行空仓。
"""

import akshare as ak
import pandas as pd
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.ticker import FuncFormatter
import warnings
warnings.filterwarnings('ignore')

# ============ 1. 获取数据 ============
print("📥 获取数据...")
start = "20140101"
end = "20260508"

# 创业板ETF
cy = ak.fund_etf_hist_em(symbol="159915", period="daily", start_date=start, end_date=end, adjust="qfq")
cy = cy[['日期', '收盘']].rename(columns={'日期': 'date', '收盘': 'cy_close'})
cy['date'] = pd.to_datetime(cy['date'])

# 纳指ETF
nq = ak.fund_etf_hist_em(symbol="513100", period="daily", start_date=start, end_date=end, adjust="qfq")
nq = nq[['日期', '收盘']].rename(columns={'日期': 'date', '收盘': 'nq_close'})
nq['date'] = pd.to_datetime(nq['date'])

# 合并
df = pd.merge(cy, nq, on='date', how='inner').sort_values('date').reset_index(drop=True)
print(f"  数据集: {df['date'].min()} ~ {df['date'].max()}, {len(df)} 个交易日")

# ============ 2. 计算信号 ============
print("📐 计算信号...")
LOOKBACK = 21  # 近一个月 ≈ 21个交易日

df['cy_ret_1m'] = df['cy_close'].pct_change(LOOKBACK)
df['nq_ret_1m'] = df['nq_close'].pct_change(LOOKBACK)

# 决策：
# - 如果创业板近1月涨幅 > 纳指 且 >0.1% → 满仓创业板
# - 如果纳指近1月涨幅 > 创业板 且 >0.1% → 满仓纳指
# - 否则 → 空仓(逆回购)
conditions = [
    (df['cy_ret_1m'] > df['nq_ret_1m']) & (df['cy_ret_1m'] > 0.001),
    (df['nq_ret_1m'] > df['cy_ret_1m']) & (df['nq_ret_1m'] > 0.001)
]
choices = ['cy', 'nq']
df['position'] = np.select(conditions, choices, default='cash')

# ============ 3. 计算收益 ============
print("💰 计算收益...")

# 每日收益率
df['cy_daily_ret'] = df['cy_close'].pct_change()
df['nq_daily_ret'] = df['nq_close'].pct_change()

# 策略每日收益率
# 关键修正：信号在t时刻生成(使用截至t的数据)，交易在t时刻收盘执行
# 因此position[t]决定的是t→t+1的收益，即daily_ret[t+1]
# 故需将position shift(1)，避免前视偏差
df['strategy_ret'] = 0.0
df.loc[df['position'].shift(1) == 'cy', 'strategy_ret'] = df['cy_daily_ret']
df.loc[df['position'].shift(1) == 'nq', 'strategy_ret'] = df['nq_daily_ret']
# 空仓时假设年化2%逆回购收益 ≈ 0.000078 / 交易日
# 按252个交易日算，日收益 = (1.02)^(1/252) - 1 ≈ 0.0000785
df.loc[df['position'].shift(1) == 'cash', 'strategy_ret'] = 0.0000785

# 复利计算净值
df['strategy_nav'] = (1 + df['strategy_ret']).cumprod()
df['cy_nav'] = df['cy_close'] / df['cy_close'].iloc[0]
df['nq_nav'] = df['nq_close'] / df['nq_close'].iloc[0]
# 等权基准
df['equal_nav'] = (df['cy_nav'] + df['nq_nav']) / 2
# 全仓创业板
df['cy_only_nav'] = df['cy_nav']
# 全仓纳指
df['nq_only_nav'] = df['nq_nav']

# ============ 4. 绩效指标 ============
print("📊 计算绩效指标...")

def calc_metrics(nav_series, daily_rets, rf=0.02):
    """计算绩效指标"""
    total_days = len(nav_series)
    years = total_days / 252
    total_ret = nav_series.iloc[-1] / nav_series.iloc[0] - 1
    
    # 年化收益
    annual_ret = (nav_series.iloc[-1] / nav_series.iloc[0]) ** (1 / years) - 1
    
    # 年化波动率
    daily_vol = daily_rets.std()
    annual_vol = daily_vol * np.sqrt(252)
    
    # 夏普比率
    excess_ret = daily_rets.mean() * 252 - rf
    sharpe = excess_ret / annual_vol if annual_vol > 0 else 0
    
    # 最大回撤
    rolling_max = nav_series.expanding().max()
    drawdown = (nav_series - rolling_max) / rolling_max
    max_drawdown = drawdown.min()
    
    # 胜率(日)
    win_rate = (daily_rets > 0).sum() / len(daily_rets[daily_rets != 0]) if len(daily_rets[daily_rets != 0]) > 0 else 0
    
    # Calmar比率
    calmar = annual_ret / abs(max_drawdown) if max_drawdown != 0 else 0
    
    return {
        '总收益率': f"{total_ret*100:.2f}%",
        '年化收益': f"{annual_ret*100:.2f}%",
        '年化波动': f"{annual_vol*100:.2f}%",
        '夏普比率': f"{sharpe:.2f}",
        'Calmar比率': f"{calmar:.2f}",
        '最大回撤': f"{max_drawdown*100:.2f}%",
        '日胜率': f"{win_rate*100:.2f}%",
        '交易天数': total_days
    }

# 过滤前LOOKBACK天(没有信号)
start_idx = LOOKBACK
strategy_daily_ret = df['strategy_ret'].iloc[start_idx:].dropna()
strategy_nav = df['strategy_nav'].iloc[start_idx:]
cy_daily_ret = df['cy_daily_ret'].iloc[start_idx:].dropna()
nq_daily_ret = df['nq_daily_ret'].iloc[start_idx:].dropna()

# 等权的日收益率
equal_daily = (df['cy_daily_ret'].fillna(0) + df['nq_daily_ret'].fillna(0)) / 2
equal_daily = equal_daily.iloc[start_idx:].dropna()

metrics_strategy = calc_metrics(strategy_nav, strategy_daily_ret)
metrics_cy_only = calc_metrics(df['cy_only_nav'].iloc[start_idx:], cy_daily_ret)
metrics_nq_only = calc_metrics(df['nq_only_nav'].iloc[start_idx:], nq_daily_ret)
metrics_equal = calc_metrics(df['equal_nav'].iloc[start_idx:], equal_daily)

print("\n========== 绩效对比 ==========")
print(f"{'指标':<15} {'策略':<12} {'全仓创业板':<12} {'全仓纳指':<12} {'等权持有':<12}")
print("-" * 63)
for k in ['总收益率', '年化收益', '年化波动', '夏普比率', 'Calmar比率', '最大回撤', '日胜率']:
    print(f"{k:<15} {metrics_strategy[k]:<12} {metrics_cy_only[k]:<12} {metrics_nq_only[k]:<12} {metrics_equal[k]:<12}")

# ============ 5. 持仓统计 ============
print("\n📈 持仓统计")
pos_counts = df['position'].iloc[start_idx:].value_counts()
total = pos_counts.sum()
for pos, cnt in pos_counts.items():
    print(f"  {pos}: {cnt}天 ({cnt/total*100:.1f}%)")

# ============ 6. 分年收益 ============
print("\n📅 分年度收益")
df['year'] = df['date'].dt.year
strategy_yearly = df.groupby('year').apply(
    lambda x: (1 + x['strategy_ret']).prod() - 1
)
# 逆回购从LOOKBACK天开始
detail = df.iloc[start_idx:].copy()
detail['year'] = detail['date'].dt.year

cy_yearly = detail.groupby('year').apply(
    lambda x: (1 + x['cy_daily_ret'].fillna(0)).prod() - 1
)
nq_yearly = detail.groupby('year').apply(
    lambda x: (1 + x['nq_daily_ret'].fillna(0)).prod() - 1
)
strat_yearly = detail.groupby('year').apply(
    lambda x: (1 + x['strategy_ret']).prod() - 1
)
yearly = pd.DataFrame({
    '策略': strat_yearly,
    '创业板': cy_yearly,
    '纳指': nq_yearly
})
for year, row in yearly.iterrows():
    print(f"  {int(year)}: 策略 {row['策略']*100:>6.2f}% | 创业板 {row['创业板']*100:>7.2f}% | 纳指 {row['纳指']*100:>7.2f}%")

# ============ 7. 绘图 ============
print("\n🎨 生成图表...")
plt.rcParams['font.sans-serif'] = ['WenQuanYi Zen Hei', 'DejaVu Sans']
plt.rcParams['axes.unicode_minus'] = False
plt.rcParams['font.family'] = 'sans-serif'

fig = plt.figure(figsize=(18, 16))
# 增加顶部指标卡区域
ax_metrics = fig.add_axes([0.05, 0.94, 0.9, 0.04])
ax_metrics.axis('off')
axes = fig.subplots(3, 1, gridspec_kw={'height_ratios': [3, 1, 1.2], 'hspace': 0.15})
fig.subplots_adjust(top=0.92)

dates = df['date'].iloc[start_idx:]
nav_strat = df['strategy_nav'].iloc[start_idx:]
nav_cy = df['cy_nav'].iloc[start_idx:]
nav_nq = df['nq_nav'].iloc[start_idx:]
nav_eq = df['equal_nav'].iloc[start_idx:]

# --- 子图1: 净值曲线 ---
ax1 = axes[0]
ax1.plot(dates, nav_strat, label='动量轮动策略', color='#E74C3C', linewidth=2.5)
ax1.plot(dates, nav_cy, label='创业板ETF(159915)', color='#2ECC71', linewidth=1.5, alpha=0.8)
ax1.plot(dates, nav_nq, label='纳指ETF(513100)', color='#3498DB', linewidth=1.5, alpha=0.8)
ax1.plot(dates, nav_eq, label='等权持有', color='#9B59B6', linewidth=1.5, alpha=0.7, linestyle='--')
ax1.set_ylabel('净值', fontsize=12)
ax1.set_title('动量轮动策略回测 (2014.01 - 2026.05) —— 创业板ETF vs 纳指ETF', fontsize=16, fontweight='bold', color='#2C3E50')
ax1.legend(fontsize=11, loc='upper left')
ax1.grid(True, alpha=0.3)
ax1.set_yscale('log')
ax1.yaxis.set_major_formatter(FuncFormatter(lambda y, _: f'{y:.1f}'))

# 标注关键点位
ymax = nav_strat.max()
ymax_idx = nav_strat.idxmax()
ax1.annotate(f'峰值: {ymax:.2f}', 
             xy=(dates.iloc[ymax_idx - start_idx], ymax),
             xytext=(dates.iloc[ymax_idx - start_idx], ymax*1.5),
             arrowprops=dict(arrowstyle='->', color='gray', lw=1.5),
             fontsize=9, color='gray')

# --- 子图2: 持仓信号 ---
ax2 = axes[1]
pos_markers = df['position'].iloc[start_idx:].map({'cy': 1, 'nq': 2, 'cash': 0})
colors_map = {'cy': '#2ECC71', 'nq': '#3498DB', 'cash': '#95A5A6'}
ax2.fill_between(dates, 0, 1, 
                 where=(df['position'].iloc[start_idx:] == 'cy').values,
                 color='#2ECC71', alpha=0.3, label='满仓创业板', step='post')
ax2.fill_between(dates, 0, 1,
                 where=(df['position'].iloc[start_idx:] == 'nq').values,
                 color='#3498DB', alpha=0.3, label='满仓纳指', step='post')
ax2.fill_between(dates, 0, 1,
                 where=(df['position'].iloc[start_idx:] == 'cash').values,
                 color='#95A5A6', alpha=0.3, label='空仓(逆回购)', step='post')
ax2.set_ylim(0, 1.5)
ax2.set_yticks([])
ax2.set_ylabel('持仓', fontsize=12)
ax2.legend(fontsize=10, loc='upper right', ncol=3)
ax2.set_title('持仓信号分布', fontsize=13, fontweight='bold')
ax2.grid(True, alpha=0.2)

# --- 子图3: 最大回撤 ---
ax3 = axes[2]
rolling_max = nav_strat.expanding().max()
drawdown = (nav_strat - rolling_max) / rolling_max
ax3.fill_between(dates, drawdown * 100, 0, color='#E74C3C', alpha=0.6)
ax3.set_ylabel('回撤(%)', fontsize=12)
ax3.set_xlabel('日期', fontsize=12)
ax3.set_title(f'策略回撤曲线 (最大回撤: {drawdown.min()*100:.2f}%)', fontsize=13, fontweight='bold')
ax3.grid(True, alpha=0.3)
ax3.set_ylim(drawdown.min() * 100 * 1.2, 2)

# 标记最大回撤点
max_dd_idx = drawdown.idxmin()
ax3.annotate(f'最大回撤: {drawdown.min()*100:.2f}%\n{df.iloc[max_dd_idx]["date"].strftime("%Y-%m-%d")}',
             xy=(dates.iloc[max_dd_idx - start_idx], drawdown.min() * 100),
             xytext=(dates.iloc[max_dd_idx - start_idx], drawdown.min() * 100 * 0.7),
             arrowprops=dict(arrowstyle='->', color='darkred', lw=1.5),
             fontsize=9, color='darkred', ha='center')

# === 顶部指标卡 ===
metrics_text = (
    f'年化收益 {metrics_strategy["年化收益"]}  |  '
    f'最大回撤 {metrics_strategy["最大回撤"]}  |  '
    f'夏普比率 {metrics_strategy["夏普比率"]}  |  '
    f'Calmar {metrics_strategy["Calmar比率"]}  |  '
    f'日胜率 {metrics_strategy["日胜率"]}  |  '
    f'总收益 {metrics_strategy["总收益率"]}'
)
ax_metrics.text(0.5, 0.5, metrics_text, transform=ax_metrics.transAxes,
                fontsize=13, ha='center', va='center', fontfamily='monospace',
                bbox=dict(boxstyle='round,pad=0.5', facecolor='#2C3E50', alpha=0.08))

plt.tight_layout(pad=2.5, rect=[0, 0, 1, 0.93])
output_path = '/home/ubuntu/backtest_momentum.png'
plt.savefig(output_path, dpi=150, bbox_inches='tight')
print(f"✅ 图表已保存: {output_path}")

# ============ 8. 额外: 持仓期间的收益贡献 ============
print("\n📊 收益贡献分析")
cy_days = (df['position'] == 'cy').sum()
nq_days = (df['position'] == 'nq').sum()
cash_days = (df['position'] == 'cash').sum()

# 各持仓状态下的累计收益
cy_contrib = (1 + df.loc[df['position'] == 'cy', 'cy_daily_ret']).prod() - 1
nq_contrib = (1 + df.loc[df['position'] == 'nq', 'nq_daily_ret']).prod() - 1
cash_contrib = (1 + 0.0000785) ** cash_days - 1

# 总收益
total_strat_ret = nav_strat.iloc[-1] - 1
print(f"  持有创业板: {cy_days}天, 期间收益 {cy_contrib*100:.2f}%")
print(f"  持有纳指:   {nq_days}天, 期间收益 {nq_contrib*100:.2f}%")
print(f"  空仓逆回购: {cash_days}天, 期间收益 {cash_contrib*100:.2f}%")
print(f"  策略总收益: {total_strat_ret*100:.2f}%")

# ============ 9. 换手率统计 ============
print("\n🔄 换手率统计")
df['pos_change'] = df['position'].ne(df['position'].shift()).astype(int)
# 排除第一次信号出现
trades = df['pos_change'].iloc[start_idx:].sum()
print(f"  总交易次数: {trades}次 (进入新仓位算一次)")
print(f"  年均交易: {trades / ((len(df)-start_idx)/252):.1f}次/年")
