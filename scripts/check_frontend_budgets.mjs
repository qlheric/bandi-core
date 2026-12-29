#!/usr/bin/env node
/**
 * CI 双前端体积与懒加载拆包硬门禁（v4.2.0 Wave 3 · DSH #10）：
 * - fde-ui 首包（index-*.js.gz + react-vendor-*.js.gz）<= 115 KiB，且必须含独立懒加载 PatchDiffViewer / GoldenShadowEvalPanel chunk
 * - fde-portal 首包（index-*.js.gz）<= 85 KiB，且必须含独立懒加载 portalDeliveryProof chunk
 */
import { readdirSync, statSync } from "node:fs";
import { join, resolve } from "node:path";

const REPO_ROOT = resolve(import.meta.dirname, "..");

function requireMatch(dir, prefix, suffix) {
  const files = readdirSync(dir).filter((f) => f.startsWith(prefix) && f.endsWith(suffix));
  if (files.length === 0) {
    throw new Error(`Missing required asset ${prefix}*${suffix} in ${dir}`);
  }
  return files.map((f) => ({ name: f, size: statSync(join(dir, f)).size }));
}

const uiAssets = join(REPO_ROOT, "fde-ui", "dist", "assets");
const uiIdx = requireMatch(uiAssets, "index-", ".js.gz")[0];
const uiVendor = requireMatch(uiAssets, "react-vendor-", ".js.gz")[0];
requireMatch(uiAssets, "PatchDiffViewer-", ".js");
requireMatch(uiAssets, "GoldenShadowEvalPanel-", ".js");
const uiInitialGz = uiIdx.size + uiVendor.size;
const UI_MAX_GZ = 115 * 1024;
if (uiInitialGz > UI_MAX_GZ) {
  throw new Error(`fde-ui initial gzip ${uiInitialGz} B exceeds budget ${UI_MAX_GZ} B`);
}

const portalAssets = join(REPO_ROOT, "fde-portal", "dist", "assets");
const portalIdx = requireMatch(portalAssets, "index-", ".js.gz")[0];
requireMatch(portalAssets, "portalDeliveryProof-", ".js");
const PORTAL_MAX_GZ = 85 * 1024;
if (portalIdx.size > PORTAL_MAX_GZ) {
  throw new Error(`fde-portal initial gzip ${portalIdx.size} B exceeds budget ${PORTAL_MAX_GZ} B`);
}

console.log(
  JSON.stringify(
    {
      ok: true,
      fde_ui_initial_gz_bytes: uiInitialGz,
      fde_ui_budget_bytes: UI_MAX_GZ,
      fde_portal_initial_gz_bytes: portalIdx.size,
      fde_portal_budget_bytes: PORTAL_MAX_GZ,
    },
    null,
    2,
  ),
);
