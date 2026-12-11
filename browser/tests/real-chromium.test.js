"use strict";

// Real-Chromium integration check for the pinning proxy.  It needs Playwright
// and a downloaded Chromium; it skips otherwise.
//
//   WEB_FORAGER_REAL_BROWSER=1 \
//   NODE_PATH=<dir-with-playwright>/node_modules \
//   PLAYWRIGHT_BROWSERS_PATH=<browser-install-dir> \
//   node --test browser/tests/real-chromium.test.js

const test = require("node:test");
const assert = require("node:assert/strict");
const http = require("node:http");
const net = require("node:net");

const { startPinningProxy } = require("../lib/pinning-proxy");

let chromium = null;
try {
  ({ chromium } = require("playwright"));
} catch {
  chromium = null;
}
const enabled = process.env.WEB_FORAGER_REAL_BROWSER === "1" && chromium;

function listen(server) {
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => resolve(server.address().port));
  });
}

test(
  "a public redirect into loopback is blocked before the private server is hit",
  { skip: enabled ? false : "set WEB_FORAGER_REAL_BROWSER=1 and install Playwright" },
  async () => {
    let privateHits = 0;

    const privateServer = http.createServer((req, res) => {
      privateHits += 1;
      res.end("private");
    });
    const privatePort = await listen(privateServer);

    const publicServer = http.createServer((req, res) => {
      if (req.url.startsWith("/redirect-private")) {
        res.writeHead(302, { Location: `http://127.0.0.1:${privatePort}/secret` });
        res.end();
        return;
      }
      if (req.url.startsWith("/redirect-name")) {
        res.writeHead(302, {
          Location: `http://private.test:${privatePort}/secret`,
        });
        res.end();
        return;
      }
      res.writeHead(200, { "Content-Type": "text/html" });
      res.end("<html><body>public page</body></html>");
    });
    const publicPort = await listen(publicServer);

    const calls = [];
    const proxy = await startPinningProxy({
      allowPrivate: false,
      allowedPorts: null,
      resolve: async (host) => {
        calls.push(host);
        return host === "public.test" ? "127.0.0.1" : null;
      },
    });

    const browser = await chromium.launch({
      headless: true,
      args: [`--proxy-bypass-list=<-loopback>`],
      proxy: { server: `http://127.0.0.1:${proxy.port}` },
    });
    const page = await browser.newPage();
    try {
      await page
        .goto(`http://public.test:${publicPort}/redirect-private`, {
          waitUntil: "domcontentloaded",
          timeout: 15000,
        })
        .catch(() => {});
      assert.equal(privateHits, 0, "loopback redirect must not reach the server");

      await page
        .goto(`http://public.test:${publicPort}/redirect-name`, {
          waitUntil: "domcontentloaded",
          timeout: 15000,
        })
        .catch(() => {});
      assert.equal(privateHits, 0, "private-name redirect must not reach the server");

      await page
        .goto(`http://public.test:${publicPort}/page`, {
          waitUntil: "domcontentloaded",
          timeout: 15000,
        })
        .catch(() => {});
      assert.match(await page.content(), /public page/);
      assert.ok(calls.includes("public.test"), "the proxy resolved the public name");
    } finally {
      await browser.close();
      await proxy.close();
      privateServer.close();
      publicServer.close();
    }
  },
);

test(
  "a resolver that changes its answer on the next connection is not trusted",
  { skip: enabled ? false : "set WEB_FORAGER_REAL_BROWSER=1 and install Playwright" },
  async () => {
    let hits = 0;
    const server = http.createServer((req, res) => {
      hits += 1;
      res.end("ok");
    });
    const port = await listen(server);
    let answers = 0;
    const proxy = await startPinningProxy({
      allowPrivate: false,
      allowedPorts: null,
      resolve: async (host) => {
        if (host !== "rebind.test") return null;
        answers += 1;
        return answers === 1 ? "127.0.0.1" : null;
      },
    });
    const browser = await chromium.launch({
      headless: true,
      args: ["--proxy-bypass-list=<-loopback>"],
      proxy: { server: `http://127.0.0.1:${proxy.port}` },
    });
    const page = await browser.newPage();
    try {
      await page
        .goto(`http://rebind.test:${port}/first`, { timeout: 15000 })
        .catch(() => {});
      assert.equal(hits, 1, "the first answer connects");
      await page
        .goto(`http://rebind.test:${port}/second`, { timeout: 15000 })
        .catch(() => {});
      assert.equal(hits, 1, "the changed answer is refused");
      assert.ok(answers >= 2, "each connection resolved the name again");
    } finally {
      await browser.close();
      await proxy.close();
      server.close();
    }
  },
);

const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const https = require("node:https");
const os = require("node:os");
const path = require("node:path");

let openssl = false;
try {
  execFileSync("openssl", ["version"], { stdio: "ignore" });
  openssl = true;
} catch {
  openssl = false;
}

test(
  "an HTTPS redirect into loopback is blocked at the CONNECT hop",
  {
    skip: enabled && openssl ? false : "needs Playwright and openssl",
  },
  async () => {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), "wf-tls-"));
    const keyPath = path.join(directory, "key.pem");
    const certPath = path.join(directory, "cert.pem");
    execFileSync("openssl", [
      "req", "-x509", "-newkey", "rsa:2048", "-nodes",
      "-keyout", keyPath, "-out", certPath, "-days", "1",
      "-subj", "/CN=public.test",
      "-addext", "subjectAltName=DNS:public.test",
    ], { stdio: "ignore" });
    const tls = { key: fs.readFileSync(keyPath), cert: fs.readFileSync(certPath) };

    let privateHits = 0;
    const privateServer = https.createServer(tls, (req, res) => {
      privateHits += 1;
      res.end("private");
    });
    const privatePort = await listen(privateServer);

    const publicServer = https.createServer(tls, (req, res) => {
      if (req.url.startsWith("/redirect")) {
        res.writeHead(302, {
          Location: `https://127.0.0.1:${privatePort}/secret`,
        });
        res.end();
        return;
      }
      res.writeHead(200, { "Content-Type": "text/html" });
      res.end("<html><body>secure public page</body></html>");
    });
    const publicPort = await listen(publicServer);

    const proxy = await startPinningProxy({
      allowPrivate: false,
      allowedPorts: null,
      resolve: async (host) => (host === "public.test" ? "127.0.0.1" : null),
    });
    const browser = await chromium.launch({
      headless: true,
      args: ["--proxy-bypass-list=<-loopback>"],
      proxy: { server: `http://127.0.0.1:${proxy.port}` },
    });
    const context = await browser.newContext({ ignoreHTTPSErrors: true });
    const page = await context.newPage();
    try {
      await page
        .goto(`https://public.test:${publicPort}/`, { timeout: 20000 })
        .catch(() => {});
      assert.match(await page.content(), /secure public page/);

      await page
        .goto(`https://public.test:${publicPort}/redirect`, { timeout: 20000 })
        .catch(() => {});
      assert.equal(privateHits, 0, "the CONNECT redirect must not reach the private server");
    } finally {
      await browser.close();
      await proxy.close();
      privateServer.close();
      publicServer.close();
      fs.rmSync(directory, { recursive: true, force: true });
    }
  },
);
