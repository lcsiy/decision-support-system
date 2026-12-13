"""LLM 输出契约测试（三方 agent: bull / bear / risk）。

覆盖 2026-11-18 的问题：14:30 报告里三方连续缺 verdict/reasoning 或返回
自拟键名（decision / final_decision / summary）与中文键，导致结构化校验失败、
靠重试硬撑。

本文件完全离线：不调用任何 LLM/网络接口，只 monkeypatch
`BaseAgent._invoke_json_mode` 返回构造好的 payload。
"""

import pytest

from dss.llm_analyst.agents.base import AgentOutputError
from dss.llm_analyst.agents.bear_researcher import BearResearcher
from dss.llm_analyst.agents.bull_researcher import BullResearcher
from dss.llm_analyst.agents.risk_manager import RiskManager

AGENT_CLASSES = (BullResearcher, BearResearcher, RiskManager)


def _patch_outputs(monkeypatch, agent, payloads):
    """按顺序返回 payloads，并记录调用次数（= 1 表示没重试）。"""
    calls = {"n": 0}

    def fake(system, user):
        idx = min(calls["n"], len(payloads) - 1)
        calls["n"] += 1
        data = payloads[idx]
        return data, data, None

    monkeypatch.setattr(agent, "_invoke_json_mode", fake)
    return calls


@pytest.mark.parametrize("cls", AGENT_CLASSES)
def test_contract_block_declares_required_keys(cls):
    """system prompt 必须写死键名与枚举值，而不是只说“输出严格 JSON”。"""
    prompt = cls()._build_system()
    assert "## 输出契约（强制）" in prompt
    for field in cls.required_fields:
        assert f"`{field}`" in prompt
    for options in cls.field_enums.values():
        for opt in options:
            assert f'"{opt}"' in prompt


@pytest.mark.parametrize("cls", AGENT_CLASSES)
def test_agent_has_reasoning_required(cls):
    assert "reasoning" in cls.required_fields
    assert "verdict" in cls.required_fields


@pytest.mark.parametrize(
    "cls,canonical",
    [
        (BullResearcher, {"verdict": "HOLD", "confidence": 0.65,
                          "hold_reasons": ["缩量回踩 MA20"],
                          "reasoning": "技术性洗盘"}),
        (BearResearcher, {"verdict": "CONFIRM_SELL", "confidence": 0.72,
                          "bearish_signals": ["下跌放量"],
                          "reasoning": "趋势恶化"}),
        (RiskManager, {"verdict": "SELL", "confidence": 0.78,
                       "debate_winner": "BEAR",
                       "reasoning": "Bear 论据更强"}),
    ],
)
def test_canonical_output_passes_without_retry(monkeypatch, cls, canonical):
    agent = cls()
    calls = _patch_outputs(monkeypatch, agent, [canonical])
    raw = agent._call_llm(agent._build_system(), "user")
    assert calls["n"] == 1, "合规输出不应触发重试"
    assert raw["verdict"] == canonical["verdict"]
    assert raw["reasoning"] == canonical["reasoning"]


@pytest.mark.parametrize(
    "cls,drifted",
    [
        # 自拟键名 decision + summary
        (BullResearcher, {"decision": "HOLD", "confidence": 0.6,
                          "summary": "洗盘"}),
        # 自拟键名 final_decision + conclusion
        (BearResearcher, {"final_decision": "CONFIRM_SELL", "confidence": 0.7,
                          "conclusion": "趋势恶化"}),
        # 中文键
        (RiskManager, {"最终裁决": "SELL", "置信度": 0.75, "裁决依据": "空头更强"}),
        # decision_confidence 漂移
        (RiskManager, {"final_decision": "HOLD", "decision_confidence": 0.55,
                       "summary": "多空均衡"}),
    ],
)
def test_drifted_keys_are_mapped_without_retry(monkeypatch, cls, drifted):
    """兼容映射在必需字段校验之前生效 → 键名漂移不再消耗重试次数。"""
    agent = cls()
    calls = _patch_outputs(monkeypatch, agent, [drifted])
    raw = agent._call_llm(agent._build_system(), "user")
    assert calls["n"] == 1, "键名漂移应被兼容映射吸收，不应重试"
    assert raw["verdict"]
    assert raw["reasoning"]


@pytest.mark.parametrize("cls", AGENT_CLASSES)
def test_missing_reasoning_raises_with_clear_message(monkeypatch, cls):
    """真正缺字段（映射后仍缺）→ 报错要指明缺哪个字段，且不静默给默认值。"""
    agent = cls()
    payload = {"verdict": "HOLD", "confidence": 0.5}
    calls = _patch_outputs(monkeypatch, agent, [payload])
    with pytest.raises(AgentOutputError) as exc:
        agent._call_llm(agent._build_system(), "user")
    assert "reasoning" in str(exc.value)
    # 1 次原始 + _MAX_LLM_RETRIES 次重试
    assert calls["n"] == agent._MAX_LLM_RETRIES + 1


def test_parse_result_populates_verdict_and_reasoning():
    agent = BullResearcher()
    result = agent._parse_result({"decision": "ACCEPT_SELL", "confidence": 0.8,
                                  "conclusion": "找不到持有理由"})
    assert result.verdict == "ACCEPT_SELL"
    assert result.reasoning == "找不到持有理由"


def test_buy_batch_keeps_agent_output_error(monkeypatch):
    import pandas as pd
    from dss.llm_analyst import buy_side

    def invalid(*args):
        raise AgentOutputError("invalid verdict")

    monkeypatch.setattr(buy_side.TechnicalAnalyst, "analyze", invalid)
    monkeypatch.setattr(buy_side.NewsSentimentAnalyst, "analyze", invalid)
    monkeypatch.setattr(buy_side, "_ohlcv_summary", lambda df: "fixture")
    result, = buy_side.analyze_batch_buy([dict(
        ts_code="000001.SZ", ohlcv_df=pd.DataFrame({"close": [10]*12}),
        market_env={"regime": "range"})])
    assert result["trader"]["verdict"] == "FAILED"
    assert result["llm_failure"] == "invalid verdict"
