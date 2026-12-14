"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { spawnSync } = require("node:child_process");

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

test(
  "Windows exact mode leaves only the owner and disables inheritance",
  { skip: process.platform !== "win32" },
  () => {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), "wf-perm-exact-"));
    const file = path.join(directory, "state.json");
    fs.writeFileSync(file, "{}");
    try {
      // An explicit, unrelated ACE that icacls /grant:r would leave behind.
      spawnSync("icacls", [file, "/grant", "*S-1-5-32-545:R"], {
        stdio: "ignore",
      });
      assert.equal(restrictPath(file, { exact: true }), true);

      const check = spawnSync(
        "powershell",
        [
          "-NoProfile",
          "-NonInteractive",
          "-Command",
          "$a=Get-Acl -LiteralPath $env:WF_ACL_PATH; " +
            "Write-Output ('protected=' + $a.AreAccessRulesProtected); " +
            "$a.Access | ForEach-Object { " +
            "Write-Output ('id=' + $_.IdentityReference.Value) }",
        ],
        {
          encoding: "utf8",
          env: { ...process.env, WF_ACL_PATH: file },
        },
      );
      const lines = String(check.stdout || "")
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean);
      assert.ok(lines.includes("protected=True"), "inheritance is off");
      const identities = lines
        .filter((line) => line.startsWith("id="))
        .map((line) => line.slice(3).toLowerCase());
      assert.equal(identities.length, 1, "only one trustee remains");
      assert.ok(
        identities[0].endsWith(`\\${String(process.env.USERNAME).toLowerCase()}`),
        `the trustee is the current user (${identities[0]})`,
      );
    } finally {
      fs.rmSync(directory, { recursive: true, force: true });
    }
  },
);
