#!/usr/bin/env node
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const { version } = require("./package.json");
const { createBackend, BACKENDS } = require("./lib/backend");
const { getPlaybook, listPlaybooks } = require("./lib/playbooks");
const { loadSession, saveSession, sessionPath } = require("./lib/session");
const { makeRecord, normalizeRecord } = require("./lib/record");
const { writeRecords } = require("./lib/workspace");
const { makeContext } = require("./lib/context");
const { ActorError, asActorError } = require("./lib/errors");
const { resolveBridge } = require("./lib/bridge");
const { assertNoStrictIsolationConflict, parseAllowPrivate } = require("./lib/network-policy");
const { doctorReport } = require("./lib/doctor");
const { restrictPath } = require("./lib/permissions");
const {
  tempPathFor,
  isInsideRealPath,
  cleanupStaleStorageTemps,
  finalizeStorageState,
  discardStorageState,
} = require("./lib/storage");
const {
  screenFields,
  screenPayload,
  screenError,
  markScreened,
  withheldReason,
  recordTextFields,
  warning: untrustedWarning,
  withheld,
  redactedFindings,
  CATALOG_DIGEST,
  CATALOG_MISMATCHES,
} = require("./lib/untrusted");

let ACTIVE_GATE = "";

const EXIT = {
  argument: 2,
  unsafe_url: 2,
  backend_unavailable: 3,
  robots_denied: 3,
  navigation: 4,
  capture: 5,
  login_required: 6,
  confirmation_required: 7,
  degraded: 8,
  blocked: 9,
  unexpected: 1,
};

const BOOLEAN_FLAGS = new Set([
  "list",
  "dry-run",
  "agent",
  "allow-write",
  "strict-robots",
  "allow-private",
  "core",
  "help",
  "version",
  "doctor",
]);

function camel(name) {
  return name.replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
}

function parse(argv) {
  const options = {
    session: "default",
    backend: "iab",
    minInterval: 1000,
    maxItems: 10,
    maxScreens: 3,
    commentScrolls: 3,
    observeMs: 3000,
    storageState: "",
    saveStorageState: "",
  };
  for (let index = 0; index < argv.length; index += 1) {
    const token = argv[index];
    if (!token.startsWith("--")) throw new ActorError("argument", `unexpected argument: ${token}`);
    const equals = token.indexOf("=");
    let key;
    let value;
    if (equals >= 0) {
      key = token.slice(2, equals);
      value = token.slice(equals + 1);
    } else {
      key = token.slice(2);
      if (BOOLEAN_FLAGS.has(key)) {
        value = true;
      } else {
        value = argv[index + 1];
        if (value === undefined) throw new ActorError("argument", `missing value for --${key}`);
        index += 1;
      }
    }
    options[camel(key)] = value;
  }
  return options;
}

function printHelp() {
  process.stdout.write(
    [
      "web-forager-browser " + version,
      "",
      "Usage: node run.js --playbook <name> [options]",
      "",
      "Playbooks:",
      ...listPlaybooks().map((item) => `  ${item.name.padEnd(12)} ${item.description}`),
      "",
      "Options:",
      "  --session NAME       resumable session name (default: default)",
      "  --url URL            seed or target URL (page-read: the page to read; wechat-dig: the article URL)",
      "  --bvid BV...         Bilibili video id",
      "  --query TEXT         search query (search-dig)",
      "  --max-items N        maximum captured items (default: 10)",
      "  --max-screens N      feed screens to scroll (default: 3)",
      "  --comment-scrolls N  comment scrolls per video (default: 3)",
      "  --observe-ms N       danmaku observation window in ms (default: 3000)",
      "  --min-interval MS    minimum delay between actions (default: 1000)",
      "  --root DIR           write into a four-zone workspace",
      "  --out FILE           write the full result as JSON",
      "  --bridge CMD         browser bridge command (default: bundled playwright bridge)",
      "  --backend NAME       iab, extension or cdp (default: iab)",
      "  --storage-state FILE  load cookies/localStorage from a Playwright state file",
      "  --save-storage-state FILE  write the session state after the run (mode 0600)",
      "  --allow-write        permit write-like clicks (default: deny)",
      "  --strict-robots      consult robots.txt before every navigation (default: off)",
      "  --allow-private      DANGEROUS: allow loopback/private targets (default: refuse)",
      "  --input-gate MODE    off | mark (default) | strict: mark instruction-shaped page text, or withhold the body",
      "  --core               report records in the shared core schema (core-1)",
      "  --dry-run            print the plan without opening a browser",
      "  --agent              emit a {\"ok\":...} JSON envelope",
      "  --list               list playbooks",
      "  --doctor             check node, bridge, playwright and Chromium",
      "  --version            print the version",
    ].join("\n") + "\n",
  );
}

function emit(payload, options, humanLines) {
  if (options.agent) {
    process.stdout.write(`${JSON.stringify({ ok: true, data: payload })}\n`);
    return;
  }
  for (const line of humanLines) process.stdout.write(`${line}\n`);
  if (!options.root && !options.out) {
    process.stdout.write(`${JSON.stringify(payload.records, null, 2)}\n`);
  }
}

async function main() {
  let options = { agent: false };
  try {
    options = { ...options, ...parse(process.argv.slice(2)) };
  } catch (error) {
    return fail(error, options.agent);
  }

  if (options.help) {
    printHelp();
    return 0;
  }
  if (options.version) {
    process.stdout.write(`web-forager-browser ${version}\n`);
    return 0;
  }
  if (options.doctor) {
    const report = doctorReport();
    if (options.agent) {
      process.stdout.write(`${JSON.stringify({ ok: report.ok, data: report })}
`);
    } else {
      process.stdout.write(`web-forager-browser doctor
`);
      process.stdout.write(`  node        ${report.node}
`);
      process.stdout.write(`  bridge      ${report.bridge.command || "(none)"}
`);
      process.stdout.write(`  playwright  ${report.playwright.installed ? report.playwright.version || "installed" : "missing"}
`);
      process.stdout.write(`  chromium    ${report.playwright.chromium_installed ? report.playwright.chromium : "missing"}
`);
      process.stdout.write(`  profile     ${report.profile.dir || "(disabled)"}
`);
      for (const hint of report.hints) process.stdout.write(`  ! ${hint}
`);
    }
    return 0;
  }

  ACTIVE_GATE = options.inputGate || "";
  if (options.list) {
    const items = listPlaybooks();
    if (options.agent) process.stdout.write(`${JSON.stringify({ ok: true, data: items })}\n`);
    else for (const item of items) process.stdout.write(`${item.name}: ${item.description}\n`);
    if (!options.agent) process.stdout.write(`backends: ${Object.keys(BACKENDS).join(", ")}\n`);
    return 0;
  }

  if (!options.playbook) return fail(new ActorError("argument", "--playbook is required"), options.agent);
  // The bridge is a child process and reads the same switch for its request
  // filter, so an explicit --allow-private must reach it as an environment
  // variable too.
  if (parseAllowPrivate(options.allowPrivate)) {
    process.env.WEB_FORAGER_ALLOW_PRIVATE = "1";
  }
  try {
    assertNoStrictIsolationConflict(process.env);
  } catch (error) {
    return fail(new ActorError("argument", error.message), options.agent);
  }
  if (!["off", "mark", "strict", "paranoid"].includes(options.inputGate || "mark")) {
    return fail(
      new ActorError("argument", `--input-gate must be off, mark, strict or paranoid (got ${options.inputGate})`),
      options.agent,
    );
  }

  let playbook;
  try {
    playbook = getPlaybook(options.playbook);
  } catch (error) {
    return fail(new ActorError("argument", error.message), options.agent);
  }
  const session = loadSession(options.session, { playbook: playbook.name });
  const bridge = resolveBridge(options.bridge);

  if (!BACKENDS[options.backend]) {
    return fail(
      new ActorError("argument", `unknown backend: ${options.backend}`, `Use one of: ${Object.keys(BACKENDS).join(", ")}.`),
      options.agent,
    );
  }

  if (options.dryRun) {
    const payload = {
      playbook: playbook.name,
      description: playbook.description,
      requires: playbook.requires,
      session: { name: session.name, captured: session.captured.length, chain: session.chain },
      backend: bridge ? options.backend : "unavailable",
      backend_detail: { name: options.backend, description: BACKENDS[options.backend], bridge: bridge ? "configured" : "missing" },
      compliance: {
        strict_robots: Boolean(options.strictRobots),
        robots_checked: false,
        note: options.strictRobots
          ? "robots.txt is fetched before every navigation"
          : "robots.txt is not consulted; pass --strict-robots to check it",
      },
      plan: [
        "open the seed page",
        "read a DOM snapshot",
        "capture unseen items",
        "scroll and repeat within the action budget",
      ],
    };
    if (options.agent) process.stdout.write(`${JSON.stringify({ ok: true, data: payload })}\n`);
    else process.stdout.write(`${JSON.stringify(payload, null, 2)}\n`);
    return 0;
  }

  const backend = createBackend({ bridge, backend: options.backend });
  if (options.storageState) {
    process.env.WEB_FORAGER_STORAGE_STATE = options.storageState;
  }
  if (options.saveStorageState) {
    const target = path.resolve(options.saveStorageState);
    options.saveStorageState = target;
    fs.mkdirSync(path.dirname(target), { recursive: true, mode: 0o700 });
    if (options.root && isInsideRealPath(path.resolve(options.root), target)) {
      return fail(
        new ActorError(
          "argument",
          "refusing to write storage state inside --root",
          "Storage state contains cookies and logins; write it outside the workspace.",
        ),
        options.agent,
      );
    }
    cleanupStaleStorageTemps(target);
  }
  const ctx = makeContext({
    backend,
    session,
    options,
    makeRecord,
    log: (message) => process.stderr.write(`${message}\n`),
  });

  let result;
  let capabilities = null;
  let storageStateResult = null;
  let storageStateError = "";
  let failure = null;
  try {
    capabilities = await backend.capabilities();
    result = await playbook.run(ctx);
  } catch (error) {
    // Do not persist a session that still contains records captured before
    // the failure: the screening loop below never ran for them.
    failure = error;
  } finally {
    if (options.saveStorageState && !failure) {
      const temp = tempPathFor(options.saveStorageState);
      let descriptor = null;
      try {
        // O_EXCL: a pre-placed symlink or file cannot be followed, and the
        // descriptor is the object written below, not a path reopened later.
        descriptor = fs.openSync(temp, "wx", 0o600);
        // Restrict before any cookie or login is written: on Windows the 0600
        // mode above is not a DACL, and tightening it after the content
        // landed would leave a readable window.
        if (!restrictPath(temp, { exact: true })) {
          throw new Error("could not restrict storage state permissions");
        }
      } catch (error) {
        if (descriptor !== null) {
          try {
            fs.closeSync(descriptor);
          } catch {
            // The descriptor is already gone.
          }
          descriptor = null;
        }
        discardStorageState(temp);
        storageStateError = error && error.message ? error.message : String(error);
      }
      if (descriptor !== null) {
        try {
          storageStateResult = await backend.request(
            "storage_state",
            { path: temp, returnData: true },
            10000,
          );
          if (storageStateResult && storageStateResult.state) {
            fs.writeFileSync(descriptor, JSON.stringify(storageStateResult.state));
            fs.fsyncSync(descriptor);
            const { state, ...rest } = storageStateResult;
            storageStateResult = { ...rest, path: temp };
          } else if (storageStateResult && storageStateResult.saved) {
            // A bridge that only writes by path reopens the file; that is not
            // the safe contract. Require the data unless the operator opts in.
            if (process.env.WEB_FORAGER_BROWSER_ALLOW_PATH_STATE !== "1") {
              throw new Error(
                "bridge did not return storage state data; refusing a path-only write",
              );
            }
            storageStateResult = { ...storageStateResult, path: temp };
          } else {
            discardStorageState(temp);
            storageStateResult = storageStateResult
              ? { ...storageStateResult, path: "" }
              : null;
          }
          fs.closeSync(descriptor);
          descriptor = null;
        } catch (error) {
          if (descriptor !== null) {
            try {
              fs.closeSync(descriptor);
            } catch {
              // The descriptor is already gone.
            }
          }
          discardStorageState(temp);
          storageStateResult = null;
          storageStateError = error && error.message ? error.message : String(error);
        }
      }
    }
    await backend.close();
  }
  if (failure) return fail(failure, options.agent);
  const summary = result && result.summary !== undefined ? result.summary : result;
  const status = (summary && summary.status) || "ok";

  const gate = options.inputGate || "mark";
  const withheldKeys = [];
  for (const record of ctx.records) {
    // Capture the identity before a withhold clears the record: the session
    // entry for this URL/title is another way to deliver the same payload.
    const originalId =
      (record.metadata &&
        (record.metadata.bvid || record.metadata.id || record.metadata.video_id)) ||
      "";
    const originalUrls = [record.url, record.final_url]
      .filter(Boolean)
      .map((value) => String(value));
    // The whole record, not a field whitelist: metadata, nested objects and
    // third-party keys all cross the same boundary.
    const gateway = screenPayload(record, { gate });
    const screened = gateway.screened || screenFields(recordTextFields(record), { gate });
    record.trust = "untrusted";
    record.injection_flags = screened.flags;
    record.injection_findings = screened.findings;
    record.security = {
      trust: "untrusted",
      scan_status: screened.scan_status,
      gate,
      disposition: screened.disposition,
      risk_score: screened.risk_score,
      risk_level: screened.risk_level,
      findings: screened.findings,
      coverage: screened.coverage,
      provenance: screened.provenance,
      rule_catalog: screened.rule_catalog,
    };
    if (screened.withhold) {
      // Clearing the Markdown alone would leave the same payload in tables,
      // metadata and the interaction trace. Clear every text-bearing field and
      // redact the findings so a warning cannot re-deliver it either.
      const safe = redactedFindings(screened.findings);
      const reason = withheldReason(screened);
      withheldKeys.push({ id: originalId, urls: originalUrls });
      record.markdown = "";
      record.tables = [];
      record.metadata = {};
      record.title = "";
      record.interaction_trace = [];
      // The URL is a delivery path too: a payload can sit in a query string.
      record.url = "";
      record.final_url = "";
      record.trust = "rejected";
      record.injection_findings = safe;
      record.security.findings = safe;
      record.security.trust = "rejected";
      // Keep the scan's own conclusion. A paranoid run that withheld because
      // a layer could not be inspected did not detect a hard rule, and the
      // audit must be able to tell those two decisions apart.
      record.security.withheld = true;
      record.security.withheld_reason = reason;
      const blockedCodes = screened.hard.length
        ? screened.hard
        : screened.flags.length
          ? screened.flags
          : ["INCOMPLETE_SCAN"];
      record.warnings = [withheld(blockedCodes, [], reason, gate)];
    } else if (screened.findings.length) {
      record.warnings.unshift(untrustedWarning(screened.flags, screened.findings));
    }
    // Sealed marker: only this module can produce it, and it records the gate
    // so an outer, stricter gate still re-decides the record.
    markScreened(record, gate);
  }

  // Session entries are a delivery path too.  Remove the capture that belongs
  // to a withheld record before the session is left on disk, so browser_session
  // cannot hand the same title/URL back.
  if (withheldKeys.length) {
    const blockedIds = new Set(withheldKeys.map((item) => String(item.id)).filter(Boolean));
    const blockedUrls = new Set(withheldKeys.flatMap((item) => item.urls));
    const keep = (entry) =>
      !blockedIds.has(String(entry.id)) && !blockedUrls.has(String(entry.url));
    session.captured = session.captured.filter(keep);
    session.visited = session.visited.filter((url) => !blockedUrls.has(String(url)));
    session.chain = session.chain.filter((value) => !blockedUrls.has(String(value)));
  }

  // The top-level summary and the run warnings are built by the playbook from
  // page text (a search result title, an article headline, a page error).
  // A blocked record must not leave the same payload there, and neither field
  // was screened before.
  const runWarnings = [
    ...ctx.warnings,
    ...((result && result.warnings) || []),
    ...(process.env.WEB_FORAGER_BROWSER_CDP
      ? [
          "this run attached to an existing browser over CDP: every cookie and " +
            "login in that profile is reachable by the pages it opens. Use the " +
            "dedicated profile for anything you would not hand to a stranger.",
          "CDP attach is an unsafe network-isolation mode: its egress is not " +
            "pinned and existing workers, WebSockets and WebTransport are not " +
            "retroactively controlled.",
        ]
      : []),
    ...(options.storageState
      ? [
          "a storage-state file was loaded; it carries cookies and logins. " +
            "Keep it out of git and off shared drives.",
        ]
      : []),
    ...(storageStateError
      ? [`could not save storage state: ${storageStateError}`]
      : []),
  ];
  const sessionView = { chain: session.chain, visited: session.visited };
  const complianceView = {
    strict_robots: ctx.compliance.strict_robots,
    robots_checked: ctx.compliance.checks.length > 0,
    checks: ctx.compliance.checks,
  };
  const summaryScan = screenPayload(
    {
      summary,
      warnings: runWarnings,
      session: sessionView,
      compliance: complianceView,
    },
    { gate },
  );
  if (summaryScan.withheld) {
    // The scan cleared any session string it saw; persist that change.
    ctx.compliance.checks = [];
  }
  const anyWithheld =
    withheldKeys.length > 0 || Boolean(summaryScan && summaryScan.withheld);
  let storageStateDiscarded = false;
  let storageStateRenameError = "";
  if (storageStateResult && storageStateResult.saved) {
    const temp = storageStateResult.path;
    if (anyWithheld) {
      // The temporary file holds cookies and logins and is never text-screened.
      // A withheld run must not move it to the operator's path.
      if (!discardStorageState(temp)) {
        storageStateError = "could not remove the temporary storage-state file";
      }
      storageStateResult = {
        ...storageStateResult,
        saved: false,
        path: "",
        skipped: "withheld",
      };
      storageStateDiscarded = true;
    } else if (options.saveStorageState) {
      try {
        finalizeStorageState(temp, options.saveStorageState);
        storageStateResult = {
          ...storageStateResult,
          path: options.saveStorageState,
        };
      } catch (error) {
        storageStateRenameError =
          error && error.message ? error.message : String(error);
        discardStorageState(temp);
        storageStateResult = {
          ...storageStateResult,
          saved: false,
          path: "",
          skipped: "rename_failed",
        };
      }
    }
  }
  let summarySecurity = null;
  let summaryWarning = "";
  if (summaryScan.screened) {
    const screened = summaryScan.screened;
    const findings = summaryScan.withheld
      ? redactedFindings(screened.findings)
      : screened.findings;
    summarySecurity = {
      scan_status: screened.scan_status,
      disposition: screened.disposition,
      risk_score: screened.risk_score,
      risk_level: screened.risk_level,
      findings,
      coverage: screened.coverage,
      provenance: screened.provenance,
      withheld: summaryScan.withheld,
    };
    if (summaryScan.withheld) {
      summarySecurity.withheld_reason = summaryScan.reason;
      const summaryCodes = screened.hard.length
        ? screened.hard
        : screened.flags.length
          ? screened.flags
          : ["INCOMPLETE_SCAN"];
      summaryWarning = withheld(summaryCodes, [], summaryScan.reason, gate);
    }
  }

  // Persist only after records, the run summary, warnings, compliance checks
  // and the withheld-capture scrub have all run. A session written earlier
  // would briefly hold the raw titles and URLs this run is about to remove.
  saveSession(session);

  const outputs = writeRecords(ctx.records, options.root);
  const payload = {
    playbook: playbook.name,
    status,
    compliance: {
      strict_robots: ctx.compliance.strict_robots,
      robots_checked: ctx.compliance.checks.length > 0,
      checks: ctx.compliance.checks,
      network_isolated: !process.env.WEB_FORAGER_BROWSER_CDP,
      unsafe_cdp: Boolean(process.env.WEB_FORAGER_BROWSER_CDP),
      // The bundled bridge keeps its own profile under ~/.web-forager. A CDP
      // attach reuses whatever browser the user pointed at, with all its logins.
      dedicated_profile: !process.env.WEB_FORAGER_BROWSER_CDP,
      shared_browser: Boolean(process.env.WEB_FORAGER_BROWSER_CDP),
    },
    storage_state: {
      loaded: Boolean(options.storageState),
      saved: Boolean(storageStateResult && storageStateResult.saved),
      path: storageStateResult && storageStateResult.path ? storageStateResult.path : "",
      skipped: storageStateResult && storageStateResult.skipped ? storageStateResult.skipped : "",
      sensitive: true,
      screened: false,
    },
    security: {
      gate,
      rule_catalog: CATALOG_DIGEST,
      rule_catalog_mismatches: CATALOG_MISMATCHES,
      dispositions: ctx.records.reduce((counts, record) => {
        const value = (record.security && record.security.disposition) || "allow";
        counts[value] = (counts[value] || 0) + 1;
        return counts;
      }, {}),
      ...(summarySecurity ? { summary: summarySecurity } : {}),
    },
    session: {
      name: session.name,
      file: sessionPath(session.name),
      captured: session.captured.length,
      chain: session.chain,
    },
    summary,
    backend: { name: backend.name, capabilities },
    warnings: [
      ...(storageStateDiscarded
        ? ["storage state was deleted because the run withheld content; it holds cookies and is not text-screened"]
        : []),
      ...(storageStateRenameError
        ? [`could not finalize storage state: ${storageStateRenameError}`]
        : []),
      ...(summaryWarning ? [summaryWarning] : []),
      ...runWarnings.filter((item) => typeof item === "string" && item.trim()),
    ],
    records: options.core ? ctx.records.map(normalizeRecord) : ctx.records,
    outputs,
  };

  if (options.out) fs.writeFileSync(options.out, `${JSON.stringify(payload, null, 2)}\n`, "utf8");

  const human = [
    `playbook: ${playbook.name}`,
    `captured: ${ctx.records.length}`,
    `status: ${status}`,
    `session: ${sessionPath(session.name)}`,
  ];
  if (outputs) human.push(`process: ${outputs.process_dir}`, `broadcast: ${outputs.broadcast_dir}`);
  if (options.out) human.push(`result: ${options.out}`);

  // A degraded run read something, but not what the playbook went looking for:
  // an empty feed, no result cards, an unreadable page. It is reported as a
  // failure with the records attached rather than as an empty success.
  if (status === "degraded") {
    const reason = (summary && summary.reason) || "the site returned nothing this playbook could read";
    if (options.agent) {
      process.stdout.write(
        `${JSON.stringify({
          ok: false,
          error: {
            code: "degraded",
            message: `degraded run: ${reason}`,
            hint: "The selectors may have drifted, the page may be blank, or the site may be rate-limiting this profile. Inspect the attached data and the record warnings before retrying.",
          },
          data: payload,
        })}\n`,
      );
    } else {
      for (const line of human) process.stdout.write(`${line}\n`);
      process.stdout.write(`${JSON.stringify(payload.records, null, 2)}\n`);
      process.stderr.write(`web-forager-browser: degraded: ${reason}\n`);
    }
    return EXIT.degraded;
  }

  emit(payload, options, human);
  return 0;
}

function fail(error, agent, gate) {
  const actorError = asActorError(error);
  const selected = gate || ACTIVE_GATE || process.env.WEB_FORAGER_INPUT_GATE || "mark";
  const safeGate = ["off", "mark", "strict", "paranoid"].includes(selected)
    ? selected
    : "mark";
  // A failure can quote a redirect target or a page marker; the error path is
  // a delivery path too.
  const safe = screenError(actorError, { gate: safeGate });
  if (agent) {
    process.stdout.write(
      `${JSON.stringify({
        ok: false,
        error: { code: safe.code, message: safe.message, hint: safe.hint },
      })}\n`,
    );
  } else {
    process.stderr.write(
      `web-forager-browser: ${safe.code}: ${safe.message}` +
        `${safe.hint ? `\nhint: ${safe.hint}` : ""}\n`,
    );
  }
  return EXIT[actorError.code] || EXIT.unexpected;
}

process.on("SIGINT", () => process.exit(130));

main()
  .then((code) => {
    process.exitCode = code;
  })
  .catch((error) => {
    process.exitCode = fail(error, false);
  });
