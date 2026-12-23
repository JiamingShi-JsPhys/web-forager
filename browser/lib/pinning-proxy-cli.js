"use strict";

// Standalone launcher for the pinning proxy. The Python render path starts
// this with Node and points Chromium at it, so a rendered page uses the same
// checked-IP egress as browser mode instead of resolving the name itself.
//
//   node browser/lib/pinning-proxy-cli.js
//
// It prints one JSON line {"port":...,"token":...} and stays alive until
// SIGTERM/SIGINT or stdin closes.

const crypto = require("node:crypto");

const { startPinningProxy } = require("./pinning-proxy");
const {
  allowPrivateEnabled,
  assertNoStrictIsolationConflict,
  parsePortList,
} = require("./network-policy");

async function main() {
  const token =
    String(process.env.WEB_FORAGER_PROXY_TOKEN || "").trim() ||
    crypto.randomBytes(16).toString("hex");
  assertNoStrictIsolationConflict(process.env);
  const allowPrivate = allowPrivateEnabled(process.env);
  const rawPorts = String(process.env.WEB_FORAGER_RENDER_ALLOWED_PORTS || "").trim();
  let allowedPorts = [80, 443];
  if (/^(any|\*)$/i.test(rawPorts)) {
    allowedPorts = null;
  } else if (rawPorts) {
    allowedPorts = parsePortList(rawPorts, [80, 443]);
    if (allowedPorts === null) {
      throw new Error(
        "WEB_FORAGER_RENDER_ALLOWED_PORTS must be a comma-separated list " +
          "of valid ports (1-65535)",
      );
    }
  }
  const proxy = await startPinningProxy({
    allowPrivate,
    token,
    // Rendering defaults to the same 80/443 policy as browser mode; an
    // operator who needs 8080/8443 adds it explicitly.
    allowedPorts,
  });
  process.stdout.write(`${JSON.stringify({ port: proxy.port, token })}\n`);

  let closing = false;
  const shutdown = async () => {
    if (closing) return;
    closing = true;
    try {
      await proxy.close();
    } finally {
      process.exit(0);
    }
  };
  process.on("SIGTERM", shutdown);
  process.on("SIGINT", shutdown);
  process.stdin.resume();
  process.stdin.on("end", shutdown);
  process.stdin.on("close", shutdown);
}

main().catch((error) => {
  process.stderr.write(
    `pinning-proxy-cli: ${error && error.message ? error.message : error}\n`,
  );
  process.exit(1);
});
