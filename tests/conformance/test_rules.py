"""`rules.json` 校验测试（T1 · 移植 autoloop `rules.ts`）。

覆盖：

* **阳性**：vendor 里两套官方 recipe（feedback / browser-handoff）必须过。
* **阴性对照**（判据 §4.2 点名）：
  * `id` 用大写 ⇒ 报错**且错误信息指出位置**（移植 `rules.ts` 的原语义）；
  * 未登记的 Agent ⇒ 报错并点名；
  * 多余字段 ⇒ 报错（「有不认识的字段」）；
  * 缺必填字段 ⇒ 报错（「缺少」）；
  * `access` / `tell` 越界 ⇒ 报错；
  * `skill` 与 `prompt` 都没有 ⇒ 报错；
  * 保留来源名 `schedule` 被占用 ⇒ 报错。
* **时区兜底**（TASK-002）：Git 的 IANA 库候选路径必须覆盖两种 `git.exe` 落位；
  `cron_never_comes` 在 tzdata 可用时真算。

**判据要求「错误信息指出位置」** ⇒ 断言里直接查错误文案含位置前缀
（如「来源的编号」、`规则「xxx」`）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from v2.domain.rules import (
    ASK_FIRST,
    SCHEDULE,
    RulesError,
    cron_never_comes,
    parse_cron,
    parse_rules,
)
from v2.domain.tz import _candidate_tzpaths

REPO_ROOT = Path(__file__).resolve().parents[2]
RECIPES = REPO_ROOT / "vendor" / "autoloop-contract" / "examples" / "recipes"

NOW = 1_762_000_000.0  # 固定时间戳 ⇒ 用例可复现
DEFAULT_TZ = "Asia/Shanghai"

# Git for Windows 的两种 `git.exe` 落位（真身见 `_candidate_tzpaths` 的推导）。
GIT_CMD_LAYOUT = "C:/fake/Git/cmd/git.exe"  # cmd 批处理入口
GIT_MINGW64_LAYOUT = "C:/fake/Git/mingw64/bin/git.exe"  # mingw64 下的真 git


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def parse_text(payload: dict) -> "object":
    return parse_rules(json.dumps(payload, ensure_ascii=False), now=NOW, timezone=DEFAULT_TZ)


def minimal_rules(**overrides) -> dict:
    """一份最小的合法 rules.json（可覆写任意字段做阴性对照）。"""
    base = {
        "timezone": "Asia/Shanghai",
        "sources": {"feedback": {"name": "用户反馈"}},
        "agents": {
            "feedback-agent": {"name": "反馈维护 Agent", "worker": "my-computer", "use": "codex"}
        },
        "rules": [
            {
                "name": "处理用户反馈",
                "when": {"source": "feedback", "types": ["feedback.new"]},
                "to": "feedback-agent",
                "cwd": "~/code/my-project",
                "skill": "handle-feedback",
            }
        ],
    }
    base.update(overrides)
    return base


# ─── 阳性 ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "recipe", ["feedback", "browser-handoff"], ids=["feedback", "browser-handoff"]
)
def test_official_recipe_accepted(recipe: str) -> None:
    """vendor 里两套官方 recipe 必须过 —— 移植不许比上游严。"""
    text = (RECIPES / recipe / "rules.json").read_text(encoding="utf-8-sig")
    rules = parse_rules(text, now=NOW, timezone=DEFAULT_TZ)
    assert rules.rules, f"{recipe} recipe 解析后没有规则"


def test_default_ask_first_is_the_seven_chinese_items() -> None:
    """缺省 askFirst 必须是那七类中文项（原样保留）。"""
    rules = parse_text(minimal_rules())
    assert rules.ask_first == list(ASK_FIRST)
    assert len(rules.ask_first) == 7


def test_schedule_source_is_auto_registered() -> None:
    """上游会自动补上保留来源 `schedule`（定时用规则的 cron，不走来源）。"""
    rules = parse_text(minimal_rules())
    assert SCHEDULE in rules.sources
    assert rules.sources[SCHEDULE]["name"] == "定时"


def test_rule_defaults_group_and_tell() -> None:
    """缺省 group = 规则名；缺省 tell = "needed"。"""
    rules = parse_text(minimal_rules())
    rule = rules.rules[0]
    assert rule.group == "处理用户反馈"
    assert rule.tell == "needed"


def test_rule_lookup_by_source_and_type() -> None:
    """按 `when.source` + `when.types` 找规则；`x.*` 前缀匹配。"""
    rules = parse_text(
        minimal_rules(
            rules=[
                {
                    "name": "处理反馈",
                    "when": {"source": "feedback", "types": ["feedback.*"]},
                    "to": "feedback-agent",
                    "cwd": "~/p",
                    "skill": "s",
                }
            ]
        )
    )
    assert rules.rule_for_source("feedback", "feedback.new") is not None
    assert rules.rule_for_source("feedback", "other.new") is None


# ─── 阴性对照 ────────────────────────────────────────────────────────────


def test_uppercase_source_id_rejected_with_location() -> None:
    """**判据点名**：`id` 用大写 ⇒ 报错且**错误信息指出位置**。

    上游原文：`来源的编号只能用小写字母、数字和 -：<id>`
    """
    payload = minimal_rules(sources={"Feedback": {"name": "用户反馈"}})
    with pytest.raises(RulesError) as exc:
        parse_text(payload)
    joined = "\n".join(exc.value.issues)
    assert "来源的编号" in joined
    assert "Feedback" in joined


def test_uppercase_agent_id_rejected_with_location() -> None:
    """**判据点名**：Agent 的 `id` 用大写 ⇒ 报错且指出位置。"""
    payload = minimal_rules(
        agents={"FeedbackAgent": {"name": "A", "worker": "w", "use": "codex"}}
    )
    with pytest.raises(RulesError) as exc:
        parse_text(payload)
    joined = "\n".join(exc.value.issues)
    assert "Agent 的编号" in joined
    assert "FeedbackAgent" in joined


def test_unknown_agent_rejected_with_name() -> None:
    """未登记的 Agent ⇒ 报错并点名（上游原文含 Agent id）。"""
    payload = minimal_rules(
        rules=[
            {
                "name": "R",
                "when": {"source": "feedback", "types": ["feedback.new"]},
                "to": "nobody",
                "cwd": "~/p",
                "skill": "s",
            }
        ]
    )
    with pytest.raises(RulesError) as exc:
        parse_text(payload)
    joined = "\n".join(exc.value.issues)
    assert "不是已登记的 Agent" in joined
    assert "nobody" in joined


def test_unknown_field_rejected() -> None:
    """多余字段必须被拒（上游原文「有不认识的字段」）。"""
    payload = minimal_rules()
    payload["sources"]["feedback"]["nonsense"] = 1
    with pytest.raises(RulesError) as exc:
        parse_text(payload)
    joined = "\n".join(exc.value.issues)
    assert "不认识的字段 nonsense" in joined


def test_missing_required_field_rejected() -> None:
    """缺必填字段必须被拒（上游原文「缺少」）。"""
    payload = minimal_rules()
    del payload["sources"]
    with pytest.raises(RulesError) as exc:
        parse_text(payload)
    assert any("缺少 sources" in issue for issue in exc.value.issues)


def test_bad_access_rejected() -> None:
    """`access` 越界必须被拒。"""
    payload = minimal_rules(
        agents={
            "a": {"name": "A", "worker": "w", "use": "codex", "access": "root"}
        }
    )
    with pytest.raises(RulesError) as exc:
        parse_text(payload)
    assert any("只能是 read、edit、full" in issue for issue in exc.value.issues)


def test_bad_tell_rejected() -> None:
    """`tell` 越界必须被拒。"""
    payload = minimal_rules()
    payload["rules"][0]["tell"] = "maybe"
    with pytest.raises(RulesError) as exc:
        parse_text(payload)
    assert any("只能是 always、needed、never" in issue for issue in exc.value.issues)


def test_rule_without_skill_and_prompt_rejected() -> None:
    """既无 skill 又无 prompt ⇒ 报错（除非该 Agent 是 command 型）。"""
    payload = minimal_rules()
    del payload["rules"][0]["skill"]
    with pytest.raises(RulesError) as exc:
        parse_text(payload)
    assert any("skill 和 prompt 至少写一个" in issue for issue in exc.value.issues)


def test_reserved_schedule_source_rejected() -> None:
    """保留来源名 `schedule` 被占用 ⇒ 报错。"""
    payload = minimal_rules(
        sources={"feedback": {"name": "用户反馈"}, SCHEDULE: {"name": "我自己写的"}}
    )
    with pytest.raises(RulesError) as exc:
        parse_text(payload)
    assert any("是保留的" in issue for issue in exc.value.issues)


def test_duplicate_rule_name_rejected() -> None:
    """规则名重复必须被拒。"""
    rule = {
        "name": "同名",
        "when": {"source": "feedback", "types": ["feedback.new"]},
        "to": "feedback-agent",
        "cwd": "~/p",
        "skill": "s",
    }
    payload = minimal_rules(rules=[rule, dict(rule)])
    with pytest.raises(RulesError) as exc:
        parse_text(payload)
    assert any("重复了" in issue for issue in exc.value.issues)


def test_inconsistent_parallel_in_group_rejected() -> None:
    """同组规则的 `parallel` 不一致 ⇒ 报错。"""
    payload = minimal_rules(
        rules=[
            {
                "name": "R1",
                "group": "g",
                "parallel": 2,
                "when": {"source": "feedback", "types": ["feedback.new"]},
                "to": "feedback-agent",
                "cwd": "~/p",
                "skill": "s",
            },
            {
                "name": "R2",
                "group": "g",
                "parallel": 3,
                "when": {"source": "feedback", "types": ["feedback.new"]},
                "to": "feedback-agent",
                "cwd": "~/p",
                "skill": "s",
            },
        ]
    )
    with pytest.raises(RulesError) as exc:
        parse_text(payload)
    assert any("parallel 要一致" in issue for issue in exc.value.issues)


def test_not_json_rejected() -> None:
    """不是 JSON ⇒ 报错「不是 JSON」。"""
    with pytest.raises(RulesError) as exc:
        parse_rules("{not json", now=NOW, timezone=DEFAULT_TZ)
    assert any("不是 JSON" in issue for issue in exc.value.issues)


def test_bad_timezone_rejected() -> None:
    """非法时区必须被拒。"""
    payload = minimal_rules(timezone="Mars/Olympus")
    with pytest.raises(RulesError) as exc:
        parse_text(payload)
    assert any("不是有效的时区" in issue for issue in exc.value.issues)


def test_bad_event_type_pattern_rejected() -> None:
    """`when.types` 里不合法的类型必须被拒。"""
    payload = minimal_rules()
    payload["rules"][0]["when"]["types"] = ["Feedback.New"]
    with pytest.raises(RulesError) as exc:
        parse_text(payload)
    assert any("要是事件类型的列表" in issue for issue in exc.value.issues)


# ─── cron（移植 kernel/cron.ts）───────────────────────────────────────────


def test_parse_cron_basic() -> None:
    """五字段 cron 解析。"""
    cron = parse_cron("*/5 * * * *")
    assert cron is not None
    assert sorted(cron.minutes) == [0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55]


def test_parse_cron_sunday_seven_is_zero() -> None:
    """0 和 7 都是周日（上游口径）。"""
    cron = parse_cron("0 9 * * 7")
    assert cron is not None
    assert 0 in cron.weekdays
    assert 7 not in cron.weekdays


@pytest.mark.parametrize(
    "text", ["* * * *", "60 * * * *", "* 24 * * *", "a * * * *", "* * * * * *"]
)
def test_parse_cron_rejects_invalid(text: str) -> None:
    """非法 cron 必须返回 `None`（⇒ 报「不是有效的 cron」）。"""
    assert parse_cron(text) is None


def test_cron_rule_accepted() -> None:
    """定时规则（`when.cron`）必须能过。"""
    payload = minimal_rules(
        rules=[
            {
                "name": "每日巡检",
                "when": {"cron": "0 9 * * *"},
                "to": "feedback-agent",
                "cwd": "~/p",
                "skill": "s",
            }
        ]
    )
    rules = parse_text(payload)
    assert rules.rules[0].when.get("cron") == "0 9 * * *"


def test_bad_cron_rejected() -> None:
    """非法 cron 表达式必须被拒。"""
    payload = minimal_rules(
        rules=[
            {
                "name": "坏定时",
                "when": {"cron": "不是 cron"},
                "to": "feedback-agent",
                "cwd": "~/p",
                "skill": "s",
            }
        ]
    )
    with pytest.raises(RulesError) as exc:
        parse_text(payload)
    assert any("不是有效的 cron" in issue for issue in exc.value.issues)


# ─── cron「永远不会到来」判定（TASK-002）────────────────────────────────
#
# 上游口径：这条 cron 算不出任何将来会到来的时刻 ⇒ 报「定时永远不会到来」。
# Python 侧需要 IANA 时区库（tzdata 或 Git 自带库）才能算偏移；算不出时
# **宁可少报、不误杀**（返回 False）。


def _never_comes(text: str, *, now: float = NOW, timezone: str = DEFAULT_TZ) -> bool:
    """跑一遍「这条 cron 永远不会到来」判定。"""
    cron = parse_cron(text)
    assert cron is not None, f"cron 表达式 {text!r} 解析失败"
    return cron_never_comes(cron, now=now, timezone=timezone)


def test_cron_daily_nine_is_not_never() -> None:
    """每天 9 点 ⇒ 将来一定会到来 ⇒ **False**（不得误杀合法规则）。"""
    assert _never_comes("0 9 * * *") is False


def test_cron_feb_thirty_never_comes() -> None:
    """2 月 30 日不存在 ⇒ 永远不会到来 ⇒ **True**。"""
    assert _never_comes("0 0 30 2 *") is True


def test_cron_never_comes_false_when_timezone_invalid() -> None:
    """时区非法 ⇒ 算不出偏移 ⇒ 宁可少报 ⇒ **False**（不误杀）。"""
    assert _never_comes("0 0 30 2 *", timezone="Not/AZone") is False


# ─── 时区库兜底候选路径（TASK-002）────────────────────────────────────────
#
# Git for Windows 自带的 IANA 库在 `<root>\mingw64\share\zoneinfo`，而 `git.exe`
# 有两种落位（`cmd\git.exe` 与 `mingw64\bin\git.exe`）。候选路径推导必须两种都覆盖，
# 否则换台没装 tzdata 的机器就会误判时区。

MINGW64_ZONEINFO_SUFFIX = str(Path("mingw64") / "share" / "zoneinfo")


def _fake_git_layout(monkeypatch, git_exe: str) -> None:
    """把 `shutil.which("git")` 指向指定落位，并清掉 `GIT_EXEC_PATH`。

    清 `GIT_EXEC_PATH` 是为了让用例只考察「从 `git.exe` 路径推导」这一条分支，
    不受环境变量干扰（否则在装了 Git 的机器上永远蒙对，测不出 bug）。
    """
    monkeypatch.delenv("GIT_EXEC_PATH", raising=False)
    monkeypatch.setattr("shutil.which", lambda name: git_exe if name == "git" else None)


@pytest.mark.parametrize(
    "git_exe",
    [GIT_CMD_LAYOUT, GIT_MINGW64_LAYOUT],
    ids=["cmd-git", "mingw64-bin-git"],
)
def test_tz_candidates_include_mingw64_share_zoneinfo(monkeypatch, git_exe: str) -> None:
    """两种 `git.exe` 落位都必须能推出 `mingw64\\share\\zoneinfo`。

    **不能只测 `available_timezones()`**：本机 tzdata 已装，主路径会先命中，
    测不出兜底路径推导对不对。
    """
    _fake_git_layout(monkeypatch, git_exe)
    candidates = _candidate_tzpaths()
    assert candidates, "候选路径为空"
    assert any(c.endswith(MINGW64_ZONEINFO_SUFFIX) for c in candidates), (
        f"{git_exe} 推出的候选里没有以 {MINGW64_ZONEINFO_SUFFIX} 结尾的项：{candidates}"
    )


def test_tz_candidates_on_real_machine_include_mingw64_share_zoneinfo() -> None:
    """本机实际环境推出来的候选里也必须含 `mingw64\\share\\zoneinfo`。"""
    candidates = _candidate_tzpaths()
    assert candidates, "候选路径为空"
    assert any(c.endswith(MINGW64_ZONEINFO_SUFFIX) for c in candidates), (
        f"本机候选路径里没有以 {MINGW64_ZONEINFO_SUFFIX} 结尾的项：{candidates}"
    )
