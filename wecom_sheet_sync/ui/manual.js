"use strict";
(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const root = $("#page-content");
  const modal = $("#wb-dialog");
  const PAGE_SIZE = 20;
  const glyph = {
    pending:"M5 3h14v18H5z M8 8h8 M8 12h6 M8 16h4",
    grid:"M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
    link:"M10 14l4-4 M8 16l-1 1a4 4 0 0 1-6-6l5-5a4 4 0 0 1 6 0 M16 8l1-1a4 4 0 0 1 6 6l-5 5a4 4 0 0 1-6 0",
    inbox:"M3 14l3-9h12l3 9v5H3z M3 14h5l2 3h4l2-3h5",clock:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 6v6l4 2",
    plus:"M12 5v14 M5 12h14",arrow:"M4 12h15 M14 7l5 5-5 5",down:"m6 9 6 6 6-6",search:"M15 10a5 5 0 1 1-10 0 5 5 0 0 1 10 0 M14 14l6 6",
    switch:"M3 7h17l-4-4 M21 17H4l4 4",table:"M3 4h18v16H3z M3 9h18 M9 9v11",play:"m7 4 13 8-13 8z",layers:"m12 3 10 5-10 5L2 8z M2 12l10 5 10-5 M2 16l10 5 10-5",
    building:"M4 21h16 M6 21V4h11v17 M9 8h1 M13 8h1 M9 12h1 M13 12h1",external:"M13 4h7v7 M20 4l-10 10 M10 5H4v15h15v-6",check:"m4 12 5 5L20 6",chevron:"m9 5 7 7-7 7",left:"m15 5-7 7 7 7",
    refresh:"M20 7v5h-5 M4 17v-5h5 M6 7a7 7 0 0 1 12-1l2 4 M4 14l2 4a7 7 0 0 0 12-1",scan:"M4 9V4h5 M15 4h5v5 M20 15v5h-5 M9 20H4v-5 M4 12h16",
    pause:"M8 5v14 M16 5v14",close:"m6 6 12 12 M18 6 6 18",sun:"M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M12 2v2 M12 20v2 M2 12h2 M20 12h2 M5 5l1 1 M18 18l1 1 M5 19l1-1 M18 6l1-1",
    moon:"M20.7 13.3A8.8 8.8 0 0 1 10.7 3.2a8.8 8.8 0 1 0 10 10.1Z",menu:"M3 6h18 M3 12h18 M3 18h18"
  };
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]));
  const icon = (name, size = 16) => '<svg width="' + Number(size) + '" height="' + Number(size) + '" viewBox="0 0 24 24" aria-hidden="true"><path d="' + (glyph[name] || glyph.table) + '"/></svg>';
  const labels = {clients:"总表工作台", customer:"客户详情", pending:"未处理反馈", associations:"表格关联", reviews:"人工队列", jobs:"运行记录"};
  let state = {target:null, targets:[], clients:[], jobs:[], reviews:[]};
  let ready = false, online = false, pending = false, signature = "", pollTimer, readSequence = 0;
  let toastTimer, lastRoute = "", dialogContext, dialogAction = null;
  let listPage = 0, query = "", filter = "all", bookQuery = "";
  const selected = new Set();

  function safeUrl(value) {
    if (!value) return "";
    try {
      const u = new URL(value);
      return u.protocol === "https:" && u.host === "doc.weixin.qq.com" && !u.username && !u.password ? u.href : "";
    } catch { return ""; }
  }
  function docLink(doc, label) {
    const title = esc(label || doc?.title || "未指定"), url = safeUrl(doc?.url);
    return url ? '<a class="inline-link" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' + title + icon("external",13) + '</a>' : title;
  }
  function displayTime(value) {
    if (!value) return "—";
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? String(value) : new Intl.DateTimeFormat("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false}).format(d);
  }
  function currentB() { return state.target?.id || state.target?.docid || ""; }
  function running() { return state.jobs.some(j => ["running","queued"].includes(j.status)); }
  function busy() { return !online || pending || running(); }
  function route() {
    const hash = location.hash.slice(1);
    const detail = /^customer\/(\d+)$/.exec(hash);
    return detail ? {page:"customer",id:Number(detail[1])} : {page:Object.hasOwn(labels,hash) && hash !== "customer" ? hash : "clients"};
  }
  function go(page) {
    if (location.hash === "#" + page) draw();
    else location.hash = page;
  }
  function notify(text) {
    const n = $("#live-toast"); n.textContent = text; n.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(() => { n.hidden = true; }, 4800);
  }
  function dialog(title, html) {
    dialogContext = currentB(); dialogAction = null;
    $("#dialog-title").textContent = title; $("#dialog-body").innerHTML = html;
    $("#dialog-error").hidden = true;
    if (!modal.open) modal.showModal();
    const first = $("#dialog-body input:not([type=hidden]),#dialog-body select");
    if (first) first.focus();
  }
  function closeDialog() { if (modal.open) modal.close(); }
  function errorText(error) {
    if (modal.open) { const e = $("#dialog-error");e.textContent = error.message;e.hidden = false; }
    else notify(error.message);
  }
  function setTheme(theme) {
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem("manual-theme",theme); } catch {}
    const next = theme === "light" ? "深色" : "浅色", button = $("#theme");
    button.innerHTML = icon(theme === "light" ? "moon" : "sun",18) + "<span>" + next + "模式</span>";
    button.setAttribute("aria-label","切换到" + next + "模式");
    const style = getComputedStyle(document.documentElement);
    const fav = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="7" fill="' + style.getPropertyValue("--accent").trim() + '"/><path d="m7 23 3-10m3 6 3-10m3 7 3-10" fill="none" stroke="' + style.getPropertyValue("--canvas").trim() + '" stroke-width="3.5" stroke-linecap="round"/></svg>';
    $('link[rel="icon"]').href = "data:image/svg+xml," + encodeURIComponent(fav);
  }
  async function http(path,body) {
    const init = {cache:"no-store", credentials:"same-origin"};
    if (body !== undefined) Object.assign(init,{method:"POST", headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const res = await fetch(path,init), data = await res.json();
    if (!res.ok || data.error) throw new Error(data.error || "工作台请求失败（" + res.status + "）");
    return data;
  }
  function scopedPost(path,body,expected) {
    if (expected !== currentB()) throw new Error("当前 B 总表已变化，请重新选择。");
    return http(path,{...body,target_id:expected,expected_target_id:expected});
  }
  function poll() {
    clearTimeout(pollTimer);
    if (!document.hidden) pollTimer = setTimeout(refresh, running() ? 1400 : 12000);
  }
  async function refresh() {
    const seq = ++readSequence;
    try {
      const data = await http("/api/state");
      if (seq !== readSequence) return;
      if (!data || !Array.isArray(data.clients) || !Array.isArray(data.jobs) || !Array.isArray(data.reviews)) throw new Error("工作台返回了无法识别的数据。");
      const oldB = currentB(), changed = JSON.stringify(data), needDraw = !online || changed !== signature;
      state = data; ready = true; online = true; signature = changed;
      $("#service-error").hidden = true;
      if (oldB !== currentB()) {
        selected.clear(); query = ""; filter = "all"; listPage = 0; bookQuery = ""; closeDialog();
        window.WorkbenchPages?.onTargetChange?.();
        window.PendingPage?.onTargetChange?.();
        if (oldB && route().page === "customer") window.history.replaceState(null,"","#clients");
      }
      const remaining = new Set(state.clients.map(client => client.id));
      for (const id of selected) if (!remaining.has(id)) selected.delete(id);
      if (needDraw) draw();
    } catch (err) {
      if (seq !== readSequence) return;
      online = false;
      const banner = $("#service-error"); banner.hidden = false;
      banner.innerHTML = '读取本机工作台失败。' + esc(err.message) + ' <button class="text-link" data-ui="refresh">重新连接</button>';
      draw();
    } finally { if (seq === readSequence) poll(); }
  }
  async function mutate(path,body,options = {},expected = currentB()) {
    if (!online) throw new Error("请先重新连接工作台。");
    if (pending) throw new Error("正在提交操作，请稍候。");
    if (expected !== currentB()) throw new Error("当前 B 总表已变化，请重新选择。");
    pending = true;
    try {
      const data = await scopedPost(path,body,expected);
      if (options.job && !options.stay) go("jobs");
      await refresh();
      if (options.job && data.job_id) notify("任务 #" + data.job_id + " 已提交");
      return data;
    } catch (err) {
      await refresh(); throw err;
    } finally {
      pending = false;
      draw();
    }
  }
  function context(p) {
    const expected = currentB();
    return {root,state,page:p,targetId:expected,esc,icon,docLink,url:safeUrl,displayTime,refresh,notify,go,busy,
      dialog,closeDialog,openCreate,openB:openTargets,moveClients,openClient:id=>go("customer/"+Number(id)),
      request:(path,body)=>body === undefined ? http(path) : scopedPost(path,body,expected),
      mutate:(path,body,opts)=>mutate(path,body,opts,expected)};
  }
  function buttons(act,text,cls="btn",disabled=false,attrs="") {
    return '<button type="button" class="'+cls+'" data-ui="'+act+'" '+attrs+(disabled?' disabled':'')+'>'+text+'</button>';
  }
  function clientCheck(c) {
    const check = c.last_check, counts = check?.counts;
    const review = state.reviews.filter(r=>r.client_id===c.id).length;
    if (review) return {label:"待人工处理 " + review + " 项", key:"review",attention:true};
    if (!counts) return {label:"尚无检查记录",key:"unseen"};
    const changes = (counts.added||0)+(counts.updated_a||0)+(counts.updated_b||0), filled=counts.filled_defaults||0;
    if (check.kind === "preview" && (changes || filled)) return {label:"待同步" + (changes ? " " + changes + " 项" : " · 待补默认值"),key:"changes"};
    if (changes || filled) return {label:changes ? "已同步 " + changes + " 项" : "已补默认值",key:"synced"};
    if (counts.ignored && !counts.review) return {label:"无待同步变更 · 本次忽略 " + counts.ignored + " 条",key:"checked"};
    if (counts.excluded && !counts.unchanged && !counts.review) return {label:"跳过 " + counts.excluded + " 条预置行，暂无可同步反馈",key:"empty"};
    if (counts.review) return {label:"最近检查发现 " + counts.review + " 项问题",key:"checked"};
    return {label:"无待同步变更",key:"checked"};
  }
  function filtered() {
    const term=query.trim().toLocaleLowerCase();
    return state.clients.filter(c=>(!term || [c.title,c.sheet_name].some(v=>String(v||"").toLocaleLowerCase().includes(term))) &&
      (filter==="all" || (filter==="enabled" ? c.enabled : filter==="paused" ? !c.enabled : clientCheck(c).key===filter)));
  }
  function pageSlice() {
    const rows=filtered();
    listPage=Math.min(listPage,Math.max(0,Math.ceil(rows.length/PAGE_SIZE)-1));
    return {rows,shown:rows.slice(listPage*PAGE_SIZE,(listPage+1)*PAGE_SIZE),pages:Math.max(1,Math.ceil(rows.length/PAGE_SIZE))};
  }
  function scopeClients() { return selected.size ? state.clients.filter(c=>selected.has(c.id)) : filtered(); }
  function activeScope() { return scopeClients().filter(c=>c.enabled); }
  function targetStatus() {
    if (!state.target) return "";
    return state.target.checked_at ? "已核验表结构" : "已接入";
  }
  function renderContext() {
    $("#target-name").textContent= state.target?.title || (ready?"尚未关联 B 总表":"读取中…");
    const status=$("#target-status");
    status.textContent=targetStatus(); status.title=state.target?.checked_at ? "上次核验表结构和视图于 "+ displayTime(state.target.checked_at) : "";
    $("#target-link").innerHTML= state.target ? docLink(state.target,"打开 B 表") : "";
    const pick=$('[data-ui="targets"]');pick.disabled=busy();$("span:last-child",pick).textContent=state.target?"切换总表":"关联 B 总表";
    const cnt=$("#nav-count");cnt.hidden=!state.reviews.length;cnt.textContent=state.reviews.length;
  }
  function scopeLabel() {
    if (selected.size) return "已选 " + selected.size + " 张 · 可同步 " + activeScope().length + " 张";
    return "同步范围 · "+(query||filter!=="all"?"筛选中已启用":"本总表已启用")+" "+activeScope().length+" 张";
  }
  function selectOptions(choices, value) {
    return choices.map(([k,t])=>'<option value="'+esc(k)+'"'+(k===value?' selected':'')+'>'+esc(t)+'</option>').join("");
  }
  function home() {
    const enabled=state.clients.filter(c=>c.enabled).length;
    const picker=buttons("create",icon("plus")+" 按模板建 A 表","primary",busy()||!state.target);
    const summary='<span>关联 <b>'+state.clients.length+'</b> 张客户表</span><span>·</span><span>已启用 <b>'+enabled+'</b> 张</span>' +
      (state.reviews.length ? '<span>·</span><a href="#reviews">待人工处理 '+state.reviews.length+' 项 '+icon("chevron",12)+'</a>':'');
    root.innerHTML='<header class="page-head"><div><h1>总表工作台</h1><p class="head-summary">'+summary+'</p></div>'+picker+'</header>'+
      '<section class="panel" aria-label="当前总表关联的客户"><div class="table-tool"><div class="toolbar"><label class="search-box">'+icon("search")+'<input id="client-search" type="search" aria-label="搜索企业或 A 表" placeholder="搜索企业或 A 表" value="'+esc(query)+'"></label>'+
      '<select id="client-filter" aria-label="筛选客户表">'+selectOptions([["all","全部状态"],["enabled","已启用"],["paused","已暂停"],["changes","预览有变更"],["review","待人工处理"],["unseen","尚未检查"]],filter)+'</select></div>'+
      '<div class="actions">'+buttons("move","更换关联 B","btn",true)+buttons("preview",icon("scan")+" 预览变更","btn",true)+buttons("sync",icon("play")+" 执行同步","primary",true)+'</div></div>'+
      '<div class="table-wrap"><table class="customer-table"><thead><tr><th><input type="checkbox" aria-label="勾选本页客户" id="check-page"></th><th>企业 / A 表</th><th>接入状态</th><th>最近检查</th><th>配对行数</th><th>最近同步</th><th>原表</th></tr></thead><tbody id="customer-rows"></tbody></table></div>'+
      '<div id="list-empty" class="empty" hidden></div><footer class="table-foot"><span id="scope-info" class="scope-info"></span><div class="table-actions"><span id="list-count"></span>'+
      buttons("previous",icon("left",14),"icon-btn",true,'aria-label="上一页"')+'<span id="page-count"></span>'+buttons("next",icon("chevron",14),"icon-btn",true,'aria-label="下一页"')+'</div></footer></section>'+
      '<details class="rules"><summary>同步规则</summary><p>首次同步时，企业名称写入 B 的第一列，预置提示和填写示例留在 A。已配对后，客户反馈从 A 写入 B，处理状态和回复从 B 回写 A。</p></details>';
    drawRows();
  }
  function drawRows() {
    const {rows,shown,pages}=pageSlice(), table=$("#customer-rows");
    if (!table) return;
    table.innerHTML=shown.map(c=>{
      const check=clientCheck(c), on=selected.has(c.id);
      return '<tr'+(on?' class="is-selected"':'')+'><td><input type="checkbox" data-select-client="'+Number(c.id)+'" aria-label="选择 '+esc(c.title)+'"'+(on?' checked':'')+'></td><td><a class="customer-name" href="#customer/'+Number(c.id)+'"><span class="doc-icon">'+icon("table")+'</span><span><strong>'+esc(c.title)+'</strong><small>'+esc(c.sheet_name)+'</small></span></a></td>'+
        '<td><span class="chip'+(c.enabled?' active':'')+'">'+(c.enabled?'已启用':'已暂停')+'</span></td><td>'+(check.attention?'<a href="#reviews" class="chip warning">'+esc(check.label)+'</a>':esc(check.label))+'</td>'+
        '<td class="number">'+esc(c.mapped_count??0)+'</td><td><time>'+esc(displayTime(c.last_run))+'</time></td><td>'+docLink(c,"打开 A 表")+'</td></tr>';
    }).join("");
    const none=$("#list-empty");none.hidden=rows.length>0;
    none.innerHTML=!state.target?'<h2>先关联一张 B 总表</h2><p>选择企业反馈要汇总到的数据子表。</p><div class="actions">'+buttons("add-target","粘贴 B 表链接","primary",busy())+'</div>':
      state.clients.length?'<strong>没有符合筛选条件的客户表</strong><button type="button" data-ui="clear-search" class="quiet">清除筛选</button>':'<strong>这张总表还没有关联客户</strong><div class="actions"><a class="btn" href="#associations">关联已有 A 表</a>'+buttons("create","按模板建 A 表","primary",busy())+'</div>';
    $("#check-page").checked=shown.length>0&&shown.every(c=>selected.has(c.id));
    $("#check-page").indeterminate=shown.some(c=>selected.has(c.id))&&!$("#check-page").checked;
    $("#check-page").disabled=!shown.length;
    $("#scope-info").textContent=scopeLabel();
    $("#list-count").textContent="共 "+rows.length+" 张";
    $("#page-count").textContent=(listPage+1)+" / "+pages;
    $('[data-ui="previous"]',root).disabled=listPage===0;
    $('[data-ui="next"]',root).disabled=listPage+1>=pages;
    for (const act of ["preview","sync"]) $('[data-ui="'+act+'"]',root).disabled=busy()||!activeScope().length;
    $('[data-ui="move"]',root).disabled=busy()||!selected.size;
  }
  function currentClient(id) { return state.clients.find(c=>c.id===Number(id)); }
  function bookLinks(id) {
    const term=bookQuery.trim().toLocaleLowerCase();
    const clients=state.clients.filter(c=>c.title.toLocaleLowerCase().includes(term));
    return clients.map(c=>'<a href="#customer/'+Number(c.id)+'"'+(c.id===id?' aria-current="page"':'')+'>'+esc(c.title)+'</a>').join("")||'<span class="caption">没有匹配的客户</span>';
  }
  function detail(id) {
    const c=currentClient(id);
    if(!c){root.innerHTML='<div class="empty"><h2>当前总表找不到这张 A 表</h2><a href="#clients">返回总表清单</a></div>';return}
    const attrs='data-client="'+Number(c.id)+'" ', chk=clientCheck(c);
    root.innerHTML='<div class="details-grid"><aside class="client-book"><h2>关联客户 <small class="caption">'+state.clients.length+'</small></h2><label class="search-box">'+icon("search",15)+'<input id="book-search" type="search" aria-label="搜索已关联客户" placeholder="搜索客户" value="'+esc(bookQuery)+'"></label><div class="book-list">'+bookLinks(id)+'</div></aside>'+
      '<article class="detail-main"><a class="inline-link" href="#clients">'+icon("left",13)+' 总表工作台</a><div class="detail-title"><h1>'+esc(c.title)+'</h1><div class="actions">'+buttons("preview","预览变更","btn",busy()||!c.enabled,attrs)+buttons("sync",icon("play",14)+" 同步此客户","primary",busy()||!c.enabled,attrs)+'</div></div>'+
      '<section class="rel-section panel"><div class="rel-heading"><h2>表格关系</h2>'+buttons("move",icon("switch")+" 更换关联 B","quiet",busy(),attrs)+'</div>'+
      '<div class="rel-grid"><div class="pane"><small>A · 客户表</small><h3>'+esc(c.title)+'</h3><span class="caption">'+esc(c.sheet_name)+' · '+(c.enabled?'同步已启用':'同步已暂停')+'</span>'+docLink(c,"打开 A 表")+'</div><span class="rel-icon" aria-label="双向同步">'+icon("switch",19)+'</span>'+
      '<div class="pane"><small>B · 目标总表</small><h3>'+esc(state.target.title)+'</h3><span class="caption">'+esc(state.target.sheet_name)+' · '+targetStatus()+'</span>'+docLink(state.target,"打开 B 表")+'</div></div></section>'+
      '<section class="detail-stats panel"><h2>同步状态</h2><dl class="facts"><div><dt>最近检查</dt><dd>'+esc(chk.label)+'</dd></div><div><dt>已配对反馈</dt><dd>'+esc(c.mapped_count??0)+' 条</dd></div><div><dt>最近同步</dt><dd>'+esc(displayTime(c.last_run))+'</dd></div></dl><div class="detail-links">'+buttons("toggle",icon(c.enabled?"pause":"play",14)+(c.enabled?" 暂停同步":" 启用同步"),"btn",busy(),attrs)+(chk.attention?'<a class="btn" href="#reviews">查看人工队列</a>':'')+'</div></section></article></div>';
  }
  function draw() {
    const focused=document.activeElement;
    const searchFocus=root.contains(focused)&&["client-search","book-search"].includes(focused.id)
      ? {id:focused.id,start:focused.selectionStart,end:focused.selectionEnd} : null;
    renderContext();
    const p=route(), section=p.page==="customer"?"clients":p.page;
    for (const n of $$("[data-nav]")) {if(n.dataset.nav===section)n.setAttribute("aria-current","page");else n.removeAttribute("aria-current")}
    document.title=(p.page==="customer"?(currentClient(p.id)?.title||labels.customer):labels[section])+" · 同频";
    root.setAttribute("aria-busy",String(!ready&&online));
    if(!ready){root.innerHTML='<div class="empty">'+(online?"正在读取工作台…":"等待连接工作台")+'</div>';return}
    if(lastRoute==="pending" && p.page!=="pending")window.PendingPage?.leave?.();
    if(["associations","reviews","jobs"].includes(lastRoute) && !["associations","reviews","jobs"].includes(p.page))window.WorkbenchPages?.leave?.();
    if(p.page==="clients"||p.page==="customer"){
      if(p.page==="clients")home();else detail(p.id);
    }else if(p.page==="pending"){
      window.PendingPage.mount(root,context(p.page));
    }else{
      const pages=window.WorkbenchPages,ctx=context(p.page);
      if(pages?.mount)pages.mount(root,p.page,ctx);
      else if(pages?.render)pages.render(p.page,ctx);
      else root.innerHTML='<div class="empty">页面资源尚未载入，请刷新。</div>';
    }
    lastRoute=p.page;
    if (searchFocus) {
      const input=document.getElementById(searchFocus.id);
      if (input) { input.focus({preventScroll:true});input.setSelectionRange(searchFocus.start,searchFocus.end); }
    }
  }
  function openTargets() {
    if(busy())return;
    dialog("B 总表",'<p class="hint">切换工作区可查看这张总表的客户、队列和运行记录。</p>'+
      (state.targets||[]).map(t=>{const id=t.id||t.docid,on=id===currentB();return '<button type="button" class="target-choice'+(on?' selected':'')+'" data-ui="select-target" data-target="'+esc(id)+'">'+icon("layers")+'<span><b>'+esc(t.title)+'</b><small>'+esc(t.sheet_name)+'</small></span>'+(on?'当前':icon("chevron",14))+'</button>'}).join("")+
      '<div class="dialog-actions">'+buttons("add-target",icon("plus")+" 关联新的 B 表","primary")+'</div>');
  }
  function openAddTarget() {
    if(busy())return;
    dialog("关联 B 总表",'<form id="add-target-form"><label class="field">企微智能表链接<input required type="url" name="url" placeholder="粘贴 B 表数据子表的链接" autocomplete="off"></label><label class="field">数据子表名称（选填）<input name="sheet_name" maxlength="128" placeholder="链接已指定子表时可留空"></label><p class="hint">工作台将核对首列「企业名称」及其在视图中的位置。接入成功后，当前工作区切换至这张 B 表。</p><div class="dialog-actions">'+buttons("close","取消")+'<button class="primary" type="submit">核验并关联</button></div></form>');
  }
  function openCreate() {
    if(busy()||!state.target)return;
    const fixed=state.template_seed_count===2,template=state.template;
    const opts=state.clients.map(c=>'<option value="'+Number(c.id)+'">'+esc(c.title+" · "+c.sheet_name)+'</option>').join("");
    dialog("按模板建 A 表",'<form id="create-form"><label class="field">企业名称<input name="title" required maxlength="128" placeholder="例如：示例企业" autocomplete="off"></label>'+
      '<dl class="dialog-facts"><dt>关联 B 表</dt><dd>'+docLink(state.target)+'</dd></dl>'+
      (fixed?'<dl class="dialog-facts"><dt>客户模板</dt><dd>'+docLink(template)+'</dd></dl><p class="hint">提示和填写示例保留在 A 表，新反馈的日期及创建人由企微记录。</p>':
        '<label class="field">建表模板<select name="template_client_id">'+(template?'<option value="">'+esc(template.title+" · "+template.sheet_name)+'</option>':'')+opts+'</select></label>')+
      '<div class="dialog-actions">'+buttons("close","取消")+'<button class="primary" type="submit"'+(!template&&!opts?' disabled':'')+'>创建并关联</button></div></form>');
  }
  function moveClients(ids) {
    if(busy())return;
    const clients=state.clients.filter(c=>ids.some(id=>Number(id)===c.id));
    if(!clients.length){notify("请先勾选当前总表的客户 A 表");return}
    const targets=(state.targets||[]).filter(t=>(t.id||t.docid)!==currentB());
    const names=clients.map(c=>c.title).join("、");
    dialog("更换关联 B 表",'<p><b>'+esc(names)+'</b></p><dl class="dialog-facts"><dt>原 B 表</dt><dd>'+esc(state.target.title)+'</dd></dl>'+
      (targets.length?'<form id="move-form"><label class="field">新的 B 总表<select name="destination">'+targets.map(t=>'<option value="'+esc(t.id||t.docid)+'">'+esc(t.title+" · "+t.sheet_name)+'</option>').join("")+'</select></label><p class="hint">后续同步使用新 B 表。原总表的业务记录和配对历史保留。</p><div class="dialog-actions">'+buttons("close","取消")+'<button type="submit" class="primary">更换 '+clients.length+' 张 A 表的关联</button></div></form>':
      '<p class="hint">目前仅接入一张 B 总表。先关联新 B，再切回原工作区选择这些 A 表。</p><div class="dialog-actions">'+buttons("add-target","关联新的 B 表","primary")+'</div>'));
    dialogAction={ids:clients.map(c=>c.id)};
  }
  async function submitJob(kind,ids,expected) {
    if(!ids.length)throw new Error("当前范围内没有启用的 A 表。");
    const result=await mutate("/api/jobs",{kind,client_ids:ids},{job:true},expected);closeDialog();return result;
  }
  function confirmSync(clients) {
    if(!clients.length)return;
    const names=clients.slice(0,8).map(c=>c.title).join("、")+(clients.length>8?" 等":"");
    dialog("执行同步",'<dl class="dialog-facts"><dt>目标 B 表</dt><dd>'+esc(state.target.title)+'</dd><dt>客户 A 表</dt><dd>'+esc(names)+'（'+clients.length+' 张）</dd></dl><p class="hint">按当前配对规则写入反馈与处理结果，并读回核对。</p><div class="dialog-actions">'+buttons("close","取消")+buttons("confirm-sync","执行同步","primary")+'</div>');
    dialogAction={ids:clients.map(c=>c.id)};
  }
  document.addEventListener("click",async event=>{
    const button=event.target.closest("[data-ui]");
    if(!button||button.disabled)return;
    const act=button.dataset.ui,expected=button.closest("dialog")?dialogContext:currentB();
    const client=button.dataset.client?currentClient(button.dataset.client):null;
    try {
      if(act==="theme"){setTheme(document.documentElement.dataset.theme==="light"?"dark":"light");return}
      if(act==="close"){closeDialog();return}
      if(act==="refresh"){await refresh();return}
      if(act==="previous"||act==="next"){listPage+=act==="next"?1:-1;drawRows();return}
      if(act==="clear-search"){query="";filter="all";selected.clear();listPage=0;home();return}
      if(busy())return;
      if(act==="targets")openTargets();
      else if(act==="add-target")openAddTarget();
      else if(act==="select-target"){
        if(button.dataset.target===currentB()){closeDialog();return}
        await mutate("/api/targets/select",{docid:button.dataset.target},{},expected);
        closeDialog();notify("已切换 B 总表");
      }else if(act==="create")openCreate();
      else if(act==="move")moveClients(client?[client.id]:[...selected]);
      else if(act==="toggle"&&client){
        await mutate("/api/clients/"+client.id,{enabled:!client.enabled},{},expected);
        notify(client.enabled?"已暂停该客户同步":"已启用该客户同步");
      }else if(act==="sync"||act==="preview"){
        const list=client?(client.enabled?[client]:[]):activeScope();
        if(act==="sync")confirmSync(list);else await submitJob("preview",list.map(c=>c.id),expected);
      }else if(act==="confirm-sync"&&dialogAction)await submitJob("sync",dialogAction.ids,expected);
    }catch(err){errorText(err)}
  });
  document.addEventListener("submit",async event=>{
    const form=event.target;
    if(!["create-form","move-form","add-target-form"].includes(form.id))return;
    event.preventDefault(); if(pending)return;
    const data=new FormData(form),expected=dialogContext,submit=form.querySelector('button[type="submit"]');
    if(submit)submit.disabled=true;
    try{
      if(form.id==="create-form"){
        const title=String(data.get("title")||"").trim();
        if(!title)throw new Error("请填写企业名称。");
        const body={title};if(data.get("template_client_id"))body.template_client_id=Number(data.get("template_client_id"));
        await mutate("/api/template",body,{job:true},expected);
      }else if(form.id==="move-form"){
        const destination=String(data.get("destination")||"");
        await mutate("/api/clients/move",{client_ids:dialogAction.ids,destination},{},expected);
        selected.clear();go("clients");notify("已更换所选 A 表的同步目标");
      }else{
        const url=String(data.get("url")||"").trim(),sheet_name=String(data.get("sheet_name")||"").trim();
        if(!safeUrl(url))throw new Error("请填写 doc.weixin.qq.com 的 https 智能表链接。");
        await mutate("/api/targets",{url,sheet_name},{job:true},expected);
      }
      closeDialog();
    }catch(err){errorText(err)}finally{if(submit)submit.disabled=false}
  });
  root.addEventListener("input",event=>{
    const el=event.target;
    if(el.id==="client-search"){query=el.value;selected.clear();listPage=0;drawRows()}
    if(el.id==="book-search"){bookQuery=el.value;$(".book-list",root).innerHTML=bookLinks(route().id)}
  });
  root.addEventListener("change",event=>{
    const el=event.target;
    if(el.id==="client-filter"){filter=el.value;listPage=0;selected.clear();drawRows()}
    else if(el.id==="check-page"){pageSlice().shown.forEach(c=>el.checked?selected.add(c.id):selected.delete(c.id));drawRows()}
    else if(el.hasAttribute("data-select-client")){const id=Number(el.dataset.selectClient);if(el.checked)selected.add(id);else selected.delete(id);drawRows();root.querySelector('[data-select-client="'+id+'"]')?.focus({preventScroll:true})}
  });
  modal.addEventListener("click",e=>{
    if(e.target!==modal)return;
    const r=modal.getBoundingClientRect();
    if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)closeDialog();
  });
  $(".skip").addEventListener("click",e=>{e.preventDefault();$("#main").focus()});
  window.addEventListener("hashchange",()=>{closeDialog();draw();window.scrollTo(0,0)});
  document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh();else clearTimeout(pollTimer)});
  $$("[data-glyph]").forEach(el=>{el.innerHTML=icon(el.dataset.glyph,el.closest("nav")||el.closest(".scope-mark")?21:15)});
  let preferred="dark";try{if(localStorage.getItem("manual-theme")==="light")preferred="light"}catch{}
  setTheme(preferred);refresh();
})();
