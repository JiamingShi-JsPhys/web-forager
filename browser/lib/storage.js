"use strict";

// Storage state holds cookies and logins. It is never text-screened, so it is
// written to a temporary path first and only moved to the operator's path
// after the run's records, summary and compliance checks have been screened.

const fs = require("node:fs");
const path = require("node:path");

const STALE_MS = 60 * 60 * 1000;

function tempPathFor(target) {
  return `${target}.tmp-${process.pid}-${Date.now()}`;
}

function cleanupStaleStorageTemps(target, maxAgeMs = STALE_MS, now = Date.now()) {
  const directory = path.dirname(target);
  const prefix = `${path.basename(target)}.tmp-`;
  let removed = 0;
  try {
    for (const name of fs.readdirSync(directory)) {
      if (!name.startsWith(prefix)) continue;
      const candidate = path.join(directory, name);
      try {
        const stat = fs.statSync(candidate);
        if (now - stat.mtimeMs > maxAgeMs) {
          fs.unlinkSync(candidate);
          removed += 1;
        }
      } catch {
        // A file that vanished between readdir and stat is already gone.
      }
    }
  } catch {
    // A missing directory is not a reason to fail the run.
  }
  return removed;
}

function finalizeStorageState(temp, target) {
  // The temporary file lives in the target directory, so rename is atomic on
  // the same volume. Remove an existing target first: on Windows rename does
  // not replace one.
  try {
    fs.rmSync(target, { force: true });
  } catch {
    // Keep going; rename reports the real error.
  }
  fs.renameSync(temp, target);
  if (process.platform !== "win32") {
    try {
      fs.chmodSync(target, 0o600);
    } catch {
      // The file is still restricted by the directory mode.
    }
  }
  return target;
}

function discardStorageState(temp) {
  try {
    fs.rmSync(temp, { force: true });
    return true;
  } catch {
    return false;
  }
}

module.exports = {
  tempPathFor,
  cleanupStaleStorageTemps,
  finalizeStorageState,
  discardStorageState,
};
