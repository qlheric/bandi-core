#!/usr/bin/env python
"""Bandi FDE 统一零运维启动与现场运维入口（薄包装层 · `--help` 全程零 `v2.*` 急切导入）。

用法示例：
  python scripts/bandi.py up --profile solo              # 小微团队零配置本地一键启动（SQLite/File-First）
  python scripts/bandi.py up --profile enterprise        # 大企业模式（自动执行私有化/HA 预检再启服务）
  python scripts/bandi.py doctor --airgap --json         # 零写入跨平台边缘宿主机体检（优先 Rust bandi-edge）
  python scripts/bandi.py backup --drill --json          # 自适应 File/PG-HA 流式逻辑备份 + 沙箱恢复演练
  python scripts/bandi.py verify <archive.zip> --json    # 离线验真合规包、补丁交接包或逻辑备份包
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_cli_module() -> Any:
    cli_path = REPO_ROOT / "v2" / "bandi_cli.py"
    spec = importlib.util.spec_from_file_location("_bandi_cli_standalone", cli_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 CLI 内核：{cli_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main(argv: Sequence[str] | None = None) -> int:
    root_str = str(REPO_ROOT)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    cli_mod = _load_cli_module()
    return int(cli_mod.main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
