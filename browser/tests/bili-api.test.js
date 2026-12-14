"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const https = require("node:https");
const { EventEmitter } = require("node:events");

const netguard = require("../lib/netguard");
const { searchVideos, stripTags } = require("../lib/bili-api");

function withPinned(responder, body) {
  const savedRequest = https.request;
  const savedResolve = netguard.resolvePublicAddress;
  netguard.resolvePublicAddress = async () => "93.184.216.34";
  https.request = (options, callback) => {
    const request = new EventEmitter();
    request.setTimeout = () => request;
    request.destroy = (error) => request.emit("error", error);
    request.end = () => {
      const answer = responder(options) || {};
      const response = new EventEmitter();
      response.statusCode = answer.status || 200;
      response.headers = answer.headers || {};
      callback(response);
      process.nextTick(() => {
        if (answer.body) response.emit("data", Buffer.from(answer.body));
        response.emit("end");
      });
    };
    return request;
  };
  const savedEnv = process.env.WEB_FORAGER_BILI_API;
  delete process.env.WEB_FORAGER_BILI_API;
  return Promise.resolve()
    .then(body)
    .finally(() => {
      https.request = savedRequest;
      netguard.resolvePublicAddress = savedResolve;
      if (savedEnv === undefined) delete process.env.WEB_FORAGER_BILI_API;
      else process.env.WEB_FORAGER_BILI_API = savedEnv;
    });
}

test("searchVideos maps titles, urls and bvids", () =>
  withPinned(
    (options) => {
      if (String(options.headers.Host).includes("api.bilibili.com")) {
        return {
          body: JSON.stringify({
            code: 0,
            data: {
              result: [
                {
                  title: '张<em class="keyword">三</em>解析',
                  arcurl: "https://www.bilibili.com/video/BV1xx411c7mD/",
                  bvid: "BV1xx411c7mD",
                  author: "测试UP主",
                  play: 12,
                  duration: "03:45",
                  description: "简介",
                },
              ],
            },
          }),
        };
      }
      return {};
    },
    async () => {
      const items = await searchVideos("张三", 5);
      assert.equal(items.length, 1);
      assert.equal(items[0].title, "张三解析");
      assert.equal(items[0].bvid, "BV1xx411c7mD");
      assert.equal(items[0].url, "https://www.bilibili.com/video/BV1xx411c7mD/");
      assert.equal(items[0].source, "bilibili-api");
    },
  ));

test("searchVideos refuses a non-zero API code", () =>
  withPinned(
    (options) => {
      if (String(options.headers.Host).includes("api.bilibili.com")) {
        return { body: JSON.stringify({ code: -412, message: "请求被拦截" }) };
      }
      return {};
    },
    async () => {
      await assert.rejects(() => searchVideos("test", 3), /code -412/);
    },
  ));

test("searchVideos stays out of the way when disabled", async () => {
  const saved = process.env.WEB_FORAGER_BILI_API;
  process.env.WEB_FORAGER_BILI_API = "off";
  try {
    await assert.rejects(() => searchVideos("test", 3), /disabled/);
  } finally {
    if (saved === undefined) delete process.env.WEB_FORAGER_BILI_API;
    else process.env.WEB_FORAGER_BILI_API = saved;
  }
});

test("the buvid3 cookie is sent but never appears in the result", () => {
  let apiCookie = "";
  return withPinned(
    (options) => {
      if (String(options.headers.Host).includes("api.bilibili.com")) {
        apiCookie = options.headers.cookie || "";
        return {
          body: JSON.stringify({
            code: 0,
            data: { result: [{ title: "t", bvid: "BV1", arcurl: "https://b/x" }] },
          }),
        };
      }
      return {
        headers: { "set-cookie": ["buvid3=SECRETVALUE; Path=/; HttpOnly"] },
      };
    },
    async () => {
      const items = await searchVideos("q", 1);
      assert.match(apiCookie, /buvid3=SECRETVALUE/);
      assert.doesNotMatch(JSON.stringify(items), /SECRETVALUE/);
    },
  );
});

test("stripTags removes markup and entities", () => {
  assert.equal(stripTags('<em class="keyword">张</em>三'), "张三");
  assert.equal(stripTags("a &amp; b"), "a & b");
});
