"use strict";

// A local egress proxy that pins every connection to the IP the guard checked.
// Chromium is launched with --proxy-server pointing here, so HTTP, HTTPS
// CONNECT, redirects, subresources and WebSockets all pass through one place;
// the proxy resolves once, checks every answer and connects to that address.
// The Host header and TLS SNI stay in the client's bytes, so pinning does not
// break certificate verification.

const http = require("node:http");
const net = require("node:net");
const { URL } = require("node:url");

const { resolvePublicAddress } = require("./netguard");

function connectTarget(raw) {
  const value = String(raw || "");
  const bracketed = value.match(/^\[([^\]]+)\]:(\d+)$/);
  if (bracketed) return { host: bracketed[1], port: Number(bracketed[2]) };
  const plain = value.match(/^([^:]+):(\d+)$/);
  if (plain) return { host: plain[1], port: Number(plain[2]) };
  return { host: value, port: 443 };
}

function startPinningProxy(options = {}) {
  const allowPrivate = Boolean(options.allowPrivate);
  const sockets = new Set();
  const tunnels = new Set();

  const server = http.createServer((req, res) => {
    let target;
    try {
      target = new URL(String(req.url || ""));
    } catch {
      res.writeHead(400);
      res.end("bad proxy request");
      return;
    }
    if (target.protocol !== "http:") {
      res.writeHead(400);
      res.end("only absolute http:// proxy requests are supported");
      return;
    }
    const host = target.hostname;
    const port = Number(target.port || 80);
    resolvePublicAddress(host, port, { allowPrivate })
      .then((address) => {
        if (!address) {
          res.writeHead(403);
          res.end("blocked by web-forager");
          return;
        }
        const headers = { ...req.headers, host: target.host };
        delete headers["proxy-connection"];
        const upstream = http.request(
          {
            host: address,
            port,
            method: req.method,
            path: `${target.pathname}${target.search}`,
            headers,
          },
          (upstreamResponse) => {
            res.writeHead(upstreamResponse.statusCode || 502, upstreamResponse.headers);
            upstreamResponse.pipe(res);
          },
        );
        upstream.on("error", () => {
          if (!res.headersSent) res.writeHead(502);
          res.end("upstream failed");
        });
        req.pipe(upstream);
      })
      .catch(() => {
        res.writeHead(502);
        res.end("resolution failed");
      });
  });

  server.on("connect", (req, clientSocket, head) => {
    const { host, port } = connectTarget(req.url);
    sockets.add(clientSocket);
    clientSocket.on("close", () => sockets.delete(clientSocket));
    resolvePublicAddress(host, port, { allowPrivate })
      .then((address) => {
        if (!address) {
          clientSocket.end("HTTP/1.1 403 Forbidden\r\n\r\n");
          return;
        }
        const upstream = net.connect(port, address, () => {
          tunnels.add(upstream);
          upstream.on("close", () => tunnels.delete(upstream));
          clientSocket.write("HTTP/1.1 200 Connection Established\r\n\r\n");
          if (head && head.length) upstream.write(head);
          clientSocket.pipe(upstream);
          upstream.pipe(clientSocket);
        });
        upstream.on("error", () => clientSocket.destroy());
        clientSocket.on("error", () => upstream.destroy());
      })
      .catch(() => clientSocket.end("HTTP/1.1 502 Bad Gateway\r\n\r\n"));
  });

  server.on("connection", (socket) => {
    sockets.add(socket);
    socket.on("close", () => sockets.delete(socket));
  });

  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      resolve({
        port: server.address().port,
        close: () =>
          new Promise((done) => {
            for (const socket of sockets) socket.destroy();
            for (const tunnel of tunnels) tunnel.destroy();
            if (typeof server.closeAllConnections === "function") {
              server.closeAllConnections();
            }
            server.close(() => done());
          }),
      });
    });
  });
}

module.exports = { startPinningProxy, connectTarget };
