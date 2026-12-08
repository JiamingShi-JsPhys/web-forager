"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const { hasLoginWall } = require("../lib/snapshot");

function page(...lines) {
  return { title: "", nodes: lines.map((name) => ({ role: "content", name, text: "" })) };
}

test("login walls are recognised in the languages foreign platforms use", () => {
  assert.equal(hasLoginWall(page("扫码登录")), true);
  assert.equal(hasLoginWall(page("Log in to continue")), true);
  assert.equal(hasLoginWall(page("Sign in to view this post")), true);
  assert.equal(hasLoginWall(page("You must be logged in to reply")), true);
  assert.equal(hasLoginWall(page("Anmelden, um fortzufahren")), true);
  assert.equal(hasLoginWall(page("Inicia sesión para continuar")), true);
  assert.equal(hasLoginWall(page("Connectez-vous pour continuer")), true);
  assert.equal(hasLoginWall(page("ログインして続行")), true);
  assert.equal(hasLoginWall(page("로그인이 필요합니다")), true);
  assert.equal(hasLoginWall(page("Войдите, чтобы продолжить")), true);
});

test("an ordinary header link is not a login wall", () => {
  assert.equal(hasLoginWall(page("Log in")), false);
  assert.equal(hasLoginWall(page("Sign in")), false);
  assert.equal(hasLoginWall(page("Home", "Explore", "Log in", "Sign up")), false);
});
