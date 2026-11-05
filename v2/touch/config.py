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
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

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


class FeishuConfigError(RuntimeError):
    """配置不完整/不合法（**消息里只含键名，绝不含值**）。"""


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
        path = self.data_dir / BOOTSTRAP_CHAT_FILENAME
        try:
            text = path.read_text(encoding="utf-8").strip()
        except (FileNotFoundError, NotADirectoryError, OSError):
            return None
        return text or None

    @property
    def first_sender_path(self) -> Path:
        """首个发送者记录文件的位置（`var/feishu-first-sender.json`）。"""
        return self.data_dir / FIRST_SENDER_FILENAME

    def is_chat_allowed(self, chat_id: str) -> bool:
        """这个会话能不能收消息？

        * `allowed_chat_ids` **非空** ⇒ 只放行名单内的；
        * `allowed_chat_ids` **为空** ⇒ **引导期**：只放行引导会话那一个。
        """
        if self.allowed_chat_ids:
            return str(chat_id) in self.allowed_chat_ids
        bootstrap = self.bootstrap_chat_id
        return bool(bootstrap) and str(chat_id) == bootstrap

    def record_first_sender(self, open_id: str, *, chat_id: str = "", at: str = "") -> Path:
        """把**首个发送者**的 open_id 记下来（供老大确认后锁死白名单）。

        **只记第一回** —— 已记录过就不覆盖（免得第二个陌生人把自己的 open_id
        顶掉首条记录）。

        返回记录文件的路径。
        """
        path = self.first_sender_path
        if path.exists():
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"open_id": str(open_id), "chat_id": str(chat_id), "at": str(at)}
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return path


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
