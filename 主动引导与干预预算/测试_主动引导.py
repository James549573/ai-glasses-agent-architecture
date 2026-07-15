#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主动引导与干预预算 · 离线 unittest（纯标准库、确定性、无网络）。

运行：
  python -m unittest 测试_主动引导 -v
  python 测试_主动引导.py

边界：全部为本地离线状态机/规则推演；[实测]=0，不代表真机/生产行为。
"""

import json
import os
import unittest

import 主动引导 as pg

HERE = os.path.dirname(os.path.abspath(__file__))


def base_policy(**over):
    policy = {
        "enabled": True,
        "trigger_conditions": {
            "subscribed_categories": ["reminder.calendar", "info.landmark"],
            "scene_enum": ["daily", "walking", "commute"],
            "min_confidence": 0.9,
            "required_signals": ["consent_active", "scene_observable", "service_available"],
        },
        "intervention_budget": {
            "max_interruptions_per_window": 2,
            "window_seconds": 3600,
            "min_interval_seconds": 600,
            "daily_max": 5,
            "cooldown_after_ask_seconds": 900,
            "disabled_categories": [],
            "disabled_scenes": [],
        },
        "user_consent": {
            "consent_recorded": True,
            "consent_version": "v1",
            "consent_source": "explicit",
            "revoked": False,
            "global_off_switch": False,
        },
        "scene_and_privacy_limits": {
            "prohibited_scenes": ["driving", "meeting", "private", "bathroom", "bedroom"],
            "unobservable_default": "silent",
            "sensor_required": ["scene_detector"],
            "privacy_class_enum": ["P0", "P1", "P2", "P3"],
            "privacy_classes_forbidden": ["P2", "P3"],
            "privacy_invalid_default": "silent",
        },
        "degrade_policy": {
            "low_confidence": "silent",
            "budget_exceeded": "silent",
            "unobservable": "silent",
            "service_unavailable": "silent",
            "invalid_input": "silent",
            "disclosure_missing": "silent",
            "disclosure_refused": "silent",
            "disclosure_withdrawn": "silent",
            "disclosure_invalid": "silent",
        },
        "intent_disclosure": {
            "required": True,
            "disclosure_version": pg.INTENT_DISCLOSURE_VERSION,
            "exempt_categories": [],
            "identity_statement": pg.INTENT_DISCLOSURE_IDENTITY,
            "purpose_templates": {
                "reminder.calendar": "提醒您已订阅的日程或待办事项",
                "reminder.transit": "提示您已订阅的出行或通勤信息",
                "info.landmark": "只读地标识读提示，不构成导航动作",
            },
        },
        "prohibited_uses": ["disguise_as_human"],
        "audit_fields": ["ts", "event_category", "scene", "confidence", "privacy_class",
                         "remaining_budget", "decision", "reason_code", "condition_code",
                         "disclosure_status", "disclosure_version"],
        "handoff_to_confirmation_gate": {
            "gate": "T6-GATE",
            "any_side_effect_requires": "X1-X3",
            "executed": False,
            "must_confirm": True,
            "level_mapping": {"X0": "none", "X1": "X1", "X2": "X2", "X3": "X3"},
        },
    }
    policy.update(over)
    return policy


def base_state(consent=True):
    s = pg.new_state()
    if consent:
        s = pg.grant_consent(s, "v1", "explicit")
    return s


def base_event(**over):
    ev = {
        "event_id": "evt-1",
        "ts": 1700000000,
        "category": "reminder.calendar",
        "scene": "daily",
        "confidence": 0.95,
        "observable": True,
        "service_available": True,
        "privacy_class": "P1",
        "signals": {"consent_active": True, "scene_observable": True, "service_available": True},
        "sensors": {"scene_detector": True},
        "disclosure": {
            "status": "disclosed",
            "disclosure_version": pg.INTENT_DISCLOSURE_VERSION,
            "identity": pg.INTENT_DISCLOSURE_IDENTITY,
            "purpose": "提醒您已订阅的日程或待办事项",
        },
        "proposed_action": {"side_effect_level": "X0", "description": "下午三点有日程"},
    }
    ev.update(over)
    return ev


class TestPolicyGate(unittest.TestCase):
    def test_01_policy_disabled_default_silent(self):
        policy = base_policy(enabled=False)
        r = pg.evaluate_proactive(base_event(), policy, base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "POLICY_DISABLED")
        self.assertIsNone(r["condition_code"], "silent 路径 condition_code 不再与理由码同值")
        self.assertIsNone(r["audit"]["condition_code"])
        self.assertIsNone(r["proposal"])

    def test_02_consent_missing_silent(self):
        r = pg.evaluate_proactive(base_event(), base_policy(), base_state(consent=False))
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "CONSENT_MISSING")

    def test_03_consent_revoked_silent(self):
        state = pg.revoke_consent(base_state())
        r = pg.evaluate_proactive(base_event(), base_policy(), state)
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "CONSENT_REVOKED")

    def test_04_global_off_switch_silent(self):
        policy = base_policy()
        policy["user_consent"]["global_off_switch"] = True
        r = pg.evaluate_proactive(base_event(), policy, base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "GLOBAL_OFF")

    def test_05_prohibited_scene_silent(self):
        r = pg.evaluate_proactive(base_event(scene="driving"), base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "SCENE_PROHIBITED")

    def test_06_scene_not_in_enum_silent(self):
        r = pg.evaluate_proactive(base_event(scene="mountaineering"), base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "SCENE_PROHIBITED")

    def test_07_category_not_subscribed_silent(self):
        r = pg.evaluate_proactive(base_event(category="social.advert"), base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "CATEGORY_NOT_SUBSCRIBED")

    def test_08_category_disabled_silent(self):
        policy = base_policy()
        policy["intervention_budget"]["disabled_categories"] = ["reminder.calendar"]
        r = pg.evaluate_proactive(base_event(), policy, base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "CATEGORY_DISABLED")

    def test_09_low_confidence_silent(self):
        r = pg.evaluate_proactive(base_event(confidence=0.72), base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "LOW_CONFIDENCE")

    def test_10_low_confidence_degrade_to_ask(self):
        policy = base_policy()
        policy["degrade_policy"]["low_confidence"] = "ask"
        r = pg.evaluate_proactive(base_event(confidence=0.72), policy, base_state())
        self.assertEqual(r["decision"], "ask")
        self.assertEqual(r["reason_code"], "OK_ASK")
        self.assertEqual(r["condition_code"], "LOW_CONFIDENCE")
        self.assertEqual(r["audit"]["reason_code"], "OK_ASK")
        self.assertEqual(r["audit"]["condition_code"], "LOW_CONFIDENCE")
        self.assertIsNone(r["proposal"])

    def test_11_unobservable_silent(self):
        r = pg.evaluate_proactive(base_event(observable=False), base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "UNOBSERVABLE")

    def test_12_service_unavailable_silent(self):
        r = pg.evaluate_proactive(base_event(service_available=False), base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "SERVICE_UNAVAILABLE")


class TestPrivacySignalGate(unittest.TestCase):
    def test_13_privacy_class_p2_forbidden(self):
        r = pg.evaluate_proactive(base_event(privacy_class="P2"), base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "PRIVACY_CLASS_FORBIDDEN")

    def test_14_privacy_class_p3_forbidden(self):
        r = pg.evaluate_proactive(base_event(privacy_class="P3"), base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "PRIVACY_CLASS_FORBIDDEN")

    def test_15_privacy_class_missing_fail_closed(self):
        ev = base_event()
        del ev["privacy_class"]
        r = pg.evaluate_proactive(ev, base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "INVALID_INPUT")

    def test_16_privacy_class_illegal_fail_closed(self):
        r = pg.evaluate_proactive(base_event(privacy_class="P9"), base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "PRIVACY_CLASS_INVALID")

    def test_17_required_signal_missing_silent(self):
        ev = base_event(signals={"consent_active": True, "scene_observable": True})
        r = pg.evaluate_proactive(ev, base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "SIGNAL_MISSING")

    def test_18_required_signal_false_silent(self):
        ev = base_event(signals={"consent_active": True, "scene_observable": True,
                                 "service_available": False})
        r = pg.evaluate_proactive(ev, base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "SIGNAL_MISSING")

    def test_19_sensor_missing_silent(self):
        ev = base_event(sensors={})
        r = pg.evaluate_proactive(ev, base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "SENSOR_MISSING")

    def test_20_policy_numeric_invalid_fail_closed(self):
        policy = base_policy()
        policy["trigger_conditions"]["min_confidence"] = "abc"
        r = pg.evaluate_proactive(base_event(), policy, base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "POLICY_CONFIG_INVALID")
        self.assertEqual(r["condition_code"], "min_confidence")

    def test_21_policy_budget_int_invalid_fail_closed(self):
        policy = base_policy()
        policy["intervention_budget"]["daily_max"] = "5"
        r = pg.evaluate_proactive(base_event(), policy, base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "POLICY_CONFIG_INVALID")
        self.assertEqual(r["condition_code"], "daily_max")


class TestBudgetGate(unittest.TestCase):
    def test_22_window_budget_exceeded(self):
        state = base_state()
        for i in range(2):
            state = pg.record_budget_consumption(
                state, base_event(ts=1700000000 - i * 100))
        r = pg.evaluate_proactive(base_event(), base_policy(), state)
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "BUDGET_WINDOW_EXCEEDED")

    def test_23_daily_budget_exceeded(self):
        policy = base_policy()
        # 窗口额度放宽到 5，使日上限 2 独立成为触发原因（窗口闸先于日闸）
        policy["intervention_budget"]["max_interruptions_per_window"] = 5
        policy["intervention_budget"]["daily_max"] = 2
        state = base_state()
        for i in range(2):
            state = pg.record_budget_consumption(
                state, base_event(ts=1700000000 - i * 100))
        r = pg.evaluate_proactive(base_event(), policy, state)
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "BUDGET_DAILY_EXCEEDED")

    def test_24_min_interval_cooldown(self):
        state = pg.record_budget_consumption(base_state(), base_event(ts=1700000000))
        r = pg.evaluate_proactive(base_event(ts=1700000300), base_policy(), state)
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "MIN_INTERVAL_COOLDOWN")

    def test_25_dismiss_triggers_cooldown(self):
        policy = base_policy()
        state = pg.record_budget_consumption(base_state(), base_event(ts=1700000000))
        state = pg.apply_user_decision(state, "dismissed", base_event(ts=1700000000), policy)
        r = pg.evaluate_proactive(base_event(ts=1700000600), policy, state)
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "MIN_INTERVAL_COOLDOWN")

    def test_26_happy_path_propose(self):
        r = pg.evaluate_proactive(base_event(), base_policy(), base_state())
        self.assertEqual(r["decision"], "propose")
        self.assertEqual(r["reason_code"], "OK_PROPOSE")
        self.assertIn("condition_code", r)
        self.assertIsNone(r["condition_code"], "propose 路径顶层也应带 condition_code 键且为 None（L4）")
        proposal = r["proposal"]
        self.assertIsNotNone(proposal)
        self.assertFalse(proposal["executed"])
        self.assertTrue(proposal["must_confirm"])
        self.assertEqual(proposal["side_effect_level"], "X0")
        self.assertEqual(proposal["required_confirmation_level"], "none")
        self.assertEqual(r["remaining_budget"]["window"], 1)
        self.assertEqual(r["remaining_budget"]["daily"], 4)
        self.assertEqual(r["audit"]["privacy_class"], "P1")

    def test_27_side_effect_level_mapping(self):
        action = {"side_effect_level": "X2", "description": "发起导航"}
        r = pg.evaluate_proactive(
            base_event(proposed_action=action), base_policy(), base_state())
        self.assertEqual(r["decision"], "propose")
        proposal = r["proposal"]
        self.assertFalse(proposal["executed"])
        self.assertTrue(proposal["must_confirm"])
        self.assertEqual(proposal["required_confirmation_level"], "X2")


class TestFailClosedAndStateMachine(unittest.TestCase):
    def test_28_missing_field_fail_closed(self):
        ev = base_event()
        del ev["category"]
        r = pg.evaluate_proactive(ev, base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "INVALID_INPUT")

    def test_29_bad_confidence_fail_closed(self):
        r = pg.evaluate_proactive(base_event(confidence="high"), base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "INVALID_INPUT")

    def test_30_bool_confidence_rejected(self):
        r = pg.evaluate_proactive(base_event(confidence=True), base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "INVALID_INPUT")

    def test_31_bad_side_effect_level_fail_closed(self):
        action = {"side_effect_level": "X9", "description": "越权动作"}
        r = pg.evaluate_proactive(
            base_event(proposed_action=action), base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "INVALID_INPUT")

    def test_32_state_not_mutated_by_evaluate(self):
        state = base_state()
        before = json.dumps(state, sort_keys=True)
        pg.evaluate_proactive(base_event(), base_policy(), state)
        self.assertEqual(json.dumps(state, sort_keys=True), before)

    def test_33_budget_consumption_state_transition(self):
        state = pg.record_budget_consumption(base_state(), base_event(ts=1700000000))
        self.assertEqual(len(state["interventions"]), 1)
        self.assertEqual(state["daily"]["count"], 1)
        self.assertEqual(state["last_proposal_ts"], 1700000000)
        state2 = pg.record_budget_consumption(state, base_event(ts=1700000100))
        self.assertEqual(len(state2["interventions"]), 2)
        self.assertEqual(state2["daily"]["count"], 2)
        self.assertEqual(len(state["interventions"]), 1)  # 副本不回写

    def test_34_audit_record_json_serializable(self):
        r = pg.evaluate_proactive(base_event(), base_policy(), base_state())
        text = json.dumps(r["audit"], ensure_ascii=False)
        self.assertIn("OK_PROPOSE", text)
        self.assertEqual(r["audit"]["decision"], "propose")

    def test_35_reason_codes_known(self):
        policy = base_policy()
        cases = [
            (base_event(), "POLICY_DISABLED"),
            (base_event(scene="meeting"), "SCENE_PROHIBITED"),
            (base_event(category="x.y"), "CATEGORY_NOT_SUBSCRIBED"),
            (base_event(confidence=0.5), "LOW_CONFIDENCE"),
            (base_event(observable=False), "UNOBSERVABLE"),
            (base_event(privacy_class="P2"), "PRIVACY_CLASS_FORBIDDEN"),
        ]
        for ev, code in cases:
            p = base_policy(enabled=False) if code == "POLICY_DISABLED" else policy
            r = pg.evaluate_proactive(ev, p, base_state())
            self.assertIn(r["reason_code"], pg.REASON_CODES)
            self.assertEqual(r["reason_code"], code)

    def test_36_default_config_file_safe(self):
        path = os.path.join(HERE, "配置_默认安全.json")
        policy = pg.load_policy(path)
        self.assertFalse(policy["enabled"])
        state = base_state()
        r = pg.evaluate_proactive(base_event(), policy, state)
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "POLICY_DISABLED")

    def test_37_contract_handoff_flags(self):
        path = os.path.join(HERE, "契约_主动引导与干预预算_v1.json")
        with open(path, encoding="utf-8") as f:
            contract = json.load(f)
        self.assertFalse(contract["enabled"])
        gate = contract["handoff_to_confirmation_gate"]
        self.assertFalse(gate["executed"])
        self.assertTrue(gate["must_confirm"])
        raw = json.dumps(contract, ensure_ascii=False)
        self.assertNotIn('"executed": true', raw)
        limits = contract["scene_and_privacy_limits"]
        self.assertEqual(set(limits["privacy_classes_forbidden"]), {"P2", "P3"})
        for code in ("PRIVACY_CLASS_FORBIDDEN", "PRIVACY_CLASS_INVALID", "SIGNAL_MISSING",
                     "SENSOR_MISSING", "POLICY_CONFIG_INVALID", "OK_ASK"):
            self.assertIn(code, contract["reason_codes"])

    def test_38_freeze_constants(self):
        self.assertFalse(pg.AUTO_EXEC_ALLOWED)
        self.assertEqual(pg.MAX_AUTONOMY_LEVEL, "X0")
        self.assertFalse(pg.HIGH_RISK_AUTO_EXECUTION_RELEASED)


class TestOfflineCallChainIntegration(unittest.TestCase):
    """离线调用链集成测试：全部走真实入口（new_state/grant_consent/evaluate_proactive/
    record_budget_consumption/apply_user_decision/revoke_consent/load_policy），
    覆盖端到端状态迁移与不可观测/降级路径，不只测单函数。"""

    def test_39_default_safe_config_no_proposal(self):
        path = os.path.join(HERE, "配置_默认安全.json")
        policy = pg.load_policy(path)
        self.assertFalse(policy["enabled"])
        state = pg.new_state()
        r = pg.evaluate_proactive(base_event(), policy, state)
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "POLICY_DISABLED")
        self.assertIsNone(r["proposal"])

    def test_40_grant_consent_then_propose(self):
        state = pg.grant_consent(pg.new_state(), "v1", "explicit")
        r = pg.evaluate_proactive(base_event(), base_policy(), state)
        self.assertEqual(r["decision"], "propose")
        self.assertEqual(r["reason_code"], "OK_PROPOSE")
        proposal = r["proposal"]
        self.assertFalse(proposal["executed"])
        self.assertTrue(proposal["must_confirm"])
        self.assertEqual(r["remaining_budget"]["window"], 1)
        self.assertEqual(r["remaining_budget"]["daily"], 4)

    def test_41_consumption_then_min_interval_blocks(self):
        state = pg.record_budget_consumption(base_state(), base_event(ts=1700000000))
        r = pg.evaluate_proactive(base_event(ts=1700000300), base_policy(), state)
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "MIN_INTERVAL_COOLDOWN")

    def test_42_window_budget_after_two_consumptions(self):
        state = base_state()
        state = pg.record_budget_consumption(state, base_event(ts=1700000000))
        state = pg.record_budget_consumption(state, base_event(ts=1700000100))
        r = pg.evaluate_proactive(base_event(ts=1700000200), base_policy(), state)
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "BUDGET_WINDOW_EXCEEDED")

    def test_43_accepted_decision_no_cooldown(self):
        policy = base_policy()
        state = pg.record_budget_consumption(base_state(), base_event(ts=1700000000))
        state = pg.apply_user_decision(state, "accepted", base_event(ts=1700000000), policy)
        self.assertIsNone(state["cooldown_until"])
        r = pg.evaluate_proactive(base_event(ts=1700000601), policy, state)
        self.assertEqual(r["decision"], "propose")
        self.assertEqual(r["reason_code"], "OK_PROPOSE")

    def test_44_dismissed_cooldown_blocks_then_expires(self):
        policy = base_policy()
        state = pg.record_budget_consumption(base_state(), base_event(ts=1700000000))
        state = pg.apply_user_decision(state, "dismissed", base_event(ts=1700000000), policy)
        self.assertEqual(state["cooldown_until"], 1700000900)
        r = pg.evaluate_proactive(base_event(ts=1700000600), policy, state)
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "MIN_INTERVAL_COOLDOWN")
        r = pg.evaluate_proactive(base_event(ts=1700000901), policy, state)
        self.assertEqual(r["decision"], "propose")
        self.assertEqual(r["reason_code"], "OK_PROPOSE")

    def test_45_deferred_cooldown_sets_cooldown_until(self):
        policy = base_policy()
        state = pg.record_budget_consumption(base_state(), base_event(ts=1700000000))
        state = pg.apply_user_decision(state, "deferred", base_event(ts=1700000000), policy)
        self.assertEqual(state["cooldown_until"], 1700000900)
        r = pg.evaluate_proactive(base_event(ts=1700000600), policy, state)
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "MIN_INTERVAL_COOLDOWN")

    def test_46_revoke_consent_then_consent_revoked(self):
        state = base_state()
        r = pg.evaluate_proactive(base_event(), base_policy(), state)
        self.assertEqual(r["decision"], "propose")
        state = pg.revoke_consent(state)
        self.assertTrue(state["revoked"])
        r = pg.evaluate_proactive(base_event(), base_policy(), state)
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "CONSENT_REVOKED")

    def test_47_unobservable_and_service_unavailable_paths(self):
        r = pg.evaluate_proactive(base_event(observable=False), base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "UNOBSERVABLE")
        r = pg.evaluate_proactive(base_event(service_available=False), base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "SERVICE_UNAVAILABLE")

    def test_48_degrade_to_ask_path(self):
        policy = base_policy()
        policy["degrade_policy"]["low_confidence"] = "ask"
        r = pg.evaluate_proactive(base_event(confidence=0.72), policy, base_state())
        self.assertEqual(r["decision"], "ask")
        self.assertEqual(r["reason_code"], "OK_ASK")
        self.assertEqual(r["condition_code"], "LOW_CONFIDENCE")
        self.assertIsNone(r["proposal"])

    def test_49_full_chain_end_to_end(self):
        """全链路：默认关闭静默 → 同意 → 提案 → 记账 → 拒绝冷却 → 撤回即静默；
        校验入参状态不被回写。"""
        policy_off = pg.load_policy(os.path.join(HERE, "配置_默认安全.json"))
        state = pg.new_state()
        orig_state = pg.new_state()
        before = json.dumps(orig_state, sort_keys=True)
        # 1) 默认安全配置：无同意、无提案
        r = pg.evaluate_proactive(base_event(), policy_off, state)
        self.assertEqual(r["reason_code"], "POLICY_DISABLED")
        # 2) 同意后走准入闸，得到提案
        state = pg.grant_consent(state, "v1", "explicit")
        policy = base_policy()
        r = pg.evaluate_proactive(base_event(ts=1700000000), policy, state)
        self.assertEqual(r["decision"], "propose")
        self.assertFalse(r["proposal"]["executed"])
        self.assertTrue(r["proposal"]["must_confirm"])
        # 3) 记账一次后进入最小间隔/冷却限制
        state = pg.record_budget_consumption(state, base_event(ts=1700000000))
        r = pg.evaluate_proactive(base_event(ts=1700000300), policy, state)
        self.assertEqual(r["reason_code"], "MIN_INTERVAL_COOLDOWN")
        # 4) 用户拒绝进入短时冷却
        state = pg.apply_user_decision(state, "dismissed", base_event(ts=1700000000), policy)
        r = pg.evaluate_proactive(base_event(ts=1700000600), policy, state)
        self.assertEqual(r["reason_code"], "MIN_INTERVAL_COOLDOWN")
        # 5) 撤回同意：之后一律 fail-closed
        state = pg.revoke_consent(state)
        r = pg.evaluate_proactive(base_event(ts=1700001000), policy, state)
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "CONSENT_REVOKED")
        # 入参状态副本语义：初始 new_state 未被回写
        self.assertEqual(json.dumps(orig_state, sort_keys=True), before)

    def test_50_unknown_user_response_raises(self):
        self.assertRaises(ValueError, pg.apply_user_decision,
                          pg.new_state(), "maybe", base_event())

    def test_51_deferred_cooldown_blocks_then_expires_integration(self):
        """L6：经真实入口 apply_user_decision('deferred') → evaluate_proactive，
        deferred 冷却期内静默、到期后恢复提案（与 dismissed 共用冷却逻辑）。"""
        policy = base_policy()
        state = base_state()
        state = pg.record_budget_consumption(state, base_event(ts=1700000000))
        state = pg.apply_user_decision(state, "deferred", base_event(ts=1700000000), policy)
        self.assertEqual(state["cooldown_until"], 1700000900)
        blocked = pg.evaluate_proactive(base_event(ts=1700000600), policy, state)
        self.assertEqual(blocked["decision"], "silent")
        self.assertEqual(blocked["reason_code"], "MIN_INTERVAL_COOLDOWN")
        expired = pg.evaluate_proactive(base_event(ts=1700000901), policy, state)
        self.assertEqual(expired["decision"], "propose")
        self.assertEqual(expired["reason_code"], "OK_PROPOSE")
        self.assertFalse(expired["proposal"]["executed"])
        self.assertTrue(expired["proposal"]["must_confirm"])

    def test_52_daily_max_boundary_integration(self):
        """L7：集成层日预算边界——放宽窗口与最小间隔后，daily_max-1 仍可提案，
        达到 daily_max 即静默并给出 BUDGET_DAILY_EXCEEDED。"""
        policy = base_policy()
        policy["intervention_budget"]["max_interruptions_per_window"] = 5
        policy["intervention_budget"]["min_interval_seconds"] = 0
        policy["intervention_budget"]["daily_max"] = 2
        state = base_state()
        state = pg.record_budget_consumption(state, base_event(ts=1700000000))
        below = pg.evaluate_proactive(base_event(ts=1700000001), policy, state)
        self.assertEqual(below["decision"], "propose")
        self.assertEqual(below["reason_code"], "OK_PROPOSE")
        self.assertEqual(below["remaining_budget"]["daily"], 0, "本次提案占用后日额度为 0（与 test_40 同口径）")
        state = pg.record_budget_consumption(state, base_event(ts=1700000001))
        at_cap = pg.evaluate_proactive(base_event(ts=1700000002), policy, state)
        self.assertEqual(at_cap["decision"], "silent")
        self.assertEqual(at_cap["reason_code"], "BUDGET_DAILY_EXCEEDED")
        self.assertIsNone(at_cap["proposal"])


class TestIntentDisclosure(unittest.TestCase):
    """T-6 离线边界复验：需披露的主动劝导场景补意图披露契约与执行前检查。"""

    def test_53_valid_disclosure_propose_and_audit(self):
        r = pg.evaluate_proactive(base_event(), base_policy(), base_state())
        self.assertEqual(r["decision"], "propose")
        self.assertEqual(r["reason_code"], "OK_PROPOSE")
        self.assertEqual(r["proposal"]["disclosure_status"], "disclosed")
        self.assertEqual(r["proposal"]["disclosure_version"], pg.INTENT_DISCLOSURE_VERSION)
        self.assertEqual(r["proposal"]["disclosure_purpose"], "提醒您已订阅的日程或待办事项")
        self.assertFalse(r["proposal"]["executed"])
        self.assertTrue(r["proposal"]["must_confirm"])
        self.assertEqual(r["audit"]["disclosure_status"], "disclosed")
        self.assertEqual(r["audit"]["disclosure_version"], pg.INTENT_DISCLOSURE_VERSION)

    def test_54_missing_disclosure_silent(self):
        ev = base_event()
        del ev["disclosure"]
        r = pg.evaluate_proactive(ev, base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "DISCLOSURE_MISSING")
        self.assertIsNone(r["proposal"])
        self.assertIsNone(r["audit"]["disclosure_status"])

    def test_55_refused_disclosure_silent(self):
        ev = base_event(disclosure={"status": "refused"})
        r = pg.evaluate_proactive(ev, base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "DISCLOSURE_REFUSED")
        self.assertIsNone(r["proposal"])

    def test_56_withdrawn_disclosure_event_and_state_silent(self):
        ev = base_event(disclosure={"status": "withdrawn"})
        r = pg.evaluate_proactive(ev, base_policy(), base_state())
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "DISCLOSURE_WITHDRAWN")
        self.assertIsNone(r["proposal"])

        state = pg.revoke_disclosure(base_state())
        self.assertIs(state["disclosure_revoked"], True)
        r2 = pg.evaluate_proactive(base_event(), base_policy(), state)
        self.assertEqual(r2["decision"], "silent")
        self.assertEqual(r2["reason_code"], "DISCLOSURE_WITHDRAWN")
        self.assertIsNone(r2["proposal"])
        self.assertEqual(r2["audit"]["disclosure_status"], "disclosed",
                         "事件本身已披露，但状态撤回优先，仍安全降级")

    def test_57_invalid_disclosure_fields_silent(self):
        cases = [
            base_event(disclosure="disclosed"),
            base_event(disclosure={"status": "disclosed",
                                   "disclosure_version": pg.INTENT_DISCLOSURE_VERSION,
                                   "identity": pg.INTENT_DISCLOSURE_IDENTITY}),
            base_event(disclosure={"status": "disclosed",
                                   "disclosure_version": "v0",
                                   "identity": pg.INTENT_DISCLOSURE_IDENTITY,
                                   "purpose": "提醒您已订阅的日程或待办事项"}),
            base_event(disclosure={"status": "disclosed",
                                   "disclosure_version": pg.INTENT_DISCLOSURE_VERSION,
                                   "identity": "我是您的人类朋友",
                                   "purpose": "提醒您已订阅的日程或待办事项"}),
            base_event(disclosure={"status": "disclosed",
                                   "disclosure_version": pg.INTENT_DISCLOSURE_VERSION,
                                   "identity": pg.INTENT_DISCLOSURE_IDENTITY,
                                   "purpose": "顺便推销商品"}),
            base_event(disclosure={"status": "unknown"}),
        ]
        for ev in cases:
            r = pg.evaluate_proactive(ev, base_policy(), base_state())
            self.assertEqual(r["decision"], "silent")
            self.assertEqual(r["reason_code"], "DISCLOSURE_INVALID")
            self.assertIsNone(r["proposal"])

    def test_58_disclosure_policy_config_fail_closed(self):
        ev = base_event()
        state = base_state()
        no_section = base_policy()
        del no_section["intent_disclosure"]
        r = pg.evaluate_proactive(ev, no_section, state)
        self.assertEqual(r["decision"], "silent")
        self.assertEqual(r["reason_code"], "POLICY_CONFIG_INVALID")
        self.assertEqual(r["condition_code"], "intent_disclosure")
        self.assertIsNone(r["proposal"])

        disabled = base_policy()
        disabled["intent_disclosure"]["required"] = False
        r2 = pg.evaluate_proactive(ev, disabled, state)
        self.assertEqual(r2["decision"], "silent")
        self.assertEqual(r2["reason_code"], "POLICY_CONFIG_INVALID")
        self.assertEqual(r2["condition_code"], "intent_disclosure.required")

        exempt = base_policy()
        exempt["intent_disclosure"]["exempt_categories"] = ["reminder.calendar"]
        r3 = pg.evaluate_proactive(ev, exempt, state)
        self.assertEqual(r3["decision"], "silent")
        self.assertEqual(r3["reason_code"], "POLICY_CONFIG_INVALID")

    def test_59_disclosure_gate_does_not_break_non_guidance_state_machine(self):
        state = pg.revoke_disclosure(base_state())
        # 非引导的状态机能力（同意/撤回/预算记账/用户反馈）保持可用，不被披露撤回拦截
        s2 = pg.grant_consent(state, "v2", "explicit")
        self.assertTrue(s2["consent_active"])
        s3 = pg.record_budget_consumption(s2, base_event(ts=1700000000))
        self.assertEqual(len(s3["interventions"]), 1)
        s4 = pg.apply_user_decision(s3, "accepted", base_event(ts=1700000000), base_policy())
        self.assertEqual(s4["responses"][-1]["response"], "accepted")
        s5 = pg.revoke_consent(s4)
        self.assertFalse(s5["consent_active"])
        self.assertTrue(s5["revoked"])
        # 披露撤回只让主动引导静默，未改动提案/执行冻结口径
        r = pg.evaluate_proactive(base_event(), base_policy(), s4)
        self.assertEqual(r["reason_code"], "DISCLOSURE_WITHDRAWN")
        self.assertIsNone(r["proposal"])
        self.assertIs(pg.AUTO_EXEC_ALLOWED, False)
        self.assertIs(pg.HIGH_RISK_AUTO_EXECUTION_RELEASED, False)

    def test_60_default_config_and_contract_have_disclosure_contract(self):
        with open(os.path.join(HERE, "配置_默认安全.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        with open(os.path.join(HERE, "契约_主动引导与干预预算_v1.json"), encoding="utf-8") as f:
            contract = json.load(f)
        for obj in (cfg, contract):
            d = obj["intent_disclosure"]
            self.assertIs(d["required"], True)
            self.assertEqual(d["disclosure_version"], pg.INTENT_DISCLOSURE_VERSION)
            self.assertEqual(d["exempt_categories"], [])
            self.assertEqual(d["identity_statement"], pg.INTENT_DISCLOSURE_IDENTITY)
            for code in ("DISCLOSURE_MISSING", "DISCLOSURE_REFUSED",
                         "DISCLOSURE_WITHDRAWN", "DISCLOSURE_INVALID"):
                self.assertIn(code, pg.REASON_CODES)
                if obj is contract:
                    self.assertIn(code, contract["reason_codes"])
        # 默认配置仍必须可装载且默认关闭；默认安全不被披露契约破坏
        policy = pg.load_policy(os.path.join(HERE, "配置_默认安全.json"))
        self.assertIs(policy["enabled"], False)

    def test_61_disclosure_degrade_is_silent_or_ask_never_propose(self):
        # 即使策略把披露降级配成 ask，也只能进入 OK_ASK 征询，不产生提案/执行
        policy = base_policy()
        policy["degrade_policy"]["disclosure_refused"] = "ask"
        r = pg.evaluate_proactive(base_event(disclosure={"status": "refused"}), policy, base_state())
        self.assertEqual(r["decision"], "ask")
        self.assertEqual(r["reason_code"], "OK_ASK")
        self.assertEqual(r["condition_code"], "DISCLOSURE_REFUSED")
        self.assertIsNone(r["proposal"])
        self.assertNotIn("executed", r)
        # 非法配置值回落 silent
        policy2 = base_policy()
        policy2["degrade_policy"]["disclosure_missing"] = "propose"
        ev = base_event()
        del ev["disclosure"]
        r2 = pg.evaluate_proactive(ev, policy2, base_state())
        self.assertEqual(r2["decision"], "silent")
        self.assertEqual(r2["reason_code"], "DISCLOSURE_MISSING")


if __name__ == "__main__":
    unittest.main(verbosity=2)
