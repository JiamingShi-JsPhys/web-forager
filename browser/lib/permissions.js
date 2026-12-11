"use strict";

// Give a file or directory an owner-only permission set on both platforms.
// POSIX uses chmod; Windows uses an explicit DACL because POSIX modes do not
// map to Windows user/group permissions.

const fs = require("node:fs");
const { spawnSync } = require("node:child_process");

function restrictPath(target, options = {}) {
  const directory = Boolean(options.directory);
  if (process.platform !== "win32") {
    try {
      fs.chmodSync(target, directory ? 0o700 : 0o600);
      return true;
    } catch {
      return false;
    }
  }
  const user = String(process.env.USERNAME || "").trim();
  if (!user) return false;
  const args = [target, "/inheritance:r", "/grant:r", `${user}:F`];
  if (directory) args.push("/T");
  const result = spawnSync("icacls", args, { stdio: "ignore" });
  return Boolean(result && !result.error && result.status === 0);
}

module.exports = { restrictPath };
