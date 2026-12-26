"""飞书网关 + 发送抽象（`v2.touch.gateway` / `v2.touch.feishu_api`）—— 纯单测，零网络。

判据对应 TASK-021 §2.3 的 12 条 + **TASK-023 §2.4 的 6 条**（引导期「认领即用」）。
所有对外动作都靠**注入的假函数**（假 api / 假 runner / 假 resolver / 假 transport），
**绝不连真飞书**。
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

from v2.touch import config as touch_config, events, feishu_api, gateway


# ────────────────────────── 测试替身 ──────────────────────────


class FakeApi:
    """记录所有发送动作的假 api（**不碰网络**）。"""

    def __init__(self) -> None:
        self.texts: list[tuple[str, str]] = []
        self.cards: list[tuple[str, dict]] = []
        self.fail_text = False
        self.fail_card = False

    def send_text(self, chat_id: str, text: str) -> str:
        if self.fail_text:
            raise RuntimeError("飞书发不出去了")
        self.texts.append((chat_id, text))
        return "om-text"

    def send_card(self, chat_id: str, card: dict) -> str:
        if self.fail_card:
            raise RuntimeError("飞书发不出去了")
        self.cards.append((chat_id, card))
        return "om-card"


class FakeRunner:
    """假 runner：记录调用，可选抛异常。"""

    def __init__(self, *, boom: Exception | None = None, result: dict | None = None) -> None:
        self.calls: list[tuple[dict, str]] = []
        self._boom = boom
        self._result = result

    def __call__(self, dispatch: dict, event_id: str) -> dict:
        self.calls.append((dispatch, event_id))
        if self._boom is not None:
            raise self._boom
        return dict(self._result or {"run_id": "run-1", "dispatch_id": "d-1"})


class FakeResolver:
    """假 resolver：记录调用，可选抛异常。"""

    def __init__(self, *, boom: Exception | None = None, result: dict | None = None) -> None:
        self.calls: list[tuple[int, str, bool]] = []
        self._boom = boom
        self._result = result

    def __call__(self, card_id: int, item_id: str, approved: bool) -> dict:
        self.calls.append((card_id, item_id, approved))
        if self._boom is not None:
            raise self._boom
        return dict(self._result or {"ok": True})


def _make_gateway(tmp_path: Path, *, runner=None, resolver=None, api=None, owners=("ou_boss",), task_recorder=None):
    """造一个网关（去重表落在 tmp_path 里）。"""
    api = api if api is not None else FakeApi()
    runner = runner if runner is not None else FakeRunner()
    resolver = resolver if resolver is not None else FakeResolver()
    config = gateway.GatewayConfig(
        owner_open_ids=frozenset(owners),
        dedupe_path=tmp_path / "feishu-events.jsonl",
    )
    gw = gateway.Gateway(api, runner=runner, resolver=resolver, config=config, task_recorder=task_recorder)
    return gw, api, runner, resolver


def _msg(
    *,
    event_id: str = "evt-1",
    message_id: str = "om-1",
    chat_id: str = "oc-1",
    open_id: str = "ou_boss",
    text: str = "帮我把上周销售数据整理成一页",
) -> events.InboundMessage:
    """造一条已解析的入站消息。"""
    return events.InboundMessage(
        event_id=event_id,
        message_id=message_id,
        chat_id=chat_id,
        open_id=open_id,
        text=text,
        is_p2p=True,
    )


def _click(
    *,
    event_id: str = "evt-click-1",
    open_id: str = "ou_boss",
    card_id: int = 3,
    item_id: str = "item-9",
    choice: str = "继续",
) -> events.ApprovalClick:
    """造一次卡片点击。"""
    return events.ApprovalClick(
        event_id=event_id,
        open_id=open_id,
        card_id=card_id,
        item_id=item_id,
        choice=choice,
        approved=choice == "继续",
    )


# ══════════════ T11b-3：引导期「认领即用」（TASK-023 §2.4）══════════════

#: 引导会话 id（测试里固定）。
BOOT_CHAT = "oc_bootstrap"
#: 老板的 open_id（测试里固定）。
BOSS_OPEN_ID = "ou_boss_real"


def _make_bootstrap_gateway(
    tmp_path: Path,
    *,
    owners: tuple[str, ...] = (),
    bootstrap_chat: str | None = BOOT_CHAT,
):
    """造一个**引导期**网关（owner 名单可空；引导会话文件写在 tmp_path 里）。

    * `owners=()` ⇒ 引导期开着（owner 空）；
    * `bootstrap_chat=None` ⇒ **不写**引导会话文件 ⇒ 引导期没开会话。
    """
    if bootstrap_chat is not None:
        (tmp_path / touch_config.BOOTSTRAP_CHAT_FILENAME).write_text(
            f"{bootstrap_chat}\n", encoding="utf-8"
        )
    api = FakeApi()
    runner = FakeRunner()
    resolver = FakeResolver()
    config = gateway.GatewayConfig(
        owner_open_ids=frozenset(owners),
        dedupe_path=tmp_path / "feishu-events.jsonl",
    )
    gw = gateway.Gateway(api, runner=runner, resolver=resolver, config=config)
    return gw, api, runner, resolver


def _first_sender_payload(tmp_path: Path) -> dict:
    """读首个发送者记录文件（测试用）。"""
    return json.loads(
        (tmp_path / touch_config.FIRST_SENDER_FILENAME).read_text(encoding="utf-8")
    )


# ── 判据 1：owner 空 + bootstrap chat ⇒ 接受 + 派单 + 记 first-sender ──


def test_bootstrap_message_is_accepted_and_records_first_sender(tmp_path):
    """判据 1：owner 空 + 引导会话 ⇒ 消息被接受、runner 调 1 次、first-sender 写入。

    （这是 T11b-3 的**核心** —— 老板第一条消息不该被「无权限」挡住。）
    """
    gw, api, runner, _ = _make_bootstrap_gateway(tmp_path)

    result = gw.handle_message(
        _msg(chat_id=BOOT_CHAT, open_id=BOSS_OPEN_ID, event_id="evt-b1", message_id="om-b1")
    )

    assert result is not None
    assert result["status"] == "dispatched"
    assert result["bootstrap_claimed"] is True
    assert len(runner.calls) == 1
    # first-sender 写进去了
    payload = _first_sender_payload(tmp_path)
    assert payload["open_id"] == BOSS_OPEN_ID
    assert payload["chat_id"] == BOOT_CHAT
    # 「已认领」提示发了一次
    assert len(api.texts) == 1
    assert "已认领" in api.texts[0][1]
    # 派活确认卡也发了
    assert len(api.cards) == 1


# ── 判据 2：owner 空 + 非 bootstrap chat ⇒ 仍「无权限」、runner 0 次 ──


def test_non_bootstrap_chat_is_still_rejected(tmp_path):
    """判据 2：owner 空 + **非**引导会话 ⇒ 仍「无权限」、runner 0 次。"""
    gw, api, runner, _ = _make_bootstrap_gateway(tmp_path)

    result = gw.handle_message(
        _msg(chat_id="oc_someone_else", open_id=BOSS_OPEN_ID, event_id="evt-b2", message_id="om-b2")
    )

    assert result is not None
    assert result["status"] == "rejected"
    assert result["reason"] == "not_owner"
    assert len(runner.calls) == 0
    assert api.cards == []
    assert len(api.texts) == 1
    assert "无权限" in api.texts[0][1]
    # **没被认领**（不该留下记录）
    assert not (tmp_path / touch_config.FIRST_SENDER_FILENAME).exists()


# ── 判据 3：第二条 bootstrap 消息 ⇒ 不重写、不再提示、仍正常派单 ──


def test_second_bootstrap_message_does_not_repeat_claim_notice(tmp_path):
    """判据 3：第二条 bootstrap 消息 ⇒ 不重复写 first-sender、不再发「已认领」、仍派单。

    （「每条都发」会刷屏 ⇒ 只发一次。）
    """
    gw, api, runner, _ = _make_bootstrap_gateway(tmp_path)

    first = gw.handle_message(
        _msg(chat_id=BOOT_CHAT, open_id=BOSS_OPEN_ID, event_id="evt-b3a", message_id="om-b3a")
    )
    assert first["status"] == "dispatched"
    payload_after_first = _first_sender_payload(tmp_path)

    second = gw.handle_message(
        _msg(chat_id=BOOT_CHAT, open_id=BOSS_OPEN_ID, event_id="evt-b3b", message_id="om-b3b")
    )

    assert second["status"] == "dispatched"
    assert second["bootstrap_claimed"] is True
    # **不重复写** first-sender（内容一模一样）
    assert _first_sender_payload(tmp_path) == payload_after_first
    # **不再**发「已认领」（只发一次）
    assert len(api.texts) == 1
    assert "已认领" in api.texts[0][1]
    # 仍正常派单（两条消息 ⇒ 两个 run）
    assert len(runner.calls) == 2
    assert len(api.cards) == 2


# ── 判据 4：owner 非空 + bootstrap chat + 不含该 sender ⇒ 拒绝（锁死生效）──


def test_locked_allowlist_blocks_bootstrap_chat(tmp_path):
    """判据 4：owner 非空（已锁死）+ 引导会话 + sender 不在名单 ⇒ **拒绝**。

    （`scripts/feishu_allow.py --confirm` 之后，引导通道自动关闭。）
    """
    gw, api, runner, _ = _make_bootstrap_gateway(tmp_path, owners=("ou_someone_else",))

    result = gw.handle_message(
        _msg(chat_id=BOOT_CHAT, open_id=BOSS_OPEN_ID, event_id="evt-b4", message_id="om-b4")
    )

    assert result is not None
    assert result["status"] == "rejected"
    assert len(runner.calls) == 0
    assert api.cards == []
    assert len(api.texts) == 1
    assert "无权限" in api.texts[0][1]


# ── 判据 5：卡片点击 ──


def test_card_action_in_bootstrap_calls_resolver(tmp_path):
    """判据 5（引导期）：owner 空 + 引导会话 ⇒ 点击**被接受**（resolver 被调）。"""
    gw, _api, _runner, resolver = _make_bootstrap_gateway(tmp_path)

    toast = gw.handle_card_action(_click(open_id=BOSS_OPEN_ID))

    assert toast["type"] == "success"
    assert len(resolver.calls) == 1
    # 顺带记了 first-sender
    assert _first_sender_payload(tmp_path)["open_id"] == BOSS_OPEN_ID


def test_card_action_without_bootstrap_chat_is_toast_error(tmp_path):
    """判据 5（非引导期）：没有引导会话 ⇒ 点击 ⇒ toast error、resolver 不被调。"""
    gw, _api, _runner, resolver = _make_bootstrap_gateway(tmp_path, bootstrap_chat=None)

    toast = gw.handle_card_action(_click(open_id=BOSS_OPEN_ID))

    assert toast["type"] == "error"
    assert "无权限" in toast["content"]
    assert resolver.calls == []


def test_card_action_locked_allowlist_is_toast_error(tmp_path):
    """判据 5（续）：owner 非空（已锁死）⇒ 点击 ⇒ toast error、resolver 不被调。"""
    gw, _api, _runner, resolver = _make_bootstrap_gateway(tmp_path, owners=("ou_other",))

    toast = gw.handle_card_action(_click(open_id=BOSS_OPEN_ID))

    assert toast["type"] == "error"
    assert resolver.calls == []


# ── 判据 6：`record_first_sender` 遇到**不同** open_id ⇒ 追加 others，不覆盖 ──


def test_record_first_sender_appends_other_open_id_without_overwriting(tmp_path):
    """判据 6：另一个 open_id ⇒ 追加到 `others[]`，**原主人不被覆盖**（并打警告）。"""
    cfg = touch_config.FeishuConfig(
        app_id="cli_fake",
        app_secret="fake",
        data_dir=tmp_path,
    )

    first = cfg.record_first_sender(BOSS_OPEN_ID, chat_id=BOOT_CHAT, at="2026-11-06T10:00:00")
    assert first.is_new is True

    second = cfg.record_first_sender("ou_stranger", chat_id=BOOT_CHAT, at="2026-11-06T10:05:00")

    assert second.is_owner is False
    assert second.added_other is True
    payload = _first_sender_payload(tmp_path)
    # **原主人一个字节都没动**
    assert payload["open_id"] == BOSS_OPEN_ID
    assert payload["chat_id"] == BOOT_CHAT
    # 陌生人在 `others[]` 里
    assert payload["others"] == ["ou_stranger"]


def test_record_first_sender_is_idempotent_for_same_open_id(tmp_path):
    """判据 6（续）：同一个 open_id ⇒ 幂等（不重写、不进 others）。"""
    cfg = touch_config.FeishuConfig(
        app_id="cli_fake",
        app_secret="fake",
        data_dir=tmp_path,
    )

    cfg.record_first_sender(BOSS_OPEN_ID, chat_id=BOOT_CHAT, at="2026-11-06T10:00:00")
    again = cfg.record_first_sender(BOSS_OPEN_ID, chat_id=BOOT_CHAT, at="2026-11-06T10:09:00")

    assert again.is_owner is True
    assert again.added_other is False
    payload = _first_sender_payload(tmp_path)
    assert payload["open_id"] == BOSS_OPEN_ID
    assert "others" not in payload
    assert payload["at"] == "2026-11-06T10:00:00"  # 没被后来的调用顶掉


# ── 补充：认领提示只发一次（跨进程 ⇒ 靠 `notice_sent_at` 标记）──


def test_claim_notice_is_sent_only_once_even_when_file_already_exists(tmp_path):
    """补充：记录文件**已经存在**（入站闸先记过）⇒ 首次进网关**仍要**发一次提示。

    （不能用「文件是不是刚建」判断首次 —— 入站闸已经先记过了。）
    """
    # 先模拟入站闸：文件已经存在
    (tmp_path / touch_config.FIRST_SENDER_FILENAME).write_text(
        json.dumps(
            {"open_id": BOSS_OPEN_ID, "chat_id": BOOT_CHAT, "at": "2026-11-06T10:00:00"},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    gw, api, _runner, _ = _make_bootstrap_gateway(tmp_path)
    gw.handle_message(
        _msg(chat_id=BOOT_CHAT, open_id=BOSS_OPEN_ID, event_id="evt-b7", message_id="om-b7")
    )

    assert len(api.texts) == 1
    assert "已认领" in api.texts[0][1]


def test_owner_in_allowlist_gets_no_claim_notice(tmp_path):
    """补充：owner 名单内的人发消息 ⇒ **不发**「已认领」（引导期不适用）。"""
    gw, api, runner, _ = _make_bootstrap_gateway(tmp_path, owners=(BOSS_OPEN_ID,))

    result = gw.handle_message(
        _msg(chat_id=BOOT_CHAT, open_id=BOSS_OPEN_ID, event_id="evt-b8", message_id="om-b8")
    )

    assert result["status"] == "dispatched"
    assert result["bootstrap_claimed"] is False
    assert api.texts == []
    assert len(runner.calls) == 1


def test_gateway_bootstrap_dedupe_still_applies(tmp_path):
    """补充：引导期也**照样去重**（同一 event_id 两次 ⇒ 只派一次单）。"""
    gw, _api, runner, _ = _make_bootstrap_gateway(tmp_path)

    first = gw.handle_message(
        _msg(chat_id=BOOT_CHAT, open_id=BOSS_OPEN_ID, event_id="evt-b9", message_id="om-b9")
    )
    second = gw.handle_message(
        _msg(chat_id=BOOT_CHAT, open_id=BOSS_OPEN_ID, event_id="evt-b9", message_id="om-b9")
    )

    assert first["status"] == "dispatched"
    assert second["status"] == "duplicate"
    assert len(runner.calls) == 1


def test_bootstrap_claim_survives_write_failure(tmp_path):
    """补充：写盘炸了 ⇒ **照样派单**（认领失败不许拖垮业务）。"""
    gw, api, runner, _ = _make_bootstrap_gateway(tmp_path)
    # 把记录文件所在目录换成**只读** ⇒ 写盘失败
    (tmp_path / touch_config.FIRST_SENDER_FILENAME).write_text("{}", encoding="utf-8")

    def _boom(*_args, **_kwargs):
        raise OSError("磁盘满了")

    original = touch_config.record_first_sender
    try:
        touch_config.record_first_sender = _boom  # type: ignore[assignment]
        result = gw.handle_message(
            _msg(chat_id=BOOT_CHAT, open_id=BOSS_OPEN_ID, event_id="evt-ba", message_id="om-ba")
        )
    finally:
        touch_config.record_first_sender = original  # type: ignore[assignment]

    assert result is not None
    assert result["status"] == "dispatched"
    assert len(runner.calls) == 1


# ── 补充：卡片点击**不许**白吃「已认领」提示标记 ──


def test_card_action_does_not_consume_claim_notice_marker(tmp_path):
    """补充：卡片点击（**没有 chat_id**）⇒ **不许**吃 `notice_sent_at` 标记。

    （否则老板第一条消息就永远看不到「已认领」提示 —— 真机顺序不确定。）
    """
    gw, api, _runner, _resolver = _make_bootstrap_gateway(tmp_path)

    # 先点卡片（引导期放行）
    toast = gw.handle_card_action(_click(open_id=BOSS_OPEN_ID))
    assert toast["type"] == "success"

    payload = _first_sender_payload(tmp_path)
    # 卡片路径**不许**把提示标记吃掉
    assert "notice_sent_at" not in payload
    assert api.texts == []  # 卡片路径发不出提示（没 chat_id）

    # 再发消息 ⇒ **仍然要**收到「已认领」提示
    gw.handle_message(
        _msg(chat_id=BOOT_CHAT, open_id=BOSS_OPEN_ID, event_id="evt-bc", message_id="om-bc")
    )
    assert len(api.texts) == 1
    assert "已认领" in api.texts[0][1]


def test_card_action_first_then_message_keeps_same_sender(tmp_path):
    """补充：卡片点击先到 ⇒ 老板的消息**不该**被当成「别人」。

    （卡片没有 chat_id ⇒ 记录里 chat_id 是空的 ⇒ 消息到来时**补上** chat_id，
    主人不变、不进 `others[]`。）
    """
    gw, _api, _runner, _resolver = _make_bootstrap_gateway(tmp_path)

    gw.handle_card_action(_click(open_id=BOSS_OPEN_ID))
    gw.handle_message(
        _msg(chat_id=BOOT_CHAT, open_id=BOSS_OPEN_ID, event_id="evt-bd", message_id="om-bd")
    )

    payload = _first_sender_payload(tmp_path)
    assert payload["open_id"] == BOSS_OPEN_ID
    assert payload["chat_id"] == BOOT_CHAT
    assert "others" not in payload


# ────────────────────────── 1. 白名单内消息 ⇒ 派单 ──────────────────────────


def test_owner_message_dispatches_and_sends_ack_card(tmp_path):
    """判据 1：白名单内 ⇒ runner 调 1 次 + 发了派活确认卡 + 返回 dispatch 状态。"""
    gw, api, runner, _ = _make_gateway(tmp_path)

    result = gw.handle_message(_msg())

    assert result is not None
    assert result["status"] == "dispatched"
    assert result["run_id"] == "run-1"
    assert len(runner.calls) == 1
    dispatch, event_id = runner.calls[0]
    assert event_id == "evt-1"
    assert dispatch["type"] == "dispatch"
    assert dispatch["dedup_key"] == "feishu:evt-1"
    # 发了**卡**（不是文本）
    assert len(api.cards) == 1
    assert api.texts == []
    chat_id, card = api.cards[0]
    assert chat_id == "oc-1"
    assert card["header"]["title"]["content"].startswith("已接单")
    assert result["ack_sent"] is True


# ────────────────────────── 2. 白名单外 ⇒ 拒绝 ──────────────────────────


def test_non_owner_message_rejected_without_dispatch(tmp_path):
    """判据 2：白名单外 ⇒ 不发卡、runner 0 次、发「无权限」文本。"""
    gw, api, runner, _ = _make_gateway(tmp_path)

    result = gw.handle_message(_msg(open_id="ou_stranger"))

    assert result is not None
    assert result["status"] == "rejected"
    assert len(runner.calls) == 0
    assert api.cards == []
    assert len(api.texts) == 1
    assert "无权限" in api.texts[0][1]


# ────────────────────────── 3. 同一 event_id 两次 ⇒ duplicate ──────────────────────────


def test_same_event_id_twice_is_duplicate(tmp_path):
    """判据 3：同一 event_id 两次 ⇒ 第二次 duplicate、runner 仍 1 次。"""
    gw, _api, runner, _ = _make_gateway(tmp_path)

    first = gw.handle_message(_msg())
    second = gw.handle_message(_msg())

    assert first["status"] == "dispatched"
    assert second["status"] == "duplicate"
    assert len(runner.calls) == 1


# ────────────────────────── 4. 双键去重（message_id 也算数）──────────────────────────


def test_same_message_id_different_event_id_is_duplicate(tmp_path):
    """判据 4：event_id 不同但 message_id 相同 ⇒ 仍 duplicate（双键去重）。"""
    gw, _api, runner, _ = _make_gateway(tmp_path)

    gw.handle_message(_msg(event_id="evt-1", message_id="om-same"))
    second = gw.handle_message(_msg(event_id="evt-2", message_id="om-same"))

    assert second["status"] == "duplicate"
    assert len(runner.calls) == 1


# ────────────────────────── 5. runner 抛异常 ⇒ 不崩 ──────────────────────────


def test_runner_exception_sends_failure_text_and_does_not_raise(tmp_path):
    """判据 5：runner 抛异常 ⇒ 发失败文本、不抛、记录继续可用。"""
    runner = FakeRunner(boom=ValueError("治理闸门关着"))
    gw, api, _runner, _ = _make_gateway(tmp_path, runner=runner)

    result = gw.handle_message(_msg())

    assert result is not None
    assert result["status"] == "failed"
    assert "治理闸门关着" in result["error"]
    assert len(api.texts) == 1
    assert "失败" in api.texts[0][1]
    assert "（已记录）" in api.texts[0][1]
    assert api.cards == []
    # 记录仍可用：去重表已落账 ⇒ 重投不会再派一次单
    again = gw.handle_message(_msg())
    assert again["status"] == "duplicate"


# ────────────────────────── 6/7. 卡片点击：继续 / 取消 ──────────────────────────


def test_card_action_continue_calls_resolver_true(tmp_path):
    """判据 6：白名单内点「继续」⇒ resolver(card_id,item_id,True) + toast success 含「继续」。"""
    gw, _api, _runner, resolver = _make_gateway(tmp_path)

    toast = gw.handle_card_action(_click(choice="继续"))

    assert isinstance(toast, dict)
    assert toast["type"] == "success"
    assert "继续" in toast["content"]
    assert resolver.calls == [(3, "item-9", True)]


def test_card_action_cancel_calls_resolver_false(tmp_path):
    """判据 7：点「取消」⇒ resolver(..., False)。"""
    gw, _api, _runner, resolver = _make_gateway(tmp_path)

    toast = gw.handle_card_action(_click(choice="取消"))

    assert toast["type"] == "success"
    assert "取消" in toast["content"]
    assert resolver.calls == [(3, "item-9", False)]


# ────────────────────────── 8. 点击者不在白名单 ──────────────────────────


def test_card_action_non_owner_toast_error_no_resolver(tmp_path):
    """判据 8：点击者不在白名单 ⇒ resolver 未被调、toast error「无权限」。"""
    gw, _api, _runner, resolver = _make_gateway(tmp_path)

    toast = gw.handle_card_action(_click(open_id="ou_stranger"))

    assert toast["type"] == "error"
    assert "无权限" in toast["content"]
    assert resolver.calls == []


# ────────────────────────── 9. 回归：必须返回非 None dict ──────────────────────────


def test_card_action_always_returns_non_none_dict(tmp_path):
    """判据 9：`handle_card_action` 返回**非 None dict**（真机按钮转圈根因）。

    白名单内、白名单外、resolver 抛异常 —— 三种情形都必须返回 dict。
    """
    gw, _api, _runner, _ = _make_gateway(tmp_path)

    ok_toast = gw.handle_card_action(_click())
    denied_toast = gw.handle_card_action(_click(open_id="ou_stranger"))
    boom_gw, _api2, _runner2, _ = _make_gateway(
        tmp_path, resolver=FakeResolver(boom=RuntimeError("M1 连不上"))
    )
    boom_toast = boom_gw.handle_card_action(_click())

    for toast in (ok_toast, denied_toast, boom_toast):
        assert toast is not None
        assert isinstance(toast, dict)
        assert toast.get("type") in ("success", "error")
        assert isinstance(toast.get("content"), str) and toast["content"]


# ────────────────────────── 10. feishu_api：token 复用 ──────────────────────────


def test_feishu_api_token_is_reused_and_content_is_json_string():
    """判据 10：token 复用（transport 只回一次 token，第二次仍正常）+ content 是 JSON 字符串。"""
    calls: list[tuple[str, dict, str | None]] = []

    def transport(url: str, body: dict, token: str | None) -> dict:
        calls.append((url, body, token))
        if url == feishu_api.TOKEN_URL:
            return {"code": 0, "msg": "ok", "tenant_access_token": "t-abc", "expire": 7200}
        return {"code": 0, "msg": "ok", "data": {"message_id": "om-new"}}

    api = feishu_api.FeishuApi("cli_x", "secret-y", transport=transport)

    first = api.send_text("oc-1", "在吗")
    second = api.send_text("oc-1", "还在吗")

    assert first == "om-new"
    assert second == "om-new"
    # token 只取了一次（复用 ⇒ 第二次不再打 token 接口）
    token_calls = [c for c in calls if c[0] == feishu_api.TOKEN_URL]
    assert len(token_calls) == 1
    # 两次发送都带上了同一个 token
    send_calls = [c for c in calls if c[0] == feishu_api.MESSAGE_URL]
    assert len(send_calls) == 2
    assert all(c[2] == "t-abc" for c in send_calls)
    # content 是 **JSON 字符串**
    content = send_calls[0][1]["content"]
    assert isinstance(content, str)
    assert json.loads(content) == {"text": "在吗"}


def test_feishu_api_send_card_content_is_json_string():
    """补充：发卡片时 content 也是 JSON 字符串（飞书要求）。"""
    calls: list[tuple[str, dict, str | None]] = []

    def transport(url: str, body: dict, token: str | None) -> dict:
        calls.append((url, body, token))
        if url == feishu_api.TOKEN_URL:
            return {"code": 0, "tenant_access_token": "t-abc", "expire": 7200}
        return {"code": 0, "data": {"message_id": "om-card"}}

    api = feishu_api.FeishuApi("cli_x", "secret-y", transport=transport)
    card = {"config": {}, "header": {"title": {"content": "hi"}}, "elements": []}
    assert api.send_card("oc-1", card) == "om-card"

    body = [c for c in calls if c[0] == feishu_api.MESSAGE_URL][0][1]
    assert body["msg_type"] == "interactive"
    assert isinstance(body["content"], str)
    assert json.loads(body["content"]) == card


# ────────────────────────── 11. code != 0 ⇒ FeishuApiError ──────────────────────────


def test_feishu_api_nonzero_code_raises_with_code():
    """判据 11：`code != 0` ⇒ `FeishuApiError`，消息含 code。"""
    def transport(url: str, body: dict, token: str | None) -> dict:
        if url == feishu_api.TOKEN_URL:
            return {"code": 0, "tenant_access_token": "t-abc", "expire": 7200}
        return {"code": 99991663, "msg": "app not in tenant"}

    api = feishu_api.FeishuApi("cli_x", "secret-y", transport=transport)

    with pytest.raises(feishu_api.FeishuApiError) as excinfo:
        api.send_text("oc-1", "在吗")

    assert excinfo.value.code == 99991663
    assert "99991663" in str(excinfo.value)
    assert "app not in tenant" in str(excinfo.value)


def test_feishu_api_token_error_raises():
    """补充：取 token 失败（code != 0）也抛 `FeishuApiError`。"""
    def transport(url: str, body: dict, token: str | None) -> dict:
        return {"code": 10003, "msg": "app_id invalid"}

    api = feishu_api.FeishuApi("cli_x", "secret-y", transport=transport)

    with pytest.raises(feishu_api.FeishuApiError) as excinfo:
        api.send_text("oc-1", "在吗")
    assert excinfo.value.code == 10003


def test_feishu_api_missing_code_or_message_id_fails():
    """缺 code / 空 message_id 都不能当发送成功。"""

    def missing_code(url: str, body: dict, token: str | None) -> dict:
        if url == feishu_api.TOKEN_URL:
            return {"code": 0, "tenant_access_token": "t-abc", "expire": 7200}
        return {"msg": "no code"}  # 缺 code

    api = feishu_api.FeishuApi("cli_x", "secret-y", transport=missing_code)
    with pytest.raises(feishu_api.FeishuApiError):
        api.send_text("oc-1", "在吗")

    def empty_id(url: str, body: dict, token: str | None) -> dict:
        if url == feishu_api.TOKEN_URL:
            return {"code": 0, "tenant_access_token": "t-abc", "expire": 7200}
        return {"code": 0, "msg": "ok", "data": {"message_id": ""}}

    api2 = feishu_api.FeishuApi("cli_x", "secret-y", transport=empty_id)
    with pytest.raises(feishu_api.FeishuApiError, match="message_id"):
        api2.send_text("oc-1", "在吗")


def test_feishu_api_does_not_leak_secret_in_repr():
    """补充：repr 里**没有** app_secret / token（凭据绝不外泄）。"""
    api = feishu_api.FeishuApi("cli_x", "super-secret-value")
    text = repr(api)
    assert "super-secret-value" not in text
    assert "cli_x" in text


# ────────────────────────── 12. 去重表坏行 ⇒ 不崩 ──────────────────────────


def test_seen_keys_read_failure_is_not_cached(tmp_path, monkeypatch):
    """去重表读失败 ⇒ 本轮空集，但下一次必须重读，不能把空集缓存下来。"""
    gw, _api, _runner, _resolver = _make_gateway(tmp_path)
    calls = {"n": 0}

    def flaky(path, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise gateway.rotation.FactLogUnavailable("disk error")
        return [{"key": "event:old"}]

    monkeypatch.setattr(gateway.rotation, "read_jsonl_with_backups", flaky)
    assert gw._seen_keys() == set()
    assert gw._seen_keys() == {"event:old"}
    assert calls["n"] == 2


def test_dedupe_read_failure_fails_closed_then_dead_letters(tmp_path, monkeypatch):
    """去重账读不出来 ⇒ 不派单；重试到上限 ⇒ 死信，不无限重放。"""
    gw, api, runner, _resolver = _make_gateway(tmp_path)
    monkeypatch.setattr(
        gateway.rotation,
        "read_jsonl_with_backups",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            gateway.rotation.FactLogUnavailable("disk error")
        ),
    )
    msg = _msg(event_id="evt-dedupe-down", message_id="om-dedupe-down")
    statuses = [gw.handle_message(msg)["status"] for _ in range(gateway.inbox_mod.DEFAULT_MAX_ATTEMPTS)]
    assert statuses[:-1] == ["deferred"] * (gateway.inbox_mod.DEFAULT_MAX_ATTEMPTS - 1)
    assert statuses[-1] == "dead_letter"
    assert runner.calls == [], "去重账坏时绝不能派单"
    assert gw._inbox.pending(min_age_s=0) == []
    assert "未执行" in " ".join(text for _, text in api.texts)


def test_broken_dedupe_line_is_skipped_and_known_key_still_deduped(tmp_path):
    """判据 12：去重文件有非法 JSON 行 ⇒ 不崩（跳过该行）仍能判重已有键。"""
    dedupe = tmp_path / "feishu-events.jsonl"
    dedupe.write_text(
        "\n".join(
            [
                "{not json",  # 坏行
                json.dumps({"key": "event:evt-known"}),  # 好行
                "[1, 2, 3]",  # 合法 JSON 但不是对象 ⇒ 也跳过
                "",
            ]
        ),
        encoding="utf-8",
    )
    gw, _api, runner, _ = _make_gateway(tmp_path)

    # 已知键 ⇒ duplicate
    dup = gw.handle_message(_msg(event_id="evt-known", message_id="om-other"))
    assert dup["status"] == "duplicate"
    assert len(runner.calls) == 0

    # 全新键 ⇒ 正常派单（坏行没把网关搞崩）
    fresh = gw.handle_message(_msg(event_id="evt-fresh", message_id="om-fresh"))
    assert fresh["status"] == "dispatched"
    assert len(runner.calls) == 1


# ────────────────────────── 补充：去重表持久化与其它细节 ──────────────────────────


def test_dedupe_file_written_with_both_keys_and_fsync(tmp_path):
    """补充：去重表按「追加」写，每条消息两行（event_id + message_id）。"""
    gw, _api, _runner, _ = _make_gateway(tmp_path)
    gw.handle_message(_msg(event_id="evt-9", message_id="om-9"))

    lines = (tmp_path / "feishu-events.jsonl").read_text(encoding="utf-8").strip().splitlines()
    keys = [json.loads(line)["key"] for line in lines]
    assert keys == ["event:evt-9", "message:om-9"]


def test_send_failure_does_not_break_business(tmp_path):
    """补充：飞书发不出去（API 抛异常）⇒ 业务照跑，不往上抛。"""
    api = FakeApi()
    api.fail_card = True
    gw, _api, runner, _ = _make_gateway(tmp_path, api=api)

    result = gw.handle_message(_msg())

    assert result["status"] == "dispatched"
    assert result["ack_sent"] is False
    assert len(runner.calls) == 1


def _imported_modules(module) -> set[str]:
    """用 AST 抽出模块**真实 import 的**顶层模块名（不看注释/文档字符串）。"""
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def test_gateway_module_has_no_network_import():
    """补充：`gateway.py` 不 import 任何网络库（判据 3）。"""
    import v2.touch.gateway as gw_mod

    imported = _imported_modules(gw_mod)
    for banned in ("urllib", "http", "socket", "ssl", "lark_oapi", "requests", "httpx"):
        assert banned not in imported, f"gateway.py 不该 import {banned}"


def test_feishu_api_module_does_not_import_lark_oapi():
    """补充：`feishu_api.py` 不 import `lark_oapi`（判据 3）。"""
    import v2.touch.feishu_api as fa_mod

    imported = _imported_modules(fa_mod)
    assert "lark_oapi" not in imported
    # 只许标准库（默认传输用 urllib），不许有第三方 SDK。
    assert imported <= {
        "__future__",
        "json",
        "time",
        "urllib",
        "typing",
        "pathlib",
    }, f"feishu_api.py 出现了预期外的 import：{imported}"


# ══════════════ T11d：接单卡必须「秒回」（ack 前置，TASK-025）══════════════
#
# 真机事故（2026-11-06 11:24）：老板发完消息 **42 秒无任何回复** ——
# 因为**接单卡被 worker 阻塞了**（worker 跑完才发卡）。
#
# 现在：`on_dispatched` 回调在**建 run 成功、跑 worker 之前**触发
# ⇒ 接单卡**秒回**；worker 跑完**只补结果卡**（不重发接单卡）。
#
# 判据对应 TASK-025 §2.4 的 7 条：


class OrderedRunner:
    """**能收 `on_dispatched` 的假 runner** —— 记录调用顺序。

    * `on_dispatched` 在**跑 worker 之前**调（模拟 `v2.chain` 的真实时序）；
    * 回调抛异常 ⇒ **吞掉**（模拟真链 `v2.chain._notify_dispatched` 的行为）
      ⇒ worker **照跑**；
    * 可选抛异常（模拟「派单炸了」）。
    """

    def __init__(
        self,
        *,
        worker_result: dict | None = None,
        boom: Exception | None = None,
    ) -> None:
        self.order: list[str] = []
        self.calls: list[tuple[dict, str]] = []
        self.callback_payloads: list[dict] = []
        self.callback_errors: list[str] = []
        self._worker_result = worker_result
        self._boom = boom

    def __call__(self, dispatch: dict, event_id: str, *, on_dispatched=None) -> dict:
        self.calls.append((dispatch, event_id))
        self.order.append("dispatch")
        if on_dispatched is not None:
            # 真链的时序：拦截那条路传 needs_approval=True
            # （网关据此**不发**接单卡 ⇒ 只发审批卡）。
            needs_approval = bool(
                (self._worker_result or {}).get("needs_approval", False)
            )
            payload = {
                "run_id": "run-t11d-1",
                "created": True,
                "dispatch_id": event_id,
                "event_id": event_id,
                "needs_approval": needs_approval,
            }
            self.callback_payloads.append(payload)
            try:
                on_dispatched(payload)
            except Exception as exc:  # noqa: BLE001 - 真链也是这么吞的
                self.callback_errors.append(type(exc).__name__)
                self.order.append("callback_raised")
            else:
                self.order.append("ack")
        if self._boom is not None:
            raise self._boom
        # worker 跑完了（**在 ack 之后**）
        self.order.append("worker")
        return dict(
            self._worker_result
            or {
                "run_id": "run-t11d-1",
                "created": True,
                "dispatch_id": event_id,
                "needs_approval": False,
                "worker": {
                    "success": True,
                    "reason_kind": "completed",
                    "session_id": "sess-t11d",
                    "text_len": 4,
                    "events": 2,
                    "text": "收到",
                },
            }
        )


class FailFirstCardApi(FakeApi):
    """**第一张卡发不出去**的假 api（其余正常）。

    （模拟「接单卡发失败、结果卡还能发」—— 真机上飞书抖动就是这个形状。）
    """

    def __init__(self) -> None:
        super().__init__()
        self.fail_first = True

    def send_card(self, chat_id: str, card: dict) -> str:
        if self.fail_first:
            self.fail_first = False
            raise RuntimeError("飞书发不出去了")
        return super().send_card(chat_id, card)


def _make_t11d_gateway(tmp_path: Path, *, runner=None, api=None):
    """造一个**支持 `on_dispatched`** 的网关。"""
    api = api if api is not None else FakeApi()
    runner = runner if runner is not None else OrderedRunner()
    config = gateway.GatewayConfig(
        owner_open_ids=frozenset({"ou_boss"}),
        dedupe_path=tmp_path / "feishu-events.jsonl",
    )
    gw = gateway.Gateway(api, runner=runner, resolver=FakeResolver(), config=config)
    return gw, api, runner


# ── 判据 1：`on_dispatched` 在 worker **之前**被调（顺序：ack → worker）──


def test_on_dispatched_fires_before_worker(tmp_path):
    """判据 1：有 worker 时 ⇒ 接单卡（ack）**在 worker 之前**发。

    **这是本单的核心**：接单确认不许等 worker（真机 42 秒无回复）。
    """
    runner = OrderedRunner()
    gw, api, _runner = _make_t11d_gateway(tmp_path, runner=runner)

    result = gw.handle_message(_msg())

    assert result is not None
    # 调用顺序：dispatch → ack → worker
    assert runner.order == ["dispatch", "ack", "worker"]
    # 接单卡**真的发出去了**（第一张卡）
    assert len(api.cards) == 2
    assert api.cards[0][1]["header"]["title"]["content"].startswith("已接单")
    # 结果卡是**第二张**
    assert "成功" in api.cards[1][1]["header"]["title"]["content"]


# ── 判据 2：接单卡内容含 run_id（回调里能拿到）──


def test_ack_card_contains_run_id_from_callback(tmp_path):
    """判据 2：接单卡里带 `run_id`（老板能一眼看到是哪个 run）。"""
    gw, api, runner = _make_t11d_gateway(tmp_path)

    gw.handle_message(_msg())

    # 回调确实拿到了 run_id
    assert runner.callback_payloads[0]["run_id"] == "run-t11d-1"
    ack_card = api.cards[0][1]
    assert "run-t11d-1" in json.dumps(ack_card, ensure_ascii=False)


# ── 判据 3：接单卡发失败 / 回调抛异常 ⇒ worker 仍执行、结果卡仍发 ──


def test_ack_failure_does_not_break_worker_or_result_card(tmp_path):
    """判据 3（网关侧）：接单卡**发不出去** ⇒ **worker 照跑**、**结果卡照发**。

    （发卡失败不许拖垮派单 —— 网关发卡一律走 `_safe_send_card`，失败吞掉。）
    """
    api = FailFirstCardApi()
    gw, _api, runner = _make_t11d_gateway(tmp_path, runner=OrderedRunner(), api=api)

    result = gw.handle_message(_msg())

    assert result is not None
    # worker **仍然跑了**
    assert "worker" in runner.order
    # 接单卡没发出去（发卡失败被吞掉）
    assert result["ack_sent"] is False
    # **结果卡照发**（只发出去一张卡 ⇒ 那张是结果卡）
    assert len(api.cards) == 1
    assert "成功" in api.cards[0][1]["header"]["title"]["content"]
    assert result["status"] == "completed"
    assert result["result_sent"] is True


def test_chain_swallows_callback_exception_and_worker_still_runs(tmp_path):
    """判据 3（链侧）：`on_dispatched` 抛异常 ⇒ **吞掉**、worker **照跑**。

    （真链在 `v2.chain._notify_dispatched` 里吞异常并记 warning
    ⇒ 发卡失败**不许**中断派单。）
    """
    from v2.chain import run_dispatch
    from v2.worker.headless import WorkerResult

    class _StubClient:
        def start_run(self, spec, *, require_approval: bool = False) -> dict:
            return {"run_id": "stub-run-t11d", "created": True}

    def _worker(prompt: str) -> WorkerResult:
        return WorkerResult(
            text="干完了",
            session_id="sess-t11d",
            success=True,
            reason_kind="completed",
            events=2,
        )

    def _boom(payload: dict) -> None:
        raise RuntimeError("飞书发不出去了")

    dispatch = {
        "to": "coding-bot",
        "type": "dispatch",
        "status": "pending",
        "due": "2026-11-06 23:59",
        "summary": "干点活",
        "prompt": "干点活",
        "dedup_key": "feishu:evt-t11d",
    }
    result = run_dispatch(
        dispatch,
        dispatch_id="t11d-1",
        client=_StubClient(),
        fact_log=tmp_path / "chain.jsonl",
        worker=_worker,
        on_dispatched=_boom,
    )

    # 回调炸了**没**让派单挂掉 ⇒ worker 跑完了、结果照样返回
    assert result["worker"]["success"] is True
    assert result["run_id"] == "stub-run-t11d"


# ── 判据 4：无 worker ⇒ 行为与现在一致（一条接单卡）──


def test_no_worker_sends_exactly_one_ack_card(tmp_path):
    """判据 4（回归）：无 worker ⇒ **一条**接单卡（不重复发）。"""
    runner = OrderedRunner(
        worker_result={
            "run_id": "run-t11d-1",
            "created": True,
            "dispatch_id": "evt-1",
            "needs_approval": False,
        }
    )
    gw, api, _runner = _make_t11d_gateway(tmp_path, runner=runner)

    result = gw.handle_message(_msg())

    assert result is not None
    assert result["status"] == "dispatched"
    assert len(api.cards) == 1
    assert api.cards[0][1]["header"]["title"]["content"].startswith("已接单")
    assert result["ack_sent"] is True
    assert result["result_sent"] is False


# ── 判据 5：`needs_approval=True` ⇒ **不发接单卡**、发审批卡（回归）──


def test_needs_approval_sends_no_ack_card(tmp_path):
    """判据 5（回归）：命中拦截 ⇒ **不发接单卡**，只发审批卡。

    （T11c 的行为**一字不变** —— 接单卡前置**不许**破坏它。）
    """
    runner = OrderedRunner(
        worker_result={
            "needs_approval": True,
            "ask": {
                "title": "帮我删掉生产数据库",
                "text": "帮我删掉生产数据库",
                "options": ["继续", "取消"],
            },
            "card_id": 1,
            "run_id": "run-approval-t11d",
            "item_id": "item-t11d",
        }
    )
    gw, api, _runner = _make_t11d_gateway(tmp_path, runner=runner)

    result = gw.handle_message(_msg())

    assert result is not None
    assert result["status"] == "awaiting_approval"
    assert len(api.cards) == 1
    title = api.cards[0][1]["header"]["title"]["content"]
    assert "待审批" in title
    assert "已接单" not in title
    assert result["ack_sent"] is False
    assert result["result_sent"] is False


# ── 判据 6：结果卡在 worker 之后发、且**只发一次** ──


def test_result_card_sent_once_after_worker(tmp_path):
    """判据 6：接单卡 1 张 + 结果卡 1 张 ⇒ **共 2 张**，顺序 ack → 结果。

    （接单卡**不许**在 worker 跑完后**再发一遍**。）
    """
    gw, api, runner = _make_t11d_gateway(tmp_path)

    gw.handle_message(_msg())

    assert len(api.cards) == 2
    assert api.cards[0][1]["header"]["title"]["content"].startswith("已接单")
    assert api.cards[1][1]["header"]["title"]["content"].startswith("完成")
    # 「已接单」**只出现一次**（不许发两张接单卡）
    ack_titles = [
        card["header"]["title"]["content"]
        for _chat_id, card in api.cards
        if card["header"]["title"]["content"].startswith("已接单")
    ]
    assert len(ack_titles) == 1
    assert runner.order == ["dispatch", "ack", "worker"]


# ── 判据 7：`chain.run_dispatch(..., on_dispatched=None)` 默认路径键集不变（回归）──


def test_chain_run_dispatch_default_path_keys_unchanged(tmp_path):
    """判据 7（回归）：`run_dispatch` 不给 `on_dispatched` ⇒ **返回值键集一字不差**。

    （既有断言 `set(result) == {run_id, created, dispatch_id, event_id}` 必须继续成立。）
    """
    from v2.chain import run_dispatch

    class _StubClient:
        def start_run(self, spec, *, require_approval: bool = False) -> dict:
            return {"run_id": "stub-run-t11d", "created": True}

    dispatch = {
        "to": "coding-bot",
        "type": "dispatch",
        "status": "pending",
        "due": "2026-11-06 23:59",
        "summary": "干点活",
        "prompt": "干点活",
        "dedup_key": "feishu:evt-t11d",
    }
    result = run_dispatch(
        dispatch,
        dispatch_id="t11d-1",
        client=_StubClient(),
        fact_log=tmp_path / "chain.jsonl",
    )

    assert set(result) == {"run_id", "created", "dispatch_id", "event_id"}
    assert "worker" not in result


def test_chain_calls_on_dispatched_before_worker_runs(tmp_path):
    """判据 1（链侧 · **真时序**）：`on_dispatched` 在**跑 worker 之前**被调。

    （这是「接单卡秒回」的**根** —— 链必须在 worker 之前就把 run_id 交出去。
    假 runner 只能模拟，本测试用**真链**（`v2.chain.run_dispatch`）钉住时序。）
    """
    from v2.chain import run_dispatch
    from v2.worker.headless import WorkerResult

    class _StubClient:
        def start_run(self, spec, *, require_approval: bool = False) -> dict:
            return {"run_id": "stub-run-order", "created": True}

    order: list[str] = []

    def _worker(prompt: str) -> WorkerResult:
        order.append("worker")
        return WorkerResult(
            text="干完了",
            session_id="sess-order",
            success=True,
            reason_kind="completed",
            events=2,
        )

    def _on_dispatched(payload: dict) -> None:
        order.append("ack")
        # 回调里能拿到 run_id ⇒ 接单卡内容有 run_id
        assert payload["run_id"] == "stub-run-order"
        assert payload["created"] is True
        assert payload["dispatch_id"] == "t11d-order"

    dispatch = {
        "to": "coding-bot",
        "type": "dispatch",
        "status": "pending",
        "due": "2026-11-06 23:59",
        "summary": "干点活",
        "prompt": "干点活",
        "dedup_key": "feishu:evt-t11d-order",
    }
    run_dispatch(
        dispatch,
        dispatch_id="t11d-order",
        client=_StubClient(),
        fact_log=tmp_path / "chain.jsonl",
        worker=_worker,
        on_dispatched=_on_dispatched,
    )

    # **ack 在 worker 之前** ⇒ 接单卡不用等 worker
    assert order == ["ack", "worker"]


# ────────────────── 审查修复（2026-11-08）：审批点击授权 / 失败不记拍板 ──────────────────


def test_card_action_bootstrap_stranger_click_denied(tmp_path):
    """审查修复：引导期**只认已认领的发送者**点审批卡。

    原实现只看 `bootstrap_open` ⇒ 群里任何看见卡片的人都能点「继续」批准一个
    危险动作。修复后：`first-sender` 已记录为 A 时，B 的点击必须被拒，
    且 resolver **不被调用**。
    """
    (tmp_path / "feishu-bootstrap-chat.txt").write_text("oc_boot", encoding="utf-8")
    touch_config.record_first_sender(tmp_path, "ou_first", chat_id="oc_boot", at="2026-11-08T00:00:00")
    config = gateway.GatewayConfig(
        owner_open_ids=frozenset(),
        dedupe_path=tmp_path / "feishu-events.jsonl",
    )
    api = FakeApi()
    resolver = FakeResolver()
    gw = gateway.Gateway(api, runner=FakeRunner(), resolver=resolver, config=config)

    toast = gw.handle_card_action(_click(open_id="ou_stranger"))

    assert toast["type"] == "error"
    assert "不属于你" in toast["content"]
    assert resolver.calls == [], "越权点击不许触达 resolver"


def test_card_action_bootstrap_claimed_owner_can_click(tmp_path):
    """引导期：已认领的发送者**可以**点（不许把正常路径也堵死）。"""
    (tmp_path / "feishu-bootstrap-chat.txt").write_text("oc_boot", encoding="utf-8")
    touch_config.record_first_sender(tmp_path, "ou_first", chat_id="oc_boot", at="2026-11-08T00:00:00")
    config = gateway.GatewayConfig(
        owner_open_ids=frozenset(),
        dedupe_path=tmp_path / "feishu-events.jsonl",
    )
    resolver = FakeResolver()
    gw = gateway.Gateway(FakeApi(), runner=FakeRunner(), resolver=resolver, config=config)

    toast = gw.handle_card_action(_click(open_id="ou_first"))

    assert toast["type"] == "success"
    assert resolver.calls == [(3, "item-9", True)]


def test_card_action_resolver_error_does_not_mark_decided(tmp_path, monkeypatch):
    """审查修复：resolver 失败（`{"error":…}`）时**不记「已拍板」**。

    原实现先记拍板再看结果 ⇒ M1 里那张卡仍是 pending，但提醒线程以为已处理
    ⇒ 老板永远不会再收到提醒（审批被静默遗忘）。
    """
    gw, _api, _runner, _resolver = _make_gateway(
        tmp_path, resolver=FakeResolver(result={"error": "M1 连不上"})
    )
    marked: list[dict] = []
    monkeypatch.setattr(gw, "_record_approval_decided", lambda **kw: marked.append(kw))

    toast = gw.handle_card_action(_click())

    assert toast["type"] == "error"
    assert marked == [], "resolver 失败不许标记为已拍板（否则提醒线程闭嘴）"


def test_card_action_resolver_ok_marks_decided(tmp_path, monkeypatch):
    """对照：resolver 成功 ⇒ 记拍板（提醒线程据此停止提醒）。"""
    gw, _api, _runner, _resolver = _make_gateway(tmp_path)
    marked: list[dict] = []
    monkeypatch.setattr(gw, "_record_approval_decided", lambda **kw: marked.append(kw))

    toast = gw.handle_card_action(_click())

    assert toast["type"] == "success"
    assert marked == [{"card_id": 3, "item_id": "item-9", "status": "approved"}]


def test_read_first_sender_open_id_reads_claimed_owner(tmp_path):
    """`read_first_sender_open_id` 只读、不写；没有文件 ⇒ None。"""
    assert touch_config.read_first_sender_open_id(tmp_path) is None
    touch_config.record_first_sender(tmp_path, "ou_claimed", chat_id="oc_1", at="t0")
    assert touch_config.read_first_sender_open_id(tmp_path) == "ou_claimed"


# ══════════════ T17a：去重表内存化 + 运行账轮转 ══════════════


def _count_dedupe_reads(monkeypatch) -> list[int]:
    """把 `Path.read_text` 打成计数版（**只数去重表**这个路径）。

    **为什么要数**：内存化的判据就是「**判重时不读盘**」⇒
    必须**证明**第二次以后 `read_text` 没被调用（口头说没用）。
    """
    counter = {"n": 0}
    original = Path.read_text

    def counted(self, *args, **kwargs):
        if self.name == "feishu-events.jsonl":
            counter["n"] += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted)
    return counter


def test_dedupe_second_lookup_does_not_read_disk(tmp_path, monkeypatch) -> None:
    """**判据（内存化）**：第一次判重读一次盘，**第二次起不再读盘**。

    原实现每条消息都 `read_text` 整个去重表 ⇒ O(n) 读盘（越跑越慢）。
    """
    gw, _api, _runner, _resolver = _make_gateway(tmp_path)
    counter = _count_dedupe_reads(monkeypatch)

    gw.handle_message(_msg(event_id="evt-a", message_id="om-a"))
    first = counter["n"]
    assert first == 1, "首次判重应当读一次盘"

    gw.handle_message(_msg(event_id="evt-b", message_id="om-b"))
    gw.handle_message(_msg(event_id="evt-c", message_id="om-c"))

    assert counter["n"] == first, (
        f"内存化后判重不该再读盘（读了 {counter['n'] - first} 次）"
    )


def test_new_key_is_deduped_immediately(tmp_path) -> None:
    """**判据（内存同步）**：新追加的键**立即**能判重（不必重启进程）。"""
    gw, _api, runner, _resolver = _make_gateway(tmp_path)

    first = gw.handle_message(_msg(event_id="evt-x", message_id="om-x"))
    assert first["status"] == "dispatched"
    assert len(runner.calls) == 1

    again = gw.handle_message(_msg(event_id="evt-x", message_id="om-x"))
    assert again["status"] == "duplicate"
    assert len(runner.calls) == 1, "重复消息不许再派单"


def test_dedupe_memory_keeps_working_after_rotation(tmp_path) -> None:
    """**判据（轮转 + 内存）**：轮转后**旧键仍能判重**（本进程内不丢）。

    轮转把旧内容挪进 `.bak` ⇒ 当前文件是空的；
    但内存集合里旧键还在 ⇒ 重复消息照样被拦下。
    """
    config = gateway.GatewayConfig(
        owner_open_ids=frozenset({"ou_boss"}),
        dedupe_path=tmp_path / "feishu-events.jsonl",
    )
    gw = gateway.Gateway(
        FakeApi(),
        runner=FakeRunner(),
        resolver=FakeResolver(),
        config=config,
        dedupe_rotate_max_bytes=200,  # 小阈值 ⇒ 很容易触发轮转
        rotate_keep_days=7,
    )

    gw.handle_message(_msg(event_id="evt-rot", message_id="om-rot"))
    # 再灌一点数据，把文件撑过阈值。
    for i in range(20):
        gw.handle_message(_msg(event_id=f"evt-fill-{i}", message_id=f"om-fill-{i}"))

    backups = list(tmp_path.glob("feishu-events.jsonl.*.bak"))
    assert backups, "文件超阈值 ⇒ 必须产生备份"

    dup = gw.handle_message(_msg(event_id="evt-rot", message_id="om-rot"))
    assert dup["status"] == "duplicate", "轮转后旧键不许丢（内存集合里还有）"


def test_dedupe_file_is_rotated_before_append(tmp_path) -> None:
    """**判据（轮转）**：去重表超限 ⇒ **追加前**就改名存档。"""
    config = gateway.GatewayConfig(
        owner_open_ids=frozenset({"ou_boss"}),
        dedupe_path=tmp_path / "feishu-events.jsonl",
    )
    gw = gateway.Gateway(
        FakeApi(),
        runner=FakeRunner(),
        resolver=FakeResolver(),
        config=config,
        dedupe_rotate_max_bytes=10,
        rotate_keep_days=7,
    )

    # 第一条：文件**还不存在** ⇒ 不会轮转（只是建了个空文件）。
    gw.handle_message(_msg(event_id="evt-1", message_id="om-1"))
    assert list(tmp_path.glob("feishu-events.jsonl.*.bak")) == [], "文件还不存在时不轮转"

    # 第二条：文件已超过 10 字节 ⇒ **追加前**改名存档。
    gw.handle_message(_msg(event_id="evt-2", message_id="om-2"))

    backups = list(tmp_path.glob("feishu-events.jsonl.*.bak"))
    assert len(backups) == 1, "超限必须产生且只产生一个备份"
    assert "event:evt-1" in backups[0].read_text(encoding="utf-8")
    # 当前文件只剩**这一笔**（轮转后的新文件）。
    current = (tmp_path / "feishu-events.jsonl").read_text(encoding="utf-8")
    assert current.count("\n") == 2, "轮转后当前文件只有本次追加的两个键"
    assert "event:evt-2" in current and "event:evt-1" not in current


def test_approval_state_ledger_is_rotated(tmp_path) -> None:
    """**判据（审批账轮转）**：审批状态账超限 ⇒ 追加前改名存档。"""
    config = gateway.GatewayConfig(
        owner_open_ids=frozenset({"ou_boss"}),
        dedupe_path=tmp_path / "feishu-events.jsonl",
    )
    gw = gateway.Gateway(
        FakeApi(),
        runner=FakeRunner(),
        resolver=FakeResolver(),
        config=config,
        approval_rotate_max_bytes=10,
        rotate_keep_days=7,
    )

    gw._record_approval_pending(
        card_id=1, item_id="item-1", run_id="run-1", chat_id="oc-1", title="干活"
    )
    gw._record_approval_pending(
        card_id=2, item_id="item-2", run_id="run-2", chat_id="oc-1", title="干活"
    )

    backups = list(tmp_path.glob("feishu-approvals.jsonl.*.bak"))
    assert backups, "审批账超限必须轮转"
    assert "item-1" in backups[0].read_text(encoding="utf-8")


def test_dedupe_bad_lines_are_skipped_and_still_deduped(tmp_path) -> None:
    """**判据（坏行不崩）**：去重表有坏行 ⇒ 跳过它，仍能判重已有键。"""
    dedupe = tmp_path / "feishu-events.jsonl"
    dedupe.write_text(
        "\n".join(
            [
                "{not json",
                '{"key": "event:evt-known"}',
                "[1, 2, 3]",
                "",
            ]
        ),
        encoding="utf-8",
    )
    gw, _api, runner, _resolver = _make_gateway(tmp_path)

    dup = gw.handle_message(_msg(event_id="evt-known", message_id="om-other"))
    assert dup["status"] == "duplicate"
    assert len(runner.calls) == 0

    fresh = gw.handle_message(_msg(event_id="evt-fresh", message_id="om-fresh"))
    assert fresh["status"] == "dispatched"
    assert len(runner.calls) == 1


def test_dedupe_ten_thousand_keys_lookup_is_in_memory_and_fast(
    tmp_path, monkeypatch
) -> None:
    """**判据（量级）**：1 万条键 ⇒ 加载后判重**不读盘**，总耗时 **< 100ms**。"""
    dedupe = tmp_path / "feishu-events.jsonl"
    dedupe.write_text(
        "\n".join(f'{{"key": "event:e{i}"}}' for i in range(10_000)),
        encoding="utf-8",
    )
    gw, _api, _runner, _resolver = _make_gateway(tmp_path)
    counter = _count_dedupe_reads(monkeypatch)

    started = time.perf_counter()
    seen = gw._seen_keys()
    for i in range(10_000):
        assert f"event:e{i}" in seen
    elapsed = time.perf_counter() - started

    assert len(seen) == 10_000
    assert counter["n"] == 1, f"加载后判重不该再读盘（读了 {counter['n']} 次）"
    assert elapsed < 0.1, f"1 万次判重花了 {elapsed * 1000:.1f}ms —— 超过 100ms"


def test_dedupe_memory_cache_is_populated_once(tmp_path, monkeypatch) -> None:
    """**判据（懒加载）**：内存集合**只在第一次**判重时加载。"""
    gw, _api, _runner, _resolver = _make_gateway(tmp_path)
    counter = _count_dedupe_reads(monkeypatch)

    assert gw._seen is None, "还没判重 ⇒ 不许预先读盘"
    gw._seen_keys()
    assert gw._seen is not None
    assert counter["n"] == 1


def test_reminder_ledger_rotation_is_applied(tmp_path) -> None:
    """**判据（提醒线程也轮转）**：提醒线程写的审批账**同样超限就轮转**。

    审批状态账是**一个文件** —— 网关写 pending/decided，提醒线程写
    reminder/expired ⇒ 只给网关加轮转的话，提醒线程那部分**不受控**。

    **怎么测**：网关用**大阈值**（不轮转）写一条 pending ⇒ 账本被撑大；
    提醒线程用**小阈值** ⇒ 它写 reminder 记录前**自己**轮转。
    """
    api = FakeApi()
    base = 1_000_000.0
    gw = gateway.Gateway(
        api,
        runner=FakeRunner(),
        resolver=FakeResolver(),
        config=gateway.GatewayConfig(
            owner_open_ids=frozenset({"ou_boss"}),
            dedupe_path=tmp_path / "feishu-events.jsonl",
        ),
        now_fn=lambda: base,  # 写入时刻
        approval_rotate_max_bytes=1024 * 1024,  # 网关这边**不轮转**
    )
    gw._record_approval_pending(
        card_id=1, item_id="item-1", run_id="run-1", chat_id="oc-1", title="干活"
    )
    ledger = tmp_path / "feishu-approvals.jsonl"
    assert ledger.stat().st_size > 10, "先把账撑过 10 字节阈值"
    assert list(tmp_path.glob("feishu-approvals.jsonl.*.bak")) == [], "网关不该轮转"

    # 提醒线程：阈值 10 字节 ⇒ 写 reminder 记录前**自己**轮转。
    reminder = gateway.ApprovalReminder(
        api,
        data_dir=tmp_path,
        remind_minutes=1,
        expire_minutes=0,
        now_fn=lambda: base + 120,  # 过了提醒阈值
        state_rotate_max_bytes=10,
        rotate_keep_days=7,
    )

    reminded = reminder.scan_once()

    assert len(reminded) == 1, "该提醒一次"
    backups = list(tmp_path.glob("feishu-approvals.jsonl.*.bak"))
    assert backups, "提醒线程写的账也必须轮转"
    assert "item-1" in backups[0].read_text(encoding="utf-8")
    assert "approval_reminder" in ledger.read_text(encoding="utf-8")


def test_approval_reminder_skips_bad_card_id_and_keeps_scanning(tmp_path: Path) -> None:
    """一条坏 card_id 不能停掉整轮提醒；好记录照常提醒。"""
    api = FakeApi()
    base = 1_000_000.0
    gw = gateway.Gateway(
        api,
        runner=FakeRunner(),
        resolver=FakeResolver(),
        config=gateway.GatewayConfig(
            owner_open_ids=frozenset({"ou_boss"}),
            dedupe_path=tmp_path / "feishu-events.jsonl",
        ),
        now_fn=lambda: base,
    )
    gw._record_approval_pending(
        card_id=1, item_id="item-good", run_id="run-1", chat_id="oc-1", title="好记录"
    )
    ledger = tmp_path / "feishu-approvals.jsonl"
    with ledger.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"kind": "approval_pending", "card_id": "bad", "item_id": "x"}) + "\n")
    reminder = gateway.ApprovalReminder(
        api, data_dir=tmp_path, remind_minutes=1, expire_minutes=0,
        now_fn=lambda: base + 120,
    )
    reminded = reminder.scan_once()
    assert [item["item_id"] for item in reminded] == ["item-good"]


# ══════════════ T17c（TASK-051）：`.bak` 启动加载 + 轮转阈值可配 ══════════════

#: 一个**固定**的墙钟（2026-11-08 12:00:00 **本地时间**）⇒ 读窗口可预测。
BAK_NOW = datetime(2026, 11, 8, 12, 0, 0).timestamp()


def _bak_gateway(tmp_path: Path, **kwargs):
    """造一个**测试用**网关（去重表与审批账都落在 `tmp_path` 里）。"""
    config = gateway.GatewayConfig(
        owner_open_ids=frozenset({"ou_boss"}),
        dedupe_path=tmp_path / "feishu-events.jsonl",
        data_dir=tmp_path,
    )
    kwargs.setdefault("now_fn", lambda: BAK_NOW)
    return gateway.Gateway(
        FakeApi(),
        runner=FakeRunner(),
        resolver=FakeResolver(),
        config=config,
        **kwargs,
    )


def test_old_key_is_deduped_in_a_new_gateway_instance(tmp_path: Path) -> None:
    """**判据 1（核心口子）**：轮转后 **新 `Gateway` 实例** ⇒ 旧键**仍判重命中**。

    **这是 T17c 的存在理由**：去重表轮转后，旧键躺在 `.bak` 里。
    老口径只读当前文件 ⇒ **进程重启后旧键被忘掉** ⇒ 同一事件重投
    **会多派一次单**（去重表存在的唯一理由被架空）。

    **模拟重启**：造**第二个** `Gateway` 实例（它的内存集合是空的
    ⇒ 只能靠**读盘**拿到旧键）。
    """
    gw1 = _bak_gateway(tmp_path, dedupe_max_bytes=200, keep_days=7)
    gw1.handle_message(_msg(event_id="evt-rot", message_id="om-rot"))
    # 再灌一点数据，把去重表撑过阈值 ⇒ 触发轮转。
    for i in range(20):
        gw1.handle_message(_msg(event_id=f"evt-fill-{i}", message_id=f"om-fill-{i}"))

    backups = sorted(tmp_path.glob("feishu-events.jsonl.*.bak"))
    assert backups, "文件超阈值 ⇒ 必须产生备份（否则本用例没测到东西）"
    assert any(
        "event:evt-rot" in backup.read_text(encoding="utf-8") for backup in backups
    ), "旧键必须被挪进 .bak（否则轮转没生效）"

    # ── **新进程**：第二个网关实例（内存里什么都没）──
    gw2 = _bak_gateway(tmp_path, dedupe_max_bytes=200, keep_days=7)
    again = gw2.handle_message(_msg(event_id="evt-rot", message_id="om-rot"))

    assert again["status"] == "duplicate", (
        "重启后旧键必须仍然判重（.bak 里的键也要加载）"
    )
    assert len(gw2._runner.calls) == 0, "判重命中 ⇒ 不许再派单"


def test_backup_and_current_keys_are_both_deduped(tmp_path: Path) -> None:
    """**判据 2**：`.bak` 里的旧键 **+** 当前文件里的新键 ⇒ **都**判重命中。"""
    gw = _bak_gateway(tmp_path, dedupe_max_bytes=10_000_000, keep_days=7)
    gw.handle_message(_msg(event_id="evt-cur", message_id="om-cur"))

    # 手工造一个「轮转过的旧键」在 `.bak` 里。
    backup = tmp_path / "feishu-events.jsonl.2026-11-07.1.bak"
    backup.write_text('{"key": "event:evt-old"}\n', encoding="utf-8")

    gw2 = _bak_gateway(tmp_path, dedupe_max_bytes=10_000_000, keep_days=7)

    old = gw2.handle_message(_msg(event_id="evt-old", message_id="om-old"))
    assert old["status"] == "duplicate", ".bak 里的旧键必须判重命中"
    cur = gw2.handle_message(_msg(event_id="evt-cur", message_id="om-cur"))
    assert cur["status"] == "duplicate", "当前文件里的键也必须判重命中"


def test_backup_outside_keep_days_window_is_not_deduped(tmp_path: Path) -> None:
    """**判据 3（读窗口）**：超出 `keep_days` 的备份 ⇒ **不参与**判重。

    窗口与**清理**窗口同口径 ⇒ 读到的与留下的同口径（不误读已删的东西）。
    """
    backup = tmp_path / "feishu-events.jsonl.2020-01-01.1.bak"
    backup.write_text('{"key": "event:evt-ancient"}\n', encoding="utf-8")

    gw = _bak_gateway(tmp_path, keep_days=7)

    result = gw.handle_message(_msg(event_id="evt-ancient", message_id="om-ancient"))
    assert result["status"] == "dispatched", (
        "超出保留窗口的旧键不该参与判重（它已经被清理了）"
    )


def test_new_rotation_parameter_names_are_effective(tmp_path: Path) -> None:
    """**判据 4（新名）**：`keep_days` / `dedupe_max_bytes` / `approval_max_bytes` 生效。"""
    gw = _bak_gateway(
        tmp_path,
        keep_days=3,
        dedupe_max_bytes=123,
        approval_max_bytes=456,
    )

    assert gw._keep_days == 3
    assert gw._dedupe_max_bytes == 123
    assert gw._approval_max_bytes == 456


def test_legacy_rotation_parameter_names_still_work(tmp_path: Path) -> None:
    """**判据 5（旧名兼容）**：T17a 的参数名 **仍生效**（不许打断既有调用方）。"""
    gw = _bak_gateway(
        tmp_path,
        rotate_keep_days=9,
        dedupe_rotate_max_bytes=111,
        approval_rotate_max_bytes=222,
    )

    assert gw._keep_days == 9
    assert gw._dedupe_max_bytes == 111
    assert gw._approval_max_bytes == 222


def test_default_rotation_parameters_are_unchanged(tmp_path: Path) -> None:
    """**判据 6（缺省不变）**：不传参数 ⇒ 仍是 **7 天 / 8MB / 2MB**。"""
    gw = _bak_gateway(tmp_path)

    assert gw._keep_days == 7
    assert gw._dedupe_max_bytes == 8 * 1024 * 1024
    assert gw._approval_max_bytes == 2 * 1024 * 1024


def test_pending_scan_reads_across_backups(tmp_path: Path) -> None:
    """**判据 7（审批账）**：轮转过的「还在等拍板」的记录 ⇒ **不漏提醒**。

    审批账的记录**没有 `key` 字段** ⇒ 跨备份读取时**一条都不许被合并掉**
    （合并掉 ⇒ 少读一条 ⇒ 漏提醒）。
    """
    ledger = tmp_path / "feishu-approvals.jsonl"
    backup = tmp_path / "feishu-approvals.jsonl.2026-11-07.1.bak"
    backup.write_text(
        '{"kind": "approval_pending", "card_id": 1, "item_id": "item-1", '
        '"chat_id": "oc-1", "title": "干活", "status": "pending", '
        f'"created_epoch": {BAK_NOW}}}\n',
        encoding="utf-8",
    )
    ledger.write_text(
        '{"kind": "approval_pending", "card_id": 2, "item_id": "item-2", '
        '"chat_id": "oc-1", "title": "干活", "status": "pending", '
        f'"created_epoch": {BAK_NOW}}}\n',
        encoding="utf-8",
    )

    api = FakeApi()
    reminder = gateway.ApprovalReminder(
        api,
        data_dir=tmp_path,
        remind_minutes=1,
        expire_minutes=0,
        now_fn=lambda: BAK_NOW + 120,
        rotate_keep_days=7,
    )

    reminded = reminder.scan_once()

    assert len(reminded) == 2, (
        "轮转过的 pending 也要提醒（漏了就等于审批卡永远没人管）"
        f"—— 实际 {len(reminded)} 条"
    )
    assert len(api.cards) == 2


def test_cli_start_help_has_the_three_new_parameters() -> None:
    """**判据 8（CLI）**：`start --help` 含 `--keep-days` / `--dedupe-max-mb`
    / `--approval-max-mb` 三个开关。"""
    repo_root = Path(__file__).resolve().parent.parent.parent
    script = repo_root / "scripts" / "feishu_gateway.py"

    proc = subprocess.run(
        [sys.executable, str(script), "start", "--help"],
        cwd=str(repo_root),
        capture_output=True,
    )

    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")[-600:]
    out = proc.stdout.decode("utf-8", errors="replace")
    for flag in ("--keep-days", "--dedupe-max-mb", "--approval-max-mb"):
        assert flag in out, f"{flag} 必须出现在 start --help 里"


def test_gateway_records_task_created_and_event(tmp_path: Path) -> None:
    """飞书消息 ⇒ 先建任务账，再记一条进度事件（不阻塞主流程）。"""
    calls: list[tuple[str, dict]] = []

    def recorder(action: str, payload: dict) -> str | None:
        calls.append((action, dict(payload)))
        return "task-1" if action == "created" else None

    gw, _api, _runner, _resolver = _make_gateway(tmp_path, task_recorder=recorder)
    result = gw.handle_message(_msg())
    assert result["status"] == "dispatched"
    assert calls and calls[0][0] == "created"
    # 收单即落账时 run 还没建出来；run_id 由后续 assigned 事件补
    assert calls[0][1]["run_id"] == ""
    assert calls[0][1]["source"] == "feishu"
    assert calls[0][1]["prompt_preview"]
    assert [a for a, _ in calls].count("created") == 1
    assert any(action == "event" and payload.get("type") == "assigned" for action, payload in calls)


def test_gateway_recorder_failure_does_not_break_message(tmp_path: Path) -> None:
    """任务账写入失败 ⇒ 只 warning，飞书消息照常派单。"""
    def boom(_action: str, _payload: dict) -> None:
        raise RuntimeError("账本坏了")

    gw, _api, _runner, _resolver = _make_gateway(tmp_path, task_recorder=boom)
    result = gw.handle_message(_msg())
    assert result["status"] == "dispatched"


def test_task_written_before_runner_failure(tmp_path: Path) -> None:
    """网关/worker 在派单前挂掉，任务与原文仍先落在任务账。"""
    calls: list[tuple[str, dict]] = []

    def recorder(action: str, payload: dict) -> str | None:
        calls.append((action, dict(payload)))
        return "task-1" if action == "created" else None

    def boom(*_args, **_kwargs):
        raise RuntimeError("worker 崩了")

    gw, _api, _runner, _resolver = _make_gateway(tmp_path, runner=boom, task_recorder=recorder)
    result = gw.handle_message(_msg())
    assert result["status"] == "failed"
    assert calls and calls[0][0] == "created"
    assert calls[0][1]["event_id"]
    assert calls[0][1]["prompt_preview"]
    assert any(
        action == "event" and payload.get("type") == "failed"
        for action, payload in calls
    )


def test_replay_pending_message(tmp_path: Path) -> None:
    """超时未完成的入站消息会被重放一次；done 后不再重放。"""
    events: list[str] = []

    def runner(dispatch, event_id, **_kwargs):
        events.append(event_id)
        return {"status": "ok", "run_id": "run-replay"}

    gw, _api, _runner, _resolver = _make_gateway(tmp_path, runner=runner)
    gw._inbox.record(_msg(), ts=0.0)
    assert gw.replay_pending(min_age_s=600) == 1
    # 重放的消息有独立去重 id，但派单/runner 仍用原 event_id（M1 才能合并）。
    assert events == ["evt-1"]
    assert gw.replay_pending(min_age_s=600) == 0


def test_replay_after_dedupe_key_was_written_still_dispatches(tmp_path: Path) -> None:
    """回归 P0-1：原消息已落去重键+inbox，重放不能被 message_id 双键吃掉。"""
    msg = _msg()
    calls: list[str] = []

    def runner(dispatch, event_id, **_kwargs):
        calls.append(event_id)
        return {"run_id": "run-replay", "created": True}

    gw, _api, _runner, _resolver = _make_gateway(tmp_path, runner=runner)
    gw._append_keys(gw._message_keys(msg))
    gw._inbox.record(msg, ts=0.0)
    assert gw.replay_pending(min_age_s=0) == 1
    assert calls == [msg.event_id]
    assert gw._inbox.pending(min_age_s=0) == []


def test_long_worker_report_uses_effective_data_dir(tmp_path: Path) -> None:
    """长回报必须用 effective_data_dir 落文件；不能因 config.data_dir=None 崩掉。"""
    text = "长报告" * 400
    runner = FakeRunner(result={
        "run_id": "run-long",
        "worker": {"success": True, "reason_kind": "completed", "text": text},
    })
    gw, _api, _runner, _resolver = _make_gateway(tmp_path, runner=runner)
    result = gw.handle_message(_msg())
    assert result["status"] == "completed"
    report = tmp_path / "docs" / "reports"
    assert report.is_dir()
    assert list(report.glob("feishu-*.md"))


def test_early_task_gets_run_id_on_dispatch(tmp_path: Path) -> None:
    """早建任务必须接住 run_id，run_sync 才不会另建 M1 占位单。"""
    calls: list[tuple[str, dict]] = []

    def recorder(action: str, payload: dict) -> str:
        calls.append((action, dict(payload)))
        return "task-early"

    class CallbackRunner:
        def __call__(self, dispatch, event_id, *, on_dispatched=None):
            if on_dispatched is not None:
                on_dispatched({"run_id": "run-bind", "created": True})
            return {"run_id": "run-bind", "created": True}

    gw, _api, _runner, _resolver = _make_gateway(
        tmp_path, runner=CallbackRunner(), task_recorder=recorder
    )
    result = gw.handle_message(_msg())
    assert result["status"] == "dispatched"
    assigned = [p for a, p in calls if a == "event" and p.get("type") == "assigned"]
    assert assigned and assigned[0]["run_id"] == "run-bind"
    assert assigned[0]["task_id"]
    started = [p for a, p in calls if a == "event" and p.get("type") == "started"]
    assert started and started[0]["run_id"] == "run-bind"
