"""业务看板 —— 把 job / run / 审批聚合成一条可追踪的进度带（**只读**）。

## 为什么要聚合

控制台能分别看 job、run、审批，但老大要的是“**这单业务现在到哪了**”：
同一屏按 `待开始 → 进行中 → 等我拍板 → 已完成 → 异常` 排开；
点卡片仍走原有详情（job/run 抽屉），不另造一套账。

## 口径

* **job**：`var/console/jobs.jsonl` 的派活任务（有 prompt 预览、执行器、耗时）；
* **run**：M1 的 run（有状态、账本时间；没有人类标题 ⇒ 标题只写短 id，不编）；
* **审批**：本地卡 ∪ M1-only；**同一 run 有审批时以审批卡为准**，避免一条业务出现两次；
* 任一来源坏掉 ⇒ 该来源不产出，`errors` 里说清，**不 500、不假成功**。
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

LANE_TODO = "todo"
LANE_DOING = "doing"
LANE_HUMAN = "human"
LANE_REVIEW = "review"
LANE_DONE = "done"
LANE_BLOCKED = "blocked"
LANE_DEAD = "dead"

LANES: tuple[dict[str, str], ...] = (
    {"id": LANE_TODO, "title": "待开始", "hint": "排队 / 已创建"},
    {"id": LANE_DOING, "title": "进行中", "hint": "正在跑"},
    {"id": LANE_HUMAN, "title": "等我拍板", "hint": "审批 / 需要人"},
    {"id": LANE_REVIEW, "title": "待验收", "hint": "等独立验证 / 签署"},
    {"id": LANE_DONE, "title": "已完成", "hint": "可验收 / 可下载"},
    {"id": LANE_BLOCKED, "title": "异常", "hint": "失败 / 超时 / 取消"},
    {"id": LANE_DEAD, "title": "死信", "hint": "重试耗尽 / 拒单"},
)

_JOB_LANES = {
    "queued": LANE_TODO,
    "running": LANE_DOING,
    "ok": LANE_DONE,
    "failed": LANE_BLOCKED,
    "timeout": LANE_BLOCKED,
    "cancelled": LANE_BLOCKED,
}

_TASK_LANES = {
    "todo": LANE_TODO,
    "doing": LANE_DOING,
    "human": LANE_HUMAN,
    "review": LANE_REVIEW,
    "verified": LANE_REVIEW,
    "done": LANE_DONE,
    "blocked": LANE_BLOCKED,
    "dead_letter": LANE_DEAD,
    "auth_required": LANE_HUMAN,
    "rejected": LANE_DEAD,
    "waiting_dependency": LANE_DOING,
}

_RUN_LANES = {
    "created": LANE_TODO,
    "running": LANE_DOING,
    "started": LANE_DOING,
    "waiting_approval": LANE_HUMAN,
    "paused": LANE_HUMAN,
    "succeeded": LANE_DONE,
    "failed": LANE_BLOCKED,
    "cancelled": LANE_BLOCKED,
    "outcome_unknown": LANE_BLOCKED,
    "degraded": LANE_BLOCKED,
}


def _text(value: Any) -> str:
    return str(value) if value is not None else ""


def _short(value: Any, limit: int = 28) -> str:
    text = _text(value)
    return text if len(text) <= limit else text[:limit] + "…"


def _job_card(job: Mapping[str, Any]) -> dict[str, Any]:
    status = _text(job.get("status")) or "unknown"
    job_id = _text(job.get("job_id"))
    executor = _text(job.get("executor"))
    model = _text(job.get("model"))
    title = _text(job.get("prompt_preview")).strip() or ("任务 " + _short(job_id, 18))
    return {
        "id": "job:" + job_id,
        "job_id": job_id,
        "kind": "job",
        "detail_id": job_id,
        "lane": _JOB_LANES.get(status, LANE_BLOCKED),
        "status": status,
        "title": title,
        "subtitle": executor + ((" · " + model) if model and model != executor else ""),
        "agent": executor,
        "created_at": _text(job.get("created_at")),
        "duration_ms": job.get("duration_ms"),
        "next": "看详情" if status != "queued" else "排队中",
    }


def _run_card(run: Mapping[str, Any]) -> dict[str, Any]:
    status = _text(run.get("status")) or "unknown"
    run_id = _text(run.get("run_id"))
    return {
        "id": "run:" + run_id,
        "kind": "run",
        "detail_id": run_id,
        "lane": _RUN_LANES.get(status, LANE_BLOCKED),
        "status": status,
        "title": str(run.get("title") or ("run " + _short(run_id, 20))),
        "subtitle": "M1 账本",
        "agent": "M1",
        "created_at": _text(run.get("ts")),
        "tokens": run.get("tokens"),
        "next": "看详情" if status != "waiting_approval" else "去拍板",
    }


def _task_card(task: Mapping[str, Any]) -> dict[str, Any]:
    """统一任务账的卡片（有标题、有事件数；优先于同 run 的裸 run 卡）。"""
    status = _text(task.get("status")) or "todo"
    task_id = _text(task.get("id"))
    agent = _text(task.get("agent"))
    source = _text(task.get("source")) or "manual"
    title = _text(task.get("title")).strip() or ("任务 " + _short(task_id, 18))
    return {
        "id": "task:" + task_id,
        "kind": "task",
        "detail_id": task_id,
        "lane": _TASK_LANES.get(status, LANE_BLOCKED),
        "status": status,
        "title": title,
        "subtitle": source + ((" · " + agent) if agent else ""),
        "agent": agent or source,
        "production_line": "orca" if agent.lower().startswith("orca:") else "native",
        "created_at": _text(task.get("created_at")),
        "events_count": len(task.get("events") or []),
        "run_id": _text(task.get("run_id")),
        "job_id": _text(task.get("job_id")),
        "next": "看进度" if status not in ("done", "blocked") else "看结果",
    }


def _approval_card(item: Mapping[str, Any], *, run_card: Mapping[str, Any] | None = None) -> dict[str, Any]:
    run_id = _text(item.get("run_id"))
    title = _text(item.get("title")).strip() or _text(item.get("prompt_preview")).strip()
    if not title:
        title = "run " + _short(run_id, 20) if run_id else "审批卡 " + _text(item.get("card_id"))
    return {
        "id": "approval:" + _text(item.get("card_id")) + ":" + run_id,
        "kind": "approval",
        "detail_id": run_id,
        "card_id": item.get("card_id"),
        "lane": LANE_HUMAN,
        "status": "waiting_approval",
        "title": title,
        "subtitle": "本地审批卡" if item.get("source") == "local" else "M1-only（无本地正文）",
        "agent": "等待你",
        "created_at": _text(item.get("created_at")),
        "next": "去拍板",
        "run_card": run_card is not None,
    }


def build_board(
    *,
    jobs: Iterable[Mapping[str, Any]] = (),
    runs: Iterable[Mapping[str, Any]] = (),
    approvals: Iterable[Mapping[str, Any]] = (),
    tasks: Iterable[Mapping[str, Any]] = (),
    errors: Iterable[str] = (),
) -> dict[str, Any]:
    """聚合四路来源 ⇒ `{lanes, cards, counts, errors}`（**只读、不编**）。"""
    task_cards = [_task_card(task) for task in tasks if str(task.get('status') or '') != 'superseded']
    task_run_ids = {card["run_id"] for card in task_cards if card.get("run_id")}
    task_job_ids = {card["job_id"] for card in task_cards if card.get("job_id")}
    run_cards: list[dict[str, Any]] = []
    runs_by_id: dict[str, dict[str, Any]] = {}
    for run in runs:
        card = _run_card(run)
        if card["detail_id"] in task_run_ids:
            continue
        run_cards.append(card)
        if card["detail_id"]:
            runs_by_id[card["detail_id"]] = card

    approval_cards: list[dict[str, Any]] = []
    approval_run_ids: set[str] = set()
    for item in approvals:
        run_id = _text(item.get("run_id"))
        if run_id:
            approval_run_ids.add(run_id)
        approval_cards.append(_approval_card(item, run_card=runs_by_id.get(run_id)))

    # 同一条 run 有审批 ⇒ 只留审批卡（但要保留 run 的进行中/完成信息？审批态优先）
    kept_runs = []
    for card in run_cards:
        if card["detail_id"] in approval_run_ids:
            continue
        kept_runs.append(card)

    job_cards = [
        card for card in (_job_card(job) for job in jobs)
        if card.get("job_id") not in task_job_ids
    ]
    cards = job_cards + task_cards + approval_cards + kept_runs
    order = {lane["id"]: i for i, lane in enumerate(LANES)}
    # 同一列内新的在前；列顺序固定（稳定排序两次）。
    cards.sort(key=lambda c: c.get("created_at") or "", reverse=True)
    cards.sort(key=lambda c: order.get(c["lane"], 99))

    counts = {lane["id"]: 0 for lane in LANES}
    for card in cards:
        counts[card["lane"]] = counts.get(card["lane"], 0) + 1

    task_counts = {lane["id"]: 0 for lane in LANES}
    for card in task_cards:
        task_counts[card["lane"]] = task_counts.get(card["lane"], 0) + 1

    return {
        "lanes": [
            {**lane, "count": counts.get(lane["id"], 0)}
            for lane in LANES
        ],
        "cards": cards,
        "counts": counts,
        "task_counts": task_counts,
        "task_total": len(task_cards),
        "errors": list(errors),
    }


__all__ = ["LANES", "build_board"]
