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

const { spawn } = require("node:child_process");
const { once } = require("node:events");

function startBridge(env = {}) {
  const child = spawn(
    process.execPath,
    [path.resolve(__dirname, "..", "bridges", "playwright-bridge.js")],
    {
      cwd: path.resolve(__dirname, "..", ".."),
      env: {
        ...process.env,
        WEB_FORAGER_BROWSER_PROFILE: "off",
        ...env,
      },
      stdio: ["pipe", "pipe", "pipe"],
    },
  );
  let buffer = "";
  let nextId = 1;
  const pending = new Map();
  child.stdout.setEncoding("utf8");
  child.stdout.on("data", (chunk) => {
    buffer += chunk;
    let newline;
    while ((newline = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, newline).trim();
      buffer = buffer.slice(newline + 1);
      if (!line) continue;
      let message;
      try {
        message = JSON.parse(line);
      } catch {
        continue;
      }
      const handler = pending.get(message.id);
      if (handler) {
        pending.delete(message.id);
        handler(message);
      }
    }
  });
  let stderrText = "";
  child.stderr.setEncoding("utf8");
  child.stderr.on("data", (chunk) => {
    stderrText = (stderrText + chunk).slice(-100000);
  });
  function request(method, params, timeoutMs = 30000) {
    const id = nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        pending.delete(id);
        reject(new Error("bridge timeout"));
      }, timeoutMs);
      pending.set(id, (message) => {
        clearTimeout(timer);
        resolve(message);
      });
      child.stdin.write(
        `${JSON.stringify({ jsonrpc: "2.0", id, method, params })}\n`,
      );
    });
  }
  async function close() {
    try {
      child.stdin.end();
    } catch {
      // stdin already gone
    }
    await Promise.race([
      once(child, "close"),
      new Promise((resolve) => setTimeout(resolve, 5000)).then(() => undefined),
    ]);
    try {
      child.kill("SIGKILL");
    } catch {
      // already exited
    }
  }
  return { child, request, close, stderr: () => stderrText };
}

test(
  "the real bridge refuses a file:// navigation",
  { skip: enabled ? false : "set WEB_FORAGER_REAL_BROWSER=1 and install Playwright" },
  async () => {
    const bridge = startBridge();
    try {
      const response = await bridge.request("goto", {
        url: "file:///C:/Windows/win.ini",
      });
      assert.ok(response.error, "goto must fail");
      assert.match(String(response.error.message), /only opens http/i);
    } finally {
      await bridge.close();
    }
  },
);

test(
  "the real bridge blocks a private navigation before the server is hit",
  { skip: enabled ? false : "set WEB_FORAGER_REAL_BROWSER=1 and install Playwright" },
  async () => {
    let hits = 0;
    const server = http.createServer((req, res) => {
      hits += 1;
      res.end("private");
    });
    const port = await listen(server);
    const bridge = startBridge({ WEB_FORAGER_ALLOW_PRIVATE: "" });
    try {
      const response = await bridge.request(
        "goto",
        { url: `http://127.0.0.1:${port}/` },
        60000,
      );
      assert.ok(response.error || !response.result, "navigation is refused");
      assert.equal(hits, 0, "the private server was not contacted");
    } finally {
      await bridge.close();
      server.close();
    }
  },
);

function waitFor(predicate, timeoutMs = 8000) {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    const tick = () => {
      try {
        if (predicate()) {
          resolve();
          return;
        }
      } catch (error) {
        reject(error);
        return;
      }
      if (Date.now() >= deadline) {
        reject(new Error("condition was not met before the deadline"));
        return;
      }
      setTimeout(tick, 50);
    };
    tick();
  });
}

test(
  "the real bridge route fetch forwards cookies and follows redirects",
  { skip: enabled ? false : "set WEB_FORAGER_REAL_BROWSER=1 and install Playwright" },
  async () => {
    let seenCookie = "";
    let failedCookie = "";
    let finalHits = 0;
    const server = http.createServer((req, res) => {
      if (req.url.startsWith("/login")) {
        res.writeHead(200, {
          "Content-Type": "text/html",
          "Set-Cookie": "sid=route-cookie; Path=/; HttpOnly",
        });
        res.end('<html><body>login<img src="/cookie-check"></body></html>');
        return;
      }
      if (req.url.startsWith("/cookie-check")) {
        seenCookie = req.headers.cookie || "";
        res.writeHead(200, { "Content-Type": "text/plain" });
        res.end("ok");
        return;
      }
      if (req.url.startsWith("/cookie-fail")) {
        failedCookie = req.headers.cookie || "";
        req.socket.destroy();
        return;
      }
      if (req.url.startsWith("/redirect")) {
        res.writeHead(302, { Location: "/final" });
        res.end();
        return;
      }
      if (req.url.startsWith("/final")) {
        finalHits += 1;
        res.writeHead(200, { "Content-Type": "text/html" });
        res.end("<html><body>final destination page</body></html>");
        return;
      }
      res.writeHead(404);
      res.end("missing");
    });
    const port = await listen(server);
    const bridge = startBridge({
      WEB_FORAGER_ALLOW_PRIVATE: "1",
      WEB_FORAGER_BROWSER_ALLOWED_PORTS: String(port),
    });
    try {
      const login = await bridge.request(
        "goto",
        { url: `http://127.0.0.1:${port}/login` },
        60000,
      );
      assert.ok(login.result, JSON.stringify(login.error));
      await waitFor(() => seenCookie.includes("sid=route-cookie"));
      assert.match(seenCookie, /sid=route-cookie/);

      const redirected = await bridge.request(
        "goto",
        { url: `http://127.0.0.1:${port}/redirect` },
        60000,
      );
      assert.ok(redirected.result, JSON.stringify(redirected.error));
      assert.match(redirected.result.url, /\/final$/);
      assert.equal(finalHits, 1);

      const failed = await bridge.request(
        "goto",
        { url: `http://127.0.0.1:${port}/cookie-fail` },
        60000,
      );
      assert.ok(failed.error || !failed.result);
      assert.match(failedCookie, /sid=route-cookie/);
      assert.doesNotMatch(bridge.stderr(), /route-cookie/);
      assert.doesNotMatch(JSON.stringify(failed), /route-cookie/);
    } finally {
      await bridge.close();
      server.close();
    }
  },
);

test(
  "the real bridge enforces the target-port allowlist and method/upload caps",
  { skip: enabled ? false : "set WEB_FORAGER_REAL_BROWSER=1 and install Playwright" },
  async () => {
    const received = [];
    const server = http.createServer((req, res) => {
      if (req.url.startsWith("/page")) {
        res.writeHead(200, { "Content-Type": "text/html" });
        res.end(
          '<html><body><script>' +
            "fetch('/api', { method: 'POST', body: 'small' }).catch(() => {});" +
            "fetch('/api', { method: 'POST', body: 'x'.repeat(64) }).catch(() => {});" +
            "</script></body></html>",
        );
        return;
      }
      if (req.url.startsWith("/api")) {
        const chunks = [];
        req.on("data", (chunk) => chunks.push(chunk));
        req.on("end", () => {
          received.push(Buffer.concat(chunks).toString());
          res.writeHead(200, { "Content-Type": "text/plain" });
          res.end("accepted");
        });
        return;
      }
      res.writeHead(200, { "Content-Type": "text/html" });
      res.end("<html><body>ok</body></html>");
    });
    const port = await listen(server);

    const blocked = startBridge({
      WEB_FORAGER_ALLOW_PRIVATE: "1",
    });
    try {
      const refused = await blocked.request(
        "goto",
        { url: `http://127.0.0.1:${port}/page` },
        60000,
      );
      assert.ok(refused.error || !refused.result, "non-allowed port is refused");
      assert.equal(received.length, 0, "the non-allowed port was not contacted");
    } finally {
      await blocked.close();
    }

    const bridge = startBridge({
      WEB_FORAGER_ALLOW_PRIVATE: "1",
      WEB_FORAGER_BROWSER_ALLOWED_PORTS: String(port),
      WEB_FORAGER_BROWSER_ALLOW_METHODS: "POST",
      WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES: "16",
    });
    try {
      const page = await bridge.request(
        "goto",
        { url: `http://127.0.0.1:${port}/page` },
        60000,
      );
      assert.ok(page.result, JSON.stringify(page.error));
      await waitFor(() => received.length >= 1);
      await new Promise((resolve) => setTimeout(resolve, 400));
      assert.deepEqual(received, ["small"], "small POST passes; oversized POST is refused");
    } finally {
      await bridge.close();
      server.close();
    }
  },
);

test(
  "global strict isolation refuses CDP even with the unsafe opt-in set",
  { skip: enabled ? false : "set WEB_FORAGER_REAL_BROWSER=1 and install Playwright" },
  async () => {
    const bridge = startBridge({
      WEB_FORAGER_STRICT_ISOLATION: "1",
      WEB_FORAGER_BROWSER_ALLOW_UNSAFE_CDP: "1",
      WEB_FORAGER_BROWSER_CDP: "http://127.0.0.1:9",
      WEB_FORAGER_ALLOW_PRIVATE: "",
    });
    try {
      const response = await bridge.request(
        "goto",
        { url: "https://example.org/" },
        60000,
      );
      assert.ok(response.error, "strict isolation must refuse the start");
      assert.match(String(response.error.message), /strict|CDP attach is disabled/i);
    } finally {
      await bridge.close();
    }
  },
);

test(
  "the real bridge fails closed on strict/private conflict and invalid ports",
  { skip: enabled ? false : "set WEB_FORAGER_REAL_BROWSER=1 and install Playwright" },
  async () => {
    const conflict = startBridge({
      WEB_FORAGER_STRICT_ISOLATION: "1",
      WEB_FORAGER_ALLOW_PRIVATE: "yes",
    });
    try {
      const response = await conflict.request(
        "goto",
        { url: "https://example.org/" },
        60000,
      );
      assert.ok(response.error, "strict + allow-private must be refused");
      assert.match(String(response.error.message), /conflicts/);
    } finally {
      await conflict.close();
    }
    const badPorts = startBridge({
      WEB_FORAGER_BROWSER_ALLOWED_PORTS: "8443,invalid",
    });
    try {
      const response = await badPorts.request(
        "goto",
        { url: "https://example.org/" },
        60000,
      );
      assert.ok(response.error, "invalid port config must be refused");
      assert.match(String(response.error.message), /ALLOWED_PORTS|valid ports/);
    } finally {
      await badPorts.close();
    }
  },
);

test(
  "the real bridge refuses an upload above the default 1 MiB cap",
  { skip: enabled ? false : "set WEB_FORAGER_REAL_BROWSER=1 and install Playwright" },
  async () => {
    let apiHits = 0;
    const server = http.createServer((req, res) => {
      if (req.url.startsWith("/page")) {
        res.writeHead(200, { "Content-Type": "text/html" });
        res.end(
          "<html><body><script>" +
            "fetch('/api', { method: 'POST', body: 'x'.repeat(1024 * 1024 + 1) })" +
            ".catch(() => {});" +
            "</script></body></html>",
        );
        return;
      }
      if (req.url.startsWith("/api")) {
        apiHits += 1;
        res.writeHead(200, { "Content-Type": "text/plain" });
        res.end("accepted");
        return;
      }
      res.writeHead(404);
      res.end("missing");
    });
    const port = await listen(server);
    const bridge = startBridge({
      WEB_FORAGER_ALLOW_PRIVATE: "1",
      WEB_FORAGER_BROWSER_ALLOWED_PORTS: String(port),
      WEB_FORAGER_BROWSER_ALLOW_METHODS: "POST",
    });
    try {
      const page = await bridge.request(
        "goto",
        { url: `http://127.0.0.1:${port}/page` },
        60000,
      );
      assert.ok(page.result, JSON.stringify(page.error));
      await new Promise((resolve) => setTimeout(resolve, 700));
      assert.equal(apiHits, 0, "oversized upload never reaches the server");
      assert.doesNotMatch(bridge.stderr(), /x{100}/);
    } finally {
      await bridge.close();
      server.close();
    }
  },
);

test(
  "the real bridge enforces the shared active request limit",
  { skip: enabled ? false : "set WEB_FORAGER_REAL_BROWSER=1 and install Playwright" },
  async () => {
    let active = 0;
    let maxActive = 0;
    let hits = 0;
    let releaseGate;
    let notifyStarted;
    const started = new Promise((resolve) => {
      notifyStarted = resolve;
    });
    const gate = new Promise((resolve) => {
      releaseGate = resolve;
    });
    const server = http.createServer(async (req, res) => {
      if (req.url.startsWith("/page")) {
        res.writeHead(200, { "Content-Type": "text/html" });
        res.end(
          "<html><body><script>" +
            "Promise.all(Array.from({ length: 6 }, () => " +
            "fetch('/slow').catch(() => null))).then(() => { document.title = 'done'; });" +
            "</script></body></html>",
        );
        return;
      }
      if (req.url.startsWith("/slow")) {
        hits += 1;
        active += 1;
        maxActive = Math.max(maxActive, active);
        if (active >= 2) notifyStarted();
        res.writeHead(200, { "Content-Type": "text/plain" });
        res.write("x");
        await gate;
        active -= 1;
        res.end("done");
        return;
      }
      res.writeHead(404);
      res.end("missing");
    });
    const port = await listen(server);
    const bridge = startBridge({
      WEB_FORAGER_ALLOW_PRIVATE: "1",
      WEB_FORAGER_BROWSER_ALLOWED_PORTS: String(port),
      WEB_FORAGER_BROWSER_MAX_ACTIVE: "2",
    });
    try {
      const page = await bridge.request(
        "goto",
        { url: `http://127.0.0.1:${port}/page` },
        60000,
      );
      assert.ok(page.result, JSON.stringify(page.error));
      await started;
      await new Promise((resolve) => setTimeout(resolve, 300));
      assert.ok(maxActive <= 2, `max concurrent ${maxActive}`);
      assert.equal(hits, 2, "excess concurrent requests are refused");
      releaseGate();
      await bridge.request("snapshot", {}, 30000);
    } finally {
      releaseGate();
      await bridge.close();
      server.close();
    }
  },
);

test(
  "the real bridge route fetch follows redirect statuses and preserves POST on 307/308",
  { skip: enabled ? false : "set WEB_FORAGER_REAL_BROWSER=1 and install Playwright" },
  async () => {
    const postArrivals = [];
    const server = http.createServer((req, res) => {
      const redirect = req.url.match(/^\/r(301|302|303|307|308)$/);
      if (redirect) {
        res.writeHead(Number(redirect[1]), { Location: `/final-${redirect[1]}` });
        res.end();
        return;
      }
      if (/^\/final-/.test(req.url)) {
        res.writeHead(200, { "Content-Type": "text/html" });
        res.end(`<html><body>arrived ${req.url}</body></html>`);
        return;
      }
      if (req.url === "/post307" || req.url === "/post308") {
        res.writeHead(req.url === "/post307" ? 307 : 308, {
          Location: "/submit-final",
        });
        res.end();
        return;
      }
      if (req.url === "/post-page") {
        res.writeHead(200, { "Content-Type": "text/html" });
        res.end(
          "<html><body><script>" +
            "fetch('/post307', { method: 'POST', body: 'payload-307' }).catch(() => {});" +
            "fetch('/post308', { method: 'POST', body: 'payload-308' }).catch(() => {});" +
            "</script></body></html>",
        );
        return;
      }
      if (req.url.startsWith("/submit-final")) {
        const chunks = [];
        req.on("data", (chunk) => chunks.push(chunk));
        req.on("end", () => {
          postArrivals.push({
            method: req.method,
            body: Buffer.concat(chunks).toString(),
          });
          res.writeHead(200, { "Content-Type": "text/plain" });
          res.end("ok");
        });
        return;
      }
      res.writeHead(404);
      res.end("missing");
    });
    const port = await listen(server);
    const bridge = startBridge({
      WEB_FORAGER_ALLOW_PRIVATE: "1",
      WEB_FORAGER_BROWSER_ALLOWED_PORTS: String(port),
      WEB_FORAGER_BROWSER_ALLOW_METHODS: "POST",
    });
    try {
      for (const status of ["301", "302", "303", "307", "308"]) {
        const response = await bridge.request(
          "goto",
          { url: `http://127.0.0.1:${port}/r${status}` },
          60000,
        );
        assert.ok(response.result, `${status}: ${JSON.stringify(response.error)}`);
        assert.match(response.result.url, new RegExp(`/final-${status}$`));
      }
      const postPage = await bridge.request(
        "goto",
        { url: `http://127.0.0.1:${port}/post-page` },
        60000,
      );
      assert.ok(postPage.result, JSON.stringify(postPage.error));
      await waitFor(() => postArrivals.length >= 2);
      assert.deepEqual(
        postArrivals.map((item) => `${item.method}:${item.body}`).sort(),
        ["POST:payload-307", "POST:payload-308"],
      );
    } finally {
      await bridge.close();
      server.close();
    }
  },
);
