"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { restrictPath } = require("../lib/permissions");

test("a temp file can be restricted to its owner", () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "wf-perm-"));
  const file = path.join(directory, "secret.json");
  fs.writeFileSync(file, "{}");
  try {
    assert.equal(restrictPath(file), true);
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});
