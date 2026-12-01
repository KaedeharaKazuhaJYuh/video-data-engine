#!/usr/bin/env node
/**
 * 把当前仓库发布到 Gitee（无需安装 git，直接调用 Gitee OpenAPI）。
 *
 * 用法：
 *   node scripts/gitee_publish.mjs --token <私人令牌> [--owner <用户名>] [--repo video-data-engine]
 *                                  [--private true|false] [--dir .] [--dry-run]
 *
 * 令牌也可通过环境变量 GITEE_TOKEN 提供。
 * 令牌只在本进程内使用，不落盘。
 */

import fs from "node:fs";
import path from "node:path";
import process from "node:process";

const API = process.env.GITEE_API_BASE || "https://gitee.com/api/v5";

const IGNORED_DIRS = new Set([
  ".git", "node_modules", "__pycache__", ".bench-data", "demo", ".tmp",
  ".idea", ".vscode", ".pytest_cache", "dist", "build",
]);
const IGNORED_FILES = new Set([".DS_Store", "Thumbs.db", "desktop.ini"]);
const IGNORED_EXT = new Set([".pyc", ".pyo", ".tmp", ".zip"]);

function parseArgs(argv) {
  const args = { dir: ".", repo: "video-data-engine", private: true, dryRun: false };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--token") args.token = argv[++i];
    else if (a === "--owner") args.owner = argv[++i];
    else if (a === "--repo") args.repo = argv[++i];
    else if (a === "--dir") args.dir = argv[++i];
    else if (a === "--description") args.description = argv[++i];
    else if (a === "--private") args.private = !/^(false|0|no)$/i.test(argv[++i] ?? "true");
    else if (a === "--dry-run") args.dryRun = true;
    else if (a === "--help" || a === "-h") {
      console.log("用法: node scripts/gitee_publish.mjs --token <TOKEN> [--owner u] [--repo r] [--private true|false] [--dir .] [--dry-run]");
      process.exit(0);
    } else {
      console.error(`未知参数: ${a}`);
      process.exit(2);
    }
  }
  args.token = args.token || process.env.GITEE_TOKEN;
  return args;
}

function walk(dir, base = dir, out = []) {
  let entries;
  try {
    entries = fs.readdirSync(dir, { withFileTypes: true });
  } catch {
    return out; // 无权限/临时目录：跳过
  }
  for (const entry of entries) {
    const full = path.join(dir, entry.name);
    const rel = path.relative(base, full).split(path.sep).join("/");
    if (entry.isDirectory()) {
      if (IGNORED_DIRS.has(entry.name) || entry.name.startsWith(".tmp")) continue;
      walk(full, base, out);
    } else {
      if (IGNORED_FILES.has(entry.name)) continue;
      if (IGNORED_EXT.has(path.extname(entry.name).toLowerCase())) continue;
      out.push({ full, rel, size: fs.statSync(full).size });
    }
  }
  return out;
}

async function api(method, url, { token, body } = {}) {
  const u = new URL(API + url);
  if (method === "GET" && token) u.searchParams.set("access_token", token);
  const init = { method, headers: { "Content-Type": "application/json" } };
  if (body) init.body = JSON.stringify(body);
  let lastErr;
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      const res = await fetch(u, { ...init, signal: AbortSignal.timeout(45000) });
      const text = await res.text();
      let data;
      try { data = JSON.parse(text); } catch { data = text; }
      if (!res.ok) {
        const msg = typeof data === "object" && data ? data.message || JSON.stringify(data) : String(data).slice(0, 300);
        const err = new Error(`HTTP ${res.status}: ${msg}`);
        err.status = res.status;
        throw err;
      }
      return data;
    } catch (e) {
      lastErr = e;
      if (e.status && e.status < 500) throw e;
      await new Promise((r) => setTimeout(r, 800 * (attempt + 1)));
    }
  }
  throw lastErr;
}

function encodePath(rel) {
  return rel.split("/").map(encodeURIComponent).join("/");
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (!args.token) {
    console.error("缺少令牌：请用 --token 传入，或设置环境变量 GITEE_TOKEN。");
    process.exit(2);
  }
  const root = path.resolve(args.dir);
  if (!fs.existsSync(path.join(root, "README.md"))) {
    console.error(`目录不像仓库根目录（缺少 README.md）：${root}`);
    process.exit(2);
  }

  console.log("→ 校验令牌…");
  const me = await api("GET", "/user", { token: args.token });
  const owner = args.owner || me.login;
  console.log(`  已登录：${me.name || me.login}（${me.login}）`);

  const repo = args.repo;
  console.log(`→ 检查仓库 ${owner}/${repo} …`);
  let info = null;
  try {
    info = await api("GET", `/repos/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}`, { token: args.token });
  } catch (e) {
    if (e.status !== 404) throw e;
  }

  if (!info) {
    console.log("  仓库不存在，正在创建…");
    info = await api("POST", "/user/repos", {
      token: args.token,
      body: {
        access_token: args.token,
        name: repo,
        description: args.description || "面向多模态视频预训练的 Clip 原生数据引擎（课题交付物）",
        private: !!args.private,
        auto_init: true,
      },
    });
    console.log(`  已创建：${info.html_url || info.full_name}`);
  } else {
    console.log(`  仓库已存在：${info.html_url || info.full_name}`);
  }

  const branch = info.default_branch || "master";
  const files = walk(root);
  console.log(`→ 待上传 ${files.length} 个文件（分支 ${branch}）`);
  if (args.dryRun) {
    files.forEach((f) => console.log(`  [dry-run] ${f.rel} (${(f.size / 1024).toFixed(1)} KiB)`));
    return;
  }

  let ok = 0, failed = [];
  for (const f of files) {
    if (f.size > 40 * 1024 * 1024) {
      failed.push(`${f.rel}（超过 40 MiB，已跳过）`);
      continue;
    }
    const content = fs.readFileSync(f.full).toString("base64");
    const pathEnc = encodePath(f.rel);
    const base = `/repos/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}/contents/${pathEnc}`;
    const message = `add ${f.rel}`;
    try {
      await api("POST", base, { token: args.token, body: { access_token: args.token, content, message, branch } });
      ok++;
      process.stdout.write(`  ✓ ${f.rel}\n`);
    } catch (e) {
      // 文件已存在（auto_init 的 README 等）：取 sha 后更新
      try {
        const cur = await api("GET", base, { token: args.token });
        await api("PUT", base, {
          token: args.token,
          body: { access_token: args.token, content, message: `update ${f.rel}`, sha: cur.sha, branch },
        });
        ok++;
        process.stdout.write(`  ↻ ${f.rel}\n`);
      } catch (e2) {
        failed.push(`${f.rel}: ${e.message} / ${e2.message}`);
        process.stdout.write(`  ✗ ${f.rel}\n`);
      }
    }
  }

  const url = info.html_url || `https://gitee.com/${owner}/${repo}`;
  console.log("");
  console.log(`完成：成功 ${ok} 个，失败 ${failed.length} 个`);
  if (failed.length) failed.forEach((x) => console.log("  - " + x));
  console.log(`仓库地址：${url}`);
  try {
    if (process.env.TEMP) fs.writeFileSync(path.join(process.env.TEMP, "vde_gitee_url.txt"), url, "utf8");
  } catch { /* 临时目录不可写时忽略 */ }
}

main().catch((e) => {
  console.error("发布失败：" + e.message);
  if (e.status === 401) console.error("提示：令牌无效或权限不足（需勾选 projects）。");
  process.exit(1);
});
