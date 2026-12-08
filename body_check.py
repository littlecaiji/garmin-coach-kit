#!/usr/bin/env python3
"""恢复状态体检：最近 N 天的 HRV / 静息心率 / 睡眠 / 身体电量 + 闸门判定。

## 为什么需要它

周报一周只有一次，而「我这周能不能上强度」这个问题随时会问。周报里的恢复表格
是「上周 Mon–Sun」的聚合，看不出**今早刚出的 HRV**；而闸门看的是最近 14 天趋势。
两者口径不同，临时想判断只能重跑一整份周报（还会撞幂等闸门）。

这个脚本直接把闸门的输入和输出都打出来，口径与周报完全一致 ——
判定结果直接调用 `coach_state.autonomic_gate()`，**不复制一份判断逻辑**，
否则「脚本说恢复了、周报说没恢复」迟早分叉。

## 用法

    python3 body_check.py              # 最近 14 天
    python3 body_check.py --days 21
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
from datetime import date, datetime, timedelta

from garminconnect import Garmin

import coach_state

TOKEN_DIR = os.path.expanduser("~/.garminconnect")


def connect():
    if not os.path.isdir(TOKEN_DIR):
        sys.exit(f"❌ 找不到 token 目录 {TOKEN_DIR}")
    c = Garmin()
    c.login(TOKEN_DIR)
    try:
        c.client.dump(TOKEN_DIR)      # 轮转结果落盘，供 workflow 回写 secret
    except Exception as e:
        print(f"   ⚠️ token 回写失败（{type(e).__name__}: {e}）")
    return c


def _n(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def fetch(client, days):
    """逐日取 HRV / RHR / 睡眠。字段名与 analyze_training._fetch_autonomic 保持一致。"""
    end = datetime.now().date()
    start = end - timedelta(days=days)
    rows, rhr_series, hrv_series = [], [], []
    hrv_last = hrv_status = hrv_baseline = None
    d = start
    while d <= end:
        ds = d.strftime("%Y-%m-%d")
        rhr = sleep_min = min_hr = bb = None
        try:
            s = client.get_user_summary(ds) or {}
            rhr = _n(s.get("restingHeartRate"))
            min_hr = _n(s.get("minHeartRate"))
            bb = _n(s.get("bodyBatteryHighestValue"))
            if s.get("sleepingSeconds"):
                sleep_min = _n(s["sleepingSeconds"])
                sleep_min = sleep_min / 60.0 if sleep_min else None
        except Exception:
            pass
        hrv = status = low_line = None
        try:
            hsum = ((client.get_hrv_data(ds) or {}).get("hrvSummary") or {})
            hrv = _n(hsum.get("lastNightAvg"))
            status = hsum.get("status")
            low_line = _n((hsum.get("baseline") or {}).get("lowUpper"))
            if hrv is not None:
                hrv_last, hrv_status = hrv, status
                hrv_baseline = hsum.get("baseline")
        except Exception:
            pass
        if rhr is not None:
            rhr_series.append((ds, rhr))
        if hrv is not None:
            hrv_series.append((ds, hrv))
        rows.append({"d": ds, "hrv": hrv, "status": status, "rhr": rhr,
                     "min_hr": min_hr, "sleep_h": (sleep_min / 60.0) if sleep_min else None,
                     "bb": bb, "low_line": low_line})
        d += timedelta(days=1)
    return {"rows": rows, "rhr_series": rhr_series, "hrv_series": hrv_series,
            "hrv_last": hrv_last, "hrv_status": hrv_status, "hrv_baseline": hrv_baseline}


def _global_low(rows):
    """整段里出现过的最常见告警线（Garmin 的 baseline.lowUpper 会随滚动窗口变化，
    按天取值会把同一条线显示成不同数，这里取众数只用于展示）。"""
    lines = [r["low_line"] for r in rows if r["low_line"]]
    if not lines:
        return None
    return max(set(lines), key=lines.count)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    args = ap.parse_args()

    client = connect()
    print(f"✅ 已连接：{client.get_full_name()}")
    data = fetch(client, args.days)
    rows = data["rows"]

    print(f"\n逐日（{rows[0]['d']} → {rows[-1]['d']}）")
    print("  日期         HRV   状态        RHR   最低HR   睡眠h   BB高")
    for r in rows:
        hrv = f"{r['hrv']:>4.0f}" if r["hrv"] is not None else "   —"
        rhr = f"{r['rhr']:>4.0f}" if r["rhr"] is not None else "   —"
        mhr = f"{r['min_hr']:>6.0f}" if r["min_hr"] is not None else "     —"
        slp = f"{r['sleep_h']:>6.1f}" if r["sleep_h"] is not None else "     —"
        bb = f"{r['bb']:>5.0f}" if r["bb"] is not None else "    —"
        _line = r["low_line"] or _global_low(rows) or coach_state.HRV_FALLBACK_LOW
        note = "  🔴" if (r["hrv"] is not None and r["hrv"] < _line) else ""
        print(f"  {r['d']}  {hrv}  {(r['status'] or '—'):<10}  {rhr}  {mhr}  {slp}  {bb}{note}")

    hrv_vals = [v for _, v in data["hrv_series"]]
    rhr_vals = [v for _, v in data["rhr_series"]]
    print("\n汇总")
    if hrv_vals:
        _bl = data["hrv_baseline"] or {}
        _lo = _bl.get("lowUpper")
        print(f"  HRV   ：最新 {hrv_vals[-1]:.0f} ｜ 窗口均值 {statistics.mean(hrv_vals):.1f}"
              f" ｜ 最低 {min(hrv_vals):.0f} ｜ 最高 {max(hrv_vals):.0f}"
              f" ｜ 告警线 {_lo if _lo is not None else '—'} ｜ 状态 {data['hrv_status'] or '—'}")
    if rhr_vals:
        print(f"  RHR   ：最新 {rhr_vals[-1]:.0f} ｜ 中位 {statistics.median(rhr_vals):.0f}"
              f" ｜ 最低 {min(rhr_vals):.0f} ｜ 最高 {max(rhr_vals):.0f}"
              f"（{len(rhr_vals)} 天）")
    sl = [r["sleep_h"] for r in rows if r["sleep_h"]]
    if sl:
        print(f"  睡眠  ：均值 {statistics.mean(sl):.1f}h ｜ 最近 {sl[-1]:.1f}h")

    # ── 闸门判定：唯一真相源是 coach_state，不在本文件里复制逻辑 ──
    gate = coach_state.autonomic_gate(
        hrv_last=data["hrv_last"], hrv_status=data["hrv_status"],
        hrv_baseline=data["hrv_baseline"], rhr_series=data["rhr_series"])
    print("\n自主神经闸门")
    if gate["blocked"]:
        print("  🔴 **触发 —— 本周不上强度**")
        for r in gate["reasons"]:
            print(f"     · {r}")
        print("  ⚠️ TSB 再好也不上强度：TSB 只反映训练负荷，看不到自主神经状态。")
    else:
        print("  ✅ **未触发 —— 可以上强度**")
        _line = _global_low(rows) or coach_state.HRV_FALLBACK_LOW
        print(f"     静息心率连升天数 {gate.get('rhr_rise', 0)} ｜ 判据门槛："
              f"HRV 跌破 {_line:.0f}；"
              f"RHR 高于中位 {coach_state.RHR_ELEVATION_BPM:.0f} / "
              f"高于最低 {coach_state.RHR_SHIFT_BPM:.0f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
