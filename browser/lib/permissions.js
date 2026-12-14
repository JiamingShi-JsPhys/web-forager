"use strict";

// Give a file or directory an owner-only permission set on both platforms.
// POSIX uses chmod; Windows uses an explicit DACL because POSIX modes do not
// map to Windows user/group permissions.

const fs = require("node:fs");
const { spawnSync } = require("node:child_process");

function restrictPath(target, options = {}) {
  const directory = Boolean(options.directory);
  const exact = Boolean(options.exact);
  if (process.platform !== "win32") {
    try {
      fs.chmodSync(target, directory ? 0o700 : 0o600);
      return true;
    } catch {
      return false;
    }
  }
  if (exact) return restrictExactWindows(target);
  const user = String(process.env.USERNAME || "").trim();
  if (!user) return false;
  const args = [target, "/inheritance:r", "/grant:r", `${user}:F`];
  if (directory) args.push("/T");
  const result = spawnSync("icacls", args, { stdio: "ignore" });
  return Boolean(result && !result.error && result.status === 0);
}

// `icacls /grant:r` replaces the owner's grant but leaves unrelated explicit
// ACEs in place. For a single secret file, build the DACL from scratch so the
// owner is the only trustee and inheritance is off.
function restrictExactWindows(target) {
  const script = [
    "$ErrorActionPreference='Stop'",
    "$p=$env:WF_ACL_PATH",
    "$acl=Get-Acl -LiteralPath $p",
    "$acl.SetAccessRuleProtection($true,$false)",
    "$acl.Access | ForEach-Object { [void]$acl.RemoveAccessRule($_) }",
    "$me=[System.Security.Principal.WindowsIdentity]::GetCurrent().Name",
    "$rule=New-Object System.Security.AccessControl.FileSystemAccessRule($me,'FullControl','Allow')",
    "$acl.AddAccessRule($rule)",
    "Set-Acl -LiteralPath $p -AclObject $acl",
  ].join("; ");
  const result = spawnSync(
    "powershell",
    ["-NoProfile", "-NonInteractive", "-Command", script],
    {
      stdio: "ignore",
      env: { ...process.env, WF_ACL_PATH: target },
    },
  );
  return Boolean(result && !result.error && result.status === 0);
}

module.exports = { restrictPath };
