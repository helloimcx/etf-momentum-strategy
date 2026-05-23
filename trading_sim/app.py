#!/usr/bin/env python3
"""
ETF动量轮动策略 — Web仪表盘
"""

from flask import Flask, render_template, jsonify, request
from simulator import (
    init_db, start_simulation, get_latest_state,
    get_equity_series, get_trade_history, get_metrics, sim_state,
    DEFAULT_START_DATE, DEFAULT_END_DATE, INITIAL_CAPITAL, LOOKBACK,
    CY_CODE, NQ_CODE, COMMISSION_RATE
)
import threading
import time
import os

app = Flask(__name__)

# 确保数据库已初始化
init_db()

# 后台模拟线程
sim_thread = None


def ensure_simulation():
    """确保模拟在后台运行"""
    global sim_thread
    # 已完成的不重启
    if sim_state['progress'] >= 1.0 and not sim_state['running']:
        return False
    if sim_thread is None or not sim_thread.is_alive():
        if not sim_state['running']:
            def _start():
                init_db()
                time.sleep(0.5)
                result = start_simulation()
                # 如果start_simulation返回None（已完成），设置进度
                if result is None and sim_state['progress'] < 1.0:
                    pass  # 状态已在start_simulation中设置
            sim_thread = threading.Thread(target=_start, daemon=True)
            sim_thread.start()
            return True
    return False


@app.route('/')
def index():
    """主仪表盘页面"""
    ensure_simulation()
    return render_template('index.html')


@app.route('/api/status')
def api_status():
    """API: 当前状态"""
    ensure_simulation()
    state = get_latest_state()
    metrics = get_metrics()
    return jsonify({
        'state': sim_state,
        'latest': state['latest'],
        'snap_count': state['snap_count'],
        'trade_count': state['trade_count'],
        'metrics': metrics,
        'initial_capital': state['initial_capital']
    })


@app.route('/api/equity')
def api_equity():
    """API: 权益曲线"""
    series = get_equity_series()
    return jsonify(series)


@app.route('/api/trades')
def api_trades():
    """API: 交易历史"""
    page = request.args.get('page', 0, type=int)
    result = get_trade_history(page=page)
    return jsonify(result)


@app.route('/api/control/<action>', methods=['GET', 'POST'])
def api_control(action):
    """API: 控制模拟"""
    if action == 'pause':
        sim_state['paused'] = True
        return jsonify({'status': 'paused'})
    elif action == 'resume':
        sim_state['paused'] = False
        return jsonify({'status': 'resumed'})
    elif action == 'speed':
        speed = int(sim_state['speed'])
        if speed >= 100:
            speed = 1
        else:
            speed = speed * 2
        sim_state['speed'] = speed
        return jsonify({'status': 'speed_changed', 'speed': speed})
    elif action == 'stop':
        sim_state['running'] = False
        return jsonify({'status': 'stopped'})
    elif action == 'restart':
        # 从 POST body 或 GET 参数读取日期
        data = request.get_json(silent=True) or {}
        start = data.get('start_date') or request.args.get('start_date')
        end = data.get('end_date') or request.args.get('end_date')

        # 清空DB并重启
        import sqlite3
        conn = sqlite3.connect(os.path.join(os.path.dirname(__file__), 'trade_log.db'))
        c = conn.cursor()
        c.execute('DELETE FROM portfolio_snapshots')
        c.execute('DELETE FROM trades')
        conn.commit()
        conn.close()
        sim_state['running'] = False
        sim_state['paused'] = False
        time.sleep(1)
        global sim_thread

        def _restart():
            init_db()
            time.sleep(0.5)
            start_simulation(start_date=start, end_date=end)

        sim_thread = threading.Thread(target=_restart, daemon=True)
        sim_thread.start()
        return jsonify({'status': 'restarted', 'start_date': sim_state['start_date'], 'end_date': sim_state['end_date']})
    return jsonify({'error': 'unknown_action'})


@app.route('/api/config')
def api_config():
    """API: 当前配置"""
    return jsonify({
        'start_date': sim_state.get('start_date', DEFAULT_START_DATE),
        'end_date': sim_state.get('end_date', DEFAULT_END_DATE),
        'default_start_date': DEFAULT_START_DATE,
        'default_end_date': DEFAULT_END_DATE,
        'initial_capital': INITIAL_CAPITAL,
        'lookback': LOOKBACK,
        'commission_rate': COMMISSION_RATE,
        'etf_codes': {'cy': CY_CODE, 'nq': NQ_CODE},
    })


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 9876))
    print(f"🚀 Web仪表盘启动: http://localhost:{port}")
    app.run(host='0.0.0.0', port=port, debug=False, threaded=True)
