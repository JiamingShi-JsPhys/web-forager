"use strict";

const { ActorError } = require("../lib/errors");
const { guardedGoto } = require("../lib/safety");
const { markVisited } = require("../lib/session");
const { bodyText, hasLoginWall } = require("../lib/snapshot");
const { capturePage, snapshotSafe } = require("./shared");

const NAME = "page-read";

module.exports = {
  name: NAME,
  description:
    "Open one http(s) URL and capture its readable text in the configured browser. Login-walled pages need a profile that is already signed in; no challenge is solved.",
  requires: ["url"],

  async run(ctx) {
    const url = String(ctx.options.url || "").trim();
    if (!url) {
      throw new ActorError("argument", "page-read needs --url with an http(s) page");
    }
    let parsed;
    try {
      parsed = new URL(url);
    } catch (error) {
      throw new ActorError("argument", `not a URL: ${url}`);
    }
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      throw new ActorError("argument", "page-read only opens http(s) URLs");
    }

    await guardedGoto(ctx, url);
    markVisited(ctx.session, url);

    // Classify a login/verification redirect before reading, then reject a
    // wall that renders only a line of chrome: without this a signed-out X or
    // Reddit page would come back as a thin but "ok" record instead of saying
    // it needs credentials.
    const snapshot = await snapshotSafe(ctx, "the page");
    const visible = bodyText(snapshot).trim();
    if (hasLoginWall(snapshot) && visible.length < 400) {
      throw new ActorError(
        "login_required",
        "the page asked for credentials instead of showing its content",
        "Use a profile that is already signed in (WEB_FORAGER_BROWSER_CDP or " +
          "WEB_FORAGER_BROWSER_PROFILE), or read a public URL in HTTP mode. " +
          "web-forager does not sign in or solve a challenge.",
      );
    }

    const page = await capturePage(ctx, {
      url,
      site: parsed.hostname,
      playbook: NAME,
    });
    return {
      summary: {
        url: page.record.url,
        title: page.title,
        chars: page.body.length,
        status: page.status,
        reason: page.reason || "",
      },
    };
  },
};
