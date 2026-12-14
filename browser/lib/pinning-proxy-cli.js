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

async function main() {
  const token =
    String(process.env.WEB_FORAGER_PROXY_TOKEN || "").trim() ||
    crypto.randomBytes(16).toString("hex");
  const allowPrivate =
    String(process.env.WEB_FORAGER_ALLOW_PRIVATE || "").trim() === "1";
  const proxy = await startPinningProxy({
    allowPrivate,
    token,
    // A rendered page may legitimately use a non-standard port; the address
    // guard, not the port list, is the boundary here.
    allowedPorts: null,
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
