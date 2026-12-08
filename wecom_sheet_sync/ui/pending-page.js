"use strict";
window.PendingPage = (() => {
  const pageSize = 20;
  const preferences = new Map();
  const snapshots = new Map();
  const freshFor = 5 * 60 * 1000;
  let current = null;
  const selected = s => s.clients.filter(c => s.prefs.ids === null || s.prefs.ids.has(c.id));
  const el = (s, key) => s.root.querySelector("[data-pf-part='" + key + "']");
  const number = n => n.toLocaleString("zh-CN");

  function structure(s) {
    return `<div class="pf-page">
      <header class="wp-head"><div><h1>未处理反馈</h1><p>按客户 A 表的当前状态，汇总需要跟进的反馈。</p></div>
        <button type="button" class="btn" data-pf-act="refresh">${s.ctx.icon("refresh",15)}刷新统计</button></header>
      <div class="pf-filters">
        <div class="pf-picker"><span class="pf-label" id="pf-client-label">客户表范围</span>
          <button type="button" class="pf-trigger" data-pf-act="picker" aria-labelledby="pf-client-label pf-selection" aria-controls="pf-picker" aria-expanded="false">
            <span id="pf-selection" data-pf-part="selection"></span>${s.ctx.icon("down",14)}</button>
          <div class="pf-menu" id="pf-picker" data-pf-part="menu" role="group" aria-label="选择已关联 A 表" hidden>
            <input type="search" data-pf-field="search" aria-label="搜索已关联 A 表" placeholder="搜索客户表">
            <div class="pf-tools"><button type="button" class="quiet" data-pf-act="all">全选</button><button type="button" class="quiet" data-pf-act="none">清空选择</button>
              <button type="button" class="quiet pf-done" data-pf-act="close">完成</button></div>
            <div class="pf-options" data-pf-part="options"></div>
          </div>
        </div>
        <div class="pf-dates"><span class="pf-label">反馈日期</span><div class="pf-daterange">
          <input type="date" aria-label="开始日期" data-pf-field="from" value="${s.ctx.esc(s.prefs.from)}"><span>至</span>
          <input type="date" aria-label="结束日期" data-pf-field="to" value="${s.ctx.esc(s.prefs.to)}">
          <button type="button" class="quiet" data-pf-act="clear-date">清除日期</button></div></div>
      </div>
      <div class="pf-validation" role="alert" data-pf-part="validation" hidden></div>
      <section class="pf-stats" aria-label="筛选结果汇总" data-pf-part="stats"></section>
      <section class="pf-section"><div class="pf-heading"><div><h2>客户表明细</h2><p role="status" data-pf-part="progress"></p></div>
        <label class="pf-zero"><input type="checkbox" data-pf-field="zeros"${s.prefs.zeros?" checked":""}>显示零条表</label></div>
        <div data-pf-part="failures"></div><div data-pf-part="result"></div></section>
      <details class="pf-notes"><summary>统计口径</summary><p>范围包含当前 B 的已关联 A 表，暂停同步的表也可选。状态为「未处理」或空白的业务反馈计入统计，模板预置行、空白占位行和当前总表下已长期忽略的反馈均会跳过。日期包含所选起止日，未填写反馈日期的记录只在不限日期时计入。</p></details>
    </div>`;
  }
  function updatePicker(s, list = true) {
    const count = selected(s).length;
    el(s,"selection").textContent = !s.clients.length ? "暂无已关联表" :
      count === s.clients.length ? `全部 ${count} 张` : `已选 ${count} / ${s.clients.length} 张`;
    s.root.querySelector('[data-pf-act="picker"]').disabled = !s.clients.length;
    if (!list) return;
    const term = s.search.trim().toLocaleLowerCase();
    const rows = s.clients.filter(c=>c.title.toLocaleLowerCase().includes(term));
    el(s,"options").innerHTML = rows.map(c=>`<label><input type="checkbox" data-pf-client="${c.id}"${s.prefs.ids===null || s.prefs.ids.has(c.id)?" checked":""}>
      <span>${s.ctx.esc(c.title)}</span>${c.enabled ? "" : "<small>已暂停</small>"}</label>`).join("") || "<p>没有匹配的客户表</p>";
  }
  function togglePicker(s, open, restoreFocus = false) {
    const menu = el(s,"menu"), trigger = s.root.querySelector('[data-pf-act="picker"]');
    menu.hidden = !open;
    trigger.setAttribute("aria-expanded",String(open));
    if (open) s.root.querySelector('[data-pf-field="search"]').focus();
    else if (restoreFocus) trigger.focus();
  }
  function countByDate(buckets, from, to) {
    let unhandled = 0, blank = 0, undated = 0;
    for (const b of buckets) {
      if (!b.date) undated += b.unhandled + b.blank;
      if ((from || to) && (!b.date || (from && b.date < from) || (to && b.date > to))) continue;
      unhandled += b.unhandled;
      blank += b.blank;
    }
    return {unhandled, blank, total:unhandled + blank, undated};
  }
  function stat(label, value, primary = false) {
    return `<div${primary?' class="pf-main-stat"':""}><span>${label}</span><strong>${value===null?"—":number(value)}</strong></div>`;
  }
  function table(s, rows) {
    return `<table class="pf-table"><thead><tr><th>客户 A 表</th><th>未处理</th><th>状态空白</th><th>合计</th><th><span class="pf-sr">原表链接</span></th></tr></thead><tbody>` +
      rows.map(({c,unhandled,blank,total})=>`<tr><th scope="row"><span>${s.ctx.esc(c.title)}</span>
        <small>${s.ctx.esc(c.sheet_name || "")}${c.enabled?"":" · 已暂停"}</small></th>
        <td data-label="未处理">${number(unhandled)}</td><td data-label="状态空白">${number(blank)}</td>
        <td data-label="合计" class="pf-total">${number(total)}</td><td class="pf-link">${s.ctx.docLink(c,"打开 A 表")}</td></tr>`).join("") + "</tbody></table>";
  }
  function report(s) {
    const picks = selected(s), {from,to,zeros} = s.prefs;
    const invalid = Boolean(from && to && from > to);
    const error = el(s,"validation");
    error.hidden = !invalid;
    error.textContent = invalid ? "开始日期晚于结束日期，请调整日期范围。" : "";
    s.root.querySelector('[data-pf-act="clear-date"]').disabled = !from && !to;
    const rows = [], failures = [];
    let latest = "", unhandled = 0, blank = 0, affected = 0, undated = 0;
    for (const c of picks) {
      const entry = s.entries.get(c.id);
      if (entry.error) { failures.push({c,error:entry.error}); continue; }
      if (!entry.data) continue;
      const tally = countByDate(entry.data.buckets,from,to);
      rows.push({c,...tally});
      unhandled += tally.unhandled; blank += tally.blank; undated += tally.undated;
      if (tally.total) affected++;
      if (entry.data.checked_at > latest) latest = entry.data.checked_at;
    }
    const waiting = picks.length - rows.length - failures.length;
    const partial = rows.length < picks.length;
    const hasValues = !invalid && rows.length > 0;
    const reading = picks.find(c=>s.entries.get(c.id).reading);
    s.root.querySelector('[data-pf-act="refresh"]').disabled = !picks.length || Boolean(waiting);
    el(s,"stats").innerHTML = stat(partial ? "已读取反馈小计" : "未处理反馈合计",hasValues ? unhandled + blank : null,true)
      + stat("有未处理反馈的表",hasValues ? affected : null)
      + stat("状态为未处理",hasValues ? unhandled : null) + stat("状态空白",hasValues ? blank : null);
    const progress = [];
    if (picks.length) {
      progress.push(`已读取 ${rows.length} / ${picks.length} 张`);
      if (reading) progress.push(`正在读取「${reading.title}」`);
      else if (waiting) progress.push("等待读取");
      if (failures.length) progress.push(`${failures.length} 张读取失败`);
      if (latest) progress.push("最近读取 " + s.ctx.displayTime(latest));
      if (!invalid && (from || to) && undated) progress.push(`${undated} 条未填日期，未计入此范围`);
    }
    el(s,"progress").textContent = progress.join(" · ");
    el(s,"failures").innerHTML = failures.length ? `<div class="pf-errors"><strong>以下客户表未纳入合计</strong>` +
      failures.map(({c,error:message})=>`<div><span>${s.ctx.esc(c.title)} · ${s.ctx.esc(message)}</span>
        ${s.ctx.docLink(c,"打开 A 表")}<button type="button" class="quiet" data-pf-act="retry" data-client="${c.id}">重试</button></div>`).join("") + "</div>" : "";
    const shown = rows.filter(row=>zeros || row.total > 0).sort((a,b)=> b.total-a.total || a.c.title.localeCompare(b.c.title,"zh-CN"));
    const pages = Math.max(1,Math.ceil(shown.length/pageSize));
    s.page = Math.min(s.page,pages-1);
    let emptyText = "";
    if (!s.id) emptyText = "请先关联 B 总表。";
    else if (!s.clients.length) emptyText = "当前总表还没有关联 A 表。";
    else if (!picks.length) emptyText = "请选择要统计的客户 A 表。";
    else if (invalid) emptyText = "调整日期后即可查看明细。";
    else if (!shown.length) emptyText = waiting ? "正在读取所选客户表…" : failures.length && !rows.length ? "暂无成功读取的客户表。" :
      partial ? "已读取的客户表中暂无符合条件的反馈。" : "所选范围内没有未处理反馈。";
    el(s,"result").innerHTML = emptyText ? `<p class="pf-empty">${emptyText}${s.id&&!s.clients.length?' <a href="#associations">关联 A 表</a>':""}</p>` :
      `<div class="pf-table-wrap">${table(s,shown.slice(s.page*pageSize,(s.page+1)*pageSize))}</div>` +
      (pages > 1 ? `<div class="pf-pagination"><button type="button" class="btn" data-pf-act="previous" ${s.page?"":"disabled"}>上一页</button>
        <span>${s.page+1} / ${pages}</span><button type="button" class="btn" data-pf-act="next" ${s.page+1===pages?"disabled":""}>下一页</button></div>` : "");
  }
  async function read(s) {
    if (s.running) return;
    s.running = true;
    try {
      while (current === s) {
        const c = selected(s).find(c=>{const entry=s.entries.get(c.id);return !entry.data && !entry.error;});
        if (!c) break;
        const entry = s.entries.get(c.id);
        entry.reading = true;
        report(s);
        try {
          const data = await s.ctx.request("/api/pending/table",{client_id:c.id});
          if (current !== s || s.entries.get(c.id)!==entry) continue;
          if (data.client_id!==c.id || data.target_id!==s.id || !Array.isArray(data.buckets) ||
              !data.buckets.every(b=>b && (b.date===null || /^\d{4}-\d{2}-\d{2}$/.test(b.date)) &&
                Number.isSafeInteger(b.unhandled) && b.unhandled>=0 && Number.isSafeInteger(b.blank) && b.blank>=0)) {
            throw new Error("统计结果与当前表不符，请重试。");
          }
          entry.data = data;
          s.cache.set(c.id,{data,version:s.versions.get(c.id),savedAt:Date.now()});
        } catch (error) {
          if (current===s && s.entries.get(c.id)===entry) entry.error = error.message || "读取失败，请重试。";
        } finally { entry.reading = false; }
      }
    } finally {
      s.running=false;
      if (current===s) report(s);
    }
  }
  function action(s, event) {
    const button = event.target.closest("[data-pf-act]");
    if (!button || button.disabled) return;
    const act = button.dataset.pfAct;
    if (act==="picker" || act==="close") { togglePicker(s,act==="picker" && el(s,"menu").hidden,true); return; }
    if (act==="all" || act==="none") {
      s.prefs.ids = act==="all" ? null : new Set();
      s.page=0; updatePicker(s);
    } else if (act==="clear-date") {
      s.prefs.from=s.prefs.to="";
      for (const field of ["from","to"]) s.root.querySelector(`[data-pf-field="${field}"]`).value="";
      s.page=0;
    } else if (act==="previous" || act==="next") s.page += act==="next" ? 1 : -1;
    else if (act==="refresh") {
      for (const c of selected(s)) {s.entries.set(c.id,{});s.cache.delete(c.id);}
    } else if (act==="retry") {
      const entry=s.entries.get(Number(button.dataset.client));
      if (entry) delete entry.error;
    }
    report(s); read(s);
  }
  function change(s, event) {
    const {pfClient,pfField} = event.target.dataset;
    if (pfClient!==undefined) {
      const id = Number(pfClient);
      if (!s.entries.has(id)) return;
      if (s.prefs.ids===null) s.prefs.ids=new Set(s.clients.map(c=>c.id));
      if (event.target.checked) s.prefs.ids.add(id); else s.prefs.ids.delete(id);
      if (s.prefs.ids.size===s.clients.length) s.prefs.ids=null;
      updatePicker(s,false);
    } else if (pfField==="from" || pfField==="to") s.prefs[pfField]=event.target.value;
    else if (pfField==="zeros") s.prefs.zeros=event.target.checked;
    else return;
    s.page=0; report(s); read(s);
  }
  function bind(s) {
    const {signal} = s.events;
    s.root.addEventListener("click",ev=>action(s,ev),{signal});
    s.root.addEventListener("change",ev=>change(s,ev),{signal});
    s.root.addEventListener("input",ev=>{
      if (ev.target.dataset.pfField==="search") {s.search=ev.target.value;updatePicker(s);}
    },{signal});
    s.root.addEventListener("keydown",ev=>{
      if (ev.key==="Escape" && !el(s,"menu").hidden) togglePicker(s,false,true);
    },{signal});
    document.addEventListener("click",ev=>{
      const picker=s.root.querySelector(".pf-picker");
      if (picker && !el(s,"menu").hidden && !picker.contains(ev.target)) togglePicker(s,false);
    },{signal});
  }
  function mount(root, ctx) {
    const id=ctx.targetId || "";
    if (!current || current.id!==id || current.root!==root) {
      leave();
      if (!preferences.has(id)) preferences.set(id,{ids:null,from:"",to:"",zeros:false});
      if (!snapshots.has(id)) snapshots.set(id,new Map());
      current={root,ctx,id,prefs:preferences.get(id),cache:snapshots.get(id),entries:new Map(),versions:new Map(),
        clients:[],search:"",page:0,events:new AbortController()};
      root.innerHTML=structure(current);
      bind(current);
    }
    const s=current;
    s.ctx=ctx;
    const clients=(ctx.state.clients || []).filter(c=>id && c.target_id===id);
    const ignored=new Map();
    for (const r of ctx.state.ignored_reviews || []) {
      if (!ignored.has(r.client_id)) ignored.set(r.client_id,[]);
      ignored.get(r.client_id).push(r.source);
    }
    const previousIds=new Set(s.entries.keys());
    for (const c of clients) {
      const version=JSON.stringify([c.docid,c.sheet_id,c.last_run,(ignored.get(c.id)||[]).sort()]);
      if (s.versions.get(c.id)!==version) {
        const saved=s.cache.get(c.id);
        if (saved && saved.version===version && Date.now()-saved.savedAt < freshFor) s.entries.set(c.id,{data:saved.data});
        else {s.entries.set(c.id,{});s.cache.delete(c.id);}
        s.versions.set(c.id,version);
      }
      previousIds.delete(c.id);
    }
    for (const id of previousIds) {s.entries.delete(id);s.versions.delete(id);s.prefs.ids?.delete(id);}
    for (const id of s.cache.keys()) if (!s.entries.has(id)) s.cache.delete(id);
    if (s.prefs.ids) {
      for (const id of s.prefs.ids) if (!s.entries.has(id)) s.prefs.ids.delete(id);
    }
    const rosterKey=JSON.stringify(clients.map(c=>[c.id,c.title,c.enabled]));
    s.clients=clients;
    updatePicker(s,s.rosterKey!==rosterKey); s.rosterKey=rosterKey;
    report(s); read(s);
  }
  function leave() {
    if (current) current.events.abort();
    current=null;
  }
  return {mount,leave,onTargetChange:leave};
})();
