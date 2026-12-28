"""Phase 2 双前端统一动效与无障碍静态红线守卫（含阴性对照）。

覆盖 `fde-ui` 与 `fde-portal` 双端：
1. 供应链与精确版本锁死：`motion` 为精确 v12.x 版本（无 ^/~/*），lockfile 含 https:// 与 sha512 integrity；
2. 强约束导入：`main.tsx` 必含 `<MotionConfig reducedMotion="user">` 与 `<LazyMotion ... strict>`，
   `motion/features.ts` 仅导入 `domAnimation`（禁止 `domMax`），全仓递归 0 处全量 `import { motion }`；
3. 5 档物理预设：`instant` / `snappy` / `smooth` / `exit`（duration ≤ 0.14s）/ `interactive` 双端齐全；
4. CSS 红线：0 处 `transition: all`，必含 `@media (prefers-reduced-motion: reduce)`、`@starting-style`、
   `transition-behavior: allow-discrete`、`content-visibility: auto` + `contain-intrinsic-size`、`tabular-nums`，
   且零外部 `https?://` / `@import`；
5. 交互与合成层：0 处 `window.confirm` / `window.prompt`，`Progress` 走 GPU `scaleX`，`SlideOverSheet`
   支持 1:1 指针拖拽关闭；
6. 主包体积红线（相对 Phase 1 基线增量 ≤ 25 kB gzip）：
   - `fde-ui` 主包 `index-*.js` gzip ≤ 163.02 kB（Phase 1 基线 138.02 kB）；
   - `fde-portal` 主包 `index-*.js` gzip ≤ 107.17 kB（Phase 1 基线 82.17 kB）；
7. 阴性对照：注入违规（`transition: all` / 删 `reducedMotion="user"` / 删 `strict` / 注入 `import { motion }` /
   去掉 `contain-intrinsic-size` / 未锁版本 `^12.43.0` / 超预算包体）均必红。
"""

from __future__ import annotations

import gzip
import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
FDE_UI_DIR = REPO_ROOT / "fde-ui"
FDE_PORTAL_DIR = REPO_ROOT / "fde-portal"

# Phase 1 收尾实测主包 gzip 基线 + 战略计划硬约束（≤ 25 kB 增量）
FDE_UI_MAIN_GZIP_BUDGET_BYTES = int((138.02 + 25.0) * 1024)
FDE_PORTAL_MAIN_GZIP_BUDGET_BYTES = int((82.17 + 25.0) * 1024)


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(^|\s)//[^\n]*", r"\1", text)


def audit_package_motion_pin(pkg_json: dict, lock_json: dict) -> list[str]:
    violations: list[str] = []
    deps = pkg_json.get("dependencies") or {}
    ver = str(deps.get("motion") or "")
    if not re.fullmatch(r"12\.\d+\.\d+", ver):
        violations.append(f"motion_version_not_exact:{ver or 'missing'}")
    packages = lock_json.get("packages") or {}
    entry = packages.get("node_modules/motion") or {}
    resolved = str(entry.get("resolved") or "")
    integrity = str(entry.get("integrity") or "")
    if not resolved.startswith("https://"):
        violations.append("motion_lock_missing_https_resolved")
    if not integrity.startswith("sha512-"):
        violations.append("motion_lock_missing_sha512_integrity")
    return violations


def audit_ts_motion_contract(files: dict[str, str]) -> list[str]:
    violations: list[str] = []
    main_code = _strip_comments(files.get("main.tsx", ""))
    if 'reducedMotion="user"' not in main_code:
        violations.append("missing_reduced_motion_config")
    if "<MotionConfig" not in main_code:
        violations.append("missing_motion_config_wrapper")
    if not re.search(r"<LazyMotion\b[^>]*\bstrict\b", main_code):
        violations.append("missing_lazy_motion_strict")

    features_code = _strip_comments(files.get("motion/features.ts", ""))
    if "domAnimation" not in features_code:
        violations.append("missing_dom_animation_feature")
    if "domMax" in features_code:
        violations.append("dom_max_forbidden")

    tokens_code = _strip_comments(files.get("motion/tokens.ts", ""))
    for preset in ("instant", "snappy", "smooth", "exit", "interactive"):
        if not re.search(rf"\b{preset}\s*:", tokens_code):
            violations.append(f"missing_motion_preset:{preset}")
    m_exit = re.search(r"\bexit\s*:\s*\{[^}]*duration\s*:\s*([0-9.]+)", tokens_code, re.S)
    if not m_exit or float(m_exit.group(1)) > 0.14:
        violations.append("exit_duration_exceeds_140ms")

    for rel, raw in files.items():
        code = _strip_comments(raw)
        if re.search(r"\bimport\s*\{[^}]*\bmotion\b[^}]*\}\s*from\s*['\"](?:motion/react|framer-motion)['\"]", code):
            violations.append(f"full_motion_import_forbidden:{rel}")
        if re.search(r"\bdomMax\b", code):
            violations.append(f"dom_max_forbidden:{rel}")
        if "window.confirm(" in code or "window.prompt(" in code:
            violations.append(f"browser_blocking_dialog_forbidden:{rel}")
    return violations


def audit_css_motion_contract(css_raw: str) -> list[str]:
    violations: list[str] = []
    css = _strip_comments(css_raw)
    if re.search(r"transition(?:-property)?\s*:\s*[^;]*\ball\b", css, re.I):
        violations.append("css_transition_all_forbidden")
    if not re.search(r"@media\s*\(\s*prefers-reduced-motion\s*:\s*reduce\s*\)", css):
        violations.append("css_missing_reduced_motion")
    if "@starting-style" not in css:
        violations.append("css_missing_starting_style")
    if "transition-behavior: allow-discrete" not in css:
        violations.append("css_missing_allow_discrete")
    if "content-visibility: auto" not in css:
        violations.append("css_missing_content_visibility_auto")
    elif "contain-intrinsic-size:" not in css:
        violations.append("css_content_visibility_missing_intrinsic_size")
    if "font-variant-numeric: tabular-nums" not in css:
        violations.append("css_missing_tabular_nums")
    if re.search(r"https?://", css_raw) or "@import" in css:
        violations.append("css_external_resource_forbidden")
    return violations


def audit_dist_bundle_budget(
    *,
    main_js_gzip_bytes: int,
    budget_bytes: int,
    css_text: str,
    index_html: str,
) -> list[str]:
    violations: list[str] = []
    if main_js_gzip_bytes > budget_bytes:
        violations.append(f"main_bundle_gzip_over_budget:{main_js_gzip_bytes}>{budget_bytes}")
    if "@starting-style" not in css_text or "allow-discrete" not in css_text:
        violations.append("dist_css_stripped_top_layer_transition")
    if re.search(r"https?://", index_html) or re.search(r"https?://", css_text):
        violations.append("dist_external_cdn_url_forbidden")
    return violations


def _load_src_ts_files(app_dir: Path) -> dict[str, str]:
    src = app_dir / "src"
    return {
        p.relative_to(src).as_posix(): p.read_text(encoding="utf-8")
        for p in src.rglob("*")
        if p.is_file() and p.suffix in {".ts", ".tsx"}
    }


@pytest.mark.parametrize("app_name,app_dir", [("fde-ui", FDE_UI_DIR), ("fde-portal", FDE_PORTAL_DIR)])
def test_dual_frontend_motion_and_a11y_static_redlines(app_name: str, app_dir: Path) -> None:
    pkg = json.loads((app_dir / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((app_dir / "package-lock.json").read_text(encoding="utf-8"))
    ts_files = _load_src_ts_files(app_dir)

    if app_name == "fde-portal":
        # v4.0 Wave 3：fde-portal 改为零依赖纯 CSS 动效以将首包压至 <= 85 kB gzip，严禁引入 motion/framer-motion
        deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
        assert "motion" not in deps and "framer-motion" not in deps, app_name
        assert "node_modules/motion" not in (lock.get("packages") or {}), app_name
        for rel, raw in ts_files.items():
            code = _strip_comments(raw)
            assert "motion/react" not in code and "framer-motion" not in code, f"{app_name}/{rel}"
            assert "window.confirm(" not in code and "window.prompt(" not in code, f"{app_name}/{rel}"
    else:
        assert audit_package_motion_pin(pkg, lock) == [], app_name
        assert audit_ts_motion_contract(ts_files) == [], app_name

    css_raw = (app_dir / "src" / "styles.css").read_text(encoding="utf-8")
    assert audit_css_motion_contract(css_raw) == [], app_name

    # 所有新建 motion/ 文件与 fde-portal 严禁外链与浏览器存储
    for rel, raw in ts_files.items():
        if rel.startswith("motion/") or app_name == "fde-portal":
            assert not re.search(r"https?://", raw), f"{app_name}/{rel}"
            code = _strip_comments(raw)
            assert "localStorage" not in code, f"{app_name}/{rel}"


def test_fde_ui_compositor_progress_and_drag_sheet_contracts() -> None:
    shared_src = _strip_comments((FDE_UI_DIR / "src" / "components" / "shared.tsx").read_text(encoding="utf-8"))
    sheet_src = _strip_comments((FDE_UI_DIR / "src" / "components" / "SlideOverSheet.tsx").read_text(encoding="utf-8"))

    # Progress 必须使用合成层 scaleX 而非触发布局重排的 width 百分比
    assert "scaleX(" in shared_src
    assert "width: `${pct}%`" not in shared_src

    # SlideOverSheet 支持 1:1 可打断指针拖拽关闭 + AnimatePresence 离场
    for token in ("AnimatePresence", "onPointerDown", "onPointerMove", "onPointerUp", "DRAG_CLOSE_PX", "DRAG_CLOSE_VELOCITY"):
        assert token in sheet_src, token


@pytest.mark.parametrize(
    "app_name,app_dir,budget",
    [
        ("fde-ui", FDE_UI_DIR, FDE_UI_MAIN_GZIP_BUDGET_BYTES),
        ("fde-portal", FDE_PORTAL_DIR, FDE_PORTAL_MAIN_GZIP_BUDGET_BYTES),
    ],
)
def test_dual_frontend_built_dist_bundle_budget_and_offline_purity(
    app_name: str,
    app_dir: Path,
    budget: int,
) -> None:
    dist = app_dir / "dist"
    assets = dist / "assets"
    if not (dist / "index.html").is_file() or not assets.is_dir():
        pytest.skip(f"{app_name}/dist 未构建")
    index_js_files = sorted(assets.glob("index-*.js"))
    css_files = sorted(assets.glob("index-*.css"))
    assert index_js_files, f"{app_name}/dist/assets 缺少 index-*.js"
    assert css_files, f"{app_name}/dist/assets 缺少 index-*.css"

    main_gz = len(gzip.compress(index_js_files[0].read_bytes(), compresslevel=9))
    css_text = css_files[0].read_text(encoding="utf-8")
    index_html = (dist / "index.html").read_text(encoding="utf-8")
    assert audit_dist_bundle_budget(
        main_js_gzip_bytes=main_gz,
        budget_bytes=budget,
        css_text=css_text,
        index_html=index_html,
    ) == [], f"{app_name} main_gz={main_gz} budget={budget}"


def test_negative_controls_prove_contract_auditors_fail_red() -> None:
    """阴性对照：逐项破坏红线规则，验证守卫函数必须真实检出报错（绝不恒绿）。"""
    # 1. CSS 阴性对照：transition: all / 缺 reduced-motion / 缺 contain-intrinsic-size
    valid_css = (FDE_UI_DIR / "src" / "styles.css").read_text(encoding="utf-8")
    assert "css_transition_all_forbidden" in audit_css_motion_contract(valid_css + "\n.bad { transition: all 0.2s; }\n")
    no_rm_css = re.sub(r"prefers-reduced-motion\s*:\s*reduce", "prefers-color-scheme: dark", valid_css)
    assert "css_missing_reduced_motion" in audit_css_motion_contract(no_rm_css)
    no_cis_css = valid_css.replace("contain-intrinsic-size:", "/* removed */")
    assert "css_content_visibility_missing_intrinsic_size" in audit_css_motion_contract(no_cis_css)

    # 2. TS 阴性对照：全量 import { motion } / 删 reducedMotion="user" / 删 strict / 引入 domMax
    ts_files = _load_src_ts_files(FDE_UI_DIR)
    mut_full = dict(ts_files)
    mut_full["Bad.tsx"] = "import { motion } from 'motion/react'\nexport const B = () => <motion.div />"
    assert any(v.startswith("full_motion_import_forbidden:") for v in audit_ts_motion_contract(mut_full))

    mut_no_rm = dict(ts_files)
    mut_no_rm["main.tsx"] = mut_no_rm["main.tsx"].replace('reducedMotion="user"', "")
    assert "missing_reduced_motion_config" in audit_ts_motion_contract(mut_no_rm)

    mut_no_strict = dict(ts_files)
    mut_no_strict["main.tsx"] = mut_no_strict["main.tsx"].replace("strict", "")
    assert "missing_lazy_motion_strict" in audit_ts_motion_contract(mut_no_strict)

    mut_dom_max = dict(ts_files)
    mut_dom_max["motion/features.ts"] = "import { domMax } from 'motion/react'\nexport default domMax\n"
    assert "dom_max_forbidden" in audit_ts_motion_contract(mut_dom_max)

    # 3. 供应链版本锁死阴性对照：带 ^ 范围符
    bad_pkg = {"dependencies": {"motion": "^12.43.0"}}
    bad_lock = {"packages": {"node_modules/motion": {"resolved": "http://insecure", "integrity": ""}}}
    pin_errs = audit_package_motion_pin(bad_pkg, bad_lock)
    assert "motion_version_not_exact:^12.43.0" in pin_errs
    assert "motion_lock_missing_https_resolved" in pin_errs
    assert "motion_lock_missing_sha512_integrity" in pin_errs

    # 4. 体积预算阴性对照：超 25 kB 增量红线
    budget_errs = audit_dist_bundle_budget(
        main_js_gzip_bytes=FDE_UI_MAIN_GZIP_BUDGET_BYTES + 1024,
        budget_bytes=FDE_UI_MAIN_GZIP_BUDGET_BYTES,
        css_text="@starting-style{} transition-behavior: allow-discrete;",
        index_html="<!doctype html><html></html>",
    )
    assert any(v.startswith("main_bundle_gzip_over_budget:") for v in budget_errs)
