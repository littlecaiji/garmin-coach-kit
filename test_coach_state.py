#!/usr/bin/env python3
"""coach_state 规则引擎离线自测 —— 不连网、不依赖 Garmin。

构造几组假的「上周完成度」，验证升档 / 退档 / 降级 / 封顶逻辑符合教练意图。
跑法：python3 test_coach_state.py
"""
import copy
import datetime as _dtime
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)   # 本文件与 coach_state.py 同级

import coach_state as cs  # noqa: E402

FAIL = []


def check(name, got, want):
    ok = got == want
    print(f"{'✅' if ok else '❌'} {name}: got={got!r} want={want!r}")
    if not ok:
        FAIL.append(name)


def sess(name, done, total, verdicts=None):
    """伪造一条 _analyze_intervals 输出。"""
    verdicts = verdicts or (["ok"] * done + ["faded"] * (total - done))
    return {
        "name": name, "done": done, "total": total,
        "reps": [{"verdict": v, "power": 200, "hr": 160} for v in verdicts],
    }


def base():
    return copy.deepcopy(cs.DEFAULT_STATE)


_WEEK0 = _dtime.datetime(2026, 10, 12, 8, 45)   # 固定周一，保证结果可复现
_CLOCK = {"n": 0}


def run(compliance, tsb=0.0, state=None):
    """每次调用**前进一周**。

    advance() 现在按 ISO 周幂等（同一周重复运行不再推进档位/负重），所以模拟
    「连续多周」的测试必须把日期往前走。否则所有调用都落在同一周里、档位纹丝
    不动 —— 这批测试最初就是这么失败的，那不是引擎的问题，是测试的假设过时了。
    """
    _CLOCK["n"] += 1
    st = state or base()
    today = _WEEK0 + _dtime.timedelta(weeks=_CLOCK["n"] - 1)
    new, log = cs.advance(st, compliance, tsb, today=today)
    return new, log


print("── 1. 力量连续断档应逐级降档 ──")
# 阶梯是 full（A+B 两次）→ single（单次主课力量A）→ minimal（B 精简版）：
# 先减次数，再减内容。一次降到最轻反而会让人直接放弃。
st = base()
c = {"strength_sessions": 0, "quality": {}, "long_ride_km": 0, "long_ride_min": 0}
st, log = run(c, state=st)
check("第1周0次 mode", st["strength"]["mode"], "full")
check("第1周0次 missed", st["strength"]["consecutive_missed"], 1)
check("仅 1 周空缺不降级（可能只是漏记）", st["strength"]["mode"], "full")
st, log = run(c, state=st)
check("第2周0次 → 先减次数（single）", st["strength"]["mode"], "single")
check("降级日志点名力量A", any("单次主课力量A" in x for x in log), True)
st, log = run(c, state=st)
check("第3周0次 missed", st["strength"]["consecutive_missed"], 3)
check("第3周0次 → 再减内容（minimal）", st["strength"]["mode"], "minimal")
st, log = run(c, state=st)
check("第4周仍在 minimal，不越级", st["strength"]["mode"], "minimal")
check("降级后负重不变", st["strength"]["weights"]["bridge"], 20.0)

print("\n── 2. 力量连续两周完成应加重 ──")
c2 = {"strength_sessions": 2, "quality": {}, "long_ride_km": 0, "long_ride_min": 0}
st, log = run(c2, state=base())
check("1周完成 未加重", st["strength"]["weights"]["bridge"], 20.0)
st, log = run(c2, state=st)
check("2周完成 → 臀桥 22.5", st["strength"]["weights"]["bridge"], 22.5)
check("2周完成 → 硬拉 22.5", st["strength"]["weights"]["rdl"], 22.5)
check("2周完成 → 分腿蹲 9", st["strength"]["weights"]["split_squat"], 9.0)
check("2周完成 → 髂腰肌 2.5", st["strength"]["weights"]["hipflex"], 2.5)

print("\n── 3. 阈值课满组两周升档 ──")
c3 = {"strength_sessions": 2, "quality": {"threshold": [sess("阈值课 3×10min", 3, 3)]},
      "long_ride_km": 0, "long_ride_min": 0}
st, log = run(c3, state=base())
check("1周满组 不变", (st["quality"]["threshold"]["sets"], st["quality"]["threshold"]["reps"]), (3, 10))
st, log = run(c3, state=st)
check("2周满组 → 3×12", (st["quality"]["threshold"]["sets"], st["quality"]["threshold"]["reps"]), (3, 12))
# 升档后连续计数归零，所以下一档又要「连续两周」，第 3 周保持、第 4 周才再升
st, log = run(c3, state=st)
check("第3周保持 3×12", (st["quality"]["threshold"]["sets"], st["quality"]["threshold"]["reps"]), (3, 12))
st, log = run(c3, state=st)
check("第4周 → 4×10", (st["quality"]["threshold"]["sets"], st["quality"]["threshold"]["reps"]), (4, 10))

print("\n── 4. 末组崩盘应退档 ──")
st = base()
st["quality"]["threshold"] = {"sets": 4, "reps": 12, "consecutive_ok": 0}
c4 = {"strength_sessions": 2, "quality": {"threshold": [sess("阈值课", 3, 4, ["ok", "ok", "ok", "blown"])]},
      "long_ride_km": 0, "long_ride_min": 0}
st, log = run(c4, state=st)
check("崩盘 4×12 → 4×10", (st["quality"]["threshold"]["sets"], st["quality"]["threshold"]["reps"]), (4, 10))
check("退档日志存在", any("退档" in x for x in log), True)

print("\n── 5. 崩盘但已在最低档不倒扣 ──")
st = base()
c5 = {"strength_sessions": 2, "quality": {"threshold": [sess("阈值课", 1, 3, ["ok", "blown", "blown"])]},
      "long_ride_km": 0, "long_ride_min": 0}
st, log = run(c5, state=st)
check("最低档维持 3×10", (st["quality"]["threshold"]["sets"], st["quality"]["threshold"]["reps"]), (3, 10))

print("\n── 6. VO2max 只加组数 ──")
c6 = {"strength_sessions": 2, "quality": {"vo2": [sess("VO2max间歇", 5, 5)]},
      "long_ride_km": 0, "long_ride_min": 0}
st, log = run(c6, state=base())
st, log = run(c6, state=st)
check("VO2 升到 6×3", (st["quality"]["vo2"]["sets"], st["quality"]["vo2"]["reps"]), (6, 3))

print("\n── 7. 长骑时长只随完成度上爬 ──")
c7 = {"strength_sessions": 2, "quality": {}, "long_ride_km": 85, "long_ride_min": 140,
      "planned_long_ride_min": 135}
st, log = run(c7, state=base())
check("1周达标 基准不变", st["endurance"]["long_ride_min"], 135)
st, log = run(c7, state=st)
check("2周达标 → 165", st["endurance"]["long_ride_min"], 165)
check("未达标不涨", run({"strength_sessions": 2, "quality": {}, "long_ride_km": 20,
                        "long_ride_min": 40, "planned_long_ride_min": 165},
                       state=st)[0]["endurance"]["long_ride_min"], 165)

print("\n── 7b. 长骑「时长够了但骑成节奏课」不算达标 ──")
# 2026-11-21 实测：232min / 99.2km / 747m，平均 143W 在 Z2，但 NP 184W、IF 0.87、
# 单次 TSS 290 是计划 125 的 2.3 倍 —— 爬坡被当成间歇骑。旧逻辑只看时长，
# 给了「达标」和更高的基准，等于奖励执行偏差。
_hard = {"strength_sessions": 2, "quality": {}, "long_ride_km": 99.2,
         "long_ride_min": 232, "planned_long_ride_min": 180, "long_ride_if": 0.87}
_st, _log = run(_hard, state=base())
check("IF 0.87 → 基准不涨", _st["endurance"]["long_ride_min"], 135)
check("IF 0.87 → 连续达标清零", _st["endurance"]["consecutive_long_ok"], 0)
check("IF 0.87 → 日志点明「骑成节奏课」",
      any("骑成节奏课" in x for x in _log), True)
check("IF 0.87 → IF 落盘", _st["endurance"]["last_long_if"], 0.87)

# 同样的时长，守住 Z2 就应该正常达标 —— 门槛不能误伤正常长骑
_ok = dict(_hard, long_ride_if=0.65)
_st, _log = run(_ok, state=base())
check("IF 0.65 → 正常达标", _st["endurance"]["consecutive_long_ok"], 1)
check("IF 0.65 → 日志不再提节奏课",
      any("骑成节奏课" in x for x in _log), False)

# 边界：恰好 0.75 放行，0.76 拦截（用 > 而不是 >=，山地路线留一点余量）
check("IF 恰好 0.75 → 放行",
      run(dict(_hard, long_ride_if=0.75), state=base())[0]["endurance"]["consecutive_long_ok"], 1)
check("IF 0.76 → 拦",
      run(dict(_hard, long_ride_if=0.76), state=base())[0]["endurance"]["consecutive_long_ok"], 0)

# 字段缺失（旧活动 / 未传）绝不冤枉 —— 退回纯时长判定
check("IF 缺失 → 只按时长判定，放行",
      run({k: v for k, v in _hard.items() if k != "long_ride_if"},
          state=base())[0]["endurance"]["consecutive_long_ok"], 1)

# 连续硬骑两周也不该攒出「连续达标」
_st = base()
_st, _ = run(_hard, state=_st)
_st, _ = run(_hard, state=_st)
check("连续两周硬骑 → 基准仍 135", _st["endurance"]["long_ride_min"], 135)

# ⚠️ 2026-11-30 实测踩到：上周只做了周一阈值 4×10（85min/42.9km）和周三 VO2，
# 周六长骑没做。阈值课成了「距离最长的一次骑行」，被当成长骑，于是报告写出
# 「🔴 长骑 85min 时长够了，但 IF 0.83 骑成节奏课」——85min 只有计划的 47%，
# 根本谈不上「时长够了」，真正该说的「长骑没骑」反而被盖掉。两处都要锁死。
_acts = [
    {"name": "建议·阈值课 4×10min", "distance": 42900, "duration": 5100,
     "activityType": {"typeKey": "cycling"}},
    {"name": "建议·VO2max间歇 6×3min", "distance": 30500, "duration": 3660,
     "activityType": {"typeKey": "cycling"}},
]
_quality = [{"name": "建议·阈值课 4×10min"}, {"name": "建议·VO2max间歇 6×3min"}]
check("质量课不算长骑（排除后无长骑）",
      cs.longest_ride(_acts, exclude=_quality), None)
check("不传 exclude 时仍取最长（向后兼容）",
      cs.longest_ride(_acts)["name"], "建议·阈值课 4×10min")
# 生产活动字段是 activityName（不是 name）—— 2026-12-21 实测踩到排除失效
_acts_real = [
    {"activityName": "建议·阈值课 4×10min", "distance": 38100, "duration": 4520,
     "activityType": {"typeKey": "indoor_cycling"}},
    {"activityName": "建议·VO2max间歇 7×3min", "distance": 33200, "duration": 4020,
     "activityType": {"typeKey": "indoor_cycling"}},
]
_quality_real = [{"name": a["activityName"]} for a in _acts_real]
check("activityName 的质量课也要被排除（生产字段）",
      cs.longest_ride(_acts_real, exclude=_quality_real), None)
check("真长骑仍能被选中",
      cs.longest_ride(_acts + [{"name": "宁波 公路骑行", "distance": 99000,
                                "duration": 13920,
                                "activityType": {"typeKey": "cycling"}}],
                      exclude=_quality)["name"], "宁波 公路骑行")

# 时长只完成 47% 时，即使 IF 超线也不能说「时长够了」，要按未达标处理
_short = {"strength_sessions": 2, "quality": {}, "long_ride_km": 42.9,
          "long_ride_min": 85, "planned_long_ride_min": 180, "long_ride_if": 0.83}
_ss, _sl = run(_short, state=base())
check("85min/计划180（47%）→ 基准不涨",
      _ss["endurance"]["long_ride_min"], 135)
check("47% 完成时不该说「时长够了」",
      any("时长够了" in x for x in _sl), False)
check("47% 完成时按未达标处理",
      any("未达标" in x for x in _sl), True)

print("\n── 8. FTP 不被自动上调 ──")
st, log = run({"strength_sessions": 2, "quality": {}, "long_ride_km": 0,
               "long_ride_min": 0, "ftp_estimate": 225.0})
check("current 保持不被覆盖", st["ftp"]["current"], cs.DEFAULT_STATE["ftp"]["current"])
check("estimate 被记录", st["ftp"]["estimate"], 225.0)
check("给出偏差提示", any("不自动调整" in x for x in log), True)

print("\n── 9. TSB 封顶与状态窗口 ──")
_, log = run({"strength_sessions": 2, "quality": {}, "long_ride_km": 0, "long_ride_min": 0}, tsb=-20)
check("TSB-20 触发封顶提示", any("封顶" in x for x in log), True)
_, log = run({"strength_sessions": 2, "quality": {}, "long_ride_km": 0, "long_ride_min": 0}, tsb=20)
check("TSB+20 状态窗口", any("状态窗口" in x for x in log), True)

print("\n── 10. 阶段判定 ──")
from datetime import datetime, timedelta  # noqa: E402
today = datetime(2026, 10, 9)
for days, want in [(70, "base"), (45, "build"), (25, "peak"), (12, "taper"), (-1, "post")]:
    st = base()
    st["goal"]["date"] = (today + timedelta(days=days)).strftime("%Y-%m-%d")
    check(f"距目标 {days} 天", cs.goal_phase(st, today), want)

print("\n── 11. 长骑专项的准入条件 ──")
ready = base()
ready["endurance"]["last_long_min"] = 140
check("base 阶段", cs.long_ride_variant(base(), "base", 0), "z2")
check("build + 有长骑基础", cs.long_ride_variant(ready, "build", 0), "hills")
check("peak + 有长骑基础", cs.long_ride_variant(ready, "peak", 0), "hills")
check("peak 疲劳时", cs.long_ride_variant(ready, "peak", -20), "z2")
check("build 但无长骑基础 → 不上专项", cs.long_ride_variant(base(), "build", 0), "z2")
_nos = copy.deepcopy(ready)
_nos["strength"]["mode"] = "minimal"
_nos["strength"]["consecutive_missed"] = 4
check("力量断档 → 不上专项", cs.long_ride_variant(_nos, "peak", 0), "z2")
check("缺口：默认仅缺长骑", len(cs.readiness_gaps(base(), 0)), 1)
check("缺口：疲劳时两条", len(cs.readiness_gaps(base(), -20)), 2)
check("缺口：就绪时为空", len(cs.readiness_gaps(ready, 5)), 0)

print("\n── 12. 周 TSS 由结构算出 ──")
t = cs.session_tss([(10, 0.50), (30, 0.97), (15, 0.45)])
check("TSS 计算合理", 30 < t < 60, True)

print("\n── 13. 状态文件向前兼容 ──")
import json  # noqa: E402
import tempfile  # noqa: E402
with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
    json.dump({"ftp": {"current": 200.0}}, f)
    p = f.name
st = cs.load(p)
check("旧文件缺字段补默认", st["strength"]["weights"]["bridge"], 20.0)
check("旧文件保留已存值", st["ftp"]["current"], 200.0)
check("缺失字段补默认", st["endurance"]["long_ride_min"], 135)
os.unlink(p)

print("\n── 14. 同周重复运行必须幂等（补跑不能顶档位）──")
# 这是真实踩到的坑：workflow 里「生成周报」无条件执行，而补跑是正常操作。
# 没有幂等保护时，同一份「上周完成度」会被反复消费，档位和负重一路往上爬，
# 全程零训练 —— 正是「负荷过山车」的生成机制。
_repeat = {
    "quality": {"threshold": [sess("阈值课", 3, 3)],
                "vo2": [sess("VO2max间歇", 5, 5)]},
    "strength_sessions": 2,
    "long_ride_min": 150.0,
    "long_ride_km": 90.0,
    "planned_long_ride_min": 135.0,
    "ftp_estimate": 217.0,
}
_mon = _dtime.datetime(2026, 10, 12, 8, 45)   # ISO 2026-W42
_thu = _dtime.datetime(2026, 10, 15, 20, 0)   # 同属 W42（补跑）
_nxt = _dtime.datetime(2026, 10, 19, 8, 45)   # W43，跨周


def _snap(st):
    return (st["quality"]["threshold"]["sets"], st["quality"]["threshold"]["reps"],
            st["quality"]["vo2"]["sets"], st["quality"]["vo2"]["reps"],
            st["strength"]["weights"]["bridge"], st["endurance"]["long_ride_min"])


_st = base()
_st, _ = cs.advance(_st, _repeat, 18.0, today=_mon)
_wk1 = _snap(_st)

_st, _ = cs.advance(_st, _repeat, 18.0, today=_mon)     # 同一天重试
_st, _log_thu = cs.advance(_st, _repeat, 18.0, today=_thu)  # 同周补跑
check("同周重复运行不推进档位/负重", _snap(_st), _wk1)
check("同周补跑日志说明了原因",
      any("同周重复运行" in x for x in _log_thu), True)
check("同周重复运行不刷新周标记", _st["last_advanced_week"], cs.week_key(_mon))

_st, _ = cs.advance(_st, _repeat, 18.0, today=_nxt)     # 跨周后必须恢复推进
check("跨周后周标记更新", _st["last_advanced_week"], cs.week_key(_nxt))
check("跨周后累计正常推进（VO2 升到 6×3）", _st["quality"]["vo2"]["sets"], 6)

# 旧文件里没有 last_advanced_week 这个字段时，必须照常推进（向前兼容）
_st2 = base()
_st2.pop("last_advanced_week", None)
_st2, _ = cs.advance(_st2, _repeat, 18.0, today=_nxt)
check("旧文件无此字段仍能推进（向前兼容）",
      _st2["last_advanced_week"], cs.week_key(_nxt))

# ══ §15 自主神经闸门（HRV / RHR）═══════════════════════════════════════════
# 用例数字全部取自 2026-10-12 的真实数据 —— 那天报告给出「TSB +16 状态窗口打开，
# 建议上 VO2max」，而实际 HRV 已跌破告警线、静息心率升了 9 bpm。闸门必须拦住它。
_BASE_HRV = {"lowUpper": 60, "balancedLow": 63, "balancedUpper": 78}


def gate(hrv=None, status=None, rhr=None, base_hrv=None):
    return cs.autonomic_gate(
        hrv_last=hrv, hrv_status=status,
        hrv_baseline=_BASE_HRV if base_hrv is None else base_hrv,
        rhr_series=[(f"d{i}", v) for i, v in enumerate(rhr or [])])


_g = gate(46, "LOW", [50, 55, 53, 56, 57, 58, 58, 59])
check("闸门：10/12 真实数据必须触发", _g["blocked"], True)
check("闸门：真实数据给出 2 条理由", len(_g["reasons"]), 2)
check("闸门：理由点出 HRV 数值", any("HRV 夜均 46" in r for r in _g["reasons"]), True)
check("闸门：理由点出 RHR 抬升", any("高 9 bpm" in r for r in _g["reasons"]), True)

# 健康场景：绝不能误伤 —— 误拦会让用户平白丢掉训练周
check("闸门：HRV 正常 + RHR 平稳 → 放行",
      gate(70, "BALANCED", [52, 51, 53, 52, 51])["blocked"], False)

# 边界：用 < 而不是 <=，恰好压在平衡区下限上算通过
check("闸门：HRV 恰好等于平衡区下限 → 放行",
      gate(63, "BALANCED", [50, 50])["blocked"], False)
check("闸门：HRV 低于平衡区下限一档 → 拦",
      gate(62, "BALANCED", [50, 50])["blocked"], True)
check("闸门：只有 status=LOW、没有数值 → 也拦",
      gate(None, "LOW", [50, 50])["blocked"], True)

# RHR 两条判据：连续上升 / 相对中位数的急性尖峰 / 整段抬高
check("闸门：RHR 连续上升 2 天 → 不拦（未到 3 天）",
      gate(70, "BALANCED", [50, 51, 52])["blocked"], False)
check("闸门：RHR 连续上升 3 天 → 拦",
      gate(70, "BALANCED", [50, 51, 52, 53])["blocked"], True)

# 2026-11-17 真实数据：中位 55、最新 57、最低 51。
# 旧判据（vs 最低值 ≥5）会把整周强度砍掉，但当天 HRV 65 正常、TSB 仅 −1，
# 且前一晚刚完成阈值 3×12 —— 这是「单夜波动」，不是异常。必须放行。
check("闸门：RHR 57 但中位 55（单夜波动）→ 放行（11/17 真实数据）",
      gate(70, "BALANCED", [51, 55, 54, 56, 53, 55, 55, 57])["blocked"], False)
# 真正的急性尖峰：平稳 50–52 之后突然 58，中位仍 51 → 必须拦
_g_spike = gate(70, "BALANCED", [50, 51, 52, 51, 50, 51, 58])
check("闸门：RHR 从中位 51 尖到 58 → 拦（急性尖峰）", _g_spike["blocked"], True)
check("闸门：急性尖峰的理由对标中位数",
      any("中位 51" in r for r in _g_spike["reasons"]), True)
# 整段抬高（10/12 的形状）：中位跟着一起漂，只有挨着最低值才看得出来
_g_shift = gate(70, "BALANCED", [50, 55, 53, 56, 57, 58, 58, 59])
check("闸门：RHR 整段抬高 9bpm（中位只差 2.5）→ 拦", _g_shift["blocked"], True)
check("闸门：整体抬高时理由点明「非单夜波动」",
      any("整段抬高" in r for r in _g_shift["reasons"]), True)
# 抬高 6bpm 但中位只动 4 —— 低于「整体抬高」门槛 8，不算异常
check("闸门：RHR 比最低值高 6 但中位只差 4 → 放行",
      gate(70, "BALANCED", [51, 53, 53, 53, 57])["blocked"], False)

# 样本不足 3 天时中位数无意义，退回原判据（保守）
check("闸门：RHR 抬高 5 bpm、样本仅 2 天 → 拦（保守兜底）",
      gate(70, "BALANCED", [50, 55])["blocked"], True)
check("闸门：RHR 抬高 4 bpm、样本仅 2 天 → 不拦",
      gate(70, "BALANCED", [50, 54])["blocked"], False)

# 缺数据绝不能当成「异常」—— Garmin 抽风那天不该平白取消整周训练
check("闸门：全空数据 → 放行（缺数据 ≠ 异常）",
      gate(None, None, [])["blocked"], False)
check("闸门：拿不到 baseline 时回落到兜底告警线 60",
      gate(59, None, [50, 50], base_hrv={})["blocked"], True)

# _rising_streak 决定「连续上升」的判定，单独钉住语义
check("_rising_streak：单调升 3 步", cs._rising_streak([50, 51, 52, 53]), 3)
check("_rising_streak：末尾持平 → 0（当天没升）", cs._rising_streak([50, 51, 52, 52]), 0)
check("_rising_streak：末尾下降 → 0", cs._rising_streak([50, 51, 50]), 0)
check("_rising_streak：单点 → 0", cs._rising_streak([50]), 0)
check("_rising_streak：空 → 0", cs._rising_streak([]), 0)

# 决策日志的措辞也必须跟着闸门改口。10/12 云端实测踩到：课表已经改成「取消全部
# 强度课」，而同一份报告的「本周决策日志」里还留着「状态窗口打开 → 适合推进质量课
# 档位」—— 同一份报告自己跟自己打架。档位推进本身不受闸门影响，只有措辞要改。
_s3 = base()
_s3, _log_gated = cs.advance(_s3, _repeat, 18.0, today=_WEEK0,
                             gate={"blocked": True, "reasons": ["HRV 夜均 46 已跌破告警线 60"]})
check("闸门触发时决策日志改口（提到闸门）",
      any("自主神经闸门触发" in x for x in _log_gated), True)
check("闸门触发时不再说「适合推进质量课档位」",
      any("适合推进质量课档位" in x for x in _log_gated), False)

_s4 = base()
_s4, _log_plain = cs.advance(_s4, _repeat, 18.0, today=_WEEK0)
check("闸门未触发时保留原「状态窗口打开」说法",
      any("状态窗口打开" in x for x in _log_plain), True)

# ══ §16 力量补录日志（state/strength_log.md）═══════════════════════════════
# 存在的理由：Garmin 里只有 strength_training 活动才算力量，而用户是自练不上表，
# 于是系统连续 9 周读到 0 次，把「没记录」当成「没在做」。补录是人肉信号源，
# 所以解析必须宽容 —— 但**不能静默丢行**，写了却不算数比不写更伤人。
print("\n── 16. 力量补录日志解析 ──")
_LOG_TODAY = _dtime.datetime(2026, 10, 13, 9, 0)
_LOG_TEXT = """
<!-- 力量训练手动补录 -->
# 这一行是注释
2026-10-06  力量A 臀桥 3×10@20kg + 保加利亚蹲 2×10@8kg
2026/10/09  力量B
- 10/11 力量A（补做）
10月12日 力量B
12/25 去年的记录
这一行没有日期，应当被跳过
2026-10-06  力量A 臀桥 3×10@20kg + 保加利亚蹲 2×10@8kg
"""
_entries, _warns = cs.parse_strength_log(_LOG_TEXT, today=_LOG_TODAY)
check("补录：识别出 5 条", len(_entries), 5)
check("补录：ISO 日期", any(e["date"] == "2026-10-06" for e in _entries), True)
check("补录：斜杠日期", any(e["date"] == "2026-10-09" for e in _entries), True)
check("补录：项目符号 + 月/日", any(e["date"] == "2026-10-11" for e in _entries), True)
check("补录：中文月日", any(e["date"] == "2026-10-12" for e in _entries), True)
check("补录：月日早于当前月 → 归到去年",
      any(e["date"] == "2025-12-25" for e in _entries), True)
check("补录：备注保留原文", any("保加利亚蹲" in e["note"] for e in _entries), True)
check("补录：粘贴重复行只计 1 次",
      sum(1 for w in _warns if "完全重复" in w), 1)
check("补录：无日期的行进 warnings，不被静默吞掉",
      any("没有可识别的日期" in w for w in _warns), True)
check("补录：注释行不进 warnings",
      any("这一行是注释" in w for w in _warns), False)
check("补录：按周区间计数（10/5–10/11 共 3 条）",
      cs.count_strength_sessions(_entries, "2026-10-05", "2026-10-11"), 3)
check("补录：区间端点外的不计",
      cs.count_strength_sessions(_entries, "2026-10-07", "2026-10-07"), 0)
check("补录：文件不存在 = 空，不是错误",
      cs.read_strength_log("/nonexistent/strength_log.md"), ([], []))
# 块注释（日志头部那几十行说明）必须整块跳过，且保留行数以便警告里的行号对得上
_blk, _bw = cs.parse_strength_log(
    "<!--\n说明第一行\n说明第二行\n-->\n2026-10-11 力量A\n", today=_LOG_TODAY)
check("补录：块注释不产生假条目", [e["date"] for e in _blk], ["2026-10-11"])
check("补录：块注释不产生假警告", _bw, [])
check("补录：块注释后行号仍准确（正文在第 5 行）", _blk[0]["line"], 5)
# 真正随仓库发布的那个日志文件必须干净解析 —— 头部写坏了会每周报一堆假警告
_live, _lw = cs.read_strength_log()
check("补录：仓库里的真实日志无解析警告", _lw, [])
check("补录：真实日志条目都在合法的日期字符串上",
      all(len(e["date"]) == 10 and e["date"][4] == "-" for e in _live), True)

# ══ §17 力量「单次档位」的推进（这是用户的现实频率）═════════════════════════
# 这个用户实际就是每周 1 次（自练、不进 Garmin）。旧规则只在 sessions_done >= 2
# 时才认「完成」，于是 1 次/周永远被算成未达标 → mode 卡死在 minimal、负重永不推进、
# 专项被 readiness_gaps 永久否决。single 档位就是为这个频率准备的。
print("\n── 17. 力量单次档位（每周 1 次）的推进 ──")
_1x = {"strength_sessions": 1, "quality": {}, "long_ride_km": 0, "long_ride_min": 0}
_s5 = copy.deepcopy(cs.DEFAULT_STATE)
_s5["strength"]["mode"] = "single"
_s5, _l5 = run(_1x, state=_s5)
check("single + 1 次 → 计入连续完成", _s5["strength"]["consecutive_done"], 1)
check("single + 1 次 → 断档清零", _s5["strength"]["consecutive_missed"], 0)
check("single + 1 次 未加重", _s5["strength"]["weights"]["bridge"], 20.0)
_s5, _l5 = run(_1x, state=_s5)
check("single 连续两周 → 负重 +2.5", _s5["strength"]["weights"]["bridge"], 22.5)
check("single 满两周也不会自动跳到 A+B（要人自己定）",
      _s5["strength"]["mode"], "single")
_s5, _l5 = run(_1x, state=_s5)
check("加重后连续计数归零", _s5["strength"]["consecutive_done"], 1)
check("single + 0 次 → 只记断档，不降级", 
      run({"strength_sessions": 0, "quality": {}, "long_ride_km": 0, "long_ride_min": 0},
          state=_s5)[0]["strength"]["mode"], "single")

# ══ §18 专项准入门槛只看「还在不在练」，不看「用哪套动作表」══════════════════
# 真实处境：连续 9 周被判 0 次 → mode=minimal → readiness_gaps() 一票否决专项。
# 而 mode 一旦降级就再不会自动回上去（回 full 需要「一周做满 2 次」），专项被
# 无限期锁死。所以门槛改看 consecutive_missed。
print("\n── 18. 专项准入门槛与档位解耦 ──")
_fix = copy.deepcopy(cs.DEFAULT_STATE)
_fix["strength"]["mode"] = "single"
_fix["strength"]["consecutive_missed"] = 0
_fix["endurance"]["last_long_min"] = 140
check("补录后准入缺口为空", cs.readiness_gaps(_fix, 0), [])
check("补录后 peak 期能上爬坡专项", cs.long_ride_variant(_fix, "peak", 0), "hills")
_broken = copy.deepcopy(_fix)
_broken["strength"]["consecutive_missed"] = 9
check("断档真的存在时仍拦（阈值没失效）",
      any("断档" in g for g in cs.readiness_gaps(_broken, 0)), True)
_1miss = copy.deepcopy(_fix)
_1miss["strength"]["consecutive_missed"] = 1
check("只缺 1 周不算断档（可能是漏记）", cs.readiness_gaps(_1miss, 0), [])

# ══ §19 三档位的力量课表形状 ═════════════════════════════════════════════════
print("\n── 19. 三档位的力量课表形状 ──")
# 本节验的是「mode → 动作表形状」这层纯映射，不是日历。冬训阶段表（11/17 起）
# 会按日期覆盖 mode，所以这里固定传一个阶段表之外的日期，避免测试随真实日期漂移。
_PRE_WINTER = _dtime.date(2026, 10, 1)
_fp = cs.strength_plan(copy.deepcopy(cs.DEFAULT_STATE), _PRE_WINTER)
check("full：A+B 都在，目标 2 次",
      (bool(_fp["A"]), bool(_fp["B"]), _fp["target"]), (True, True, 2))
_ss = copy.deepcopy(cs.DEFAULT_STATE)
_ss["strength"]["mode"] = "single"
_sp2 = cs.strength_plan(_ss, _PRE_WINTER)
check("single：只有主课 A，目标 1 次",
      (bool(_sp2["A"]), bool(_sp2["B"]), _sp2["target"]), (True, False, 1))
_mm = copy.deepcopy(cs.DEFAULT_STATE)
_mm["strength"]["mode"] = "minimal"
_mp2 = cs.strength_plan(_mm, _PRE_WINTER)
check("minimal：只有 B 精简版，目标 1 次",
      (bool(_mp2["A"]), bool(_mp2["B"]), _mp2["target"]), (False, True, 1))
check("single 的主课含保加利亚分腿蹲（用户实际在练的动作）",
      any("保加利亚" in m["name"] for m in _sp2["A"]), True)
check("single 的主课含髂腰肌离心（fitting 认定的短板）",
      any("髂腰肌" in m["name"] for m in _sp2["A"]), True)

# ══ §20 闸门必须拦住长骑专项 —— 而且要拦在 state 里 ═════════════════════════
# 2026-10-12 实测踩到：力量断档一解除、专项准入放行之后，advance() 立刻写了
# variant="hills" 并记了一条「插入爬坡专项」，而报告因为闸门把课表渲染成纯 Z2，
# 同时 push_plan_to_connect 读 state 里的 "hills" 会把爬坡专项推上手表 ——
# 报告与课表分叉，日志还跟课表自相矛盾。所以闸门必须在 advance() 里就生效。
print("\n── 20. 闸门触发时长骑专项必须退回 Z2 ──")
_gh = copy.deepcopy(cs.DEFAULT_STATE)
_gh["strength"]["consecutive_missed"] = 0
_gh["endurance"]["last_long_min"] = 140
# 阶段由 goal.date 算出来，不是写 goal.phase —— DEFAULT_STATE 里那个占位日期
# 是「远期」，会被判成 base 从而根本不进专项分支。这里显式给一个距 _WEEK0
# 三周的目标（2.5 < 3 ≤ 4.5 → peak），让测试不依赖任何个人数据。
_gh["goal"]["date"] = (_WEEK0 + _dtime.timedelta(days=21)).strftime("%Y-%m-%d")
_gh["goal"]["phase"] = "peak"
_gh["goal"]["long_ride_variant"] = "z2"
_gh_cmp = {"strength_sessions": 1, "quality": {}, "long_ride_km": 100,
           "long_ride_min": 150, "planned_long_ride_min": 135}

_gh_on, _lg_on = cs.advance(copy.deepcopy(_gh), _gh_cmp, 6.0, today=_WEEK0,
                            gate={"blocked": True, "reasons": ["HRV 夜均 46"]})
check("闸门触发 → state 里长骑退回 z2",
      _gh_on["goal"]["long_ride_variant"], "z2")
check("闸门触发 → 日志说明专项已取消",
      any("爬坡专项取消" in x for x in _lg_on), True)
check("闸门触发 → 日志不再说「插入爬坡专项」",
      any("插入**爬坡专项**" in x for x in _lg_on), False)

_gh_off, _lg_off = cs.advance(copy.deepcopy(_gh), _gh_cmp, 6.0, today=_WEEK0)
check("未触发时仍照常插入爬坡专项",
      _gh_off["goal"]["long_ride_variant"], "hills")
check("未触发时日志保留原文",
      any("插入**爬坡专项**" in x for x in _lg_off), True)

# 闸门结论必须落进 state —— push_plan_to_connect 没有 TSB/HRV，只能读 state。
# 10/19 实测：不写这一项时，报告渲染成全 Z2、手表仍推阈值课 + VO2max。
check("闸门触发 → state.gate.blocked 落盘",
      _gh_on.get("gate", {}).get("blocked"), True)
check("闸门触发 → state.gate 记录周号",
      _gh_on.get("gate", {}).get("week"), cs.week_key(_WEEK0))
check("闸门触发 → state.gate 记录原因",
      _gh_on.get("gate", {}).get("reasons"), ["HRV 夜均 46"])
check("未触发 → state.gate.blocked 为 False",
      _gh_off.get("gate", {}).get("blocked"), False)
check("未触发 → state.gate 原因清空（不残留上周理由）",
      _gh_off.get("gate", {}).get("reasons"), [])

# ── 赛日占位（race_day）────────────────────────────────────────────────────
# 模板只按 weekday 排课，goal_phase 只判阶段 —— 没人知道「周日那天就是比赛」。
# 2026-11-02 实测：goal.date=2026-11-08（周日）、phase 已判 taper，课表却给
# 周日排「力量B 精简版」、给周六排 135min 长骑。以下锁住这个判定。
def _with_race(date_str):
    s = base()
    s["goal"]["date"] = date_str
    return s


check("赛日=本周日 → offset 6",
      (cs.race_day(_with_race("2026-10-18"), today=_WEEK0) or {}).get("offset"), 6)
check("赛日=本周日 → prev_offset 5（周六开腿）",
      (cs.race_day(_with_race("2026-10-18"), today=_WEEK0) or {}).get("prev_offset"), 5)
check("赛日=本周日 → days_to 6",
      (cs.race_day(_with_race("2026-10-18"), today=_WEEK0) or {}).get("days_to"), 6)
check("赛日=本周日 → date 原样回传",
      (cs.race_day(_with_race("2026-10-18"), today=_WEEK0) or {}).get("date"),
      "2026-10-18")
check("赛日=今天周一 → offset 0 / days_to 0",
      ((cs.race_day(_with_race("2026-10-12"), today=_WEEK0) or {}).get("offset"),
       (cs.race_day(_with_race("2026-10-12"), today=_WEEK0) or {}).get("days_to")),
      (0, 0))
check("赛日=今天周一 → prev_offset -1（赛前一天在上周）",
      (cs.race_day(_with_race("2026-10-12"), today=_WEEK0) or {}).get("prev_offset"),
      -1)
check("赛日=下周一 → 不在本周窗口，None",
      cs.race_day(_with_race("2026-10-19"), today=_WEEK0), None)
check("赛日=上周日（已过） → None",
      cs.race_day(_with_race("2026-10-11"), today=_WEEK0), None)
check("DEFAULT_STATE 的 2099 占位 → None",
      cs.race_day(base(), today=_WEEK0), None)
check("日期格式非法 → None（不抛异常）",
      cs.race_day(_with_race("11/08/2026"), today=_WEEK0), None)
check("goal 缺失 → None",
      cs.race_day({"goal": {}}, today=_WEEK0), None)

# ── FTP 测试日占位（ftp_test_day）────────────────────────────────────────
# 与赛日同一套特殊日机制：模板只按 weekday 排课，不认识「这天要测 FTP」。
# 报告与推课表必须读同一个判定，否则会出现「报告写测试日、手表推阈值课」。
def _with_ftp_test(date_str):
    s = base()
    s["ftp_test"] = {"date": date_str}
    return s


check("未配置测试日 → None", cs.ftp_test_day(base(), today=_WEEK0), None)
check("测试日=本周一 → offset 0 / days_to 0",
      ((cs.ftp_test_day(_with_ftp_test("2026-10-12"), today=_WEEK0) or {}).get("offset"),
       (cs.ftp_test_day(_with_ftp_test("2026-10-12"), today=_WEEK0) or {}).get("days_to")),
      (0, 0))
check("测试日=本周三 → offset 2",
      (cs.ftp_test_day(_with_ftp_test("2026-10-14"), today=_WEEK0) or {}).get("offset"), 2)
check("测试日=本周日 → offset 6",
      (cs.ftp_test_day(_with_ftp_test("2026-10-18"), today=_WEEK0) or {}).get("offset"), 6)
check("测试日=下周一 → 不在本周窗口，None",
      cs.ftp_test_day(_with_ftp_test("2026-10-19"), today=_WEEK0), None)
check("测试日已过 → None（不需要手工清 state）",
      cs.ftp_test_day(_with_ftp_test("2026-10-11"), today=_WEEK0), None)
check("测试日格式非法 → None（不抛异常）",
      cs.ftp_test_day(_with_ftp_test("10/12/2026"), today=_WEEK0), None)
check("ftp_test 整个字段缺失 → None",
      cs.ftp_test_day({}, today=_WEEK0), None)
check("测试日不应影响赛日判定（两者互不干扰）",
      cs.race_day(_with_ftp_test("2026-10-12"), today=_WEEK0), None)

# CP20 协议总时长必须和推课表里那条 workout 的 duration 对得上，
# 否则手表上显示 65min、实际步骤只有 55min（已踩过这类错位）。
check("CP20 协议总时长 = 65min",
      (cs.CP20_WARMUP_MIN + cs.CP20_BLOWOUT_MIN + cs.CP20_RECOVER_MIN
       + cs.CP20_TEST_MIN + cs.CP20_COOLDOWN_MIN), 65)

# 配速锚点：11/30 那次失败是因为 20min 段完全不给上限，开局冲到 287W 就崩了。
# 锚点必须落在「明显高于当前 FTP、但低于能撑 8 分钟的上限」之间，否则又白测。
check("CP20 配速锚点存在且是 5 的整数倍", cs.CP20_PACE_ANCHOR % 5, 0)
check("配速锚点高于当前 FTP（否则起步被压太低、结果偏低）",
      cs.CP20_PACE_ANCHOR > cs.DEFAULT_STATE["ftp"]["current"], True)
check("配速锚点低于 11/30 实测的 best-5min 278W（否则一开局就崩）",
      cs.CP20_PACE_ANCHOR < 278, True)

# ── 身体指标取数（analyze_training._fetch_body_metrics）────────────────────
# 锁两件事：
#   1) 「昨夜 HRV」必须取到**今天凌晨**那一夜，不能停在「上周日」——
#      否则周一报告里表格写「昨夜 66 · 正常」、闸门写「HRV 31 · 告警」。
#   2) 入参可能是 datetime 也可能是 date。2026-11-02 CI 实测：用 date 测通过，
#      线上传的却是 datetime → `can't compare datetime.datetime to datetime.date`
#      → 调用处的 try/except 把**整段 🩺 身体恢复指标**静默吞掉。
try:
    import types as _types
    try:
        import garminconnect  # noqa: F401
    except Exception:
        _m = _types.ModuleType("garminconnect")
        _m.Garmin = object
        sys.modules["garminconnect"] = _m
    import analyze_training as _at

    _T = _dtime.date.today()

    class _FakeGarmin:
        def get_user_summary(self, ds):
            return {"restingHeartRate": 55, "sleepingSeconds": 24000}

        def get_hrv_data(self, ds):
            v = 31 if _dtime.date.fromisoformat(ds) == _T else 66
            return {"hrvSummary": {"lastNightAvg": v, "weeklyAvg": 60,
                                   "status": "LOW"}}

        def get_body_composition(self, ds):
            return []

    for _kind, _end in (
            ("date", _T - _dtime.timedelta(days=1)),
            ("datetime", _dtime.datetime.combine(_T - _dtime.timedelta(days=1),
                                                 _dtime.time()))):
        _b = _at._fetch_body_metrics(_FakeGarmin(), _end - _dtime.timedelta(days=7), _end)
        check(f"[{_kind}] 昨夜 HRV 取到今天凌晨", _b["hrv_last"], 31)
        check(f"[{_kind}] hrv_last_date 是今天",
              str(_b["hrv_last_date"]), _T.isoformat())
        check(f"[{_kind}] 周均不被今日污染", _b["hrv_weekly"], 60)
        check(f"[{_kind}] RHR 仍是窗口均值（未被今日污染）", _b["rhr_avg"], 55.0)
        check(f"[{_kind}] 渲染出的 HRV 行带日期",
              any("夜间HRV(" + _T.strftime("%m-%d") in x
                  for x in _at._write_body_section(_b).splitlines()), True)
except ImportError as e:  # pragma: no cover - 缺少依赖时跳过而不是误报
    print(f"⏭️  跳过 analyze_training 渲染测试（{e}）")

# ── 长骑上限（2026-11-03 上调）────────────────────────────────────────────
# 旧上限 base=180min，会把「周末固定 5–6h 长骑」在系统里压成 3h —— 计划说 5h、
# 报告排 3h，正是最该避免的「说一套推一套」。这里锁住新上限。
_lr = base()
_lr["endurance"]["long_ride_min"] = 330
check("base 阶段长骑 330min 不再被压在 180",
      cs.planned_long_ride_min(_lr, "base"), 330)
_lr["endurance"]["long_ride_min"] = 999
check("长骑时长不超过 base 阶段上限 330",
      cs.planned_long_ride_min(_lr, "base"), 330)
check("peak 阶段上限 360（6h 硬顶）",
      cs.planned_long_ride_min(_lr, "peak"), 360)
check("taper 阶段仍压到 150（减量不可突破）",
      cs.planned_long_ride_min(_lr, "taper"), 150)

# ── 本周临时替代课表（state/plan_override.json）──────────────────────────
# 2026-12-21 需求：车坏停骑一周，把本周骑行课换成力量课。按 ISO 周生效，
# 过周自动失效；坏文件不能阻断正常排课。
import json as _json, os as _os, tempfile as _tf
_tmp = _tf.mkdtemp()
_old_path = cs.PLAN_OVERRIDE_PATH
cs.PLAN_OVERRIDE_PATH = _os.path.join(_tmp, "plan_override.json")
_T52 = _dtime.datetime(2026, 12, 21, 10, 0)
check("无 override 文件 → None", cs.week_override(_T52), None)
_json.dump({"week": "2026-W52", "strength_only": True,
            "sessions": [{"offset": 0, "kind": "A"}]},
           open(cs.PLAN_OVERRIDE_PATH, "w"))
_ov = cs.week_override(_T52)
check("本周 override 生效", bool(_ov and _ov.get("strength_only")), True)
check("跨周 override 自动失效", cs.week_override(_T52 + timedelta(days=7)), None)
open(cs.PLAN_OVERRIDE_PATH, "w").write("{bad")
check("坏 override 文件不阻断排课", cs.week_override(_T52), None)
cs.PLAN_OVERRIDE_PATH = _old_path
_st = base()
_tb = cs.strength_tables(_st)
check("strength_tables 三套齐全", sorted(_tb.keys()), ["A", "B", "B_min"])

print("\n" + "=" * 56)
if FAIL:
    print(f"❌ {len(FAIL)} 项失败：")
    for x in FAIL:
        print("   -", x)
    sys.exit(1)
print("✅ 全部通过")
