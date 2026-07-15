#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主动引导与干预预算 · 参考实现（纯标准库、离线、确定性、fail-closed）。

定位
----
在既有六层架构（L0 设备与感知 / L1 近场协同 / L2 接入与实时传输 / L3 认知与执行 /
L4 信任与治理 / L5 观测评测发布）中，本模块只在 **L3 提案层与 L4 治理层之间**
增加一道主动引导预算闸：判断「这条主动提示是否允许走到提案」。

冻结口径（与 最终架构.md、02_架构设计/00_架构总纲与共享契约.md 一致，禁止在本模块放宽）
------------------------------------------------------------------------------
* AUTO_EXEC_ALLOWED = False
* MAX_AUTONOMY_LEVEL = "X0"
* HIGH_RISK_AUTO_EXECUTION_RELEASED = False
* 任何输出 executed = False、must_confirm = True；有副作用动作仍须走 T6-GATE 的
  X1–X3 确认门，本模块不代执行、不自动外发。
* 全部为设计推演与本地离线 unittest；[实测]=0，不代表真机/生产行为。

状态约定
--------
状态由调用方传入，本模块不写外部系统、不联网、不访问全局时钟；时间戳由事件/状态
显式携带（ts 为整数秒），便于离线复跑。所有状态转换返回状态副本，不修改入参。
"""

import copy
import json
import os
from datetime import datetime, timezone

# ----------------------------------------------------------------------------
# 冻结常量（禁止放宽）
# ----------------------------------------------------------------------------
AUTO_EXEC_ALLOWED = False
MAX_AUTONOMY_LEVEL = "X0"
HIGH_RISK_AUTO_EXECUTION_RELEASED = False

# 意图披露（离线边界复验）：主动劝导场景提案前必须已向用户披露“这是眼镜助手、
# 为何主动提示”；缺失、拒绝、撤回或字段不符一律安全降级，不进入提案。
INTENT_DISCLOSURE_VERSION = "v1"
INTENT_DISCLOSURE_IDENTITY = "这是眼镜助手提供的主动提醒或建议，不是人类，也不是销售人员。"
INTENT_DISCLOSURE_STATUSES = ("disclosed", "refused", "withdrawn")

DECISIONS = ("propose", "silent", "ask")
SIDE_EFFECT_LEVELS = ("X0", "X1", "X2", "X3")
PRIVACY_CLASS_ENUM = ("P0", "P1", "P2", "P3")

REASON_CODES = (
    "POLICY_DISABLED",
    "POLICY_CONFIG_INVALID",
    "CONSENT_MISSING",
    "CONSENT_REVOKED",
    "GLOBAL_OFF",
    "SCENE_PROHIBITED",
    "PRIVACY_CLASS_FORBIDDEN",
    "PRIVACY_CLASS_INVALID",
    "SIGNAL_MISSING",
    "SENSOR_MISSING",
    "CATEGORY_NOT_SUBSCRIBED",
    "CATEGORY_DISABLED",
    "DISCLOSURE_MISSING",
    "DISCLOSURE_REFUSED",
    "DISCLOSURE_WITHDRAWN",
    "DISCLOSURE_INVALID",
    "LOW_CONFIDENCE",
    "UNOBSERVABLE",
    "SERVICE_UNAVAILABLE",
    "BUDGET_WINDOW_EXCEEDED",
    "BUDGET_DAILY_EXCEEDED",
    "MIN_INTERVAL_COOLDOWN",
    "INVALID_INPUT",
    "OK_PROPOSE",
    "OK_ASK",
)

# 事件必填字段；缺失任一即按 INVALID_INPUT fail-closed。
_EVENT_REQUIRED = ("event_id", "ts", "category", "scene", "confidence",
                   "observable", "service_available", "privacy_class",
                   "proposed_action")

# 策略内必须为整数的预算字段（bool 不算整数）。
_BUDGET_INT_FIELDS = ("max_interruptions_per_window", "window_seconds",
                      "daily_max", "min_interval_seconds",
                      "cooldown_after_ask_seconds")


# ----------------------------------------------------------------------------
# 策略装载
# ----------------------------------------------------------------------------
def load_policy(path):
    """从 JSON 文件装载策略。文件缺失/解析失败/结构非法时抛 ValueError（fail-closed）。"""
    if not isinstance(path, str) or not os.path.isfile(path):
        raise ValueError("policy file not found: %r" % (path,))
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("policy root must be an object")
    _validate_policy_shape(data)
    return data


def _validate_policy_shape(policy):
    for key in ("trigger_conditions", "intervention_budget", "user_consent",
                "scene_and_privacy_limits", "degrade_policy", "prohibited_uses",
                "audit_fields", "handoff_to_confirmation_gate", "intent_disclosure"):
        if key not in policy:
            raise ValueError("policy missing section: %s" % key)
    gate = policy["handoff_to_confirmation_gate"]
    if gate.get("executed") is not False:
        raise ValueError("handoff executed must be false")
    if gate.get("must_confirm") is not True:
        raise ValueError("handoff must_confirm must be true")
    disclosure_error = _intent_disclosure_config_error(policy)
    if disclosure_error is not None:
        raise ValueError("invalid intent_disclosure config: %s" % disclosure_error)


def _intent_disclosure_config_error(policy):
    """意图披露策略必须是“强制且版本/身份/目的模板完整”，否则 fail-closed。"""
    d = policy.get("intent_disclosure") if isinstance(policy, dict) else None
    if not isinstance(d, dict):
        return "intent_disclosure"
    if d.get("required") is not True:
        return "intent_disclosure.required"
    if d.get("disclosure_version") != INTENT_DISCLOSURE_VERSION:
        return "intent_disclosure.disclosure_version"
    if d.get("identity_statement") != INTENT_DISCLOSURE_IDENTITY:
        return "intent_disclosure.identity_statement"
    exempt = d.get("exempt_categories", [])
    if not isinstance(exempt, list) or exempt:
        return "intent_disclosure.exempt_categories"
    templates = d.get("purpose_templates")
    if not isinstance(templates, dict):
        return "intent_disclosure.purpose_templates"
    trig = policy.get("trigger_conditions", {})
    for category in trig.get("subscribed_categories", []):
        if not isinstance(templates.get(category), str) or not templates.get(category).strip():
            return "intent_disclosure.purpose_templates"
    return None


def _disclosure_gate(event, policy, category, state):
    """执行前检查：返回 (reason_code, degrade_key) 或 (None, None)。

    优先级：状态已撤回 > 事件披露缺失/拒绝/撤回 > 字段与契约不符。
    """
    if state.get("disclosure_revoked") is True:
        return "DISCLOSURE_WITHDRAWN", "disclosure_withdrawn"
    disclosure = event.get("disclosure")
    if disclosure is None:
        return "DISCLOSURE_MISSING", "disclosure_missing"
    if not isinstance(disclosure, dict):
        return "DISCLOSURE_INVALID", "disclosure_invalid"
    status = disclosure.get("status")
    if status is None or status == "missing":
        return "DISCLOSURE_MISSING", "disclosure_missing"
    if status == "refused":
        return "DISCLOSURE_REFUSED", "disclosure_refused"
    if status == "withdrawn":
        return "DISCLOSURE_WITHDRAWN", "disclosure_withdrawn"
    if status != "disclosed":
        return "DISCLOSURE_INVALID", "disclosure_invalid"
    d = policy.get("intent_disclosure", {})
    if disclosure.get("disclosure_version") != d.get("disclosure_version"):
        return "DISCLOSURE_INVALID", "disclosure_invalid"
    if disclosure.get("identity") != d.get("identity_statement"):
        return "DISCLOSURE_INVALID", "disclosure_invalid"
    expected_purpose = (d.get("purpose_templates") or {}).get(category)
    purpose = disclosure.get("purpose")
    if (not isinstance(purpose, str) or not purpose.strip()
            or not isinstance(expected_purpose, str)
            or purpose != expected_purpose):
        return "DISCLOSURE_INVALID", "disclosure_invalid"
    return None, None


def _policy_numeric_error(policy):
    """校验策略数值字段类型；返回非法字段名，全部合法返回 None（不抛异常）。"""
    trig = policy.get("trigger_conditions", {})
    budget = policy.get("intervention_budget", {})
    mc = trig.get("min_confidence")
    if isinstance(mc, bool) or not isinstance(mc, (int, float)):
        return "min_confidence"
    for k in _BUDGET_INT_FIELDS:
        v = budget.get(k)
        if isinstance(v, bool) or not isinstance(v, int):
            return k
    return None


# ----------------------------------------------------------------------------
# 状态工厂与纯函数状态机
# ----------------------------------------------------------------------------
def new_state():
    """返回初始状态：未同意、零消耗。"""
    return {
        "consent_active": False,
        "consent_version": None,
        "revoked": False,
        "interventions": [],          # [{"ts", "category", "scene"}]
        "responses": [],              # [{"ts", "category", "response"}]
        "last_proposal_ts": None,
        "cooldown_until": None,
        "daily": {"date": None, "count": 0},
        "disclosure_revoked": False,  # 撤销披露后持久 fail-closed，主动引导不再提案
    }


def grant_consent(state, consent_version, consent_source=None):
    """记录同意（调用方在拿到用户显式授权后调用）。返回状态副本。"""
    s = copy.deepcopy(state)
    s["consent_active"] = True
    s["revoked"] = False
    s["consent_version"] = consent_version
    s["consent_source"] = consent_source
    return s


def revoke_consent(state):
    """撤回同意：立即 fail-closed，之后不再产生主动引导。返回状态副本。"""
    s = copy.deepcopy(state)
    s["consent_active"] = False
    s["revoked"] = True
    return s


def revoke_disclosure(state):
    """撤回意图披露：此后主动劝导一律安全降级为静默（只影响引导，不影响非引导能力）。"""
    s = copy.deepcopy(state)
    s["disclosure_revoked"] = True
    return s


def record_budget_consumption(state, event):
    """记录一次已发出的提案消耗（窗口/日配额/最小间隔/冷却）。返回状态副本。"""
    s = copy.deepcopy(state)
    ts = _ts_of(event)
    category = event.get("category") if isinstance(event, dict) else None
    scene = event.get("scene") if isinstance(event, dict) else None
    s["interventions"].append({"ts": ts, "category": category, "scene": scene})
    s["last_proposal_ts"] = ts
    day = _day_key(ts)
    if s["daily"]["date"] != day:
        s["daily"] = {"date": day, "count": 0}
    s["daily"]["count"] += 1
    return s


def apply_user_decision(state, response, event, policy=None):
    """记录用户对提案的反馈（accepted / dismissed / deferred / ignored）。

    dismissed / deferred 进入短时冷却；返回状态副本。本函数不执行任何动作。
    """
    s = copy.deepcopy(state)
    ts = _ts_of(event)
    category = event.get("category") if isinstance(event, dict) else None
    if response not in ("accepted", "dismissed", "deferred", "ignored"):
        raise ValueError("unknown user response: %r" % (response,))
    s["responses"].append({"ts": ts, "category": category, "response": response})
    if response in ("dismissed", "deferred") and policy is not None:
        cooldown = int(policy.get("intervention_budget", {})
                       .get("cooldown_after_ask_seconds", 0))
        s["cooldown_until"] = ts + cooldown
    return s


# ----------------------------------------------------------------------------
# 评估主入口
# ----------------------------------------------------------------------------
def evaluate_proactive(event, policy, state):
    """判断一条主动引导事件是否允许走到提案。

    返回 dict（全部可 JSON 序列化）：
      decision:   propose / silent / ask
      reason_code: 见 REASON_CODES；ask 去向记 OK_ASK，原始阻断条件记入 condition_code；
                   silent 路径 reason_code 即阻断条件，condition_code 为 None（避免同值冗余；仅输入/策略字段级错误在 condition_code 记字段名）
      proposal:   提案块（仅 propose 时非 None），executed=False、must_confirm=True
      audit:      审计记录（字段见契约 audit_fields）
      remaining_budget: 窗口/日剩余额度
    """
    # 1) 输入完整性：缺字段/类型异常 → fail-closed 静默
    if not isinstance(event, dict) or not isinstance(policy, dict) or not isinstance(state, dict):
        return _closed("INVALID_INPUT", "silent", None, None, None)
    missing = [k for k in _EVENT_REQUIRED if k not in event]
    action = event.get("proposed_action")
    if missing or not isinstance(action, dict):
        return _closed("INVALID_INPUT", "silent", event, policy, None)

    ts = event["ts"]
    category = str(event["category"])
    scene = str(event["scene"])
    confidence = event["confidence"]
    privacy_class = event["privacy_class"]
    level = action.get("side_effect_level", "X0")

    # 显式排除 bool：bool 是 int 子类，不得被当作数值/时间戳通过
    if isinstance(ts, bool) or not isinstance(ts, int) or ts < 0:
        return _closed("INVALID_INPUT", "silent", event, policy, None)
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        return _closed("INVALID_INPUT", "silent", event, policy, None)
    if level not in SIDE_EFFECT_LEVELS:
        return _closed("INVALID_INPUT", "silent", event, policy, None)
    if not isinstance(privacy_class, str) or privacy_class not in PRIVACY_CLASS_ENUM:
        return _closed("PRIVACY_CLASS_INVALID", "silent", event, policy, None)

    consent = policy.get("user_consent", {})
    budget = policy.get("intervention_budget", {})
    limits = policy.get("scene_and_privacy_limits", {})
    degrade = policy.get("degrade_policy", {})
    trig = policy.get("trigger_conditions", {})

    def closed(code, degrade_key=None):
        decision = degrade.get(degrade_key, "silent") if degrade_key else "silent"
        if decision not in ("silent", "ask"):
            decision = "silent"
        # ask 是允许征询的降级去向：理由码记 OK_ASK，原始阻断条件留 condition_code；
        # silent 路径 reason_code 已经承载阻断条件，condition_code 置 None（L2：消除同值冗余）
        reason = "OK_ASK" if decision == "ask" else code
        condition_code = code if decision == "ask" else None
        return _closed(reason, decision, event, policy, condition_code)

    # 2) 策略数值类型非法 → fail-closed 静默，不上抛异常
    bad_field = _policy_numeric_error(policy)
    if bad_field is not None:
        return _closed("POLICY_CONFIG_INVALID", "silent", event, policy, bad_field)
    disclosure_field = _intent_disclosure_config_error(policy)
    if disclosure_field is not None:
        return _closed("POLICY_CONFIG_INVALID", "silent", event, policy, disclosure_field)

    # 3) 策略总开关：默认关闭
    if policy.get("enabled") is not True:
        return closed("POLICY_DISABLED")

    # 4) 同意与撤回
    if consent.get("global_off_switch") is True:
        return closed("GLOBAL_OFF")
    if state.get("revoked") is True or consent.get("revoked") is True:
        return closed("CONSENT_REVOKED")
    if not state.get("consent_active") is True or consent.get("consent_recorded") is not True:
        return closed("CONSENT_MISSING")

    # 5) 场景限制
    if scene in limits.get("prohibited_scenes", []):
        return closed("SCENE_PROHIBITED")
    if scene not in trig.get("scene_enum", []):
        return closed("SCENE_PROHIBITED")

    # 6) 类别订阅与禁用
    if category not in trig.get("subscribed_categories", []):
        return closed("CATEGORY_NOT_SUBSCRIBED")
    if category in budget.get("disabled_categories", []):
        return closed("CATEGORY_DISABLED")

    # 6.1) 意图披露执行前检查（需披露的主动劝导场景）：缺失/拒绝/撤回/非法 → 安全降级
    # 只约束主动引导提案；非引导基本能力不经过本模块，不受影响。
    disclosure_code, disclosure_degrade = _disclosure_gate(event, policy, category, state)
    if disclosure_code is not None:
        return closed(disclosure_code, disclosure_degrade)

    # 7) 信号清单核对（required_signals）：缺失或非 True → 静默
    event_signals = event.get("signals")
    if not isinstance(event_signals, dict):
        event_signals = {}
    missing_signals = [s for s in trig.get("required_signals", [])
                       if event_signals.get(s) is not True]
    if missing_signals:
        return closed("SIGNAL_MISSING", "unobservable")

    # 8) 传感器清单核对（sensor_required）：缺失或非 True → 静默
    event_sensors = event.get("sensors")
    if not isinstance(event_sensors, dict):
        event_sensors = {}
    missing_sensors = [s for s in limits.get("sensor_required", [])
                       if event_sensors.get(s) is not True]
    if missing_sensors:
        return closed("SENSOR_MISSING", "unobservable")

    # 9) 可观测性与服务可用性（顶层布尔兜底）
    if event.get("observable") is not True:
        return closed("UNOBSERVABLE", "unobservable")
    if event.get("service_available") is not True:
        return closed("SERVICE_UNAVAILABLE", "service_unavailable")

    # 10) 隐私类别禁止：P2/P3 不得用于主动引导
    if privacy_class in limits.get("privacy_classes_forbidden", []):
        return closed("PRIVACY_CLASS_FORBIDDEN")

    # 11) 置信度阈值
    min_conf = float(trig.get("min_confidence", 1.0))
    if float(confidence) < min_conf:
        return closed("LOW_CONFIDENCE", "low_confidence")

    # 12) 预算闸：窗口 / 日上限 / 最小间隔 / 冷却
    window = budget.get("max_interruptions_per_window", 0)
    window_sec = budget.get("window_seconds", 0)
    daily_max = budget.get("daily_max", 0)
    min_interval = budget.get("min_interval_seconds", 0)

    window_used = _window_count(state, ts, window_sec)
    daily_used = _daily_count(state, ts)
    last_ts = state.get("last_proposal_ts")
    cooldown_until = state.get("cooldown_until")

    if window_used >= window:
        return closed("BUDGET_WINDOW_EXCEEDED", "budget_exceeded")
    if daily_used >= daily_max:
        return closed("BUDGET_DAILY_EXCEEDED", "budget_exceeded")
    if last_ts is not None and ts - last_ts < min_interval:
        return closed("MIN_INTERVAL_COOLDOWN", "budget_exceeded")
    if cooldown_until is not None and ts < cooldown_until:
        return closed("MIN_INTERVAL_COOLDOWN", "budget_exceeded")

    # 13) 通过：输出提案（只到提案，executed=False；披露检查已在前置门通过）
    proposal = _build_proposal(action, level, event.get("disclosure"))
    remaining = {"window": max(0, window - window_used - 1),
                 "daily": max(0, daily_max - daily_used - 1)}
    audit = _audit(event, "propose", "OK_PROPOSE", None, remaining, policy)
    # 与 silent/ask 返回结构对齐：propose 路径顶层同样带 condition_code 键（值为 None），避免调用方取键 KeyError（L4）
    return {"decision": "propose", "reason_code": "OK_PROPOSE",
            "condition_code": None, "proposal": proposal, "audit": audit,
            "remaining_budget": remaining}


# ----------------------------------------------------------------------------
# 内部工具
# ----------------------------------------------------------------------------
def _closed(code, decision, event, policy, condition_code):
    remaining = None
    audit = _audit(event, decision, code, condition_code, remaining, policy) if event else \
        {"reason_code": code, "decision": decision, "audit_fields": []}
    return {"decision": decision, "reason_code": code,
            "condition_code": condition_code, "proposal": None,
            "audit": audit, "remaining_budget": remaining}


def _build_proposal(action, level, disclosure=None):
    level_mapping = {"X0": "none", "X1": "X1", "X2": "X2", "X3": "X3"}
    proposal = {
        "kind": "proposal",
        "executed": False,
        "must_confirm": True,
        "side_effect_level": level,
        "required_confirmation_level": level_mapping[level],
        "text": action.get("description", ""),
        "handoff": "任何含外部副作用的动作须经 T6-GATE 按 X1–X3 分级确认；本提案不代执行。",
    }
    if isinstance(disclosure, dict):
        proposal["disclosure_status"] = disclosure.get("status")
        proposal["disclosure_version"] = disclosure.get("disclosure_version")
        proposal["disclosure_purpose"] = disclosure.get("purpose")
    return proposal


def _audit(event, decision, code, condition_code, remaining, policy):
    fields = (policy or {}).get("audit_fields", [
        "ts", "event_category", "scene", "confidence", "privacy_class",
        "remaining_budget", "decision", "reason_code", "condition_code",
        "disclosure_status", "disclosure_version"])
    disclosure = event.get("disclosure") if isinstance(event, dict) else None
    audit = {
        "ts": _ts_of(event),
        "event_category": event.get("category") if isinstance(event, dict) else None,
        "scene": event.get("scene") if isinstance(event, dict) else None,
        "confidence": event.get("confidence") if isinstance(event, dict) else None,
        "privacy_class": event.get("privacy_class") if isinstance(event, dict) else None,
        "remaining_budget": remaining,
        "decision": decision,
        "reason_code": code,
        "condition_code": condition_code,
        "disclosure_status": disclosure.get("status") if isinstance(disclosure, dict) else None,
        "disclosure_version": disclosure.get("disclosure_version") if isinstance(disclosure, dict) else None,
    }
    return {k: audit.get(k) for k in fields} if fields else audit


def _ts_of(event):
    ts = event.get("ts")
    return ts if isinstance(ts, int) and not isinstance(ts, bool) else -1


def _day_key(ts):
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


def _window_count(state, ts, window_sec):
    if window_sec <= 0:
        return len(state.get("interventions", []))
    return sum(1 for iv in state.get("interventions", [])
               if isinstance(iv.get("ts"), int) and ts - window_sec <= iv["ts"] <= ts)


def _daily_count(state, ts):
    day = _day_key(ts)
    d = state.get("daily", {})
    if d.get("date") == day:
        return int(d.get("count", 0))
    return sum(1 for iv in state.get("interventions", [])
               if _day_key(iv["ts"]) == day)


# ----------------------------------------------------------------------------
# 自检入口：python 主动引导.py --selftest
# ----------------------------------------------------------------------------
def _selftest():
    policy = {
        "enabled": True,
        "trigger_conditions": {
            "subscribed_categories": ["reminder.calendar"],
            "scene_enum": ["daily", "walking"],
            "min_confidence": 0.9,
            "required_signals": ["consent_active", "scene_observable", "service_available"],
        },
        "intervention_budget": {"max_interruptions_per_window": 2, "window_seconds": 3600,
                                "min_interval_seconds": 600, "daily_max": 5,
                                "cooldown_after_ask_seconds": 900, "disabled_categories": [],
                                "disabled_scenes": []},
        "user_consent": {"consent_recorded": True, "consent_version": "v1",
                         "consent_source": "explicit", "revoked": False,
                         "global_off_switch": False},
        "scene_and_privacy_limits": {"prohibited_scenes": ["driving", "meeting", "private"],
                                     "unobservable_default": "silent",
                                     "sensor_required": ["scene_detector"],
                                     "privacy_classes_forbidden": ["P2", "P3"],
                                     "privacy_class_enum": ["P0", "P1", "P2", "P3"]},
        "degrade_policy": {"low_confidence": "silent", "budget_exceeded": "silent",
                           "unobservable": "silent", "service_unavailable": "silent",
                           "invalid_input": "silent"},
        "prohibited_uses": ["disguise_as_human"],
        "intent_disclosure": {
            "required": True,
            "disclosure_version": INTENT_DISCLOSURE_VERSION,
            "identity_statement": INTENT_DISCLOSURE_IDENTITY,
            "purpose_templates": {"reminder.calendar": "提醒您已订阅的日程或待办事项"},
        },
        "audit_fields": ["ts", "event_category", "scene", "confidence", "privacy_class",
                         "remaining_budget", "decision", "reason_code", "condition_code",
                         "disclosure_status", "disclosure_version"],
        "handoff_to_confirmation_gate": {"gate": "T6-GATE", "any_side_effect_requires": "X1-X3",
                                        "executed": False, "must_confirm": True,
                                        "level_mapping": {"X0": "none", "X1": "X1", "X2": "X2", "X3": "X3"}},
    }
    state = grant_consent(new_state(), "v1", "explicit")
    ev = {"event_id": "e1", "ts": 1700000000, "category": "reminder.calendar", "scene": "daily",
          "confidence": 0.95, "observable": True, "service_available": True,
          "privacy_class": "P1",
          "signals": {"consent_active": True, "scene_observable": True, "service_available": True},
          "sensors": {"scene_detector": True},
          "disclosure": {"status": "disclosed", "disclosure_version": INTENT_DISCLOSURE_VERSION,
                         "identity": INTENT_DISCLOSURE_IDENTITY,
                         "purpose": "提醒您已订阅的日程或待办事项"},
          "proposed_action": {"side_effect_level": "X0", "description": "下午三点有日程"}}
    r = evaluate_proactive(ev, policy, state)
    assert r["decision"] == "propose" and r["proposal"]["executed"] is False
    assert r["proposal"]["must_confirm"] is True
    # 负向探针：P2 禁止类别不得提案
    ev_p2 = dict(ev, privacy_class="P2")
    r_p2 = evaluate_proactive(ev_p2, policy, state)
    assert r_p2["decision"] == "silent" and r_p2["reason_code"] == "PRIVACY_CLASS_FORBIDDEN"
    # 负向探针：意图披露缺失/拒绝/撤回均不得提案
    ev_missing = dict(ev)
    del ev_missing["disclosure"]
    assert evaluate_proactive(ev_missing, policy, state)["reason_code"] == "DISCLOSURE_MISSING"
    ev_refused = dict(ev, disclosure={"status": "refused"})
    assert evaluate_proactive(ev_refused, policy, state)["reason_code"] == "DISCLOSURE_REFUSED"
    assert evaluate_proactive(ev, policy, revoke_disclosure(state))["reason_code"] == "DISCLOSURE_WITHDRAWN"
    assert AUTO_EXEC_ALLOWED is False and HIGH_RISK_AUTO_EXECUTION_RELEASED is False
    print("SELFTEST= PASS")


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        _selftest()
    else:
        print("主动引导.py：参考实现；用 测试_主动引导.py 跑离线 unittest。")
