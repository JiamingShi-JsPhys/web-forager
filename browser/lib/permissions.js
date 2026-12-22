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
      env: {
        ...process.env,
        WF_ACL_PATH: target,
      },
    },
  );
  return Boolean(result && !result.error && result.status === 0);
}

function auditProfileAcl(profile) {
  // The bridge's default for a reused profile is a whole-tree audit, not just
  // credential-bearing files: any explicit ACE for another identity is
  // refused.  The walk skips reparse points in findForeignAces.
  return findForeignAces(profile, { allFiles: true });
}

module.exports = { restrictPath, findForeignAces, auditProfileAcl };

// A recursive DACL inventory for a reused profile. When `allFiles` is false
// only credential-bearing files are audited: Chromium's sandbox adds
// AppContainer ACEs (S-1-15-*) to cache/log files. The bridge calls
// `auditProfileAcl`, which audits every file in the tree. `icacls /T` with
// `/grant:r` also leaves unrelated explicit ACEs in place, so the audit sees them.
function findForeignAces(target, options = {}) {
  if (process.platform !== "win32") return [];
  const allFiles = Boolean(options.allFiles);
  const script = [
    "$ErrorActionPreference='Stop'",
    "$p=$env:WF_ACL_PATH",
    "$me=([System.Security.Principal.WindowsIdentity]::GetCurrent()).User.Value",
    "$allowed=@($me,'S-1-5-18','S-1-5-32-544','S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')",
    "$sensitive=@('Cookies','Cookies-journal','Login Data','Login Data For Account','Login Data-journal','Local State','Web Data','Web Data-journal','History','History-journal')",
    "function Is-AppSid($s){ return ($s -in @('S-1-15-2-1','S-1-15-2-2')) -or $s.StartsWith('S-1-15-3-') }",
    "$bad=@()",
    "function Walk($dir){",
    "  foreach($item in Get-ChildItem -LiteralPath $dir -Force -ErrorAction Stop){",
    "    if($item.Attributes -band [IO.FileAttributes]::ReparsePoint){ continue }",
    "    if($env:WF_ACL_ALL_FILES -eq '1' -or $item.PSIsContainer -or $sensitive -contains $item.Name){ $script:items += $item }",
    "    if($item.PSIsContainer){ Walk $item.FullName }",
    "  }",
    "}",
    "$items=@()",
    "Walk $p",
    "foreach($item in $items){",
    "  $acl=Get-Acl -LiteralPath $item.FullName",
    "  try { $owner=$acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value }",
    "  catch { $owner=$acl.Owner }",
    "  if($allowed -notcontains $owner -and -not (Is-AppSid $owner)){ $bad += ('owner:' + $acl.Owner) }",
    "  foreach($rule in $acl.Access){",
    "    try { $sid=$rule.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value }",
    "    catch { $sid=$rule.IdentityReference.Value }",
    "    if($sid -eq 'S-1-1-0' -and [string]$rule.FileSystemRights -eq 'ExecuteFile'){ continue }",
    "    if($allowed -notcontains $sid -and -not (Is-AppSid $sid)){ $bad += $rule.IdentityReference.Value }",
    "  }",
    "}",
    "if($bad.Count -gt 0){ [Console]::Error.WriteLine(($bad | Select-Object -Unique) -join '; '); exit 1 }",
  ].join("\n");
  const result = spawnSync(
    "powershell",
    ["-NoProfile", "-NonInteractive", "-Command", script],
    {
      encoding: "utf8",
      env: {
        ...process.env,
        WF_ACL_PATH: target,
        WF_ACL_ALL_FILES: allFiles ? "1" : "0",
      },
    },
  );
  if (result && !result.error && result.status === 0) return [];
  const detail = String((result && result.stderr) || "").trim();
  return detail ? detail.split(";").map((value) => value.trim()).filter(Boolean) : ["(ACL audit failed)"];
}
