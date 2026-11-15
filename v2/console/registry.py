r"""控制台的**执行器注册表**（TASK-055 / T19b · Phase 2C）。

## 这一层负责什么

把「**派活默认执行器**」这件事**登记**下来，并管住它的**快照与回滚**：

| 文件 | 作用 |
|---|---|
| `var/console/executors.json` | 注册表本身（console 自己的登记簿） |
| `var/console/snapshots/<ts>-executors.json` | 写前快照（**逐字节**拷贝旧文件） |

## 铁律（这一层的口径）

* **不改 DSH / Claude 的原配置** —— 注册表是 console **自己**的登记簿；
  将来要让切换真正影响派单，由 dispatcher 去读它（**2D 才做**）。
* **不自动写文件** —— 注册表不存在时，GET **只返回**可选项与
  「（未设置，用系统默认）」，**绝不**擅自造一个文件出来。
* **写前必快照** —— 改注册表**先**把旧文件逐字节拷进 `snapshots/`，
  再写新的 ⇒ 任何时候都能回滚。
* **会话模型只读** —— `default_session_model` 由 **DSH 运行时**决定，
  2C **不许改**（改它属于动 DSH 的运行时 ⇒ UI 置灰）。
* **回滚防逃逸** —— 只接受**纯文件名**（不含分隔符、不含 `..`），
  且必须落在 `snapshots/` 目录里。

## 可选项从哪来（**只读扫描**，不写任何东西）

* **Claude 手 profile** —— `G:\CodexData\claude-profiles\allow-*.json`
  的**文件名**（去掉 `.json`）；
* **飞书 worker profile** —— DSH home 下 `profiles/*/` 的**目录名**，
  **只保留**含 `cordis.patch.yml` 或 `cordis.yml` 的目录
  （⇒ 天然排除 `node_modules` 这种依赖目录）；
* **DSH 会话模型** —— 从 `v2/console/executors.py` 的解析器取
  （**只展示**，不可选）。

## 派活的**模型清单**（TASK-059 / T20c · 收敛到 6 档）

派活只认**老大钦定的 6 档**（`CURATED_MODELS`，**写死**）⇒
派活时要校验 `executor:model` **命中精选清单**（不命中 ⇒ **400**）。

| # | 显示名 | 执行器:模型 | 状态 |
|---|---|---|---|
| 1 | Claude Opus 5.5 | `claude:claude-opus-5-5` | ✅ 已验证（34.1 s） |
| 2 | Claude Fable 5.2 | `claude:claude-fable-5-2` | ✅ 已验证（36.7 s → 41） |
| 3 | Kimi K3.1 Pro | `kimi:moonshot-cn/kimi-k3.1-pro` | ✅ 已验证（38.1 s → 9） |
| 4 | DeepSeek Flash | `deepseek:deepseek-flash` | ⚠️ **替代档**：`deepseek-v4.1-flash` 本机不可用 |
| 5 | Gemini 4 | `claude:gemini-4-argon` | ✅ 已验证（36.3 s → 42） |
| 6 | GPT-6 Astra | `claude:gpt-6-astra` | ✅ 已验证（37.2 s → 6） |

* **ollama 从派活选项里彻底移除**（代码可留 —— `executors_adapters` 里那套还在，
  **不暴露** ⇒ `ollama:xxx` 一律 **400**）；
* **worker 也不在派活下拉里**（它继续跑飞书 / 控制台审批链路，**不属于「选模型」**）；
* **三套清单各管一件事（别混）**：

| 函数 | 是什么 | 谁用 |
|---|---|---|
| `list_dispatch_models()` | **精选 6 档**（写死；`{id, label, executor, model, note}`） | 页面下拉 |
| `list_available_models()` | **派活白名单**（由精选 6 档派生 ⇒ `{kind: [model, …]}`） | **派活校验**（`v2/console/server.py` 的闸） |
| `claude_models()` / `kimi_models()` / `ollama_models()` | **动态扫来源**（线路真有的模型） | **展示 / 诊断**（**不**管派活口径） |

> ⚠️ **派活白名单不再联网** —— 精选清单是**写死的常量** ⇒ 派活校验
> 既**快**又**确定**（旧口径是每次派活去问 llmapi / ollama / kimi 配置）。

## 本机**不可用**的模型（⇒ 派活时给一句**能照着做**的说明）

`UNAVAILABLE_MODELS` 是**写死**的一张表：键 = `执行器:模型`，值 = 给老大看的说明。
命中 ⇒ **400**，文案**不是**「不在清单里」，而是「**本机不可用，请用 X**」。

* `deepseek:deepseek-v4.1-flash` —— DSH 2026-11-05 已 auto-disabled（"no longer resolves"）；
  DeepSeek 官方 API 实测只接受 `deepseek-flash` / `deepseek-v4-pro`
  （传 `deepseek-v4.1-flash` ⇒ **400**，
  `The supported API model names are deepseek-flash, deepseek-v4-pro`）。

## 命名纪律

本模块**只做文件读写与选项扫描**；
**写操作的流水（审计）由 `v2/console/server.py` 统一记**
（本模块**不碰**那条流水 ⇒ 也就不必在标识符里出现那些词）。
"""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from v2.console import executors as executors_mod
from v2.console import executors_adapters as adapters_mod

#: 注册表文件名（放在 console 目录下）。
REGISTRY_FILENAME = "executors.json"

#: 快照目录名（放在 console 目录下）。
SNAPSHOT_DIR_NAME = "snapshots"

#: 快照文件名的固定后缀（`<时间戳>-executors.json`）。
SNAPSHOT_SUFFIX = "-executors.json"

#: 「这个默认值还没设」的**固定文案**（页面直接显示这句话）。
NOT_SET_TEXT = "（未设置，用系统默认）"

#: 注册表里三个字段名。
FIELD_HAND = "default_hand_profile"
FIELD_WORKER = "default_worker_profile"
FIELD_SESSION = "default_session_model"
FIELD_UPDATED = "updated_at"

#: Claude 手 profile 的文件名通配（**只取 `allow-*`** —— 别的文件不是手线路）。
HAND_PROFILE_GLOB = "allow-*.json"

#: worker profile 目录里**必须有的**标记文件（**任选其一**就算 worker profile）。
#:
#: **为什么写死**：DSH home 的 `profiles/` 下还躺着 `node_modules` 这种
#: 依赖目录 ⇒ 光看目录名会把它们当成可选执行器 ⇒ 只认这两个配置文件。
WORKER_PROFILE_MARKS: tuple[str, ...] = ("cordis.patch.yml", "cordis.yml")

#: worker profile 的**排除名单**（**写死并注释**：非 worker 的目录）。
#:
#: * `node_modules` —— npm 依赖目录（不是 profile，只是恰好没标记文件）；
#: * `desktop` —— **DSH 桌面端（脑）**的 profile，不是 worker；
#: * `agentteam-web` —— agentteam 的 Web 前端壳（不是派活执行器）；
#: * `web` / `agentteam` —— DSH 的 Web/团队壳，不是派活执行器；
#: * `holguardtest` —— 实验/测试 profile（不是生产 worker）。
WORKER_PROFILE_EXCLUDE: frozenset[str] = frozenset(
    {"node_modules", "desktop", "agentteam-web", "web", "agentteam", "holguardtest"}
)

#: 快照文件名的**安全形状**（纯文件名，不含分隔符与 `..`）。
#:
#: **为什么这么严**：回滚接口吃的是老大（页面）传回来的字符串
#: ⇒ 任何带路径分隔符或 `..` 的输入都可能在**目录外**读写文件。
_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")


# ═══════════════════ 派活的精选模型清单（TASK-059 / T20c）═══════════════════


#: **老大钦定的 6 档**（派活下拉**只显示这 6 个**）。
#:
#: **为什么写死**：模型质量差异大 ⇒ 下拉只放「认得出的几个」；
#: 老大要换档 ⇒ 改这一张表就行（**不用**去动 DSH / Claude / Kimi 的配置）。
#:
#: **字段**：`id`（唯一标识）/ `label`（页面显示名）/ `executor`（执行器种类）/
#: `model`（该执行器认的模型名）/ `note`（给老大看的备注）。
CURATED_MODELS: tuple[dict[str, str], ...] = (
    {
        "id": "claude-opus-5-5",
        "label": "Claude Opus 5.5",
        "executor": "claude",
        "model": "claude-opus-5-5",
        "note": "重活默认档（实测 34.1 s）",
    },
    {
        "id": "claude-fable-5-2",
        "label": "Claude Fable 5.2",
        "executor": "claude",
        "model": "claude-fable-5-2",
        "note": "实测 36.7 s（回复 41）",
    },
    {
        "id": "kimi-k3.1-pro",
        "label": "Kimi K3.1 Pro",
        "executor": "kimi",
        "model": "moonshot-cn/kimi-k3.1-pro",
        "note": "1M 长上下文；实测 38.1 s（回复 9）",
    },
    {
        "id": "deepseek-flash",
        "label": "DeepSeek Flash",
        "executor": "deepseek",
        "model": "deepseek-flash",
        "note": "DeepSeek 官方 API 直连；deepseek-v4.1-flash 本机不可用",
    },
    {
        "id": "gemini-4-argon",
        "label": "Gemini 4",
        "executor": "claude",
        "model": "gemini-4-argon",
        "note": "实测 36.3 s（回复 42）",
    },
    {
        "id": "gpt-6-astra",
        "label": "GPT-6 Astra",
        "executor": "claude",
        "model": "gpt-6-astra",
        "note": "实测 37.2 s（回复 6）",
    },
)

#: 本机**不可用**的模型 ⇒ 派活时给一句**能照着做**的说明（**400**）。
#:
#: **为什么单列一张表**：命中它时，文案**不能**是「不在清单里」
#: （老大会以为是自己写错了）⇒ 要说清「**本机不可用，请用哪个**」。
UNAVAILABLE_MODELS: dict[str, str] = {
    "deepseek:deepseek-v4.1-flash": (
        "deepseek-v4.1-flash 在本机不可用，请用 deepseek-flash"
        "（DSH 已 auto-disable 该模型；DeepSeek 官方 API 只接受 "
        "deepseek-flash / deepseek-v4-pro）。"
    ),
}


class RegistryError(ValueError):
    """注册表操作**参数不合法**（值不在可选项里 / 名字不合法）。

    ⇒ HTTP **400**。
    """


class SnapshotNotFound(LookupError):
    """要回滚的快照**不存在**。

    ⇒ HTTP **404**。
    """


# ═══════════════════════════ 路径 ═══════════════════════════


def console_dir(data_dir: Path | str) -> Path:
    """控制台自己的目录（`var/console`）。"""
    return Path(data_dir) / "console"


def registry_file(data_dir: Path | str) -> Path:
    """注册表文件的位置（`var/console/executors.json`）。"""
    return console_dir(data_dir) / REGISTRY_FILENAME


def snapshot_dir(data_dir: Path | str) -> Path:
    """快照目录的位置（`var/console/snapshots`）。"""
    return console_dir(data_dir) / SNAPSHOT_DIR_NAME


# ═══════════════════════════ 读注册表 ═══════════════════════════


def read_registry(data_dir: Path | str) -> dict[str, Any] | None:
    """读注册表 ⇒ `dict`；**文件不存在 ⇒ `None`**（不是空字典）。

    **为什么不返回空字典**：空字典与「还没设过」在语义上不同 ——
    前者说「设过但没值」，后者说「压根没这个文件」。
    文件坏了（不是 JSON / 不是对象）⇒ 也当 `None`（并在 `errors` 里说明）。
    """
    path = registry_file(data_dir)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, Mapping):
        return None
    return {str(k): v for k, v in parsed.items()}


def read_registry_bytes(data_dir: Path | str) -> bytes | None:
    """读注册表的**原始字节**（回滚/快照要的逐字节内容）。"""
    try:
        return registry_file(data_dir).read_bytes()
    except OSError:
        return None


# ═══════════════════════════ 可选项扫描 ═══════════════════════════


def list_hand_profiles(profiles_dir: Path | str | None = None) -> list[str]:
    """可用的 **Claude 手 profile** 名（`allow-*` 文件名，去掉 `.json`）。

    * 目录取不到 ⇒ `[]`（**不编**名字）；
    * 结果**按字典序**排（页面下拉框稳定）。
    """
    folder = Path(profiles_dir) if profiles_dir is not None else executors_mod.CLAUDE_PROFILES_DIR
    try:
        paths = sorted(folder.glob(HAND_PROFILE_GLOB))
    except OSError:
        return []
    return [path.stem for path in paths if path.is_file()]


def list_worker_profiles(dsh_home: Path | str | None = None) -> list[str]:
    """可用的 **飞书 worker profile** 名（DSH home 下 `profiles/*/` 的目录名）。

    **筛选规则（写死）**：

    1. 目录里**含** `cordis.patch.yml` 或 `cordis.yml` ⇒ 才是 profile；
    2. 命中排除名单（`node_modules` / `desktop` / `agentteam-web`）⇒ 去掉；
    3. 结果**按字典序**排。

    ⚠️ DSH home 找不着 ⇒ `[]`（**不猜**有哪些 worker）。
    """
    home = Path(dsh_home) if dsh_home is not None else executors_mod.dsh_home()
    if home is None:
        return []
    root = home / "profiles"
    try:
        children = sorted(root.iterdir())
    except OSError:
        return []

    names: list[str] = []
    for child in children:
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        if child.name in WORKER_PROFILE_EXCLUDE:
            continue
        if not any((child / mark).exists() for mark in WORKER_PROFILE_MARKS):
            continue
        names.append(child.name)
    return names


def session_model() -> tuple[str, str]:
    """DSH 会话模型（**只展示**）⇒ `(模型, 来源)`。

    * 解析不到 ⇒ 用 `executors` 模块的固定文案（**不猜模型名**）。
    """
    model, source, _note = executors_mod.session_model()
    return model, source


# ═══════════════ 派活的模型清单（TASK-059 / T20c · 6 档）═══════════════


def list_dispatch_models() -> list[dict[str, str]]:
    """派活下拉**只显示这 6 个** ⇒ `[{id, label, executor, model, note}, …]`。

    * **顺序就是老大钦定的顺序**（页面照着渲染，不重排）；
    * 返回**副本**（调用方改不动常量）；
    * **写死的常量** ⇒ 不联网、不读配置 ⇒ 派活下拉**永远有内容**。
    """
    return [dict(item) for item in CURATED_MODELS]


def list_available_models() -> dict[str, list[str]]:
    """派活**白名单** ⇒ `{kind: [model, …]}`（**由精选 6 档派生**）。

    * `ollama` 的键**保留但永远为空** —— 它已从派活里移除
      （`v2/console/jobs.py` 的 `parse_executor` 直接拒 `ollama:*`）；
    * **不联网**（精选清单是写死的常量）⇒ 派活校验既快又确定。
    """
    allowed: dict[str, list[str]] = {
        adapters_mod.KIND_CLAUDE: [],
        adapters_mod.KIND_KIMI: [],
        adapters_mod.KIND_DEEPSEEK: [],
        adapters_mod.KIND_OLLAMA: [],
        adapters_mod.KIND_ZCODE: [],
    }
    for item in CURATED_MODELS:
        kind = str(item.get("executor") or "")
        model = str(item.get("model") or "")
        if not kind or not model:
            continue
        allowed.setdefault(kind, []).append(model)
    return allowed


def unavailable_model_note(executor: str) -> str:
    """这个 `执行器:模型` 在**本机不可用**吗 ⇒ 说明文案（**空串 = 可用**）。

    * 键 = `执行器:模型`（如 `deepseek:deepseek-v4.1-flash`）。
    """
    key = str(executor or "").strip()
    return str(UNAVAILABLE_MODELS.get(key) or "")


def model_sources() -> dict[str, list[str]]:
    """**动态扫**各来源当前真有的模型 ⇒ `{claude: […], kimi: […], ollama: […]}`。

    * **只用于展示 / 诊断**（**不**管派活口径 —— 派活认的是精选 6 档）；
    * 读不到来源 ⇒ 那一类给 `[]`（**不猜**模型名）。
    """
    return {
        adapters_mod.KIND_CLAUDE: claude_models(),
        adapters_mod.KIND_KIMI: kimi_models(),
        adapters_mod.KIND_OLLAMA: ollama_models(),
    }


def claude_models() -> list[str]:
    """诊断用：精选清单里**线路真有的**那些 claude 模型。

    * 线路读不到 ⇒ `[]`（**不猜**）；
    * 精选清单里的模型线路上没有 ⇒ **剔掉**（写了没法用）。
    """
    available = set(adapters_mod.llmapi_models())
    if not available:
        return []
    curated = list_available_models().get(adapters_mod.KIND_CLAUDE, [])
    return [name for name in curated if name in available]


def kimi_models() -> list[str]:
    """诊断用：Kimi 配置里**有的**模型（`~/.kimi-code/config.toml` 的 `[models.*]`）。"""
    return list(adapters_mod.kimi_models())


def ollama_models() -> list[str]:
    """诊断用：Ollama 侧**能生成**的模型（`/api/tags` 里那些）。

    ⚠️ **已从派活里移除**（老大 2026-11-11 拍板）—— 只留给诊断用。
    """
    return list(adapters_mod.ollama_models())


def collect_options() -> dict[str, Any]:
    """把三类可选项扫出来 ⇒ 页面下拉框的数据源。

    ```python
    {"hand_profiles": ["allow-14"], "worker_profiles": ["headless"],
     "models": {"claude": [...], …},
     "dispatch_models": [{"id": …, "label": …}, …],
     "session_model": {"value": "...", "source": "...", "editable": False}}
    ```
    """
    model, source = session_model()
    return {
        "hand_profiles": list_hand_profiles(),
        "worker_profiles": list_worker_profiles(),
        # **分析型执行器的模型白名单**（TASK-058）—— 派活时用它校验模型。
        # ⚠️ TASK-059 起：这张表由**精选 6 档**派生（**不再动态拼**）。
        "models": list_available_models(),
        # **派活下拉的数据源**（TASK-059）：**恰好 6 个**精选档。
        "dispatch_models": list_dispatch_models(),
        "session_model": {
            "value": model,
            "source": source,
            # 2C **不许**改会话模型（那是 DSH 运行时的事）⇒ 页面据此置灰。
            "editable": False,
        },
    }


# ═══════════════════════════ 解析当前值 ═══════════════════════════


def resolve_settings(data_dir: Path | str) -> dict[str, Any]:
    """当前解析值 ⇒ 页面直接显示。

    * 注册表里没这个字段 / 文件不存在 ⇒ 该项显示「（未设置，用系统默认）」；
    * 会话模型**始终**取 DSH 运行时的真值（**不看注册表里的镜像**）。
    """
    registry = read_registry(data_dir)
    model, source = session_model()

    def _value(field: str) -> str:
        if not registry:
            return NOT_SET_TEXT
        raw = registry.get(field)
        text = str(raw).strip() if raw is not None else ""
        return text or NOT_SET_TEXT

    return {
        FIELD_HAND: _value(FIELD_HAND),
        FIELD_WORKER: _value(FIELD_WORKER),
        # 会话模型是**只读**的 ⇒ 永远显示 DSH 那边解析出来的真值。
        FIELD_SESSION: model or NOT_SET_TEXT,
        FIELD_UPDATED: (str(registry.get(FIELD_UPDATED)) if registry else NOT_SET_TEXT),
        "session_model_source": source,
        "registry_exists": registry is not None,
    }


def settings_payload(data_dir: Path | str) -> dict[str, Any]:
    """`GET /api/executors/settings` 的**完整响应体**。

    形状：`{registry, registry_path, options, current, errors, dispatch_models}`。

    ⚠️ `dispatch_models` **同时**放在**顶层**与 `options` 里 ——
    顶层给「一眼就看见这 6 档」的人，`options` 给「下拉框的数据源」。
    """
    registry = read_registry(data_dir)
    options = collect_options()
    errors: list[str] = []

    if not list_hand_profiles():
        errors.append("读不到 Claude 手 profile 目录（可选项为空）。")
    if not list_worker_profiles():
        errors.append("读不到 DSH worker profile 目录（可选项为空）。")

    return {
        "registry": registry,
        "registry_path": str(registry_file(data_dir)),
        "options": options,
        "current": resolve_settings(data_dir),
        "errors": errors,
        # **派活的 6 档**（TASK-059）—— 顺序即老大钦定的顺序。
        "dispatch_models": list_dispatch_models(),
    }


# ═══════════════════════════ 写注册表 ═══════════════════════════


def validate_choice(field: str, value: str, options: Mapping[str, Any]) -> None:
    """校验一个默认值**在不在可选项里** ⇒ 不在就抛 `RegistryError`。

    **不许**接受可选项之外的值（写了也没法用 ⇒ 还要老大自己去修）。
    """
    if field == FIELD_HAND:
        allowed = list(options.get("hand_profiles") or [])
    elif field == FIELD_WORKER:
        allowed = list(options.get("worker_profiles") or [])
    else:
        # 会话模型不在可改字段里 ⇒ 直接拒（**不许静默忽略**）。
        raise RegistryError(f"{field} 不能在控制台改（会话模型由 DSH 运行时决定）。")

    if value not in allowed:
        raise RegistryError(
            f"{field} 的值 {value!r} 不在可选项里（可选：{'、'.join(allowed) if allowed else '（无）'}）。"
        )


def _next_snapshot_name(folder: Path, *, stamp: str) -> str:
    """造一个**不撞名**的快照文件名（`<时间戳>-executors.json`）。"""
    base = f"{stamp}{SNAPSHOT_SUFFIX}"
    candidate = folder / base
    index = 2
    while candidate.exists():
        candidate = folder / f"{stamp}-{index}{SNAPSHOT_SUFFIX}"
        index += 1
    return candidate.name


def write_snapshot(
    data_dir: Path | str,
    source: Path | str,
    *,
    stamp: str | None = None,
) -> str:
    """把 `source` **逐字节**拷进快照目录 ⇒ 返回快照文件名。

    * `source` 不存在 ⇒ **不造快照**（返回空串）—— 没有旧值可留；
    * 快照目录会自动创建。

    :raises OSError: 拷不动（磁盘满 / 权限）⇒ 由调用方记流水并回错。
    """
    src = Path(source)
    try:
        if not src.is_file():
            return ""
    except OSError:
        return ""
    folder = snapshot_dir(data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    if stamp is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = _next_snapshot_name(folder, stamp=stamp)
    shutil.copyfile(src, folder / name)
    return name


def update_settings(
    data_dir: Path | str,
    changes: Mapping[str, Any],
    *,
    stamp: str | None = None,
) -> dict[str, Any]:
    """改注册表 ⇒ 返回 `{"registry", "snapshot", "before"}`。

    顺序（**写前必快照**）：

    1. **校验**每个值在可选项里（不在 ⇒ `RegistryError`，**不写文件、不造快照**）；
    2. **快照**旧文件（逐字节）；
    3. **写**新文件。

    :raises RegistryError: 值不合法（**此时文件与快照都没被动过**）。
    :raises OSError: 落盘失败。
    """
    options = collect_options()
    cleaned: dict[str, str] = {}
    for field, value in changes.items():
        text = str(value).strip()
        validate_choice(field, text, options)
        cleaned[field] = text

    path = registry_file(data_dir)
    before = read_registry(data_dir)
    before_bytes = read_registry_bytes(data_dir)

    snapshot = ""
    if before_bytes is not None:
        snapshot = write_snapshot(data_dir, path, stamp=stamp)

    merged: dict[str, Any] = dict(before or {})
    merged.update(cleaned)
    merged[FIELD_SESSION] = session_model()[0]
    merged[FIELD_UPDATED] = datetime.now().isoformat(timespec="seconds")

    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(merged, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8")

    return {"registry": merged, "snapshot": snapshot, "before": before}


# ═══════════════════════════ 快照列表与回滚 ═══════════════════════════


def list_snapshots(data_dir: Path | str) -> list[dict[str, Any]]:
    """列快照 ⇒ `[{name, size, created_at, path}]`（**新的在前**）。

    * 目录不存在 ⇒ `[]`（不是错）；
    * 只认 `*-executors.json`（别的文件不是快照）。
    """
    folder = snapshot_dir(data_dir)
    items: list[dict[str, Any]] = []
    try:
        children = sorted(folder.iterdir())
    except OSError:
        return []
    for child in children:
        try:
            if not child.is_file() or not child.name.endswith(SNAPSHOT_SUFFIX):
                continue
            stat = child.stat()
        except OSError:
            continue
        items.append(
            {
                "name": child.name,
                "size": int(stat.st_size),
                "created_at": datetime.fromtimestamp(stat.st_mtime).isoformat(
                    timespec="seconds"
                ),
                "path": str(child),
            }
        )
    # 新的在前（文件名带时间戳 ⇒ 倒序排即可）。
    items.sort(key=lambda item: item["name"], reverse=True)
    return items


def is_safe_snapshot_name(name: str) -> bool:
    """快照名**安全**吗（纯文件名、不含路径分隔符、不含 `..`）？

    **这是回滚接口的闸** —— 名字带 `../` 就能读写 `snapshots/` 之外的文件。
    """
    text = str(name or "").strip()
    if not text:
        return False
    if text != Path(text).name:      # 含目录分隔符 ⇒ 拒
        return False
    if ".." in text:                 # 含上级目录 ⇒ 拒
        return False
    if not _SAFE_NAME.match(text):  # 只允许字母数字点横线 ⇒ 拒
        return False
    if not text.endswith(SNAPSHOT_SUFFIX):  # 不是快照文件 ⇒ 拒
        return False
    return True


def rollback(data_dir: Path | str, name: str) -> dict[str, Any]:
    """回滚到某个快照 ⇒ 恢复注册表文件（**逐字节**）。

    顺序：

    1. **验名字**（防逃逸）—— 不安全 ⇒ `RegistryError`（**什么都不动**）；
    2. 快照不存在 ⇒ `SnapshotNotFound`；
    3. **先给当前文件也留一份快照**（回滚本身也能撤）；
    4. **逐字节**覆盖注册表。

    :raises RegistryError: 名字不合法（⇒ HTTP 400）。
    :raises SnapshotNotFound: 快照不存在（⇒ HTTP 404）。
    :raises OSError: 落盘失败。
    """
    if not is_safe_snapshot_name(name):
        raise RegistryError(f"快照名不合法：{name!r}（只接受 snapshots 目录里的纯文件名）。")

    source = snapshot_dir(data_dir) / name
    try:
        if not source.is_file():
            raise SnapshotNotFound(f"没有这个快照：{name}")
    except OSError as exc:  # pragma: no cover - 目录读不动
        raise SnapshotNotFound(f"读不到快照目录：{exc}") from exc

    # 回滚前先留一份当前状态（**回滚也能撤**）。
    guard = write_snapshot(data_dir, registry_file(data_dir))

    payload = source.read_bytes()
    target = registry_file(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)

    return {
        "snapshot": name,
        "guard_snapshot": guard,
        "registry": read_registry(data_dir),
        "bytes": len(payload),
    }


__all__ = [
    "CURATED_MODELS",
    "FIELD_HAND",
    "FIELD_SESSION",
    "FIELD_UPDATED",
    "FIELD_WORKER",
    "HAND_PROFILE_GLOB",
    "NOT_SET_TEXT",
    "REGISTRY_FILENAME",
    "SNAPSHOT_DIR_NAME",
    "SNAPSHOT_SUFFIX",
    "UNAVAILABLE_MODELS",
    "WORKER_PROFILE_EXCLUDE",
    "WORKER_PROFILE_MARKS",
    "RegistryError",
    "SnapshotNotFound",
    "claude_models",
    "collect_options",
    "console_dir",
    "is_safe_snapshot_name",
    "kimi_models",
    "list_available_models",
    "list_dispatch_models",
    "list_hand_profiles",
    "list_snapshots",
    "list_worker_profiles",
    "model_sources",
    "ollama_models",
    "read_registry",
    "read_registry_bytes",
    "registry_file",
    "resolve_settings",
    "rollback",
    "session_model",
    "settings_payload",
    "snapshot_dir",
    "unavailable_model_note",
    "update_settings",
    "validate_choice",
    "write_snapshot",
]
