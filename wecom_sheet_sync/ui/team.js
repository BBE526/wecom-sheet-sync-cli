"use strict";
(() => {
  const byId = id => document.getElementById(id);
  const jobKey = "wecom-team-create-request";
  let session, page, activeJob, createBusy = false, tableRead = 0;

  async function api(path, body) {
    const options = {credentials: "same-origin", cache: "no-store"};
    if (body !== undefined) {
      options.method = "POST";
      options.headers = {"Content-Type": "application/json"};
      options.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(path, options);
    } catch {
      throw new Error("无法连接工作台，请检查网络。");
    }
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) {
      const error = new Error(data?.error || "工作台暂时无法处理请求，请稍后再试。");
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function docUrl(value) {
    try {
      const url = new URL(value);
      return url.protocol === "https:" && url.host === "doc.weixin.qq.com" &&
        !url.username && !url.password ? url.href : "";
    } catch { return ""; }
  }
  function esc(value) {
    const codes = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"};
    return String(value ?? "").replace(/[&<>"']/g, c => codes[c]);
  }
  function docLink(client, label) {
    const url = docUrl(client.url);
    return url ? '<a class="inline-link" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' +
      esc(label) + ' <span aria-hidden="true">↗</span></a>' : "";
  }
  function icon(name, size) {
    const path = name === "down" ? "m6 9 6 6 6-6" :
      "M20 7v5h-5 M4 17v-5h5 M6 7a7 7 0 0 1 12-1l2 4 M4 14l2 4a7 7 0 0 0 12-1";
    return '<svg width="' + size + '" height="' + size + '" viewBox="0 0 24 24" aria-hidden="true"><path d="' + path + '"/></svg>';
  }
  function displayTime(value) {
    const date = new Date(value);
    return value && !Number.isNaN(date.getTime()) ? date.toLocaleString("zh-CN", {
      month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false
    }) : "";
  }

  function updateForm(busy) {
    createBusy = busy;
    const disabled = busy || session?.template_ready === false || !session?.can_create;
    byId("team-title").disabled = disabled;
    byId("team-create-button").disabled = disabled;
  }
  function jobNotice(message, {url, retry = false, error = false} = {}) {
    const box = byId("team-job"), link = byId("team-result-link");
    const resultUrl = docUrl(url);
    box.hidden = false;
    box.dataset.tone = error ? "error" : "";
    byId("team-job-message").textContent = message;
    link.hidden = !resultUrl;
    if (link.hidden) link.removeAttribute("href");
    else link.href = resultUrl;
    byId("team-job-retry").hidden = !retry;
  }
  function rememberJob(id) {
    activeJob = id;
    try {
      if (id) sessionStorage.setItem(jobKey, id);
      else sessionStorage.removeItem(jobKey);
    } catch { /* The current tab can still check its request without storage. */ }
  }
  async function checkJob() {
    if (!session?.can_create || !activeJob) return;
    const id = activeJob;
    byId("team-job-retry").hidden = true;
    updateForm(true);
    try {
      const job = await api("/api/team/requests/" + encodeURIComponent(id));
      if (id !== activeJob) return;
      if (job.status === "queued" || job.status === "running") {
        jobNotice(job.status === "queued" ? "建表请求已排队，正在等待处理…" : "正在按模板创建客户表并关联总表…");
        window.setTimeout(checkJob, 1800);
        return;
      }
      if (job.status === "done") {
        jobNotice(job.message || "客户表已创建并关联总表。", {url: job.url});
        byId("team-create-form").reset();
        if (page === "pending") loadTables();
      } else if (job.status === "failed") {
        jobNotice(job.message || "建表任务未完成，请联系管理员查看运行记录。", {error: true, url: job.url});
      } else {
        throw new Error("暂时无法确认任务状态。");
      }
      updateForm(false);
    } catch (error) {
      if (id !== activeJob) return;
      if (error.status === 403 || error.status === 404) {
        rememberJob(null);
        updateForm(false);
        jobNotice("找不到可查看的建表记录。如已提交，请联系管理员核对结果。", {error: true});
      } else {
        jobNotice(error.message + " 可以重新查询这次建表的进度。", {error: true, retry: true});
      }
    }
  }
  async function createTable(event) {
    event.preventDefault();
    if (!session?.can_create || session.template_ready === false || createBusy) return;
    const field = byId("team-title"), title = field.value.trim();
    if (!title) {
      field.setCustomValidity("请输入企业名称。");
      field.reportValidity();
      return;
    }
    updateForm(true);
    jobNotice("正在提交建表请求…");
    try {
      const result = await api("/api/team/create", {title});
      if (typeof result.request_id !== "string" || !result.request_id) throw new Error("未收到建表请求编号。");
      rememberJob(result.request_id);
      await checkJob();
    } catch (error) {
      const uncertain = !error.status || error.status >= 500;
      jobNotice(error.message + (uncertain ? " 再次提交前，请联系管理员确认建表结果。" : ""), {error: true});
      updateForm(false);
    }
  }

  async function loadTables() {
    if (!session?.can_view || page !== "pending") return;
    const read = ++tableRead;
    const root = byId("team-pending-content"), notice = byId("team-pending-notice");
    const message = byId("team-pending-message"), scope = byId("team-scope");
    window.PendingPage.leave();
    root.replaceChildren();
    notice.hidden = false;
    scope.hidden = true;
    byId("team-tables-retry").hidden = true;
    message.textContent = "正在读取客户表…";
    try {
      const {target, clients} = await api("/api/team/tables");
      if (read !== tableRead) return;
      const linked = (clients || []).filter(c => target?.id && c.target_id === target.id && Number.isSafeInteger(c.id));
      if (target?.title) {
        scope.textContent = "总表 · " + target.title;
        scope.hidden = false;
      }
      if (!linked.length) {
        message.textContent = target?.id ? "这张总表还没有关联的客户 A 表。" : "暂无可用总表，请联系管理员。";
        byId("team-tables-retry").hidden = false;
        return;
      }
      notice.hidden = true;
      window.PendingPage.mount(root, {
        targetId: target.id, state: {clients: linked}, esc, icon, docLink, displayTime,
        request: (_path, body) => api("/api/team/pending", {client_id: body.client_id})
      });
    } catch (error) {
      if (read !== tableRead) return;
      notice.hidden = false;
      message.textContent = error.message;
      byId("team-tables-retry").hidden = false;
    }
  }

  function showPage() {
    if (!session || (!session.can_view && !session.can_create)) return;
    if (page && location.hash === "#team-main") return;
    const next = session.can_view && (!session.can_create || location.hash === "#pending") ? "pending" : "create";
    if (page === next) return;
    if (page === "pending") { tableRead++; window.PendingPage.leave(); }
    page = next;
    byId("team-create").hidden = page !== "create";
    byId("team-pending").hidden = page !== "pending";
    for (const link of byId("team-nav").querySelectorAll("a")) {
      if (link.hash === "#" + page) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    document.title = (page === "pending" ? "未处理反馈" : "新建客户表") + " · 同频";
    if (page === "pending") loadTables();
  }
  async function start() {
    byId("team-reload").hidden = true;
    byId("team-start-message").textContent = "正在读取访问权限…";
    try {
      session = await api("/api/team/session");
      if (!session.can_create && !session.can_view) throw new Error("当前账号尚未分配权限，请联系管理员。");
      byId("team-start").hidden = true;
      byId("team-nav").hidden = !(session.can_create && session.can_view);
      if (session.can_create) {
        try { activeJob = sessionStorage.getItem(jobKey); } catch { /* Storage may be unavailable. */ }
        updateForm(false);
        byId("team-template-notice").hidden = session.template_ready !== false;
        if (activeJob) checkJob();
      }
      showPage();
    } catch (error) {
      byId("team-start-message").textContent = error.message;
      byId("team-reload").hidden = false;
    }
  }
  byId("team-title").addEventListener("input", event => event.target.setCustomValidity(""));
  byId("team-create-form").addEventListener("submit", createTable);
  byId("team-job-retry").addEventListener("click", checkJob);
  byId("team-tables-retry").addEventListener("click", loadTables);
  byId("team-reload").addEventListener("click", start);
  window.addEventListener("hashchange", showPage);
  start();
})();
