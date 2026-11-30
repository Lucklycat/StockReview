"""Creed contracts and mocked executor checks; never invokes a real model."""
import copy
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from stockreview import advisor_model, creed_model


def context():
    return {"mode": "creed", "as_of": "2026-11-30T09:00:00+08:00",
            "journal_text": "合成复盘：原计划未写明失效条件。", "entities": [{"symbol": "sh600000"}],
            "evidence": [{"id": "ev1", "quote": "合成引文：计划变化后应重新复核。", "date": "2020-01-01"},
                         {"id": "ev2", "quote": "合成反例：条件不同，原判断未必适用。", "date": "2020-01-02"}],
            "market": {"as_of": "2026-11-30T09:00:00+08:00", "items": [{
                "symbol": "sh600000", "status": "unavailable", "price": None, "observed_at": None,
                "prior_daily_bars": [{"date": "2026-11-27", "close": 10}]}]}}


def output(count=15):
    return {"title": "合成每日清单", "summary": "结构验证夹具，不是真实经验或交易建议。",
            "precepts": [{"text": f"合成测试提醒第{i+1}项", "priority": "standing", "basis": "general",
                          "reason": "这段合成原文用于验证引用约束。", "condition": "在原计划发生变更需要复核时。",
                          "exception": "当原假设已经不再成立时，不直接沿用。", "evidence_ids": ["ev1"], "symbols": []}
                         for i in range(count)], "limitations": ["本测试仅核验结构，不判断经验收益。"]}


class CreedValidationTests(unittest.TestCase):
    def setUp(self):
        self.context = context()
        self.output = output()

    def test_schema_and_valid_counts_include_default_fifteen(self):
        for count in (10, 15, 20):
            self.assertEqual(len(creed_model.validate_output(output(count), self.context)["precepts"]), count)
        schema = creed_model.SCHEMA
        self.assertEqual(schema["properties"]["precepts"]["minItems"], 10)
        self.assertEqual(schema["properties"]["precepts"]["maxItems"], 20)
        self.assertEqual(set(schema["required"]), {"title", "summary", "precepts", "limitations"})
        self.assertFalse(schema["additionalProperties"])
        self.assertNotIn("cards", schema["properties"])

    def test_too_few_or_many_precepts_are_rejected(self):
        for count in (0, 9, 21):
            with self.assertRaises(ValueError): creed_model.validate_output(output(count), self.context)

    def test_each_precept_needs_known_nonduplicated_evidence(self):
        for values in ([], ["invented"], ["ev1", "ev1"], [None], "ev1"):
            with self.subTest(values=values):
                result = output(); result["precepts"][0]["evidence_ids"] = values
                with self.assertRaises(ValueError): creed_model.validate_output(result, self.context)
        self.output["precepts"][0]["evidence_ids"] = ["ev1", "ev2"]
        creed_model.validate_output(self.output, self.context)

    def test_symbols_must_be_input_entities(self):
        self.output["precepts"][0]["symbols"] = ["sh600000"]
        creed_model.validate_output(self.output, self.context)
        for values in (["sz000001"], ["sh600000", "sh600000"], [1], "sh600000"):
            self.output["precepts"][0]["symbols"] = values
            with self.assertRaises(ValueError): creed_model.validate_output(self.output, self.context)

    def test_today_at_most_five_and_general_cannot_be_today(self):
        self.output["precepts"][0]["priority"] = "today"
        with self.assertRaisesRegex(ValueError, "通用"): creed_model.validate_output(self.output, self.context)
        for row in self.output["precepts"][:5]: row.update(priority="today", basis="review")
        creed_model.validate_output(self.output, self.context)
        self.output["precepts"][5].update(priority="today", basis="review")
        with self.assertRaisesRegex(ValueError, "最多5"): creed_model.validate_output(self.output, self.context)

    def test_today_review_needs_real_review_text(self):
        self.output["precepts"][0].update(priority="today", basis="review")
        for value in ("", "   ", None, {}):
            self.context["journal_text"] = value
            with self.assertRaisesRegex(ValueError, "缺少原复盘"):
                creed_model.validate_output(self.output, self.context)

    def test_premarket_can_use_prior_day_bars_without_inventing_open(self):
        self.output["precepts"][0].update(priority="today", basis="market", symbols=["sh600000"])
        creed_model.validate_output(self.output, self.context)
        self.assertIsNone(self.context["market"]["items"][0]["price"])
        self.context["market"]["items"][0]["prior_daily_bars"][0]["date"] = "2026-11-30"
        with self.assertRaisesRegex(ValueError, "行情依据"):
            creed_model.validate_output(self.output, self.context)

    def test_missing_future_or_stale_market_cannot_support_market_basis(self):
        self.output["precepts"][0].update(priority="today", basis="market", symbols=["sh600000"])
        item = self.context["market"]["items"][0]
        item["prior_daily_bars"] = []
        for status, stamp in (("unavailable", None), ("stale", "2026-11-30T08:55:00+08:00"),
                              ("live", "2026-11-30T09:01:00+08:00")):
            item.update(status=status, observed_at=stamp, price=10)
            with self.assertRaisesRegex(ValueError, "行情依据"):
                creed_model.validate_output(self.output, self.context)
        item.update(status="historical", observed_at="2026-11-30T08:59:00+08:00", price=10)
        creed_model.validate_output(self.output, self.context)

    def test_duplicate_whitespace_punctuation_and_fullwidth_text_rejected(self):
        for first, second in (("先复核原条件", " 先复核，原条件。"), ("观察A1条件", "观察Ａ１条件")):
            self.output["precepts"][0]["text"] = first
            self.output["precepts"][1]["text"] = second
            with self.assertRaisesRegex(ValueError, "重复"):
                creed_model.validate_output(self.output, self.context)

    def test_condition_and_exception_cannot_be_empty_or_permanent_claim(self):
        for key, value in (("condition", ""), ("exception", "无"), ("exception", "永远适用"),
                           ("condition", "任何时候"), ("exception", None)):
            result = output(); result["precepts"][0][key] = value
            with self.assertRaises(ValueError): creed_model.validate_output(result, self.context)

    def test_short_limits_types_and_unknown_fields_are_enforced(self):
        for key, limit in creed_model.TEXT_LIMITS.items():
            result = output(); result["precepts"][0][key] = "字"*(limit+1)
            with self.assertRaises(ValueError): creed_model.validate_output(result, self.context)
        for key, value in (("title", "字"*61), ("summary", "字"*201), ("limitations", ["缺口"]*9)):
            result = output(); result[key] = value
            with self.assertRaises(ValueError): creed_model.validate_output(result, self.context)
        for key in ("priority", "basis"):
            result = output(); result["precepts"][0][key] = "invented"
            with self.assertRaises(ValueError): creed_model.validate_output(result, self.context)
        self.output["precepts"][0]["profit_guarantee"] = 100
        with self.assertRaises(ValueError): creed_model.validate_output(self.output, self.context)

    def test_no_real_quotation_fails_before_executor(self):
        for evidence in ([], [{"id": "ev1", "quote": ""}], [{"id": "ev1"}]):
            self.context["evidence"] = evidence
            with patch.object(advisor_model, "generate") as execute:
                with self.assertRaisesRegex(ValueError, "历史引文"):
                    creed_model.generate(self.context)
                execute.assert_not_called()


class ExecutorReuseTests(unittest.TestCase):
    def setUp(self):
        self.context = context()
        self.calls = []

    def fake_run(self, answer, events=None, code=0):
        def run(command, **kwargs):
            self.calls.append((command, kwargs))
            path = Path(command[command.index("--output-last-message")+1])
            path.write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
            for event in events or [{"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 20}}]:
                kwargs["stdout"].write(json.dumps(event)+"\n")
            return SimpleNamespace(returncode=code)
        return run

    def test_creed_uses_its_schema_validator_and_unchanged_tool_isolation(self):
        expected = output()
        with tempfile.TemporaryDirectory() as temporary, patch.object(advisor_model, "executable", return_value="codex-test"):
            with patch.object(advisor_model.subprocess, "run", side_effect=self.fake_run(expected)):
                actual, metadata = creed_model.generate(self.context, directory=temporary, timeout=12)
            command, kwargs = self.calls[0]
            self.assertEqual(actual, expected)
            self.assertEqual(metadata["usage"]["output_tokens"], 20)
            self.assertEqual(kwargs["timeout"], 12)
            self.assertTrue(kwargs["input"].startswith(creed_model.INSTRUCTIONS))
            self.assertEqual(command[command.index("--sandbox")+1], "read-only")
            for flag in ("--ephemeral", "--ignore-user-config", 'web_search="disabled"', "shell_tool", "apps"):
                self.assertIn(flag, command)
            self.assertNotIn("shell", kwargs)
            schema = json.loads(Path(command[command.index("--output-schema")+1]).read_text(encoding="utf-8"))
            self.assertEqual(schema, creed_model.SCHEMA)
            run_dir = Path(command[command.index("-C")+1])
            self.assertEqual(run_dir.parent, Path(temporary))
            self.assertTrue((run_dir/"events.jsonl").exists())
            self.assertTrue((run_dir/"error.log").exists())

    def test_default_advisor_schema_prompt_and_validator_stay_unchanged(self):
        expected = {"title": "旧建议", "summary": "原有结构", "cards": [{"verdict": "wait", "title": "观察",
                    "judgment": "先复核条件", "reason": "原计划未完成", "condition": "有承接后再判断",
                    "evidence_ids": ["ev1"], "symbols": ["sh600000"], "alternatives": []}], "limitations": []}
        with tempfile.TemporaryDirectory() as temporary, patch.object(advisor_model, "executable", return_value="codex-test"):
            with patch.object(advisor_model.subprocess, "run", side_effect=self.fake_run(expected)), patch.object(
                    advisor_model, "validate_output", wraps=advisor_model.validate_output) as validate:
                actual, _ = advisor_model.generate(self.context, directory=temporary)
            self.assertEqual(actual, expected)
            validate.assert_called_once_with(expected, self.context)
            command, kwargs = self.calls[0]
            self.assertTrue(kwargs["input"].startswith(advisor_model.INSTRUCTIONS))
            self.assertEqual(json.loads(Path(command[command.index("--output-schema")+1]).read_text()), advisor_model.SCHEMA)

    def test_creed_rejects_invalid_output_in_executor(self):
        invalid = output(); invalid["precepts"][0]["evidence_ids"] = ["invented"]
        with tempfile.TemporaryDirectory() as temporary, patch.object(advisor_model, "executable", return_value="codex-test"):
            with patch.object(advisor_model.subprocess, "run", side_effect=self.fake_run(invalid)):
                with self.assertRaisesRegex(ValueError, "evidence_ids"):
                    creed_model.generate(self.context, directory=temporary)

    def test_creed_cannot_bypass_forbidden_tool_check(self):
        events = [{"type": "item.completed", "item": {"type": "command_execution"}}]
        with tempfile.TemporaryDirectory() as temporary, patch.object(advisor_model, "executable", return_value="codex-test"):
            with patch.object(advisor_model.subprocess, "run", side_effect=self.fake_run(output(), events)):
                with self.assertRaisesRegex(RuntimeError, "工具"):
                    creed_model.generate(self.context, directory=temporary)

    def test_shared_timeout_remains_explicit_failure(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(advisor_model, "executable", return_value="codex-test"):
            with patch.object(advisor_model.subprocess, "run", side_effect=subprocess.TimeoutExpired("codex-test", 1)):
                with self.assertRaisesRegex(RuntimeError, "超时"):
                    creed_model.generate(self.context, directory=temporary, timeout=1)


if __name__ == "__main__":
    unittest.main()
