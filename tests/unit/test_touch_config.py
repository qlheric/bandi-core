"""飞书网关的**配置层**与**长连接适配层**（`v2.touch.config` / `v2.touch.ws`）—— 单测。

* **配置部分**（`v2.touch.config`）：判据对应 TASK-022 §2.4 的 5 条；
* **适配部分**（`v2.touch.ws`）：判据对应 TASK-022 §2.2 的「事件适配」与
  「回调必须返回值」。

**红线**：测试用的凭据全是**假值**；**任何一条断言都不许把 secret 写进失败消息**
（否则 pytest 的输出会把真 secret 印到日志里）。
**零网络**：适配层测试全部走假网关 / 假 api。

**卡片事件为什么走 `_do_without_validation`**（而不是直接调 processor）：
那才是**真机路径**（SDK 反序列化 → 分发 → 回调）。
本机实测（2026-11-06）：SDK 的 `CallBackOperator` 是**扁平**的，
嵌套的 `operator_id` 在反序列化时**会被整层丢掉** ⇒ 操作者 open_id 变 `None`。
本模块因此在反序列化**之前**拦一份原始 payload（见 `v2.touch.ws` 模块 docstring）。
走真机路径 ⇒ 这条降级**测得到**。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from v2.touch import cards, config as touch_config, events, gateway, ws


# ────────────────────────── 测试替身 ──────────────────────────

#: 假凭据（**不是真的**）。
FAKE_APP_ID = "cli_fake_app_id"
FAKE_APP_SECRET = "fake-secret-value-not-real"


def _write_credentials(path: Path, *, app_id: str = FAKE_APP_ID, secret: str = FAKE_APP_SECRET) -> Path:
    """写一份假的凭据文件（形状照真机 `G:\\DSH-Home\\.credentials.yaml`）。"""
    path.write_text(
        "version: 1\n"
        "refs:\n"
        f"  FEISHU_APP_ID: {app_id}\n"
        f"  FEISHU_APP_SECRET: {secret}\n"
        "  OTHER_KEY: not-used\n",
        encoding="utf-8",
    )
    return path


class FakeApi:
    """记录所有发送动作的假 api（**不碰网络**）。"""

    def __init__(self) -> None:
        self.texts: list[tuple[str, str]] = []
        self.cards: list[tuple[str, dict]] = []

    def send_text(self, chat_id: str, text: str) -> str:
        self.texts.append((chat_id, text))
        return "om-text"

    def send_card(self, chat_id: str, card: dict) -> str:
        self.cards.append((chat_id, card))
        return "om-card"


class FakeGateway:
    """假网关（记调用，不做业务）。"""

    def __init__(self) -> None:
        self.messages: list[events.InboundMessage] = []
        self.clicks: list[events.ApprovalClick] = []
        self.message_result: dict = {"status": "dispatched", "run_id": "run-1"}
        self.click_toast: dict = {"type": "success", "content": "已收到：继续"}

    def handle_message(self, msg: events.InboundMessage) -> dict:
        self.messages.append(msg)
        return dict(self.message_result)

    def handle_card_action(self, click: events.ApprovalClick) -> dict:
        self.clicks.append(click)
        return dict(self.click_toast)


def _message_payload(
    *,
    event_id: str = "evt-1",
    message_id: str = "om-1",
    chat_id: str = "oc-1",
    open_id: str = "ou_boss",
    text: str = "帮我看下今天有没有待办",
    event_type: str = "im.message.receive_v1",
    sender_type: str = "user",
) -> dict:
    """造一份飞书 webhook 形状的**消息**事件。"""
    return {
        "schema": "2.0",
        "header": {
            "event_id": event_id,
            "event_type": event_type,
            "create_time": "1762300000000",
            "app_id": "cli_fake",
            "tenant_key": "tk_fake",
        },
        "event": {
            "sender": {
                "sender_id": {
                    "open_id": open_id,
                    "user_id": "u_fake",
                    "union_id": "on_fake",
                },
                "sender_type": sender_type,
                "tenant_key": "tk_fake",
            },
            "message": {
                "message_id": message_id,
                "chat_id": chat_id,
                "chat_type": "p2p",
                "message_type": "text",
                "content": json.dumps({"text": text}, ensure_ascii=False),
                "create_time": "1762300000000",
            },
        },
    }


def _card_payload(
    *,
    event_id: str = "evt-click-1",
    open_id: str = "ou_boss",
    value: dict | None = None,
) -> dict:
    """造一份飞书 webhook 形状的**卡片点击**事件。

    **注意 `operator` 用的是飞书文档的嵌套形状**
    （`operator.operator_id.open_id`）—— SDK 1.7.5 会把这一层丢掉
    （本模块在反序列化前拦原始 payload 来救）。
    """
    if value is None:
        value = {
            "action": "approval",
            "card_id": 3,
            "item_id": "item-9",
            "run_id": "run-77",
            "choice": "继续",
        }
    return {
        "schema": "2.0",
        "header": {
            "event_id": event_id,
            "event_type": "card.action.trigger",
            "create_time": "1762300000000",
            "app_id": "cli_fake",
            "tenant_key": "tk_fake",
        },
        "event": {
            "operator": {
                "operator_id": {"open_id": open_id, "user_id": "u_fake"},
                "tenant_key": "tk_fake",
            },
            "action": {"value": value, "tag": "button"},
            "host": "im_message",
            "delivery_type": "event",
        },
    }


def _dispatch(handler: Any, payload: dict) -> Any:
    """走**真机路径**投喂一个事件（SDK 反序列化 → 分发 → 回调）。

    返回卡片回调的响应（消息回调返 `None`）。
    """
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return handler._do_without_validation(raw)


# ═══════════════════════ 一、配置层（TASK-022 §2.4）═══════════════════════


# ────────────────────────── 1. 凭据文件解析 ──────────────────────────


def test_credentials_file_is_parsed(tmp_path):
    """判据 1：凭据文件里的 `FEISHU_APP_ID`/`FEISHU_APP_SECRET` 能解析出来。"""
    creds = tmp_path / ".credentials.yaml"
    _write_credentials(creds)

    parsed = touch_config.parse_credentials(creds.read_text(encoding="utf-8"))

    assert parsed["FEISHU_APP_ID"] == FAKE_APP_ID
    assert parsed["FEISHU_APP_SECRET"] == FAKE_APP_SECRET
    # 别的键也读得到（但配置层只认那两个）
    assert parsed["OTHER_KEY"] == "not-used"


def test_load_config_reads_credentials_file(tmp_path):
    """判据 1（续）：`load_config_with_dir` 能从文件里拿到凭据。"""
    creds = tmp_path / ".credentials.yaml"
    _write_credentials(creds)

    cfg = touch_config.load_config_with_dir(
        data_dir=tmp_path / "var",
        credentials=creds,
        env={},
    )

    assert cfg.app_id == FAKE_APP_ID
    assert cfg.app_secret == FAKE_APP_SECRET


# ────────────────────────── 2. 环境变量覆盖 ──────────────────────────


def test_env_overrides_credentials_file(tmp_path):
    """判据 2：环境变量**覆盖**文件里的值。"""
    creds = tmp_path / ".credentials.yaml"
    _write_credentials(creds)

    cfg = touch_config.load_config_with_dir(
        data_dir=tmp_path / "var",
        credentials=creds,
        env={
            touch_config.APP_ID_ENV: "cli_from_env",
            touch_config.APP_SECRET_ENV: "secret-from-env",
        },
    )

    assert cfg.app_id == "cli_from_env"
    assert cfg.app_secret == "secret-from-env"


def test_env_only_works_without_credentials_file(tmp_path):
    """判据 2（续）：只有环境变量、**没有凭据文件**也能起（文件不存在不算错）。"""
    missing = tmp_path / "not-exist.yaml"

    cfg = touch_config.load_config_with_dir(
        data_dir=tmp_path / "var",
        credentials=missing,
        env={
            touch_config.APP_ID_ENV: "cli_env_only",
            touch_config.APP_SECRET_ENV: "secret-env-only",
        },
    )

    assert cfg.app_id == "cli_env_only"
    assert cfg.app_secret == "secret-env-only"


# ────────────────────────── 3. allow 文件解析 ──────────────────────────


def test_allow_file_is_parsed(tmp_path):
    """判据 3：allow 文件里的两个名单都能读出来。"""
    allow = tmp_path / "feishu-allow.json"
    allow.write_text(
        json.dumps(
            {
                "owner_open_ids": ["ou_boss", "ou_second"],
                "allowed_chat_ids": ["oc_1"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    parsed = touch_config.read_allow_file(allow)

    assert parsed["owner_open_ids"] == frozenset({"ou_boss", "ou_second"})
    assert parsed["allowed_chat_ids"] == frozenset({"oc_1"})


def test_missing_allow_file_gives_empty_allowlists(tmp_path):
    """判据 3（续）：allow 文件不存在 ⇒ 两个名单都空（**不是错**）。"""
    parsed = touch_config.read_allow_file(tmp_path / "nope.json")

    assert parsed["owner_open_ids"] == frozenset()
    assert parsed["allowed_chat_ids"] == frozenset()


# ────────────────────────── 4. 引导期只放行 bootstrap chat ──────────────────────────


def test_bootstrap_mode_only_allows_bootstrap_chat(tmp_path):
    """判据 4：`allowed_chat_ids` 为空 ⇒ **只放行**引导会话那一个。"""
    data_dir = tmp_path / "var"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / touch_config.BOOTSTRAP_CHAT_FILENAME).write_text(
        "oc_bootstrap_only\n", encoding="utf-8"
    )

    cfg = touch_config.FeishuConfig(
        app_id=FAKE_APP_ID,
        app_secret=FAKE_APP_SECRET,
        owner_open_ids=frozenset({"ou_boss"}),
        allowed_chat_ids=frozenset(),
        data_dir=data_dir,
    )

    assert cfg.bootstrap_chat_id == "oc_bootstrap_only"
    assert cfg.is_chat_allowed("oc_bootstrap_only") is True
    # 别的会话**一律不放行**
    assert cfg.is_chat_allowed("oc_someone_else") is False


def test_allowlist_mode_blocks_bootstrap_chat_when_not_listed(tmp_path):
    """判据 4（续）：白名单**非空**时按名单走（引导会话不在名单里 ⇒ 不放行）。"""
    data_dir = tmp_path / "var"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / touch_config.BOOTSTRAP_CHAT_FILENAME).write_text(
        "oc_bootstrap_only\n", encoding="utf-8"
    )

    cfg = touch_config.FeishuConfig(
        app_id=FAKE_APP_ID,
        app_secret=FAKE_APP_SECRET,
        allowed_chat_ids=frozenset({"oc_allowed"}),
        data_dir=data_dir,
    )

    assert cfg.is_chat_allowed("oc_allowed") is True
    assert cfg.is_chat_allowed("oc_bootstrap_only") is False


def test_first_sender_is_recorded_only_once(tmp_path):
    """判据 4（续）：首个发送者**只记第一回**（第二个陌生人顶不掉）。"""
    data_dir = tmp_path / "var"
    data_dir.mkdir(parents=True, exist_ok=True)

    cfg = touch_config.FeishuConfig(
        app_id=FAKE_APP_ID,
        app_secret=FAKE_APP_SECRET,
        data_dir=data_dir,
    )
    cfg.record_first_sender("ou_first", chat_id="oc_1", at="2026-11-06T10:00:00")
    cfg.record_first_sender("ou_second", chat_id="oc_2", at="2026-11-06T10:01:00")

    payload = json.loads(cfg.first_sender_path.read_text(encoding="utf-8"))
    assert payload["open_id"] == "ou_first"
    assert payload["chat_id"] == "oc_1"


# ────────────────────────── 5. 缺凭据 ⇒ 明确报错（不含值） ──────────────────────────


def test_missing_app_id_raises_with_key_name_only(tmp_path):
    """判据 5：缺 `FEISHU_APP_ID` ⇒ 报错**含键名、不含值**。"""
    with pytest.raises(touch_config.FeishuConfigError) as excinfo:
        touch_config.load_config_with_dir(
            data_dir=tmp_path / "var",
            credentials=tmp_path / "missing.yaml",
            env={},
        )

    message = str(excinfo.value)
    assert touch_config.APP_ID_KEY in message
    # **不许**把别的凭据值带进消息
    assert "DEEPSEEK" not in message


def test_missing_app_id_error_does_not_leak_other_secret(tmp_path):
    """**泄密红线**：缺 app_id 的报错里**不许**出现凭据文件里另一个 secret 的真值。

    （负控专用：把 `_resolve_app_id` 的报错改成带上 secret 的真值 ⇒ 这条必须红。）
    """
    creds = tmp_path / ".credentials.yaml"
    creds.write_text(
        f"  FEISHU_APP_SECRET: {FAKE_APP_SECRET}\n",
        encoding="utf-8",
    )

    with pytest.raises(touch_config.FeishuConfigError) as excinfo:
        touch_config.load_config_with_dir(
            data_dir=tmp_path / "var",
            credentials=creds,
            env={},
        )

    message = str(excinfo.value)
    assert touch_config.APP_ID_KEY in message
    # **一个字符都不许**出现 secret 的真值
    assert FAKE_APP_SECRET not in message
    # 连 secret 的一部分都不许
    assert FAKE_APP_SECRET[:6] not in message


def test_missing_app_secret_raises_with_key_name_only(tmp_path):
    """判据 5（续）：缺 `FEISHU_APP_SECRET` ⇒ 报错**含键名、不含值**。"""
    creds = tmp_path / ".credentials.yaml"
    creds.write_text(f"  FEISHU_APP_ID: {FAKE_APP_ID}\n", encoding="utf-8")

    with pytest.raises(touch_config.FeishuConfigError) as excinfo:
        touch_config.load_config_with_dir(
            data_dir=tmp_path / "var",
            credentials=creds,
            env={},
        )

    message = str(excinfo.value)
    assert touch_config.APP_SECRET_KEY in message
    # 报错里**不许**出现 app_id 的值（哪怕那不是 secret，也不该顺带泄漏）
    assert FAKE_APP_ID not in message


# ────────────────────────── 补充：不泄密 ──────────────────────────


def test_repr_does_not_leak_secret(tmp_path):
    """补充：`repr(config)` **不含 secret**（打印 repr 不等于泄密）。"""
    cfg = touch_config.FeishuConfig(
        app_id=FAKE_APP_ID,
        app_secret=FAKE_APP_SECRET,
        data_dir=tmp_path / "var",
    )

    assert FAKE_APP_SECRET not in repr(cfg)
    assert "app_secret='***'" in repr(cfg)


def test_describe_config_masks_secret(tmp_path):
    """补充：`describe_config` 出来的摘要里 secret 是脱敏的。"""
    cfg = touch_config.FeishuConfig(
        app_id=FAKE_APP_ID,
        app_secret=FAKE_APP_SECRET,
        owner_open_ids=frozenset({"ou_boss"}),
        data_dir=tmp_path / "var",
    )

    summary = touch_config.describe_config(cfg)

    assert FAKE_APP_SECRET not in json.dumps(summary, ensure_ascii=False)
    assert summary["app_id"] == FAKE_APP_ID
    assert summary["owner_open_ids"] == ["ou_boss"]


def test_bad_allow_file_raises_clear_error(tmp_path):
    """补充：allow 文件是坏 JSON ⇒ 明确报错（不许静默当空名单）。"""
    allow = tmp_path / "feishu-allow.json"
    allow.write_text("{不是 JSON", encoding="utf-8")

    with pytest.raises(touch_config.FeishuConfigError) as excinfo:
        touch_config.read_allow_file(allow)

    assert "JSON" in str(excinfo.value)


def test_allow_file_wrong_shape_raises(tmp_path):
    """补充：allow 文件里名单不是数组 ⇒ 明确报错。"""
    allow = tmp_path / "feishu-allow.json"
    allow.write_text(json.dumps({"owner_open_ids": "ou_boss"}), encoding="utf-8")

    with pytest.raises(touch_config.FeishuConfigError) as excinfo:
        touch_config.read_allow_file(allow)

    assert "owner_open_ids" in str(excinfo.value)


# ═══════════════════════ 二、长连接适配层（TASK-022 §2.2）═════════════════════
#
# 验的是「SDK 的事件对象 → 内部结构」这条适配线：
# **真对象** —— 走 SDK 自己的反序列化（`handler._do_without_validation`），
# 那就是**真机路径**（不手搓假对象、不直接调 processor）。


# ────────────────────────── 1. SDK 对象 → 摊平 dict ──────────────────────────


def test_flatten_message_event_reads_sdk_object():
    """SDK 的 `P2ImMessageReceiveV1` → 摊平 dict（字段名照 webhook 形状）。"""
    sdk_event = ws.make_sdk_event(_message_payload())

    flat = ws.flatten_message_event(sdk_event)

    assert flat["header"]["event_id"] == "evt-1"
    assert flat["header"]["event_type"] == "im.message.receive_v1"
    assert flat["event"]["sender"]["sender_id"]["open_id"] == "ou_boss"
    assert flat["event"]["sender"]["sender_type"] == "user"
    assert flat["event"]["message"]["message_id"] == "om-1"
    assert flat["event"]["message"]["chat_id"] == "oc-1"
    assert flat["event"]["message"]["message_type"] == "text"
    assert "待办" in flat["event"]["message"]["content"]


def test_flatten_card_action_event_adds_operator_id_layer():
    """卡片：`operator` 摊平成 `operator.operator_id.open_id`（webhook 形状）。"""
    sdk_event = ws.make_sdk_event(_card_payload())

    flat = ws.flatten_card_action_event(sdk_event, raw=_card_payload())

    assert flat["event"]["operator"]["operator_id"]["open_id"] == "ou_boss"
    assert flat["event"]["action"]["value"]["card_id"] == 3
    assert flat["event"]["action"]["value"]["run_id"] == "run-77"


def test_flatten_handles_plain_dicts_too():
    """摊平层对 dict 也认（便于单测直接喂 dict）。"""
    flat = ws.flatten_message_event(_message_payload())

    assert flat["event"]["message"]["chat_id"] == "oc-1"


# ────────────────────────── 2. 适配 ⇒ 内部结构 ──────────────────────────


def test_message_event_becomes_inbound_message():
    """SDK 消息事件 ⇒ `InboundMessage`（走 `events.parse_message_event`）。"""
    sdk_event = ws.make_sdk_event(_message_payload())
    flat = ws.flatten_message_event(sdk_event)

    msg = events.parse_message_event(flat)

    assert msg is not None
    assert msg.event_id == "evt-1"
    assert msg.message_id == "om-1"
    assert msg.chat_id == "oc-1"
    assert msg.open_id == "ou_boss"
    assert msg.text == "帮我看下今天有没有待办"
    assert msg.is_p2p is True


def test_card_event_becomes_approval_click_with_run_id():
    """SDK 卡片事件 ⇒ `ApprovalClick`，**带 run_id**（TASK-022 §3.0）。"""
    payload = _card_payload()
    sdk_event = ws.make_sdk_event(payload)
    flat = ws.flatten_card_action_event(sdk_event, raw=payload)

    click = events.parse_card_action_event(flat)

    assert click is not None
    assert click.card_id == 3
    assert click.item_id == "item-9"
    assert click.choice == "继续"
    assert click.approved is True
    assert click.run_id == "run-77"


def test_bot_message_is_ignored():
    """机器人自己发的消息（`sender_type == "app"`）⇒ 忽略（防自环）。"""
    sdk_event = ws.make_sdk_event(_message_payload(sender_type="app"))
    flat = ws.flatten_message_event(sdk_event)

    assert events.parse_message_event(flat) is None


# ────────────────────────── 3. 回调行为（走真机路径） ──────────────────────────


def test_message_handler_calls_gateway():
    """消息回调 ⇒ 调 `gateway.handle_message`。"""
    gw = FakeGateway()
    handler = ws.build_handler(gateway=gw)

    _dispatch(handler, _message_payload())

    assert len(gw.messages) == 1
    assert gw.messages[0].text == "帮我看下今天有没有待办"


def test_card_handler_returns_toast_response():
    """卡片回调**必须**返回带 toast 的响应（真机：返回 None ⇒ 按钮转圈）。"""
    gw = FakeGateway()
    handler = ws.build_handler(gateway=gw)

    response = _dispatch(handler, _card_payload())

    assert response is not None
    assert response.toast is not None
    assert response.toast.type == "success"
    assert "继续" in response.toast.content


def test_card_handler_recovers_operator_open_id():
    """SDK 会丢掉 `operator.operator_id` 嵌套层 ⇒ **仍要**拿到操作者 open_id。

    （本机实测 2026-11-06：SDK 1.7.5 的 `CallBackOperator` 是扁平的。）
    """
    gw = FakeGateway()
    handler = ws.build_handler(gateway=gw)

    _dispatch(handler, _card_payload(open_id="ou_real_boss"))

    assert len(gw.clicks) == 1
    assert gw.clicks[0].open_id == "ou_real_boss"


def test_card_handler_never_returns_none_on_exception():
    """网关抛异常 ⇒ **仍然返回**一个 error toast（绝不让 SDK 线程死掉）。"""
    class BoomGateway(FakeGateway):
        def handle_card_action(self, click):
            raise RuntimeError("炸了")

    handler = ws.build_handler(gateway=BoomGateway())

    response = _dispatch(handler, _card_payload())

    assert response is not None
    assert response.toast is not None
    assert response.toast.type == "error"
    assert "炸了" in response.toast.content


def test_message_handler_swallows_exception():
    """网关抛异常 ⇒ 消息回调**不抛**（SDK 线程必须活着）。"""
    class BoomGateway(FakeGateway):
        def handle_message(self, msg):
            raise RuntimeError("炸了")

    handler = ws.build_handler(gateway=BoomGateway())

    # 不抛 ⇒ 测试通过
    _dispatch(handler, _message_payload())


def test_unparsable_card_action_returns_error_toast():
    """`value` 里的 choice 非法 ⇒ 回 error toast（**不是 None**）。"""
    gw = FakeGateway()
    handler = ws.build_handler(gateway=gw)

    response = _dispatch(
        handler,
        _card_payload(
            value={"action": "approval", "card_id": 1, "item_id": "i", "choice": "乱点"}
        ),
    )

    assert response is not None
    assert response.toast.type == "error"
    assert gw.clicks == []


# ────────────────────────── 4. 入站闸（会话白名单） ──────────────────────────


def test_admit_hook_blocks_message_from_other_chat():
    """入站闸返回 `False` ⇒ **这条消息不进门**（网关压根没被调）。"""
    gw = FakeGateway()
    handler = ws.build_handler(gateway=gw, admit_message=lambda msg: False)

    _dispatch(handler, _message_payload())

    assert gw.messages == []


def test_admit_hook_lets_allowed_message_through():
    """入站闸返回 `True` ⇒ 消息**进门**。"""
    gw = FakeGateway()
    handler = ws.build_handler(gateway=gw, admit_message=lambda msg: True)

    _dispatch(handler, _message_payload())

    assert len(gw.messages) == 1


# ────────────────────────── 5. 审批链：run_id 传到 resolver ──────────────────────────


def test_resolver_with_run_id_receives_run_id(tmp_path):
    """给了 `resolver_with_run_id` ⇒ 点击时**带上 run_id**（真审批要它）。"""
    calls: list[tuple[int, str, bool, str]] = []

    def _resolver(card_id: int, item_id: str, approved: bool, run_id: str) -> dict:
        calls.append((card_id, item_id, approved, run_id))
        return {"ok": True}

    gw = gateway.Gateway(
        FakeApi(),
        runner=lambda dispatch, event_id: {"run_id": "run-1"},
        resolver=lambda card_id, item_id, approved: pytest.fail("三参 resolver 不该被调"),
        resolver_with_run_id=_resolver,
        config=gateway.GatewayConfig(
            owner_open_ids=frozenset({"ou_boss"}),
            dedupe_path=tmp_path / "events.jsonl",
        ),
    )

    handler = ws.build_handler(gateway=gw)
    _dispatch(handler, _card_payload())

    assert calls == [(3, "item-9", True, "run-77")]


def test_approval_card_value_carries_run_id():
    """审批卡的按钮 `value` 里**带 run_id**（发卡时就得写进去）。"""
    card = cards.build_approval_card(
        card_id=3,
        item_id="item-9",
        run_id="run-77",
        title="要动生产库",
        text="清空生产库表",
        options=["继续", "取消"],
    )

    values = [
        action["value"]
        for element in card["elements"]
        for action in element.get("actions", [])
        if action.get("tag") == "button"
    ]
    assert all(item["run_id"] == "run-77" for item in values)
    cards.validate_card(card)
