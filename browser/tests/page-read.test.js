"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const { contextFor, FakeBackend } = require("./helpers");
const pageRead = require("../playbooks/page-read");

test("page-read captures a public page", async () => {
  const backend = new FakeBackend([
    {
      url: "https://example.org/post",
      title: "A post",
      nodes: [{ role: "content", name: "A long enough body about the subject." }],
    },
  ]);
  const ctx = contextFor(backend, { url: "https://example.org/post", allowPrivate: true });
  const result = await pageRead.run(ctx);

  assert.equal(result.summary.status, "ok");
  assert.match(ctx.records[0].markdown, /long enough body/);
  assert.ok(ctx.session.visited.includes("https://example.org/post"));
});

test("page-read reports an English login wall as login_required", async () => {
  const backend = new FakeBackend([
    {
      url: "https://x.com/home",
      title: "X",
      nodes: [{ role: "content", name: "Log in to continue" }],
    },
  ]);
  const ctx = contextFor(backend, { url: "https://x.com/home", allowPrivate: true });
  await assert.rejects(
    () => pageRead.run(ctx),
    (error) => error.code === "login_required",
  );
});

test("page-read rejects a non-http URL", async () => {
  const ctx = contextFor(new FakeBackend([]), { url: "file:///etc/passwd" });
  await assert.rejects(
    () => pageRead.run(ctx),
    (error) => error.code === "argument",
  );
});
