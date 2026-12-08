const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ui = path.join(__dirname, "../wecom_sheet_sync/ui");
const html = fs.readFileSync(path.join(ui, "team.html"), "utf8");
const script = fs.readFileSync(path.join(ui, "team.js"), "utf8");
const tick = () => new Promise(resolve => setImmediate(resolve));

function fixture(roles, {hash = "", saved, reply = () => null} = {}) {
  const elements = {}, listeners = {}, calls = [], mounts = [], timers = [];
  const store = new Map(saved ? [["wecom-team-create-request", saved]] : []);
  const navLinks = ["create", "pending"].map(route => ({
    hash: "#" + route, setAttribute() {}, removeAttribute() {}
  }));
  for (const tag of html.matchAll(/<[^>]+ id="(team-[\w-]+)"[^>]*>/g)) {
    elements[tag[1]] = {
      hidden: /\shidden\b/.test(tag[0]), value: "", dataset: {},
      addEventListener(type, callback) { listeners[tag[1] + ":" + type] = callback; },
      setCustomValidity() {}, reportValidity() {}, reset() {}, replaceChildren() {},
      removeAttribute(name) { delete this[name]; }, querySelectorAll: () => navLinks
    };
  }
  const location = {hash};
  const document = {getElementById: id => elements[id]};
  const window = {
    addEventListener: (type, callback) => { listeners[type] = callback; },
    setTimeout: callback => timers.push(callback),
    PendingPage: {leave() {}, mount(root, ctx) { mounts.push(ctx); }}
  };
  async function fetch(url, options) {
    const body = options.body && JSON.parse(options.body);
    calls.push({url, body});
    const data = url === "/api/team/session" ? roles : await reply(url, body);
    if (data == null) throw new TypeError("disconnected");
    return {ok: !data.error, status: data.error ? (data.status || 400) : 200, json: async () => data};
  }
  const sessionStorage = {
    getItem: key => store.get(key), setItem: (key, val) => store.set(key, val), removeItem: key => store.delete(key)
  };
  vm.runInNewContext(script, {URL, document, window, location, sessionStorage, fetch});
  const submit = () => listeners["team-create-form:submit"]({preventDefault() {}});
  return {el: elements, calls, listeners, timers, store, mounts, location, submit};
}

test("只建表账号打开统计地址时，不读取名单，仅提交企业名；连续提交只建一次", async () => {
  let finish = false;
  const url = "https://doc.weixin.qq.com/smartsheet/test";
  const f = fixture({can_create: true, can_view: false, template_ready: true}, {
    hash: "#pending",
    reply: path => path.endsWith("/create") ? {request_id: "job-1"} :
      finish ? {status: "done", url} : {status: "queued"}
  });
  await tick();
  assert.equal(f.el["team-create"].hidden, false);
  assert.equal(f.el["team-nav"].hidden, true);
  assert.equal(f.el["team-pending"].hidden, true);
  f.el["team-title"].value = " 测试公司 ";
  await Promise.all([f.submit(), f.submit()]);
  assert.deepEqual(f.calls.map(c => c.url), ["/api/team/session", "/api/team/create", "/api/team/requests/job-1"]);
  assert.deepEqual(f.calls[1].body, {title: "测试公司"});
  assert.equal(f.el["team-create-button"].disabled, true);
  assert.equal(f.store.get("wecom-team-create-request"), "job-1");
  finish = true;
  await f.timers.shift()();
  assert.equal(f.el["team-create-button"].disabled, false);
  assert.equal(f.el["team-result-link"].href, url);
});

test("只查看账号仅请求固定总表的客户，统计经同事接口，不能发起建表", async () => {
  const f = fixture({can_create: false, can_view: true}, {
    hash: "#create", saved: "other-request",
    reply: name => name.endsWith("/tables") ? {
      target: {id: "b", title: "总表"}, clients: [
        {id: 1, target_id: "b", title: "<客户>", url: "javascript:alert(1)"},
        {id: 2, target_id: "other", title: "其它总表的客户"}
      ]
    } : {}
  });
  await tick();
  assert.equal(f.el["team-create"].hidden, true);
  assert.equal(f.el["team-pending"].hidden, false);
  assert.equal(f.el["team-nav"].hidden, true);
  const ctx = f.mounts[0];
  assert.equal(ctx.state.clients.length, 1);
  assert.equal(ctx.docLink(ctx.state.clients[0], "打开 A 表"), "");
  await ctx.request("/api/pending/table", {client_id: 1});
  await f.submit();
  assert.deepEqual(f.calls.map(c => c.url), ["/api/team/session", "/api/team/tables", "/api/team/pending"]);
  assert.deepEqual(f.calls[2].body, {client_id: 1});
});

test("双权限可切换，空名单可刷新；无建表模板禁用表单", async () => {
  const f = fixture({can_create: true, can_view: true, template_ready: false}, {
    reply: () => ({target: {id: "b"}, clients: []})
  });
  await tick();
  assert.equal(f.el["team-nav"].hidden, false);
  assert.equal(f.el["team-create-button"].disabled, true);
  assert.equal(f.el["team-template-notice"].hidden, false);
  await f.submit();
  f.location.hash = "#pending";
  f.listeners.hashchange();
  await tick();
  assert.equal(f.mounts.length, 0);
  assert.equal(f.el["team-tables-retry"].hidden, false);
  assert.match(f.el["team-pending-message"].textContent, /没有关联/);
  await f.listeners["team-tables-retry:click"]();
  assert.deepEqual(f.calls.map(c => c.url), ["/api/team/session", "/api/team/tables", "/api/team/tables"]);
});

test("刷新后可补查本人已有任务；断线后重查时保留部分失败提示和已有文档", async () => {
  let connected = false;
  const doc = "https://doc.weixin.qq.com/smartsheet/partial";
  const f = fixture({can_create: true}, {
    saved: "existing", reply: () => connected ? {status: "failed", message: "已建表，关联失败", url: doc} : null
  });
  await tick();
  assert.equal(f.el["team-job-retry"].hidden, false);
  assert.equal(f.el["team-create-button"].disabled, true);
  connected = true;
  await f.listeners["team-job-retry:click"]();
  assert.match(f.el["team-job-message"].textContent, /关联失败/);
  assert.equal(f.el["team-result-link"].href, doc);
  assert.equal(f.el["team-create-button"].disabled, false);
  assert.deepEqual(f.calls.map(c => c.url), ["/api/team/session", "/api/team/requests/existing", "/api/team/requests/existing"]);
});

test("旧任务已无权访问时清除本地编号，未获任何角色时保留空白功能页", async () => {
  const old = fixture({can_create: true}, {saved: "other", reply: () => ({error: "不可访问", status: 404})});
  const none = fixture({can_create: false, can_view: false}, {saved: "ignored"});
  await tick();
  assert.equal(old.store.size, 0);
  assert.equal(old.el["team-result-link"].hidden, true);
  assert.equal(none.el["team-create"].hidden, true);
  assert.equal(none.el["team-pending"].hidden, true);
  assert.deepEqual(none.calls.map(c => c.url), ["/api/team/session"]);
  assert.doesNotMatch(html, /manual\.js|workbench-pages\.js|href="#associations"/);
});
