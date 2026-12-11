"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const {
  tempPathFor,
  cleanupStaleStorageTemps,
  finalizeStorageState,
  discardStorageState,
} = require("../lib/storage");

function tempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "wf-storage-"));
}

test("stale temporary files are removed and fresh ones are kept", () => {
  const directory = tempDir();
  const target = path.join(directory, "state.json");
  const stale = `${target}.tmp-1-2`;
  const fresh = `${target}.tmp-3-4`;
  fs.writeFileSync(stale, "old");
  fs.writeFileSync(fresh, "new");
  const old = Date.now() - 2 * 60 * 60 * 1000;
  fs.utimesSync(stale, old / 1000, old / 1000);

  assert.equal(cleanupStaleStorageTemps(target), 1);
  assert.equal(fs.existsSync(stale), false);
  assert.equal(fs.existsSync(fresh), true);
  fs.rmSync(directory, { recursive: true, force: true });
});

test("finalize moves the temporary file to the target", () => {
  const directory = tempDir();
  const target = path.join(directory, "state.json");
  const temp = tempPathFor(target);
  fs.writeFileSync(temp, "{}");

  finalizeStorageState(temp, target);
  assert.equal(fs.readFileSync(target, "utf8"), "{}");
  assert.equal(fs.existsSync(temp), false);
  fs.rmSync(directory, { recursive: true, force: true });
});

test("discard removes the temporary file and leaves no target", () => {
  const directory = tempDir();
  const target = path.join(directory, "state.json");
  const temp = tempPathFor(target);
  fs.writeFileSync(temp, "{}");

  assert.equal(discardStorageState(temp), true);
  assert.equal(fs.existsSync(temp), false);
  assert.equal(fs.existsSync(target), false);
  fs.rmSync(directory, { recursive: true, force: true });
});

const { isInsideRealPath } = require("../lib/storage");

test("finalize replaces an existing target and removes the backup", () => {
  const directory = tempDir();
  const target = path.join(directory, "state.json");
  const temp = tempPathFor(target);
  fs.writeFileSync(target, "old");
  fs.writeFileSync(temp, "new");

  finalizeStorageState(temp, target);
  assert.equal(fs.readFileSync(target, "utf8"), "new");
  assert.equal(
    fs.readdirSync(directory).some((name) => name.includes(".bak-")),
    false,
  );
  fs.rmSync(directory, { recursive: true, force: true });
});

test("realpath containment catches a symlinked parent", () => {
  const directory = tempDir();
  const root = path.join(directory, "root");
  const other = path.join(directory, "other");
  const link = path.join(directory, "link");
  fs.mkdirSync(root);
  fs.mkdirSync(other);
  fs.symlinkSync(root, link, process.platform === "win32" ? "junction" : "dir");

  assert.equal(isInsideRealPath(root, path.join(link, "state.json")), true);
  assert.equal(isInsideRealPath(root, path.join(other, "state.json")), false);
  fs.rmSync(directory, { recursive: true, force: true });
});
