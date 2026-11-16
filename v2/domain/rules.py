"""`rules.json` 校验 —— **逐条移植** autoloop `protocol/rules.ts`（185 行）。

真源：`vendor/autoloop-contract/rules.ts`（read-only 冻结件）。
**移植纪律**：

* 校验规则、错误语义、错误文案**逐条照搬**（中文文案保持一致）——
  上游改文案，V2 跟着改；上游改规则，这里也要改。
* **不重抄枚举**：能��契约/真源推的就推。
  * `ACCESS` / `TELLS` / `ID` / `TYPE_PATTERN` / `ASK_FIRST` 在 `rules.ts` 里是常量
    ⇒ 本模块照搬（它们是**上游校验规则本身**，不是 V2 的数据形状枚举）。
  * `SCHEDULE`（保留来源名）来自 autoloop `kernel/rules.ts` 的 `export const SCHEDULE = "schedule"`。
* cron 语义（`parseCron` / `nextRun`）移植 autoloop `kernel/cron.ts`（五字段 cron）。
* 时区校验用 `v2/domain/tz.py`（本机没 IANA 库 ⇒ 有兜底）。

**关于 `window` / `precheck` / `mix`**：这三个是**点将台派单语义**
（`vendor/djt-contract/dispatch.schema.json` + `派单规范.md` §2），
autoloop 的 `rules.ts` 里**没有** ⇒ 它们走**派单契约**校验，不塞进本模块的
rules 结构（`rules.json` 是 autoloop 的形状，别混两套）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .tz import is_valid_timezone

#: autoloop `kernel/rules.ts`：`export const SCHEDULE = "schedule"`（保留的来源编号）。
SCHEDULE = "schedule"

#: rules.ts 的常量 —— 校验规则本身，逐条照搬。
ACCESS = ("read", "edit", "full")
TELLS = ("always", "needed", "never")
ID = re.compile(r"^[a-z][a-z0-9-]*$")
TYPE_PATTERN = re.compile(r"^(\*|[a-z][a-z0-9_.-]{0,63}(\.\*)?)$")
#: 七类中文项 —— **原样保留**（派单规范 §2 与 autoloop rules.ts 一致）。
ASK_FIRST = ("删数据", "停服", "花钱", "对外发消息", "改产品方向", "新建或轮换密钥", "修改权限")
NOT_EMPTY = "不能为空"
ID_WORDS = "只能用小写字母、数字和 -"

#: cron 各字段的取值范围（autoloop `kernel/cron.ts` 的 LOWEST/HIGHEST）。
_CRON_LOWEST = (0, 0, 1, 1, 0)
_CRON_HIGHEST = (59, 23, 31, 12, 7)
#: 「远到足够覆盖一个闰日」的搜索视界（kernel/cron.ts 的 HORIZON，单位天）。
_CRON_HORIZON_DAYS = 8 * 366

_CRON_FIELD = re.compile(r"^(\*|(\d+)(?:-(\d+))?)(?:/(\d+))?$")


class RulesError(ValueError):
    """`rules.json` 有问题。

    **错误语义照搬 upstream**：`issues` 逐条列出，每条指明**位置**
    （如「规则「xxx」的 when 缺少 source」）。
    """

    def __init__(self, issues: Sequence[str]) -> None:
        self.issues = list(issues)
        super().__init__("rules.json 有问题：\n" + "\n".join(self.issues))


# ─── 基础检查器（照搬 rules.ts 的 Check 类型）──────────────────────────────


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _is_object(value: Any) -> bool:
    return isinstance(value, dict)


def _is_words(value: Any) -> bool:
    return isinstance(value, list) and all(_is_text(item) for item in value)


def _is_some_words(value: Any) -> bool:
    return _is_words(value) and len(value) > 0


def _is_id(value: Any) -> bool:
    return isinstance(value, str) and bool(ID.match(value))


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_types(value: Any) -> bool:
    return _is_some_words(value) and all(TYPE_PATTERN.match(item) for item in value)


def _is_key_of(table: Mapping[str, Any]) -> Callable[[Any], bool]:
    def check(value: Any) -> bool:
        return isinstance(value, str) and value in table

    return check


# ─── cron（移植 autoloop kernel/cron.ts）──────────────────────────────────


@dataclass(frozen=True)
class Cron:
    """五字段 cron 的解析结果（形状照 kernel/cron.ts）。"""

    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    any_day: bool
    any_weekday: bool


def _cron_field(text: str, low: int, high: int) -> set[int] | None:
    """解析一个 cron 字段；不合法返回 `None`（照搬 kernel/cron.ts 的 `field`）。"""
    values: set[int] = set()
    for part in text.split(","):
        match = _CRON_FIELD.match(part)
        if not match:
            return None
        all_, from_, to_, step = match.groups()
        if all_ == "*":
            start = low
        else:
            start = int(from_)
        if all_ == "*":
            end = high
        elif to_ is not None:
            end = int(to_)
        elif step is not None:
            end = high
        else:
            end = start
        by = 1 if step is None else int(step)
        if start < low or end > high or start > end or by < 1:
            return None
        values.update(range(start, end + 1, by))
    return values


def parse_cron(text: Any) -> Cron | None:
    """解析五字段 cron；不合法返回 `None`（照搬 kernel/cron.ts 的 `parseCron`）。

    与上游一致的口径：**日**与**星期**都给时取其一（cron 惯例），
    任何一个是 `*` 时两个都要匹配。
    """
    if not isinstance(text, str):
        return None
    parts = text.strip().split()
    if len(parts) != 5:
        return None
    sets = [_cron_field(part, _CRON_LOWEST[i], _CRON_HIGHEST[i]) for i, part in enumerate(parts)]
    if any(s is None for s in sets):
        return None
    minutes, hours, days, months, weekdays = (set(s) for s in sets)  # type: ignore[misc]
    # 0 和 7 都是周日（上游：weekdays.delete(7); weekdays.add(0)）。
    if 7 in weekdays:
        weekdays.discard(7)
        weekdays.add(0)
    return Cron(
        minutes=frozenset(minutes),
        hours=frozenset(hours),
        days=frozenset(days),
        months=frozenset(months),
        weekdays=frozenset(weekdays),
        any_day=parts[2].startswith("*"),
        any_weekday=parts[4].startswith("*"),
    )


def cron_never_comes(cron: Cron, *, now: float, timezone: str) -> bool:
    """这条 cron 会不会**永远不会到来**（上游 `nextRun(...) === null` 的判定）。

    上游用 `Intl.DateTimeFormat` 取时区墙上时钟；本机 Python 没有 IANA 库时
    **算不出偏移** ⇒ 此时**不判"永远不会到来"**（只判"cron 格式非法"）。
    理由：宁可少报一条问题，也不误杀一条合法规则；时区可用时该判定会自动生效。
    """
    from .tz import ZoneUnavailable, zone  # 局部导入：避免 import 期就要求时区库

    try:
        tz = zone(timezone)
    except (ZoneUnavailable, ValueError, KeyError):
        return False

    import datetime as _dt

    moment = _dt.datetime.fromtimestamp(now, tz)
    # 必须从**本地午夜**起算；把本地日期直接挂 UTC 会整整错开时区偏移。
    start_local = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    for day_index in range(_CRON_HORIZON_DAYS):
        date = start_local + _dt.timedelta(days=day_index)
        if date.month not in cron.months:
            continue
        on_day = date.day in cron.days
        on_weekday = date.weekday() in cron.weekdays
        # 上游口径：任一个是 * 时两个都要匹配，否则取其一。
        if not (on_day and on_weekday if (cron.any_day or cron.any_weekday) else on_day or on_weekday):
            continue
        for hour in sorted(cron.hours):
            for minute in sorted(cron.minutes):
                candidate = date.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if candidate >= moment:
                    return False  # 找到一个将来会到来的时刻
    return True


# ─── 字段检查（照搬 rules.ts 的 checkFields）──────────────────────────────


@dataclass(frozen=True)
class _Field:
    name: str
    check: Callable[[Any], bool]
    problem: str
    optional: bool = False


def _check_fields(issues: list[str], where: str, value: Any, spec: Sequence[_Field]) -> None:
    """每个字段都在、且格式正确，**且没有别的字段**（拼错的字段会被静默忽略 ⇒ 必须拒）。"""
    if not _is_object(value):
        issues.append(f"{where}要是一个对象")
        return
    for spec_field in spec:
        if spec_field.name not in value:
            if not spec_field.optional:
                issues.append(f"{where}缺少 {spec_field.name}")
        elif not spec_field.check(value[spec_field.name]):
            issues.append(f"{where}的 {spec_field.name} {spec_field.problem}")
    for name in value:
        if not any(known.name == name for known in spec):
            issues.append(f"{where}有不认识的字段 {name}")


def _name_of(entry: Any) -> str:
    if _is_object(entry) and isinstance(entry.get("name"), str):
        return entry["name"]
    return ""


# ─── 规则结构 ─────────────────────────────────────────────────────────────


@dataclass
class Rule:
    """一条规则（照搬 autoloop `kernel/rules.ts` 的 `Rule` 类型）。"""

    name: str
    when: dict[str, Any]
    to: str
    cwd: str
    skill: str | None = None
    prompt: str | None = None
    group: str = ""
    parallel: int | None = None
    tell: str = "needed"
    emits: dict[str, Any] | None = None


@dataclass
class Rules:
    """一份解析好的 `rules.json`（照搬 autoloop `kernel/rules.ts` 的 `Rules` 类型）。"""

    timezone: str
    ask_first: list[str]
    sources: dict[str, dict[str, Any]]
    agents: dict[str, dict[str, Any]]
    channels: dict[str, dict[str, Any]]
    rules: list[Rule]
    elsewhere: list[dict[str, Any]] = field(default_factory=list)

    def rule_for_source(self, source: str, event_type: str) -> Rule | None:
        """按 `when.source` + `when.types` 找规则（上游 `typeMatches` 的口径）。

        类型匹配：**精确匹配** / `*` 全匹配 / `前缀.*` 前缀匹配。
        """
        for rule in self.rules:
            when = rule.when
            if when.get("source") != source:
                continue
            if "cron" in when:
                continue  # 定时规则不吃事件
            types = when.get("types") or []
            if any(_type_matches(pattern, event_type) for pattern in types):
                return rule
        return None


def _type_matches(pattern: str, event_type: str) -> bool:
    """上游 `kernel/rules.ts` 的 `typeMatch` 口径。"""
    if pattern == "*":
        return True
    if pattern == event_type:
        return True
    if pattern.endswith(".*") and event_type.startswith(pattern[:-1]):
        return True
    return False


# ─── 主入口（照搬 rules.ts 的 parseRules）─────────────────────────────────


def parse_rules(
    json_text: str | bytes,
    *,
    now: float,
    timezone: str,
) -> Rules:
    """解析并校验一份 `rules.json`；不合法就抛 `RulesError`（`issues` 逐条）。

    参数与上游 `parseRules(json, now, timezone)` 一一对应。
    """
    if isinstance(json_text, bytes):
        json_text = json_text.decode("utf-8-sig")
    try:
        parsed = json.loads(json_text)
    except json.JSONDecodeError as exc:
        raise RulesError([f"不是 JSON：{exc}"]) from None

    issues: list[str] = []
    _check_fields(
        issues,
        "rules.json ",
        parsed,
        [
            _Field("timezone", is_valid_timezone, "不是有效的时区", optional=True),
            _Field("askFirst", _is_words, "要是文字的列表", optional=True),
            _Field("sources", _is_object, "要是一个对象"),
            _Field("agents", _is_object, "要是一个对象"),
            _Field("channels", _is_object, "要是一个对象", optional=True),
            _Field("rules", lambda v: isinstance(v, list), "要是一个列表"),
            _Field("elsewhere", lambda v: isinstance(v, list), "要是一个列表", optional=True),
        ],
    )
    if issues:
        raise RulesError(issues)

    rules = parsed
    rules.setdefault("timezone", timezone)
    rules.setdefault("askFirst", list(ASK_FIRST))
    rules.setdefault("channels", {})
    rules.setdefault("elsewhere", [])

    # 上游：保留来源名不能被占用（定时用规则的 cron，不走来源）。
    if SCHEDULE in rules["sources"]:
        issues.append(f"来源 {SCHEDULE} 是保留的，定时用规则的 cron")

    for source_id, source in rules["sources"].items():
        if not ID.match(source_id):
            issues.append(f"来源的编号{ID_WORDS}：{source_id}")
        _check_fields(
            issues,
            f"来源 {source_id} ",
            source,
            [
                _Field("name", _is_text, NOT_EMPTY),
                _Field("adapter", _is_text, NOT_EMPTY, optional=True),
            ],
        )
    # 上游：定时来源是**自动补上**的（不是用户写的）。
    rules["sources"][SCHEDULE] = {"name": "定时"}

    for channel_id, channel in rules["channels"].items():
        if not ID.match(channel_id):
            issues.append(f"通道的编号{ID_WORDS}：{channel_id}")
        _check_fields(
            issues,
            f"通道 {channel_id} ",
            channel,
            [
                _Field("name", _is_text, NOT_EMPTY),
                _Field("answerers", _is_words, "要是文字的列表", optional=True),
                _Field("links", lambda v: isinstance(v, bool), "要是 true 或 false", optional=True),
            ],
        )

    for agent_id, agent in rules["agents"].items():
        if not ID.match(agent_id):
            issues.append(f"Agent 的编号{ID_WORDS}：{agent_id}")
        _check_fields(
            issues,
            f"Agent {agent_id} ",
            agent,
            [
                _Field("name", _is_text, NOT_EMPTY),
                _Field("worker", _is_id, ID_WORDS),
                _Field("use", _is_id, ID_WORDS),
                _Field("model", _is_text, NOT_EMPTY, optional=True),
                _Field("effort", _is_text, NOT_EMPTY, optional=True),
                _Field("access", lambda v: v in ACCESS, f"只能是 {'、'.join(ACCESS)}", optional=True),
                _Field(
                    "command",
                    _is_some_words,
                    "要是命令行的列表",
                    optional=not _is_object(agent) or agent.get("use") != "command",
                ),
                _Field("timeout", _is_count, "要是正整数（分钟）", optional=True),
            ],
        )
        if _is_object(agent):
            agent.setdefault("access", "edit")

    names: set[str] = set()
    parsed_rules: list[Rule] = []
    for raw_rule in rules["rules"]:
        parsed_rules.append(_check_rule(issues, rules, raw_rule, names, now=now))
    if issues:
        raise RulesError(issues)

    limits: dict[str, int | None] = {}
    for rule in parsed_rules:
        group = rule.group
        parallel = rule.parallel
        if group in limits and limits[group] != parallel:
            issues.append(f"组「{group}」里的规则 parallel 要一致")
        limits[group] = parallel

    for task in rules["elsewhere"]:
        name = _name_of(task)
        if name in names:
            issues.append(f"定时任务「{name}」和别的规则或定时任务重名")
        names.add(name)
        _check_fields(
            issues,
            f"定时任务「{name}」",
            task,
            [
                _Field("name", _is_text, NOT_EMPTY),
                _Field("source", _is_key_of(rules["sources"]), "不是已登记的来源"),
                _Field("to", _is_key_of(rules["agents"]), "不是已登记的 Agent"),
                _Field("cron", lambda v: parse_cron(v) is not None, "不是有效的 cron"),
                _Field("where", _is_text, NOT_EMPTY),
            ],
        )
    if issues:
        raise RulesError(issues)

    return Rules(
        timezone=rules["timezone"],
        ask_first=list(rules["askFirst"]),
        sources=rules["sources"],
        agents=rules["agents"],
        channels=rules["channels"],
        rules=parsed_rules,
        elsewhere=list(rules["elsewhere"]),
    )


def _check_rule(
    issues: list[str],
    rules: Mapping[str, Any],
    raw_rule: Any,
    names: set[str],
    *,
    now: float,
) -> Rule:
    """校验一条规则（照搬 rules.ts 的 `checkRule`）。"""
    name = _name_of(raw_rule)
    if name in names:
        issues.append(f"规则名「{name}」重复了")
    names.add(name)
    where = f"规则「{name}」"
    when = raw_rule.get("when") if _is_object(raw_rule) else None

    _check_fields(
        issues,
        where,
        raw_rule,
        [
            _Field("name", _is_text, NOT_EMPTY),
            _Field("when", _is_object, "要是一个对象"),
            _Field(
                "to",
                _is_key_of(rules["agents"]),
                f"不是已登记的 Agent：{raw_rule.get('to') if _is_object(raw_rule) else ''}",
            ),
            _Field("cwd", lambda v: isinstance(v, str) and v.startswith(("~/", "/")), "要是以 ~/ 或 / 开头的目录"),
            _Field("skill", _is_text, NOT_EMPTY, optional=True),
            _Field("prompt", _is_text, NOT_EMPTY, optional=True),
            _Field("group", _is_text, NOT_EMPTY, optional=True),
            _Field("parallel", _is_count, "要是正整数", optional=True),
            _Field("tell", lambda v: v in TELLS, f"只能是 {'、'.join(TELLS)}", optional=True),
            _Field("emits", _is_object, "要是一个对象", optional=True),
        ],
    )

    if _is_object(when) and "source" in when:
        _check_fields(
            issues,
            f"{where}的 when ",
            when,
            [
                _Field("source", _is_key_of(rules["sources"]), f"不是已登记的来源：{when.get('source')}"),
                _Field("types", _is_types, "要是事件类型的列表，可以用 x.* 或 *"),
            ],
        )
    elif _is_object(when):
        cron = parse_cron(when.get("cron"))
        if cron is not None and cron_never_comes(cron, now=now, timezone=rules["timezone"]):
            issues.append(f"{where}的定时永远不会到来：{when.get('cron')}")
        _check_fields(
            issues,
            f"{where}的 when ",
            when,
            [_Field("cron", lambda v: parse_cron(v) is not None, "不是有效的 cron")],
        )

    if not _is_object(raw_rule):
        return Rule(name=name, when={}, to="", cwd="")

    # 一条纯命令不需要 skill/prompt：轮询脚本也算一个 agent。
    if not raw_rule.get("skill") and not raw_rule.get("prompt"):
        agent = rules["agents"].get(raw_rule.get("to"))
        if not (_is_object(agent) and agent.get("use") == "command"):
            issues.append(f"{where}的 skill 和 prompt 至少写一个")

    emits = raw_rule.get("emits")
    if _is_object(emits):
        def emittable(value: Any) -> bool:
            return value != SCHEDULE and _is_key_of(rules["sources"])(value)

        _check_fields(
            issues,
            f"{where}的 emits ",
            emits,
            [
                _Field("source", emittable, f"不是已登记的来源：{emits.get('source')}"),
                _Field("types", _is_types, "要是事件类型的列表"),
            ],
        )

    return Rule(
        name=name,
        when=dict(when) if _is_object(when) else {},
        to=raw_rule.get("to", ""),
        cwd=raw_rule.get("cwd", ""),
        skill=raw_rule.get("skill"),
        prompt=raw_rule.get("prompt"),
        # 上游默认值：group 缺省 = 规则名；tell 缺省 = "needed"。
        group=raw_rule.get("group") or name,
        parallel=raw_rule.get("parallel"),
        tell=raw_rule.get("tell") or "needed",
        emits=dict(emits) if _is_object(emits) else None,
    )


def load_rules(path: str | Path, *, now: float, timezone: str) -> Rules:
    """从文件读 `rules.json` 再解析（可能是 BOM ⇒ utf-8-sig）。"""
    text = Path(path).read_text(encoding="utf-8-sig")
    return parse_rules(text, now=now, timezone=timezone)


def format_rules_issues(issues: Iterable[str]) -> str:
    """把 issues 拼成可读文本（回执/日志用）。"""
    return "\n".join(issues)
