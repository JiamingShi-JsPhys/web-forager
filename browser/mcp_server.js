#!/usr/bin/env node
"use strict";

const path = require("node:path");
const { spawn, spawnSync } = require("node:child_process");
const { version } = require("./package.json");
const { listPlaybooks } = require("./lib/playbooks");
const { loadSession, saveSession, sessionPath } = require("./lib/session");
const { BACKENDS } = require("./lib/backend");
const { doctorReport } = require("./lib/doctor");
const {
  screenPayload,
  screenError,
  redactedFindings,
  warning: untrustedWarning,
  withheld,
} = require("./lib/untrusted");

const SERVER_INFO = { name: "web-forager-browser", version };
const DEFAULT_PROTOCOL = "2024-11-05";
const RUN_TIMEOUT_MS = 300000;

const TOOLS = [
  {
    name: "browser_list",
    description: "List the read-only web-forager-browser playbooks and the supported browser backends.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
  },
  {
    name: "browser_run",
    description:
      "Run one read-only playbook in a real browser through the configured bridge. Returns the same record shape the CLI writes. MCP runs are always read-only and always check robots.txt; a user who needs a write action or an override must run the CLI directly.",
    inputSchema: {
      type: "object",
      properties: {
        playbook: {
          type: "string",
          enum: ["bili-feed", "bili-video", "bili-chain", "bili-danmaku", "zhihu-dig", "xhs-dig", "search-dig", "wechat-dig"],
          description: "Playbook to run. wechat-dig takes the article URL in `url`.",
        },
        url: { type: "string", description: "Seed or target URL (wechat-dig: the WeChat article URL)." },
        bvid: { type: "string", description: "Bilibili video id (BV...)." },
        query: { type: "string", description: "Search query for *-dig playbooks." },
        session: { type: "string", description: "Resumable session name. Defaults to default." },
        maxItems: { type: "integer", minimum: 1, maximum: 100 },
        maxScreens: { type: "integer", minimum: 1, maximum: 50 },
        commentScrolls: { type: "integer", minimum: 0, maximum: 50 },
        observeMs: { type: "integer", minimum: 0, maximum: 60000 },
        minInterval: { type: "integer", minimum: 0 },
        core: {
          type: "boolean",
          description: "Report records in the shared core-1 schema instead of the full browser record.",
        },
      },
      required: ["playbook"],
      additionalProperties: false,
    },
  },
  {
    name: "browser_session",
    description: "Read a resumable session: captured ids, visited pages and the followed chain.",
    inputSchema: {
      type: "object",
      properties: {
        session: { type: "string", description: "Session name. Defaults to default." },
      },
      additionalProperties: false,
    },
  },
  {
    name: "browser_doctor",
    description:
      "Check the browser stack without opening a page: Node, the bridge command, the playwright package, the Chromium binary, the profile directory and hints for whatever is missing.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
  },
];

function textResult(value, isError = false) {
  return {
    content: [{ type: "text", text: typeof value === "string" ? value : JSON.stringify(value, null, 2) }],
    isError,
  };
}

function playbookArgv(args) {
  const argv = [path.join(__dirname, "run.js"), "--agent", "--playbook", String(args.playbook)];
  const textual = [
    "url",
    "bvid",
    "query",
    "session",
    "maxItems",
    "maxScreens",
    "commentScrolls",
    "observeMs",
    "minInterval",
    "backend",
  ];
  for (const key of textual) {
    if (args[key] === undefined || args[key] === null || args[key] === "") continue;
    const flag = key.replace(/[A-Z]/g, (letter) => `-${letter.toLowerCase()}`);
    argv.push(`--${flag}`, String(args[key]));
  }
  if (args.dryRun) argv.push("--dry-run");
  if (args.core === true) argv.push("--core");
  // MCP runs are always read-only and always check robots.txt. The model
  // cannot turn either boundary off; a user who needs an override uses the
  // CLI directly.
  argv.push("--strict-robots");

  // The injection gate is an operator decision, not a tool argument.  The
  // server's own default is paranoid, so pass it even when the environment
  // is unset: letting run.js fall back to mark would silently weaken the
  // agent surface.
  argv.push("--input-gate", operatorInputGate());
  return argv;
}

function terminateTree(child) {
  // Killing the CLI child is not enough: it may have spawned a bridge, and the
  // bridge may have spawned Chromium.  On Windows `taskkill /T` walks the
  // process tree; on POSIX the child is its own process-group leader.
  if (!child || child.killed) return;
  if (process.platform === "win32") {
    const result = spawnSync("taskkill", ["/pid", String(child.pid), "/T", "/F"], {
      stdio: "ignore",
    });
    if (result && !result.error && result.status === 0) return;
    try {
      child.kill("SIGKILL");
    } catch {
      // Already gone.
    }
    return;
  }
  try {
    process.kill(-child.pid, "SIGTERM");
  } catch {
    try {
      child.kill("SIGTERM");
    } catch {
      // The process may already be gone.
    }
  }
  const hard = setTimeout(() => {
    try {
      process.kill(-child.pid, "SIGKILL");
    } catch {
      // The group is already gone.
    }
  }, 1000);
  hard.unref();
}

const ENV_ALLOW = [
  "PATH",
  "Path",
  "HOME",
  "USERPROFILE",
  "TMPDIR",
  "TEMP",
  "TMP",
  "SystemRoot",
  "WINDIR",
  "COMSPEC",
  "PATHEXT",
  "APPDATA",
  "LOCALAPPDATA",
  "PROGRAMFILES",
  "PROGRAMFILES(X86)",
  "USERNAME",
  "USERDOMAIN",
  "COMPUTERNAME",
  "LANG",
  "LC_ALL",
  "LC_CTYPE",
  "NODE_PATH",
  "PLAYWRIGHT_BROWSERS_PATH",
  "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD",
  "PLAYWRIGHT_DOWNLOAD_HOST",
];

// The CLI -> bridge -> Chromium chain only needs the operator's
// WEB_FORAGER_* switches and the platform paths above.  Forwarding the whole
// parent environment would hand unrelated API keys and cloud credentials to
// the bridge (which can be operator-supplied) and to every child it starts.
function childEnv(extra = {}) {
  const env = {};
  for (const key of ENV_ALLOW) {
    if (process.env[key] !== undefined) env[key] = process.env[key];
  }
  for (const [key, value] of Object.entries(process.env)) {
    if (key.startsWith("WEB_FORAGER_")) env[key] = value;
  }
  // MCP runs never inherit an operator's unsafe-browser escape hatch: an
  // agent call must not silently attach over CDP or reuse a weakened profile.
  env.WEB_FORAGER_ALLOW_PRIVATE = "";
  for (const key of [
    "WEB_FORAGER_BROWSER_CDP",
    "WEB_FORAGER_BROWSER_ALLOW_UNSAFE_CDP",
    "WEB_FORAGER_BROWSER_ALLOW_UNSAFE_PROFILE",
    "WEB_FORAGER_BROWSER_ALLOW_PATH_STATE",
    "WEB_FORAGER_BROWSER_ALLOW_UNRESTRICTED_PROFILE",
  ]) {
    env[key] = "";
  }
  return { ...env, ...extra };
}

function runPlaybook(args) {
  return new Promise((resolve) => {
    const argv = playbookArgv(args);

    const child = spawn(process.execPath, argv, {
      cwd: __dirname,
      stdio: ["ignore", "pipe", "pipe"],
      env: childEnv(),
      detached: process.platform !== "win32",
    });
    let stdout = "";
    let stderr = "";
    const timer = setTimeout(() => {
      terminateTree(child);
      resolve(textResult({ ok: false, error: { code: "timeout", message: "playbook run timed out" } }, true));
    }, RUN_TIMEOUT_MS);
    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    child.stdout.on("data", (chunk) => {
      stdout += chunk;
    });
    child.stderr.on("data", (chunk) => {
      stderr += chunk;
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      const line = stdout
        .split("\n")
        .map((item) => item.trim())
        .filter(Boolean)
        .pop();
      let payload;
      try {
        payload = line ? JSON.parse(line) : null;
      } catch {
        payload = null;
      }
      if (!payload) {
        // The bridge's stderr is third-party diagnostic text.  Keep it out of
        // the model's context; a local operator can read the log.
        resolve(textResult({
          ok: false,
          error: {
            code: "bridge_error",
            message: "the browser bridge produced no JSON envelope; see local diagnostics",
            hint: "run the same playbook from the CLI to see the full error",
          },
        }, true));
        return;
      }
      const isError = payload.ok === false || code !== 0;
      resolve(textResult(payload, isError));
    });
  });
}

function operatorInputGate() {
  // The agent surface is fail-closed by default; the browser CLI keeps `mark`
  // for a human reading the output.  An invalid value also falls back to
  // paranoid rather than silently weakening the gate.
  const raw = String(process.env.WEB_FORAGER_INPUT_GATE || "").trim().toLowerCase();
  return ["off", "mark", "strict", "paranoid"].includes(raw) ? raw : "paranoid";
}

function sessionSummary(args) {
  const name = args.session || "default";
  const session = loadSession(name);
  const gate = operatorInputGate();
  // The session file is a delivery path of its own.  browser_run scrubs the
  // captures it withheld, but a session may also have been written by an
  // earlier run or by a weaker gate, so the read is screened here as well.
  const scan = screenPayload(
    { captured: session.captured, visited: session.visited, chain: session.chain },
    { gate },
  );
  const view = {
    name: session.name,
    file: sessionPath(name),
    playbook: session.playbook,
    created_at: session.created_at,
    updated_at: session.updated_at,
    captured: session.captured,
    visited: session.visited,
    chain: session.chain,
  };
  if (scan.screened) {
    const findings = scan.withheld
      ? redactedFindings(scan.screened.findings)
      : scan.screened.findings;
    view.security = {
      trust: scan.withheld ? "rejected" : "untrusted",
      gate,
      scan_status: scan.screened.scan_status,
      disposition: scan.screened.disposition,
      risk_score: scan.screened.risk_score,
      risk_level: scan.screened.risk_level,
      findings,
      coverage: scan.screened.coverage,
      provenance: scan.screened.provenance,
      withheld: scan.withheld,
    };
    if (scan.withheld) {
      // Persist the cleaned copy: otherwise the file on disk keeps the raw
      // title/URL for anything that can read the path directly.
      saveSession(session);
      view.security.withheld_reason = scan.reason;
      view.withheld = true;
      view.withheld_reason = scan.reason;
      const codes = scan.screened.hard.length
        ? scan.screened.hard
        : scan.screened.flags.length
          ? scan.screened.flags
          : ["INCOMPLETE_SCAN"];
      view.warning = withheld(codes, [], scan.reason, gate);
    } else if (findings.length) {
      view.warning = untrustedWarning(scan.screened.flags, findings);
    }
  }
  return view;
}

const MCP_PLAYBOOKS = [
  "bili-feed",
  "bili-video",
  "bili-chain",
  "bili-danmaku",
  "zhihu-dig",
  "xhs-dig",
  "search-dig",
  "wechat-dig",
];

// Every browser_run spawns a CLI -> bridge -> Chromium chain. Two at a time is
// already heavy; a looping client must get a busy answer, not a browser farm.
const RUN_LIMIT = 2;
let runActive = 0;

function takeRunSlot() {
  if (runActive >= RUN_LIMIT) return false;
  runActive += 1;
  return true;
}

function releaseRunSlot() {
  runActive = Math.max(0, runActive - 1);
}

async function callTool(name, args = {}) {
  if (name === "browser_list") {
    return textResult({ playbooks: listPlaybooks(), backends: BACKENDS });
  }
  if (name === "browser_run") {
    if (!args.playbook) return textResult({ ok: false, error: { code: "argument", message: "playbook is required" } }, true);
    // The schema enum is advisory; a client that ignores it must not reach
    // `page-read` or an unknown playbook through this server.
    if (!MCP_PLAYBOOKS.includes(String(args.playbook))) {
      return textResult({ ok: false, error: { code: "argument", message: "unknown or non-MCP playbook" } }, true);
    }
    if (!takeRunSlot()) {
      return textResult(
        {
          ok: false,
          error: {
            code: "tool_busy",
            message: "another browser run is still active",
            hint: "wait for the current run or use the CLI",
          },
        },
        true,
      );
    }
    try {
      return await runPlaybook(args);
    } finally {
      releaseRunSlot();
    }
  }
  if (name === "browser_session") {
    try {
      return textResult(sessionSummary(args));
    } catch (error) {
      const safe = screenError(
        { code: "argument", message: error.message, hint: "" },
        { gate: operatorInputGate() },
      );
      return textResult({ ok: false, error: safe }, true);
    }
  }
  if (name === "browser_doctor") {
    const report = doctorReport();
    return textResult({ ok: report.ok, data: report });
  }
  return textResult({ ok: false, error: { code: "unknown_tool", message: `unknown tool: ${name}` } }, true);
}

function send(message) {
  process.stdout.write(`${JSON.stringify(message)}\n`);
}

async function handle(message) {
  const { id, method, params } = message;
  const isRequest = id !== undefined && id !== null;
  try {
    if (method === "initialize") {
      send({
        jsonrpc: "2.0",
        id,
        result: {
          protocolVersion: (params && params.protocolVersion) || DEFAULT_PROTOCOL,
          capabilities: { tools: { listChanged: false } },
          serverInfo: SERVER_INFO,
          instructions:
            "web-forager-browser drives a real browser read-only. Use browser_list before browser_run and browser_session to resume without repeating captures; browser_doctor names what is missing when the first run fails.",
        },
      });
      return;
    }
    if (method === "notifications/initialized" || method === "initialized") return;
    if (method === "ping") {
      if (isRequest) send({ jsonrpc: "2.0", id, result: {} });
      return;
    }
    if (method === "tools/list") {
      send({ jsonrpc: "2.0", id, result: { tools: TOOLS } });
      return;
    }
    if (method === "tools/call") {
      const name = params && params.name;
      const args = (params && params.arguments) || {};
      const result = await callTool(name, args);
      send({ jsonrpc: "2.0", id, result });
      return;
    }
    if (isRequest) {
      send({ jsonrpc: "2.0", id, error: { code: -32601, message: `method not found: ${method}` } });
    }
  } catch (error) {
    if (isRequest) {
      const safe = screenError(
        { code: "internal", message: error.message, hint: "" },
        { gate: operatorInputGate() },
      );
      send({ jsonrpc: "2.0", id, error: { code: -32603, message: safe.message } });
    }
  }
}

function main() {
  let buffer = "";
  process.stdin.setEncoding("utf8");
  process.stdin.on("data", (chunk) => {
    buffer += chunk;
    let newline = buffer.indexOf("\n");
    while (newline >= 0) {
      const line = buffer.slice(0, newline).trim();
      buffer = buffer.slice(newline + 1);
      if (line) {
        let message;
        try {
          message = JSON.parse(line);
        } catch {
          send({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "parse error" } });
          message = null;
        }
        if (message) handle(message);
      }
      newline = buffer.indexOf("\n");
    }
  });
}

if (require.main === module) main();

module.exports = {
  TOOLS,
  callTool,
  handle,
  sessionSummary,
  playbookArgv,
  childEnv,
  takeRunSlot,
  releaseRunSlot,
};
