"""飞书网关**配置** —— 凭据解析 + 白名单 + 数据目录（**不打印 secret**）。

本模块回答四个问题：

1. **凭据从哪来** —— `G:\\DSH-Home\\.credentials.yaml` 里的 `FEISHU_APP_ID` /
   `FEISHU_APP_SECRET`（**正则行解析**，兼容 YAML 的 `key: value` 与 `key = value`）；
   环境变量 `FEISHU_APP_ID` / `FEISHU_APP_SECRET` **优先**（覆盖文件）。
2. **谁能下指令** —— `owner_open_ids`（open_id 白名单）。
3. **哪个会话能收** —— `allowed_chat_ids`（chat_id 白名单）。
4. **产物落哪** —— `data_dir`（默认 `var/`）。

**红线**

* **secret 绝不进日志 / 异常消息 / `repr`** —— 缺凭据时抛的异常**只含键名**；
* **凭据只进内存** —— 解析出来就放在 `FeishuConfig` 的字段里，不落盘；
* **引导期（bootstrap）** —— `allowed_chat_ids` 为空时，只放行
  `var/feishu-bootstrap-chat.txt` 里那**一个** chat_id（真机实测的引导会话）；
  首次收到消息时把**完整 open_id** 记到 `var/feishu-first-sender.json`
  （供老大确认后把它写进 `owner_open_ids` 锁死）。

**T11b-3：引导期「认领即用」**

引导期（owner 名单还是空的）老板的**第一条**消息不该被「无权限」挡住 ——
本模块为此加了几件事：

* `is_bootstrap(config, chat_id)` —— 判断「现在是不是引导期、且这条消息来自
  引导会话」：**owner 名单为空**（还没锁死）**且** chat_id 命中引导会话；
* `record_first_sender` —— 幂等：**已记录的同一个 open_id** 不重复写；
  **另一个 open_id** ⇒ 追加到 `others[]` 并打警告，**绝不覆盖**原记录；
* `claim_bootstrap` —— 记录首个发送者 **+** 打 `claimed_at` / `claimed_by` 标记
  （谁认领了这个会话）+ `notice_sent_at` 标记（「已认领」提示**只发一次**）。

**为什么用独立标记，不看「文件是不是刚建」**：入站闸
（`scripts/feishu_gateway.py`）已经在网关之前记过首个发送者 ⇒
轮到网关时文件**一定已存在** ⇒ 只能用标记判断。
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

#: 本模块的日志器（**不打印 secret**）。
LOGGER = logging.getLogger("v2.touch.config")

#: 凭据文件里的两个键名（**只认这两个**，别的键一概不读）。
APP_ID_KEY = "FEISHU_APP_ID"
APP_SECRET_KEY = "FEISHU_APP_SECRET"

#: 环境变量名（**优先级高于文件**）。
APP_ID_ENV = "FEISHU_APP_ID"
APP_SECRET_ENV = "FEISHU_APP_SECRET"

#: M1 地址的环境变量名（与 `scripts/verify.py` 同一口径）。
M1_BASE_URL_ENV = "M1_BASE_URL"

#: M1 的缺省地址（显式 18085 —— 默认 18080 在本机被别的项目占用）。
DEFAULT_M1_BASE_URL = "http://127.0.0.1:18085"

#: 引导会话文件的缺省位置（相对 `data_dir`）。
BOOTSTRAP_CHAT_FILENAME = "feishu-bootstrap-chat.txt"

#: 首个发送者记录的缺省文件名（相对 `data_dir`）。
FIRST_SENDER_FILENAME = "feishu-first-sender.json"

#: 凭据行解析用的正则：`KEY: value` / `KEY = value` / `- KEY: value`。
#:
#: **为什么用正则而不是 yaml 库**：本仓不引第二个 YAML 依赖；
#: 凭据文件是本机自己写的扁平 `refs:` 映射，正则足够且**不会执行任何东西**。
_CREDENTIAL_LINE = re.compile(
    r"^\s*-?\s*(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*[:=]\s*(?P<value>.+?)\s*$"
)


def _mask(value: str) -> str:
    """把一个值脱敏（只留头 2 尾 2）—— 供日志用，**不进异常消息**。"""
    text = str(value)
    if len(text) <= 4:
        return "*" * len(text)
    return f"{text[:2]}***{text[-2:]}"


def mask_open_id(value: str) -> str:
    """open_id 的日志/打印脱敏（**只显示前 8 位**）—— 完整值在文件里，不进日志。"""
    text = str(value)
    if len(text) <= 8:
        return text
    return f"{text[:8]}…"


class FeishuConfigError(RuntimeError):
    """配置不完整/不合法（**消息里只含键名，绝不含值**）。"""


# ═══════════════════════ 引导期：首个发送者与认领（T11b-3）═══════════════════════


@dataclass(frozen=True)
class FirstSenderRecord:
    """`record_first_sender` 的结果（**只带判定信息，不带 secret**）。

    * `path` —— 记录文件的位置；
    * `open_id` —— 记录里**主人**的 open_id（原记录，**不会被顶掉**）；
    * `is_new` —— 本次调用**新建**了文件（之前不存在）；
    * `is_owner` —— 本次传入的 open_id **就是**记录里的主人；
    * `added_other` —— 本次把传入的 open_id **追加**进了 `others[]`；
    * `others` —— 记录里已知的**其它**发送者（不含主人）。

    **为什么返回值不是裸 `Path`**：要区分「首次认领」与「重复记录」，
    光看路径不够（文件可能早被入站闸建好了）。
    为了不破坏 `scripts/feishu_gateway.py` 里 `path.exists()` 的旧用法，
    本类**兼容路径**：有 `exists()` / `__fspath__` / `__str__`。
    """

    path: Path
    open_id: str
    is_new: bool = False
    is_owner: bool = True
    added_other: bool = False
    others: tuple[str, ...] = ()

    def exists(self) -> bool:
        """兼容旧用法（`scripts/feishu_gateway.py` 里 `path.exists()`）。"""
        return self.path.exists()

    def __fspath__(self) -> str:
        return str(self.path)

    def __str__(self) -> str:
        return str(self.path)


@dataclass(frozen=True)
class ClaimResult:
    """`claim_bootstrap` 的结果。

    * `record` —— 首个发送者记录（见 `FirstSenderRecord`）；
    * `first_time` —— 本次调用**首次记录**了这个 open_id（`record.is_new`）；
    * `notice` —— 本次**应当发**「已认领」提示（只发一次 ⇒ 由 `notice_sent_at` 控制）；
    * `claimed_by` —— **已经认领**这个会话的 open_id
      （可能是别人 —— 那当前发送者就不是认领人）。
    """

    record: FirstSenderRecord
    first_time: bool = False
    notice: bool = False
    claimed_by: str = ""


def read_bootstrap_chat_id(data_dir: Path) -> str | None:
    """读引导会话 id（`<data_dir>/feishu-bootstrap-chat.txt`）；没有 ⇒ `None`。"""
    path = Path(data_dir) / BOOTSTRAP_CHAT_FILENAME
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, NotADirectoryError, OSError):
        return None
    return text or None


def first_sender_file(data_dir: Path) -> Path:
    """首个发送者记录文件的位置（`<data_dir>/feishu-first-sender.json`）。"""
    return Path(data_dir) / FIRST_SENDER_FILENAME


def _read_first_sender_payload(path: Path) -> dict[str, Any]:
    """读首个发送者记录（**坏文件当空** —— 不许因一行脏数据崩掉）。"""
    try:
        raw = path.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError, OSError):
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return dict(parsed) if isinstance(parsed, Mapping) else {}


def _write_first_sender_payload(path: Path, payload: Mapping[str, Any]) -> None:
    """写首个发送者记录（**整份重写**，UTF-8 + 缩进 2）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(dict(payload), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def record_first_sender(
    data_dir: Path,
    open_id: str,
    *,
    chat_id: str = "",
    at: str = "",
) -> FirstSenderRecord:
    """把**首个发送者**的 open_id 记下来（供老大确认后锁死白名单）。

    **幂等，且绝不静默覆盖**：

    * 文件不存在 ⇒ 写 `{"open_id":…, "chat_id":…, "at":…}`（`is_new=True`）；
    * 文件存在且**主人就是**这个 open_id ⇒ **不重写**（`is_owner=True`）；
      *唯一例外*：记录的 `chat_id` 是**空**的（卡片点击先到，没有 chat_id）
        而这次**带**了 chat_id ⇒ **补上** chat_id（不改主人、不改 at）；
    * 文件存在且**主人不是**这个 open_id ⇒ 把这个 open_id **追加**到
      `others[]` 并打**警告**日志 ⇒ **主人的记录一个字节都不动**。
    """
    path = first_sender_file(data_dir)
    payload = _read_first_sender_payload(path)

    if not payload:
        payload = {"open_id": str(open_id), "chat_id": str(chat_id), "at": str(at)}
        _write_first_sender_payload(path, payload)
        return FirstSenderRecord(
            path=path,
            open_id=str(open_id),
            is_new=True,
            is_owner=True,
            added_other=False,
            others=(),
        )

    owner = str(payload.get("open_id") or "")
    others = [str(item) for item in (payload.get("others") or []) if str(item)]

    if str(open_id) == owner:
        # 同一个 open_id ⇒ 幂等（不重写，不改主人字段）。
        # **例外**：记录的 chat_id 是空的（卡片点击先到）⇒ 这次补上。
        if chat_id and not str(payload.get("chat_id") or ""):
            payload["chat_id"] = str(chat_id)
            _write_first_sender_payload(path, payload)
        return FirstSenderRecord(
            path=path,
            open_id=owner,
            is_new=False,
            is_owner=True,
            added_other=False,
            others=tuple(others),
        )

    added_other = False
    if str(open_id) not in others:
        others.append(str(open_id))
        payload["others"] = others
        _write_first_sender_payload(path, payload)
        added_other = True
        LOGGER.warning(
            "另一个 open_id 也发了消息（不是首个发送者）⇒ 追加到 others，"
            "**不覆盖**原记录：文件=%s open_id=%s",
            path,
            mask_open_id(open_id),
        )

    return FirstSenderRecord(
        path=path,
        open_id=owner,
        is_new=False,
        is_owner=False,
        added_other=added_other,
        others=tuple(others),
    )


def read_first_sender_open_id(data_dir: Path) -> str | None:
    """读**已认领**的首个发送者 open_id（只读，不写盘）。

    **为什么要它**（2026-11-08 审查发现）：引导期「owner 白名单为空」时，
    `handle_card_action` 原先只看 `bootstrap_open` 就放行**任何人的点击** ——
    群里任何能看见审批卡的人都能批一个危险动作。审批的点击方必须收敛到
    「已认领的那个发送者」。

    :return: 已记录的 open_id；文件不存在/坏行/字段缺失 ⇒ `None`
    """
    path = first_sender_file(Path(data_dir))
    payload = _read_first_sender_payload(path)
    value = payload.get("open_id")
    if isinstance(value, str) and value:
        return value
    return None


def claim_bootstrap(
    data_dir: Path,
    open_id: str,
    *,
    chat_id: str = "",
    at: str = "",
    with_notice: bool = False,
) -> ClaimResult:
    """引导期「认领」—— 记录首个发送者 **+** 标记**谁认领**了这个会话。

    * `claimed_at` / `claimed_by` —— **第一次**认领的人（之后不再改）；
    * `notice_sent_at` —— 「已认领」提示**只发一次**
      ⇒ 只在 `with_notice=True` 且还没发过时置位。

    **为什么用独立标记，不看「文件是不是刚建」**：入站闸
    （`scripts/feishu_gateway.py`）已经在网关之前记过首个发送者 ⇒
    轮到网关时文件**一定已存在** ⇒ 只能用独立的 `notice_sent_at` 标记判断。

    **只在真变了才写盘** —— 重复认领时**一个字节都不动**（免得无谓地刷 mtime）。

    :param with_notice: 本次调用方**能**把提示发出去吗？
        **不能**就传 `False` ⇒ **不许**消耗掉 `notice_sent_at`
        （否则提示会被白白吃掉，老板永远看不到）。
    """
    record = record_first_sender(data_dir, open_id, chat_id=chat_id, at=at)
    path = record.path
    payload = _read_first_sender_payload(path)

    changed = False
    notice = False
    if with_notice and not str(payload.get("notice_sent_at") or ""):
        payload["notice_sent_at"] = str(at)
        changed = True
        notice = True

    if not str(payload.get("claimed_at") or ""):
        payload["claimed_at"] = str(at)
        payload["claimed_by"] = str(open_id)
        changed = True
    elif not str(payload.get("claimed_by") or ""):
        payload["claimed_by"] = str(open_id)
        changed = True

    if changed:
        _write_first_sender_payload(path, payload)

    return ClaimResult(
        record=record,
        first_time=record.is_new,
        notice=notice,
        claimed_by=str(payload.get("claimed_by") or ""),
    )


def is_bootstrap_session(
    *,
    owner_open_ids: Any,
    chat_id: str,
    data_dir: Path,
    bootstrap_chat_id: str = "",
) -> bool:
    """**引导期**判定（低层纯函数 —— 网关层与配置层共用同一口径）。

    * owner 名单**为空**（还没锁死）**且** chat_id 命中引导会话 ⇒ `True`；
    * owner 名单**非空** ⇒ `False`（引导通道已关闭）。
    """
    if owner_open_ids:
        return False
    bootstrap = str(bootstrap_chat_id or "") or (read_bootstrap_chat_id(data_dir) or "")
    return bool(bootstrap) and str(chat_id) == bootstrap


@dataclass(frozen=True)
class FeishuConfig:
    """飞书网关的运行时配置。

    * `app_id` / `app_secret` —— 应用凭据（**只进内存**）；
    * `owner_open_ids` —— **只有**这些人能下指令/点审批；
    * `allowed_chat_ids` —— **允许收消息的会话**（空 ⇒ 引导期，见 `bootstrap`）；
    * `m1_base_url` —— M1 控制面地址；
    * `data_dir` —— 运行产物目录（去重表 / 事实日志 / 治理账本）。
    """

    app_id: str
    app_secret: str
    owner_open_ids: frozenset[str] = frozenset()
    allowed_chat_ids: frozenset[str] = frozenset()
    m1_base_url: str = DEFAULT_M1_BASE_URL
    data_dir: Path = field(default_factory=lambda: Path("var"))

    def __repr__(self) -> str:
        # **刻意不回显 secret** —— 打印 repr 不等于泄密。
        return (
            f"FeishuConfig(app_id={self.app_id!r}, "
            f"app_secret='***', "
            f"owners={len(self.owner_open_ids)}, "
            f"chats={len(self.allowed_chat_ids)}, "
            f"m1_base_url={self.m1_base_url!r}, "
            f"data_dir={str(self.data_dir)!r})"
        )

    # ── 引导期 ──
    @property
    def bootstrap_chat_id(self) -> str | None:
        """引导会话 id（读 `var/feishu-bootstrap-chat.txt`）；没有 ⇒ `None`。"""
        return read_bootstrap_chat_id(self.data_dir)

    @property
    def first_sender_path(self) -> Path:
        """首个发送者记录文件的位置（`var/feishu-first-sender.json`）。"""
        return first_sender_file(self.data_dir)

    def is_chat_allowed(self, chat_id: str) -> bool:
        """这个会话能不能收消息？

        * `allowed_chat_ids` **非空** ⇒ 只放行名单内的；
        * `allowed_chat_ids` **为空** ⇒ **引导期**：只放行引导会话那一个。
        """
        if self.allowed_chat_ids:
            return str(chat_id) in self.allowed_chat_ids
        bootstrap = self.bootstrap_chat_id
        return bool(bootstrap) and str(chat_id) == bootstrap

    def is_bootstrap(self, chat_id: str) -> bool:
        """**引导期**判定：owner 名单为空（还没锁死）**且** chat_id 命中引导会话。

        **owner 名单非空 ⇒ 一律 `False`** ⇒ 引导通道自动关闭
        （`scripts/feishu_allow.py --confirm` 锁死之后就走这条路）。
        """
        return is_bootstrap_session(
            owner_open_ids=self.owner_open_ids,
            chat_id=chat_id,
            data_dir=self.data_dir,
        )

    def record_first_sender(
        self,
        open_id: str,
        *,
        chat_id: str = "",
        at: str = "",
    ) -> FirstSenderRecord:
        """把**首个发送者**的 open_id 记下来（见模块级 `record_first_sender`）。

        返回值兼容旧用法（`path.exists()` / `str(path)` 都还能用）。
        """
        return record_first_sender(self.data_dir, open_id, chat_id=chat_id, at=at)

    def claim_bootstrap(
        self,
        open_id: str,
        *,
        chat_id: str = "",
        at: str = "",
        with_notice: bool = False,
    ) -> ClaimResult:
        """引导期「认领」（见模块级 `claim_bootstrap`）。"""
        return claim_bootstrap(
            self.data_dir,
            open_id,
            chat_id=chat_id,
            at=at,
            with_notice=with_notice,
        )


def is_bootstrap(config: FeishuConfig, chat_id: str) -> bool:
    """**引导期**判定（模块级纯函数）—— 见 `FeishuConfig.is_bootstrap`。

    * owner 名单**为空**（还没锁死）**且** chat_id 命中引导会话 ⇒ `True`；
    * owner 名单**非空** ⇒ `False`（引导通道已关闭）。
    """
    return config.is_bootstrap(chat_id)


def parse_credentials(text: str) -> dict[str, str]:
    """从凭据文件文本里抠出 `KEY: value` 对（**只认顶层键名，不认嵌套**）。

    * 值两侧的引号会被去掉；
    * `#` 注释行与空行跳过；
    * 同名键**后者覆盖前者**（文件里后面的那份算数）。
    """
    found: dict[str, str] = {}
    for line in str(text).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _CREDENTIAL_LINE.match(line)
        if not match:
            continue
        key = match.group("key")
        value = match.group("value").strip()
        # 去掉成对的引号（`"xxx"` / `'xxx'`）
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        found[key] = value
    return found


def read_credentials_file(path: Path) -> dict[str, str]:
    """读凭据文件（不存在 ⇒ 空 dict；**不打印内容**）。"""
    try:
        return parse_credentials(path.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except OSError as exc:
        raise FeishuConfigError(
            f"读凭据文件失败：{path}（{type(exc).__name__}）"
        ) from exc


def read_allow_file(path: Path) -> dict[str, frozenset[str]]:
    """读白名单文件（JSON；不存在 ⇒ 空）。

    形状：`{"owner_open_ids": [...], "allowed_chat_ids": [...]}`。
    """
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (FileNotFoundError, NotADirectoryError):
        return {"owner_open_ids": frozenset(), "allowed_chat_ids": frozenset()}
    except OSError as exc:
        raise FeishuConfigError(
            f"读白名单文件失败：{path}（{type(exc).__name__}）"
        ) from exc

    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise FeishuConfigError(
            f"白名单文件不是合法 JSON：{path}（{exc}）"
        ) from exc
    if not isinstance(parsed, Mapping):
        raise FeishuConfigError(
            f"白名单文件必须是 JSON 对象：{path}（实际 {type(parsed).__name__}）"
        )

    def _ids(key: str) -> frozenset[str]:
        value = parsed.get(key)
        if value is None:
            return frozenset()
        if isinstance(value, str) or not isinstance(value, (list, tuple, set)):
            raise FeishuConfigError(
                f"白名单文件的 {key} 必须是字符串数组（实际 {type(value).__name__}）"
            )
        return frozenset(str(item) for item in value if str(item))

    return {
        "owner_open_ids": _ids("owner_open_ids"),
        "allowed_chat_ids": _ids("allowed_chat_ids"),
    }


def _resolve_app_id(
    credentials: Mapping[str, str],
    *,
    env: Mapping[str, str],
) -> str:
    """取 app_id：环境变量 > 文件 > 报错（**报错只含键名**）。"""
    from_env = env.get(APP_ID_ENV, "").strip()
    if from_env:
        return from_env
    from_file = credentials.get(APP_ID_KEY, "").strip()
    if from_file:
        return from_file
    raise FeishuConfigError(
        f"缺 {APP_ID_KEY}：请在凭据文件里写 {APP_ID_KEY}，"
        f"或设环境变量 {APP_ID_ENV}（**不要把值贴进对话**）"
    )


def _resolve_app_secret(
    credentials: Mapping[str, str],
    *,
    env: Mapping[str, str],
) -> str:
    """取 app_secret：环境变量 > 文件 > 报错（**报错只含键名**）。"""
    from_env = env.get(APP_SECRET_ENV, "").strip()
    if from_env:
        return from_env
    from_file = credentials.get(APP_SECRET_KEY, "").strip()
    if from_file:
        return from_file
    raise FeishuConfigError(
        f"缺 {APP_SECRET_KEY}：请在凭据文件里写 {APP_SECRET_KEY}，"
        f"或设环境变量 {APP_SECRET_ENV}（**不要把值贴进对话**）"
    )


def load_config(
    credentials: Path = Path(r"G:\DSH-Home\.credentials.yaml"),
    allow_file: Path = Path("var/feishu-allow.json"),
) -> FeishuConfig:
    """把「凭据文件 + 白名单文件 + 环境变量」合成一份运行时配置。

    **优先级**（凭据）：环境变量 `FEISHU_APP_ID`/`FEISHU_APP_SECRET` **高于**文件。

    **白名单**：从 `allow_file` 读；文件不存在 ⇒ 两个名单都空
    （⇒ 引导期，只放行 `var/feishu-bootstrap-chat.txt` 里的那个会话）。

    **异常**：`FeishuConfigError` —— 消息**只含键名**，绝不回显值。

    :param credentials: 凭据文件路径。
    :param allow_file: 白名单文件路径（JSON）。
    """
    credentials_path = Path(credentials)
    allow_path = Path(allow_file)

    creds = read_credentials_file(credentials_path)
    env = os.environ

    app_id = _resolve_app_id(creds, env=env)
    app_secret = _resolve_app_secret(creds, env=env)

    allow = read_allow_file(allow_path)

    m1_base_url = env.get(M1_BASE_URL_ENV, "").strip() or DEFAULT_M1_BASE_URL

    # `data_dir` —— 一律用 `var/`（相对仓根）；要绝对路径请用
    # `load_config_with_dir`（CLI 走那条）。
    data_dir = Path("var")

    return FeishuConfig(
        app_id=app_id,
        app_secret=app_secret,
        owner_open_ids=allow["owner_open_ids"],
        allowed_chat_ids=allow["allowed_chat_ids"],
        m1_base_url=m1_base_url.rstrip("/"),
        data_dir=data_dir,
    )


def load_config_with_dir(
    *,
    data_dir: Path,
    credentials: Path = Path(r"G:\DSH-Home\.credentials.yaml"),
    allow_file: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> FeishuConfig:
    """`load_config` 的**显式目录版**（CLI 用它 —— 目录必须是绝对路径）。

    `allow_file` 缺省 ⇒ `<data_dir>/feishu-allow.json`。
    """
    data_dir = Path(data_dir).resolve()
    allow_path = Path(allow_file) if allow_file is not None else data_dir / "feishu-allow.json"
    environ = os.environ if env is None else env

    creds = read_credentials_file(Path(credentials))
    app_id = _resolve_app_id(creds, env=environ)
    app_secret = _resolve_app_secret(creds, env=environ)
    allow = read_allow_file(allow_path)
    m1_base_url = environ.get(M1_BASE_URL_ENV, "").strip() or DEFAULT_M1_BASE_URL

    return FeishuConfig(
        app_id=app_id,
        app_secret=app_secret,
        owner_open_ids=allow["owner_open_ids"],
        allowed_chat_ids=allow["allowed_chat_ids"],
        m1_base_url=m1_base_url.rstrip("/"),
        data_dir=data_dir,
    )


def describe_config(config: FeishuConfig) -> dict[str, Any]:
    """给日志用的**摘要**（**绝不含 secret**）。

    返回的每个值都能直接打印。
    """
    bootstrap = config.bootstrap_chat_id
    return {
        "app_id": config.app_id,
        "app_secret": _mask(config.app_secret),
        "owner_open_ids": sorted(config.owner_open_ids),
        "allowed_chat_ids": sorted(config.allowed_chat_ids),
        "bootstrap_mode": not config.allowed_chat_ids,
        "bootstrap_chat_id": bootstrap,
        "m1_base_url": config.m1_base_url,
        "data_dir": str(config.data_dir),
    }
