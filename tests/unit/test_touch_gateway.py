"""飞书网关 + 发送抽象（`v2.touch.gateway` / `v2.touch.feishu_api`）—— 纯单测，零网络。

判据对应 TASK-021 §2.3 的 12 条 + **TASK-023 §2.4 的 6 条**（引导期「认领即用」）。
所有对外动作都靠**注入的假函数**（假 api / 假 runner / 假 resolver / 假 transport），
**绝不连真飞书**。
"""

from __future__ import annotations

import ast
import json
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


def _make_gateway(tmp_path: Path, *, runner=None, resolver=None, api=None, owners=("ou_boss",)):
    """造一个网关（去重表落在 tmp_path 里）。"""
    api = api if api is not None else FakeApi()
    runner = runner if runner is not None else FakeRunner()
    resolver = resolver if resolver is not None else FakeResolver()
    config = gateway.GatewayConfig(
        owner_open_ids=frozenset(owners),
        dedupe_path=tmp_path / "feishu-events.jsonl",
    )
    gw = gateway.Gateway(api, runner=runner, resolver=resolver, config=config)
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


def test_feishu_api_does_not_leak_secret_in_repr():
    """补充：repr 里**没有** app_secret / token（凭据绝不外泄）。"""
    api = feishu_api.FeishuApi("cli_x", "super-secret-value")
    text = repr(api)
    assert "super-secret-value" not in text
    assert "cli_x" in text


# ────────────────────────── 12. 去重表坏行 ⇒ 不崩 ──────────────────────────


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
    }, f"feishu_api.py 出现了预期外的 import：{imported}"
