"use strict";

// Storage state holds cookies and logins. It is never text-screened, so it is
// written to a temporary path first and only moved to the operator's path
// after the run's records, summary and compliance checks have been screened.

const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");

const STALE_MS = 60 * 60 * 1000;

function tempPathFor(target) {
  return `${target}.tmp-${process.pid}-${Date.now()}-${crypto
    .randomBytes(6)
    .toString("hex")}`;
}

function isInsideRealPath(root, target) {
  // String prefixes miss symlinks and Windows junctions: resolve the parent
  // and the root first, then compare path components.
  try {
    const realRoot = fs.realpathSync(root);
    const realParent = fs.realpathSync(path.dirname(target));
    const left = process.platform === "win32" ? realRoot.toLowerCase() : realRoot;
    const right = process.platform === "win32" ? realParent.toLowerCase() : realParent;
    const relative = path.relative(left, right);
    return relative === "" || (!relative.startsWith("..") && !path.isAbsolute(relative));
  } catch {
    return false;
  }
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
  if (process.platform !== "win32") {
    // POSIX rename replaces an existing target atomically; a failure leaves
    // both the old target and the temporary file in place.
    fs.renameSync(temp, target);
    try {
      fs.chmodSync(target, 0o600);
    } catch {
      // The directory mode still restricts the file; the caller reports it.
    }
    return target;
  }
  // Windows rename does not replace an existing target. Keep the old state as
  // a backup and restore it if the new one cannot be installed.
  const backup = `${target}.bak-${process.pid}-${Date.now()}`;
  const existed = fs.existsSync(target);
  if (existed) fs.renameSync(target, backup);
  try {
    fs.renameSync(temp, target);
  } catch (error) {
    if (existed && fs.existsSync(backup)) {
      try {
        fs.renameSync(backup, target);
      } catch {
        // The error below names the failed install; the backup remains.
      }
    }
    throw error;
  }
  if (existed) {
    try {
      fs.rmSync(backup, { force: true });
    } catch {
      // A leftover backup is still restricted by the directory mode.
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
  isInsideRealPath,
  cleanupStaleStorageTemps,
  finalizeStorageState,
  discardStorageState,
};
