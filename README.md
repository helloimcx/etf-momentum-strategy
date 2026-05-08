# ETF 动量轮动策略 · 回测与模拟交易系统

每日在 **创业板ETF(159915)** 与 **纳指ETF(513100)** 之间，选择近1月涨幅更大的满仓持有，均不满足条件时空仓逆回购。

## 项目结构

```
├── backtest_momentum.py      # 回测脚本（Python）
├── trading_sim/
│   ├── simulator.py          # 模拟交易引擎
│   ├── app.py                # Flask Web 仪表盘
│   └── templates/
│       └── index.html        # Chart.js 前端仪表盘
├── requirements.txt          # 依赖
└── README.md                 # 本文件
```

## 核心结果

- **回测年化收益**: 29.17%（2014-2026，不含佣金）
- **模拟交易年化**: 25.66%（含万0.5佣金）
- **最大回撤**: -27.36%
- **夏普比率**: 0.96-1.08

## 使用方式

```bash
# 回测
python3 backtest_momentum.py

# 启动模拟交易仪表盘
cd trading_sim && python3 app.py
# 访问 http://localhost:9876
```

## 数据来源

东方财富 (East Money) — akshare 库

## 声明

仅供学习研究，不构成投资建议。
