"""LLM 消息历史（2026-12）：回答路径带最近一轮对话，生成路径保持单发。"""

from __future__ import annotations

from types import SimpleNamespace

from devprompt_ai.harness.llm import _messages_payload
from devprompt_ai.service import ForgeService


def test_messages_payload_keeps_single_shot_without_history() -> None:
    assert _messages_payload((), "你好", ()) == "你好"


def test_messages_payload_appends_history_before_current_turn() -> None:
    payload = _messages_payload(
        (("user", "上一问"), ("assistant", "上一答")), "继续", ()
    )

    assert payload == [
        {"role": "user", "content": "上一问"},
        {"role": "assistant", "content": "上一答"},
        {"role": "user", "content": "继续"},
    ]


def test_messages_payload_keeps_image_parts_on_current_turn() -> None:
    payload = _messages_payload(
        (("user", "前一轮"),), "看这张图", ("data:image/png;base64,xx",)
    )

    assert isinstance(payload, list)
    assert payload[0] == {"role": "user", "content": "前一轮"}
    assert payload[-1]["role"] == "user"
    assert isinstance(payload[-1]["content"], list)


def test_history_messages_uses_previous_turn() -> None:
    session = SimpleNamespace(
        data={
            "turn_memory": {
                "sentence": "把按钮改圆角",
                "variants": [{"title": "圆角按钮", "body": "正文"}],
            }
        }
    )

    messages = ForgeService._history_messages(None, session)  # type: ignore[arg-type]

    assert messages[0] == ("user", "把按钮改圆角")
    assert messages[1][0] == "assistant"
    assert "圆角按钮" in messages[1][1]
