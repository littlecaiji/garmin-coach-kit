#!/usr/bin/env python3
"""单次活动体检：分段（lap）+ 峰值功率曲线 + 心率走向。

## 为什么需要它

周报只回答「这周练得怎么样」，回答不了「这一次到底发生了什么」。而实际决策
经常卡在后者：2026-11-30 室内 CP20 因体温被迫中止，用户反馈「前半段功率还不错」
—— 这种「中止前的数字能不能用」的判断，必须看 lap 级功率 + 当时心率，
看周汇总永远看不出来。

## 用法

    python3 inspect_activity.py                    # 昨天
    python3 inspect_activity.py --date 2026-11-30
    python3 inspect_activity.py --date 2026-11-30 --id 1234567890   # 直接指定活动

输出全部走 stdout（Actions 日志里直接可读），不写文件、不动 state。

## ⚠️ token 轮转

本脚本只读，但 garminconnect 在 access token 临近过期时会**自动刷新**，
而 refresh token 是轮转的 —— 刷新结果必须写回 secret，否则这张票就废了。
所以调用方（inspect-activity.yml）在跑完后必须做 dump + 回写，
并且与其它工作流共用 concurrency group `garmin-tokens`。见 keepalive_token.py 的说明。
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, timedelta

from garminconnect import Garmin

TOKEN_DIR = os.path.expanduser("~/.garminconnect")


# ────────────────────────────── 连接 ──────────────────────────────
def connect():
    if not os.path.isdir(TOKEN_DIR):
        sys.exit(f"❌ 找不到 token 目录 {TOKEN_DIR}")
    c = Garmin()
    c.login(TOKEN_DIR)
    try:
        c.client.dump(TOKEN_DIR)          # 轮转结果立刻落盘，供 workflow 回写
    except Exception as e:
        print(f"   ⚠️ token 回写失败（{type(e).__name__}: {e}）")
    return c


# ────────────────────────────── 小工具 ──────────────────────────────
def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _fmt(v, unit="", nd=0):
    if v is None:
        return "—"
    try:
        return f"{float(v):.{nd}f}{unit}"
    except (TypeError, ValueError):
        return str(v)


def _dur(sec):
    sec = int(_num(sec))
    if sec <= 0:
        return "—"
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ────────────────────────────── 峰值功率 ──────────────────────────────
POWER_KEYS = ("directPower", "directCorrectedPower", "directPowerB")
HR_KEYS = ("directHeartRate", "directHeartRateB")
TIME_KEYS = ("sumElapsed", "sumElapsedB")


def _series(details, keys):
    """从 activityDetailsMetrics 里抽一条序列；找不到返回 None。"""
    desc = details.get("metricDescriptors") or []
    index = {}
    for m in desc:
        k = m.get("key")
        if k:
            index.setdefault(k, m.get("metricsIndex"))
    idx = next((index[k] for k in keys if k in index), None)
    if idx is None:
        return None
    rows = details.get("activityDetailMetrics") or []
    out = []
    for r in rows:
        vals = r.get("metrics") or []
        out.append(vals[idx] if idx < len(vals) else None)
    return out


def peak_curve(power, dt, windows=(60, 300, 600, 1200, 1800, 2700, 3600)):
    """每个窗口的最长平均功率。dt = 采样间隔（秒）。

    窗口内非空样本占比 <70% 视为数据不足，跳过 —— 否则中途断记会被算成「零功率」，
    把一个间断的骑法误判成掉功率。
    """
    if not power or dt <= 0:
        return []
    out = []
    n = len(power)
    for sec in windows:
        w = max(1, int(round(sec / dt)))
        if w > n:
            break
        best, cur_sum, cur_cnt = 0.0, 0.0, 0
        for i, v in enumerate(power):
            if v is not None:              # 断记样本不参与均值，只影响填充率
                cur_sum += float(v)
                cur_cnt += 1
            if i >= w:
                old = power[i - w]
                if old is not None:
                    cur_sum -= float(old)
                    cur_cnt -= 1
            if i >= w - 1 and cur_cnt >= 0.7 * w:
                avg = cur_sum / cur_cnt
                if avg > best:
                    best = avg
        if best > 0:
            out.append((sec, best))
    return out


def minute_trace(series, dt, last_n=None):
    """按分钟聚合，返回 [(min, avg)]；用于看心率/功率的时间走向。

    last_n=None 表示全量输出 —— 判断「一次测试在哪一分钟崩的」必须看全程，
    截掉前段会把最关键的掉速拐点藏在窗口外面。
    """
    if not series or dt <= 0:
        return []
    per_min = max(1, int(round(60.0 / dt)))
    out = []
    for i in range(0, len(series), per_min):
        chunk = [v for v in series[i:i + per_min] if v is not None]
        if chunk:
            out.append((i // per_min + 1, sum(chunk) / len(chunk)))
    return out[-last_n:] if last_n else out


# ────────────────────────────── 主流程 ──────────────────────────────
def inspect(g, act, show_minutes=True):
    aid = act.get("activityId")
    name = (act.get("activityName") or "").strip()
    print("\n" + "═" * 78)
    print(f"活动 {aid} ｜ {name}")
    print("─" * 78)

    dur = _num(act.get("duration") or act.get("elapsedDuration"))
    dist = _num(act.get("distance")) / 1000.0
    print(f"开始        ：{str(act.get('startTimeLocal') or '?')[:19]}")
    print(f"类型        ：{(act.get('activityType') or {}).get('typeKey', '?')}"
          f" ｜ 时长 {_dur(dur)} ｜ 距离 {dist:.2f}km")
    print(f"平均功率    ：{_fmt(act.get('avgPower'), 'W')}"
          f" ｜ NP {_fmt(act.get('normPower') or act.get('normPower2'), 'W')}"
          f" ｜ 最大 {_fmt(act.get('maxPower'), 'W')}")
    print(f"训练负荷    ：TSS {_fmt(act.get('trainingStressScore'), '', 1)}"
          f" ｜ IF {_fmt(act.get('intensityFactor'), '', 2)}")
    print(f"心率        ：平均 {_fmt(act.get('averageHR'), '')}"
          f" ｜ 最高 {_fmt(act.get('maxHR'), '')}")
    print(f"踏频        ：平均 {_fmt(act.get('averageBikingCadenceInRevPerMinute'), '')}"
          f" ｜ 最高 {_fmt(act.get('maxBikingCadenceInRevPerMinute'), '')}")
    print(f"卡路里      ：{_fmt(act.get('calories'), '')}"
          f" ｜ 有氧训练效果 {_fmt(act.get('aerobicTrainingEffect'), '', 1)}")

    # ── 分段 ──
    try:
        splits = g.get_activity_splits(aid) or {}
        laps = splits.get("lapDTOs") or []
    except Exception as e:
        laps = []
        print(f"\n分段         ：读取失败（{type(e).__name__}）")
    if laps:
        print(f"\n分段（{len(laps)} 个）")
        print("  #  时长      距离km   平均W    NP    平均HR  最大HR  踏频")
        for i, lap in enumerate(laps, 1):
            print(f"  {i:<2} {_dur(lap.get('duration')):<9} "
                  f"{_num(lap.get('distance')) / 1000.0:6.2f}  "
                  f"{_fmt(lap.get('averagePower'), '', 0):>6}  "
                  f"{_fmt(lap.get('normalizedPower') or lap.get('avgPower'), '', 0):>5}  "
                  f"{_fmt(lap.get('averageHR'), '', 0):>6}  "
                  f"{_fmt(lap.get('maxHR'), '', 0):>6}  "
                  f"{_fmt(lap.get('averageBikeCadence'), '', 0):>5}")

    # ── 采样流 ──
    # ⚠️ maxchart 默认只有 2000 —— 55min 的骑行直接砍掉一半（2026-12-01 实测：
    # 55:09 的活动只回来 1664 点、覆盖前 28min，**测试段整段不在里面**，
    # 于是峰值功率曲线全是热身和冲刺段算出来的假数字）。必须显式放大。
    try:
        details = g.get_activity_details(aid, maxchart=20000) or {}
    except Exception as e:
        print(f"\n采样流       ：读取失败（{type(e).__name__}）")
        return

    power = _series(details, POWER_KEYS)
    hr = _series(details, HR_KEYS)
    elapsed = _series(details, TIME_KEYS)
    n = len(power or hr or [])
    if not n:
        print("\n采样流       ：无数据")
        return
    total = _num(elapsed[-1]) if elapsed and elapsed[-1] is not None else 0
    if not total:
        total = dur                       # sumElapsed 缺失时用活动时长兜底
    dt = total / n if total else 1.0
    print(f"\n采样流       ：{n} 点 ｜ 采样间隔 ≈ {dt:.2f}s ｜ 覆盖 {_dur(total)}")
    if dur and n * dt < 0.9 * dur:
        print(f"   ⚠️ 采样流只覆盖 {n * dt:.0f}s / 活动 {dur:.0f}s —— 数据被截断，"
              f"下面的峰值曲线与逐分钟表**不代表全程**，以分段表为准。")

    curve = peak_curve(power, dt)
    if curve:
        print("\n峰值平均功率（整段活动内最长平均）")
        for sec, w in curve:
            print(f"  {_dur(sec):>8}  {w:6.0f}W")

    # ── 左右平衡 ──
    # 为什么单独拎出来：左右比例**不是固定属性**，它随功率、踏频、疲劳漂移。
    # 「台子上左腿多、路骑右腿多」这种反转，只看整课均值永远分不清是设定差异
    # 还是「骑久了弱侧先掉」。按 lap 展开才能看到漂移方向。
    _keys = [m.get("key") for m in (details.get("metricDescriptors") or []) if m.get("key")]
    _bkey = next((k for k in _keys if "alance" in k.lower()), None)
    # ⚠️ 量纲/方向都要看 key 名：固件里叫 directRightBalance 的，**值就是右脚占比**。
    # 2026-12-07 踩过：默认按左脚解读，把 52/48 印成「左多」，和 fitting 的
    # 「左48/右52」正好镜像，差点得出「左右反转」的错误结论。
    _is_right = "ight" in (_bkey or "").lower()
    if _bkey:
        _lr = _series(details, (_bkey,))
        print(f"\n左右平衡（{_bkey} · 值= {'右脚' if _is_right else '左脚'}占比，按分段）")
        print("  #  时长      平均W    L%     R%")
        _all = []
        _t = 0.0
        for i, lap in enumerate(laps, 1):
            _d = _num(lap.get("duration"))
            i0 = int(round(_t / dt))
            i1 = int(round((_t + _d) / dt))
            _t += _d
            chunk = [v for v in _lr[i0:i1] if v is not None]
            if not chunk:
                continue
            v = sum(chunk) / len(chunk)
            if v <= 1.5:                   # 有的固件存 0–1 比例
                v *= 100.0
            if not (1.0 < v < 99.0):       # 0/100 = 单侧无数据（滑行时解锁等）
                continue
            left = (100.0 - v) if _is_right else v
            _all.append(left)
            print(f"  {i:<2} {_dur(_d):<9} {_num(lap.get('averagePower')):6.0f}  "
                  f"{left:5.1f}  {100 - left:5.1f}")
        if _all:
            _m = lambda xs: sum(xs) / len(xs)
            _k = max(1, len(_all) // 3)
            print(f"  → 全段 L {_m(_all):.1f} / R {100 - _m(_all):.1f}"
                  f" ｜ 前 1/3 L {_m(_all[:_k]):.1f}"
                  f" ｜ 中 1/3 L {_m(_all[_k:len(_all) - _k]):.1f}"
                  f" ｜ 后 1/3 L {_m(_all[-_k:]):.1f}")
    elif "--dump-keys" in sys.argv:
        print(f"\n左右平衡    ：未找到含 'alance' 的指标。可用 key（{len(_keys)} 个）：")
        print("   " + ", ".join(_keys))
    else:
        print("\n左右平衡    ：该活动没有左右平衡数据（单边功率计或未记录）")

    if show_minutes and power:
        print("\n逐分钟功率（全程）")
        for m, w in minute_trace(power, dt):
            print(f"  min {m:>3}  {w:6.0f}W")
    if show_minutes and hr:
        print("\n逐分钟心率（全程）")
        for m, h in minute_trace(hr, dt):
            print(f"  min {m:>3}  {h:6.0f}bpm")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD，默认昨天")
    ap.add_argument("--id", help="直接指定 activityId")
    ap.add_argument("--quiet-minutes", action="store_true", help="不打印逐分钟明细")
    ap.add_argument("--dump-keys", action="store_true",
                    help="找不到左右平衡时，列出该活动全部指标 key")
    args = ap.parse_args()

    g = connect()
    print(f"✅ 已连接：{g.get_full_name()}")

    if args.id:
        acts = [g.get_activity(args.id)]
    else:
        day = (date.fromisoformat(args.date) if args.date
               else date.today() - timedelta(days=1))
        print(f"窗口：{day.isoformat()}")
        acts = g.get_activities_by_date(day.isoformat(), day.isoformat()) or []

    if not acts:
        print("⚠️ 没有活动")
        return 0

    print(f"活动数：{len(acts)}")
    for a in sorted(acts, key=lambda x: str(x.get("startTimeLocal") or "")):
        inspect(g, a, show_minutes=not args.quiet_minutes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
