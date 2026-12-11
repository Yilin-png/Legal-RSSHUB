#!/usr/bin/env node
/**
 * Build Legal-RSSHUB Oksskolten static frontend + Edge Worker data artifacts
 * for Cloudflare Workers Builds (`npm run build`).
 *
 * Designed to be:
 *  - Pure Node.js (zero Python requirement on Cloudflare Workers Builds runner)
 *  - Deterministic & idempotent (skips Vite rebuild when input hash matches `.build-stamp`)
 *  - Fast & native-free (strips server-only native deps like `libsql` from the cloned frontend tree)
 */

import { execFileSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import YAML from "yaml";
import { buildLegalReaderData } from "./seed_builder.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WORKER_DIR = path.resolve(__dirname, "..");
const REPO_ROOT = path.resolve(WORKER_DIR, "../..");
const CACHE_DIR = path.join(WORKER_DIR, ".cache", "oksskolten");
const DIST_DIR = path.join(WORKER_DIR, "dist");
const PATCH_PATH = path.join(WORKER_DIR, "patches", "0001-legal-static-reader.patch");

const OKSSKOLTEN_REPO = process.env.OKSSKOLTEN_REPO || "https://github.com/babarot/oksskolten.git";
const OKSSKOLTEN_REF =
  process.env.OKSSKOLTEN_REF || "3d1504b7ad7b80bf411a9a0a048d5d07409d0ad6";
const FORCE_REBUILD = process.argv.includes("--force") || process.env.FORCE_REBUILD === "1";

/** Server-only packages not needed by `vite build --mode demo` (avoids native libsql builds). */
const SERVER_ONLY_DEPS = [
  "@anthropic-ai/sdk",
  "@fastify/jwt",
  "@fastify/multipart",
  "@fastify/rate-limit",
  "@fastify/static",
  "@google/genai",
  "@modelcontextprotocol/sdk",
  "@mozilla/readability",
  "@simplewebauthn/server",
  "@types/bcryptjs",
  "@types/jsdom",
  "@types/node-cron",
  "@typescript-eslint/eslint-plugin",
  "@typescript-eslint/parser",
  "@vite-pwa/assets-generator",
  "@vitest/coverage-istanbul",
  "@vitest/coverage-v8",
  "arctic",
  "bcryptjs",
  "eslint",
  "eslint-plugin-react-hooks",
  "fast-xml-parser",
  "fastify",
  "feedsmith",
  "jsdom",
  "libsql",
  "meilisearch",
  "node-cron",
  "openai",
  "pino-pretty",
  "piscina",
  "remark-cli",
  "tsx",
  "vitest",
  "zod",
];

function run(cmd, args, cwd, env = process.env) {
  execFileSync(cmd, args, {
    cwd,
    env,
    stdio: "inherit",
  });
}

function runQuiet(cmd, args, cwd) {
  return execFileSync(cmd, args, {
    cwd,
    encoding: "utf-8",
    stdio: ["ignore", "pipe", "pipe"],
  }).trim();
}

function readDiskDigests(digestsDir) {
  if (!fs.existsSync(digestsDir)) return [];
  const entries = fs
    .readdirSync(digestsDir)
    .filter((f) => /^\d{4}-\d{2}-\d{2}\.md$/.test(f))
    .sort()
    .reverse();
  return entries.map((filename) => ({
    filename,
    digest_date: filename.slice(0, 10),
    markdown: fs.readFileSync(path.join(digestsDir, filename), "utf-8"),
  }));
}

function computeBuildStamp({ feedsRaw, archiveRaw, diskDigests, patchRaw }) {
  const hash = crypto.createHash("sha256");
  hash.update(OKSSKOLTEN_REF);
  hash.update("\0");
  hash.update(feedsRaw);
  hash.update("\0");
  hash.update(archiveRaw);
  hash.update("\0");
  hash.update(patchRaw);
  hash.update("\0");
  hash.update(fs.readFileSync(path.join(__dirname, "seed_builder.mjs"), "utf-8"));
  hash.update("\0");
  hash.update(fs.readFileSync(path.join(__dirname, "build_reader.mjs"), "utf-8"));
  for (const d of diskDigests) {
    hash.update("\0");
    hash.update(d.filename);
    hash.update(":");
    hash.update(d.markdown);
  }
  return hash.digest("hex");
}

function ensureOksskoltenCheckout() {
  const localOverride = process.env.OKSSKOLTEN_LOCAL_DIR;
  if (localOverride && fs.existsSync(path.join(localOverride, "package.json"))) {
    console.log(`[build_reader] Copying local Oksskolten source from ${localOverride}`);
    fs.mkdirSync(path.dirname(CACHE_DIR), { recursive: true });
    if (!fs.existsSync(path.join(CACHE_DIR, ".git"))) {
      fs.rmSync(CACHE_DIR, { recursive: true, force: true });
      run("git", ["clone", "--no-hardlinks", localOverride, CACHE_DIR], REPO_ROOT);
    }
    run("git", ["checkout", "--force", OKSSKOLTEN_REF], CACHE_DIR);
    run("git", ["clean", "-fd", "-e", "node_modules", "-e", ".deps-hash"], CACHE_DIR);
    return;
  }

  let alreadyAtRef = false;
  if (fs.existsSync(path.join(CACHE_DIR, ".git"))) {
    try {
      const head = runQuiet("git", ["rev-parse", "HEAD"], CACHE_DIR);
      if (head === OKSSKOLTEN_REF) {
        alreadyAtRef = true;
      }
    } catch {
      alreadyAtRef = false;
    }
  }

  if (!alreadyAtRef) {
    console.log(`[build_reader] Fetching Oksskolten (${OKSSKOLTEN_REF.slice(0, 12)})...`);
    fs.rmSync(CACHE_DIR, { recursive: true, force: true });
    fs.mkdirSync(CACHE_DIR, { recursive: true });
    run("git", ["init", "-q"], CACHE_DIR);
    run("git", ["remote", "add", "origin", OKSSKOLTEN_REPO], CACHE_DIR);
    run("git", ["fetch", "--depth", "1", "origin", OKSSKOLTEN_REF], CACHE_DIR);
    run("git", ["checkout", "--force", "FETCH_HEAD"], CACHE_DIR);
  } else {
    console.log(`[build_reader] Reusing cached Oksskolten (${OKSSKOLTEN_REF.slice(0, 12)}).`);
    run("git", ["reset", "--hard", OKSSKOLTEN_REF], CACHE_DIR);
    run("git", ["clean", "-fd", "-e", "node_modules", "-e", ".deps-hash"], CACHE_DIR);
  }
}

function stripServerDependencies(pkgPath) {
  const pkg = JSON.parse(fs.readFileSync(pkgPath, "utf-8"));
  for (const field of ["dependencies", "devDependencies"]) {
    if (!pkg[field]) continue;
    for (const dep of SERVER_ONLY_DEPS) {
      delete pkg[field][dep];
    }
  }
  const serialized = JSON.stringify(pkg, null, 2) + "\n";
  fs.writeFileSync(pkgPath, serialized, "utf-8");
  return crypto
    .createHash("sha256")
    .update(JSON.stringify({ d: pkg.dependencies, dd: pkg.devDependencies }))
    .digest("hex");
}

function main() {
  const feedsPath = path.join(REPO_ROOT, "config", "feeds.yaml");
  const archivePath = path.join(REPO_ROOT, "data", "reader_archive.json");
  const digestsDir = path.join(REPO_ROOT, "digests");

  const feedsRaw = fs.readFileSync(feedsPath, "utf-8");
  const archiveRaw = fs.existsSync(archivePath) ? fs.readFileSync(archivePath, "utf-8") : "{}";
  const patchRaw = fs.readFileSync(PATCH_PATH, "utf-8");
  const diskDigests = readDiskDigests(digestsDir);

  const stamp = computeBuildStamp({ feedsRaw, archiveRaw, diskDigests, patchRaw });
  const stampPath = path.join(DIST_DIR, ".build-stamp");
  const indexHtmlPath = path.join(DIST_DIR, "index.html");
  const workerArchivePath = path.join(DIST_DIR, "_legal-data", "archive.json");

  if (
    !FORCE_REBUILD &&
    fs.existsSync(stampPath) &&
    fs.existsSync(indexHtmlPath) &&
    fs.existsSync(workerArchivePath) &&
    fs.readFileSync(stampPath, "utf-8").trim() === stamp
  ) {
    console.log("[build_reader] Build output is up-to-date (matching .build-stamp); skipping rebuild.");
    return;
  }

  const feedsDoc = YAML.parse(feedsRaw);
  const archivePayload = archiveRaw.trim() ? JSON.parse(archiveRaw) : {};
  const generated = buildLegalReaderData({
    feedsDoc,
    archivePayload,
    diskDigests,
    rsshubBaseUrl: process.env.RSSHUB_PUBLIC_URL || "https://rsshub.app",
    bridgeBaseUrl: process.env.LEGAL_BRIDGE_PUBLIC_URL || "http://legal-bridge:8000",
    nowIso: new Date().toISOString(),
  });

  ensureOksskoltenCheckout();

  console.log("[build_reader] Applying Legal-RSSHUB static reader patch...");
  run("git", ["apply", PATCH_PATH], CACHE_DIR);

  // Strip server-only native deps (libsql/jsdom/etc.) for fast, portable frontend builds.
  const depsHash = stripServerDependencies(path.join(CACHE_DIR, "package.json"));
  const depsHashPath = path.join(CACHE_DIR, ".deps-hash");
  const nodeModulesPath = path.join(CACHE_DIR, "node_modules");
  const hasCachedDeps =
    fs.existsSync(nodeModulesPath) &&
    fs.existsSync(depsHashPath) &&
    fs.readFileSync(depsHashPath, "utf-8").trim() === depsHash;

  if (!hasCachedDeps) {
    console.log("[build_reader] Installing Oksskolten frontend dependencies...");
    // Remove lockfile so npm resolves the stripped frontend-only dependency graph cleanly.
    fs.rmSync(path.join(CACHE_DIR, "package-lock.json"), { force: true });
    run("npm", ["install", "--no-audit", "--no-fund"], CACHE_DIR);
    fs.writeFileSync(depsHashPath, `${depsHash}\n`, "utf-8");
  } else {
    console.log("[build_reader] Reusing cached Oksskolten frontend node_modules.");
  }

  // Inject Legal-RSSHUB real feeds, articles, digests, and onboarding conversations.
  const seedDir = path.join(CACHE_DIR, "src", "lib", "demo", "seed");
  fs.writeFileSync(
    path.join(seedDir, "feeds.json"),
    JSON.stringify(generated.seedFeeds, null, 2),
    "utf-8",
  );
  fs.writeFileSync(
    path.join(seedDir, "articles.json"),
    JSON.stringify(generated.seedArticles, null, 2),
    "utf-8",
  );
  for (const localeDir of ["en", "ja"]) {
    const convDir = path.join(seedDir, localeDir);
    fs.mkdirSync(convDir, { recursive: true });
    fs.writeFileSync(
      path.join(convDir, "conversations.json"),
      JSON.stringify(generated.conversations, null, 2),
      "utf-8",
    );
  }

  console.log(
    `[build_reader] Building Oksskolten SPA (${generated.seedFeeds.length} feeds, ${generated.seedArticles.length} items, ${generated.archiveBundle.digests.length} digests)...`,
  );
  run("npx", ["vite", "build", "--mode", "demo"], CACHE_DIR, {
    ...process.env,
    NODE_OPTIONS: process.env.NODE_OPTIONS || "--max-old-space-size=3072",
  });

  // Sync Vite output -> deploy/cloudflare-worker/dist
  fs.rmSync(DIST_DIR, { recursive: true, force: true });
  fs.cpSync(path.join(CACHE_DIR, "dist"), DIST_DIR, { recursive: true });

  // Write Edge Worker MCP/OPML static data assets
  const legalDataDir = path.join(DIST_DIR, "_legal-data");
  fs.mkdirSync(legalDataDir, { recursive: true });
  fs.writeFileSync(
    workerArchivePath,
    JSON.stringify(generated.archiveBundle),
    "utf-8",
  );
  fs.writeFileSync(
    path.join(legalDataDir, "opml.xml"),
    generated.opmlXml,
    "utf-8",
  );

  // Exclude .build-stamp from Cloudflare static asset uploads via .assetsignore
  fs.writeFileSync(path.join(DIST_DIR, ".assetsignore"), ".build-stamp\n", "utf-8");
  fs.writeFileSync(stampPath, `${stamp}\n`, "utf-8");

  console.log(`[build_reader] Done! Static site + Edge MCP archive written to ${DIST_DIR}`);
}

main();
