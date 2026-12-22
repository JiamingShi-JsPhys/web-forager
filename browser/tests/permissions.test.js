"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { spawnSync } = require("node:child_process");

const { restrictPath, findForeignAces, auditProfileAcl } = require("../lib/permissions");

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
      spawnSync("icacls", [directory, "/reset", "/T"], { stdio: "ignore" });
      fs.rmSync(directory, { recursive: true, force: true });
    }
  },
);


test(
  "Windows detects a foreign ACE inside a profile tree",
  { skip: process.platform !== "win32" },
  () => {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), "wf-acl-tree-"));
    const cookies = path.join(directory, "Network", "Cookies");
    const log = path.join(directory, "chrome_debug.log");
    fs.mkdirSync(path.dirname(cookies), { recursive: true });
    fs.writeFileSync(cookies, "cookie");
    fs.writeFileSync(log, "log");
    try {
      assert.equal(restrictPath(directory, { directory: true }), true);
      assert.deepEqual(findForeignAces(directory), []);
      // The bridge's default audit covers the whole tree, not only credentials.
      spawnSync("icacls", [log, "/grant", "*S-1-5-32-545:R"], {
        stdio: "ignore",
      });
      assert.deepEqual(findForeignAces(directory), []);
      assert.ok(
        auditProfileAcl(directory).length > 0,
        "the default profile audit checks the whole tree",
      );
      assert.ok(
        findForeignAces(directory, { allFiles: true }).length > 0,
        "strict mode checks the whole tree",
      );
      spawnSync("icacls", [cookies, "/grant", "*S-1-5-32-545:R"], {
        stdio: "ignore",
      });
      assert.ok(
        findForeignAces(directory).length > 0,
        "the Users ACE on Cookies is reported",
      );
    } finally {
      spawnSync("icacls", [directory, "/reset", "/T"], { stdio: "ignore" });
      fs.rmSync(directory, { recursive: true, force: true });
    }
  },
);

test(
  "Windows detects an inheritable ACE on a profile directory",
  { skip: process.platform !== "win32" },
  () => {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), "wf-acl-dir-"));
    const network = path.join(directory, "Network");
    fs.mkdirSync(network);
    try {
      assert.equal(restrictPath(directory, { directory: true }), true);
      assert.deepEqual(findForeignAces(directory), []);
      spawnSync(
        "icacls",
        [network, "/grant", "*S-1-5-32-545:(OI)(CI)(R)"],
        { stdio: "ignore" },
      );
      assert.ok(
        findForeignAces(directory).length > 0,
        "the directory ACE is reported before Cookies exists",
      );
    } finally {
      spawnSync("icacls", [directory, "/reset", "/T"], { stdio: "ignore" });
      fs.rmSync(directory, { recursive: true, force: true });
    }
  },
);

test(
  "Windows does not walk a junction out of the profile",
  { skip: process.platform !== "win32" },
  () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "wf-acl-link-"));
    const profile = path.join(root, "profile");
    const outside = path.join(root, "outside");
    fs.mkdirSync(profile);
    fs.mkdirSync(outside);
    const secret = path.join(outside, "Cookies");
    fs.writeFileSync(secret, "cookie");
    const link = path.join(profile, "link");
    try {
      assert.equal(restrictPath(profile, { directory: true }), true);
      const made = spawnSync("cmd", ["/c", "mklink", "/J", link, outside], {
        stdio: "ignore",
      });
      if (made.status !== 0) return;
      spawnSync("icacls", [secret, "/grant", "*S-1-5-32-545:R"], {
        stdio: "ignore",
      });
      assert.deepEqual(
        findForeignAces(profile),
        [],
        "the junction target is outside the audited tree",
      );
      assert.deepEqual(findForeignAces(profile, { allFiles: true }), []);
    } finally {
      try {
        fs.rmdirSync(link);
      } catch {
        // Not a junction or already gone.
      }
      spawnSync("icacls", [outside, "/reset", "/T"], { stdio: "ignore" });
      fs.rmSync(root, { recursive: true, force: true });
    }
  },
);
