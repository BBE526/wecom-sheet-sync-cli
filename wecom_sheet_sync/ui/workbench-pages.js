(() => {
  "use strict";
  const views = {board:"全部分拣", available:"待归类", linked:"已关联", ignored:"不接入", other:"其他总表"};
  const levels = {"historical_match":"配对待确认", "field_conflict":"字段修改冲突", "missing_a":"记录缺失或清空", "missing_b":"记录缺失或清空", "empty_a":"记录缺失或清空", "empty_b":"记录缺失或清空", "schema":"字段或权限异常", "cell":"字段或权限异常", "read_error":"字段或权限异常", "uncertain_add":"写入待核实", "write_error":"写入待核实", "readback":"写入待核实"};
  const guidance = {
    historical_match:"核对客户反馈及历史 B 行。选择对应行进行配对，或确认需要另建反馈。",
    field_conflict:"逐项选定要保留的值，打开原表，把另一侧对应单元格改成相同的值，然后点击「重新预览」。",
    missing_a:"对照 A 表检查记录是否移除。原 B 行已保留；恢复 A 行后可以重新检查。",
    missing_b:"核对 B 表中的已有记录，再决定关联候选行或批准下次重建。",
    empty_a:"打开 A 表确认是否误清空，补全真实反馈后再检查。",
    empty_b:"打开 B 表核对处理内容，恢复需要保留的信息后再检查。",
    schema:"核对 A、B 表的列名、类型和选项。修正后重新检查。",
    cell:"按提示核对该行的字段值和目标表选项，修正后重新检查。",
    read_error:"确认当前账号能访问对应子表，并核对子表、字段或提示中的错误。",
    write_error:"检查目标表的编辑权限和字段值，再预览受影响的客户表。",
    readback:"检查目标表的实际行内容，核对本次写入结果后重新检查。",
    uncertain_add:"先在 B 表查找本条反馈。找到后核对并关联，避免重复创建。"
  };
  const jobKinds = {preview:"预览变更",sync:"执行同步",register:"粘贴链接接入",register_batch:"批量关联",create:"按模板建表",resolve:"处理人工队列",add_target:"关联 B 总表"};
  const jobStates = {queued:"排队中",running:"运行中",done:"已完成",partial:"部分完成",failed:"失败"};
  const countsNames = {added:"新增至 B",updated_a:"更新 A",updated_b:"更新 B",filled_defaults:"补默认值",excluded:"跳过预置行",ignored:"跳过已忽略反馈",unchanged:"无需更新",review:"待处理"};
  const detailNames = {add:"新增至 B",update_a:"更新 A",update_b:"更新 B",fill_defaults:"补默认值",excluded:"跳过预置行",ignored:"跳过已忽略反馈",unchanged:"无需更新",review:"待处理"};
  const statusText = {active:"已启用",paused:"已暂停",available:"待归类",ignored:"不接入",other:"关联其他总表"};
  const batchStatus = {registered:"已关联",existing:"已关联",needs_sheet:"待选子表",failed:"接入失败"};
  const batchLimit = 100, listSize = 24, laneSize = 6;
  let ui, root, page = "", targetId = "", generation = 0, searching = false, searchDone = false;
  let query = "", draft = "", cursor = null, notice = "", error = "", filter = "board", listPage = 0;
  let category = "全部", kindFilter = "全部", clientFilter = "", pendingConfirmation, mutation = false;
  let fetched = new Map(), selected = new Map(), batchChoices = new Map(), candidates = new Map(), openJobs = new Set();
  const e = value => ui.esc(String(value ?? ""));
  const idOf = target => String(target?.id || target?.docid || "");
  const targetName = () => ui.state.target?.title || "当前 B 总表";
  const lock = () => mutation || Boolean(ui.busy?.());
  const btn = (act, label, options = {}) => `<button type="button" data-wp-act="${act}" class="${options.cls || 'btn'}"${options.value == null ? '' : ` data-wp-value="${e(options.value)}"`}${options.disabled ? ' disabled' : ''}>${options.icon ? ui.icon(options.icon) : ''}${e(label)}</button>`;
  const mainHead = (name, note, tools = "") => `<header class="wp-head"><div><h1>${e(name)}</h1><p>${e(note)}</p></div>${tools ? `<div class="wp-actions">${tools}</div>` : ''}</header>`;
  const empty = (title, text = "") => `<div class="wp-empty"><strong>${e(title)}</strong>${text ? `<span>${e(text)}</span>` : ''}</div>`;
  const nativeLink = (url, label) => ui.docLink({url,title:label},label);
  const categoryOf = review => levels[review.code] || "其他问题";
  const reviewActions = review => (review.actions||[]).filter(a=>review.code!=="field_conflict"||a.value==="recheck");
  const activeJob = job => ["queued","running"].includes(job.status);
  const storageKey = () => "wecom-association-view:" + targetId;
  function viewFromStorage() {
    try { const value = localStorage.getItem(storageKey()); return Object.hasOwn(views,value) ? value : "board"; }
    catch { return "board"; }
  }
  function resetScope(id = "") {
    targetId = id; generation++; searching = searchDone = mutation = false;
    query = draft = notice = error = clientFilter = ""; cursor = null; listPage = 0;
    selected.clear(); fetched.clear(); candidates.clear(); batchChoices.clear(); openJobs.clear();
    filter = viewFromStorage(); category = kindFilter = "全部"; pendingConfirmation = null;
  }
  function associatedClients() { return ui.state.all_clients || ui.state.clients || []; }
  function documents() {
    const docs = new Map(), targets = new Set((ui.state.targets || []).map(idOf));
    if (targetId) targets.add(targetId);
    const add = (d,extra={}) => {
      if (!d?.docid || targets.has(d.docid) || d.status === "target") return;
      docs.set(d.docid, {...docs.get(d.docid), ...d, ...extra});
    };
    for (const d of ui.state.catalog || []) add(d, {status:"available"});
    for (const d of fetched.values()) add(d);
    for (const d of docs.values()) d.status="available";
    for (const d of ui.state.ignored_documents || []) add(d,{status:"ignored"});
    for (const id of ui.state.ignored_docids || []) { if (docs.has(id)) docs.get(id).status="ignored"; }
    for (const c of associatedClients()) {
      const other = c.target_id != null && String(c.target_id) !== targetId;
      add(c,{status: other ? "other" : c.enabled ? "active":"paused",client_id:c.id,
        owner:(ui.state.targets || []).find(b=>idOf(b)===String(c.target_id))?.title || c.target_title || "", target_id:c.target_id});
    }
    return docs;
  }
  function laneOf(doc){return ["active","paused"].includes(doc.status) ? "linked" : doc.status;}
  function visible(docs){
    const q=query.toLocaleLowerCase();
    return [...docs.values()].filter(d=>!q || String(d.title||"").toLocaleLowerCase().includes(q) || fetched.has(d.docid))
      .sort((a,b)=>String(a.title||"").localeCompare(String(b.title||""),"zh-CN"));
  }
  function validSelection(docs){
    for (const [k,status] of selected) if(docs.get(k)?.status!==status)selected.delete(k);
    return [...selected].map(([id])=>docs.get(id));
  }
  function docRow(d, checkable=true){
    const title=d.title || d.docid, id=e(d.docid);
    const titleControl = d.client_id && laneOf(d)==="linked"
      ? `<button type="button" class="wp-title-link" data-wp-act="client" data-wp-value="${e(d.client_id)}">${e(title)}</button>`
      : `<strong title="${e(title)}">${e(title)}</strong>`;
    const metadata = d.status==="other" ? "关联至 "+d.owner
      : [d.sheet_name, ["active","paused"].includes(d.status) ? statusText[d.status] : ""].filter(Boolean).join(" · ");
    return `<div class="wp-doc${selected.has(d.docid)?" is-selected":""}">
      ${checkable ? `<input type="checkbox" data-wp-doc="${id}" aria-label="选择 ${e(title)}"${selected.has(d.docid)?" checked":""}${lock()?" disabled":""}>` : ''}
      <div class="wp-doc-body">${titleControl}${metadata?`<small>${e(metadata)}</small>`:""}</div>
      <span class="wp-doc-open">${nativeLink(d.url,"打开 A 表")}</span></div>`;
  }
  function groupHeading(k,rows,full,total=rows.length){
    const visibleRows = full ? rows : rows.slice(0,laneSize);
    const picked=visibleRows.filter(d=>selected.has(d.docid)).length;
    const canSelect=k!=="other" && visibleRows.length>0;
    return `<div class="wp-group-heading">${canSelect?`<input data-wp-group="${k}" type="checkbox" aria-label="选择本页${views[k]}的表" ${picked===visibleRows.length?"checked":""} ${picked>0&&picked<visibleRows.length?'data-wp-mixed':''} ${lock()?"disabled":""}>`:''}<h3>${e(views[k])}</h3><span class="wp-qty">${total}</span></div>`;
  }
  function actions(docs){
    const picks=validSelection(docs), has=k=>picks.some(d=>d.status===k);
    const associate=picks.length>0 && picks.every(d=>["available","ignored"].includes(d.status));
    const ignore=picks.length>0 && !has("other") && !has("ignored");
    const restore=picks.length>0 && picks.every(d=>d.status==="ignored");
    const move=picks.length>0 && picks.every(d=>laneOf(d)==="linked") && (ui.state.targets||[]).length>1;
    return `<div class="wp-batch"><span>已选 <b>${picks.length}</b> 张</span>${picks.length?btn("uncheck","取消选择",{cls:"quiet"}):""}<div class="wp-actions">
      ${move?btn("move","更换关联 B",{disabled:lock()}):""}
      ${restore?btn("restore","恢复为待归类",{disabled:lock()}):""}
      ${btn("ignore","标记不接入",{disabled:lock()||!ignore})}
      ${btn("associate","关联到当前 B 表",{cls:"primary",icon:"link",disabled:lock()||!associate})}</div></div>`;
  }
  function association(){
    const docs=documents(), shown=visible(docs), groups=Object.fromEntries(Object.keys(views).map(k=>[k,shown.filter(d=>laneOf(d)===k)]));
    const noTarget=!ui.state.target;
    if(noTarget)return mainHead("表格关联","先选择接收客户反馈的 B 总表。",btn("pick-b","关联 B 总表",{cls:"primary"})) + empty("尚未关联 B 总表");
    validSelection(docs);
    const tabs=['board','available','linked','ignored','other'].filter(k=>k!=='other'||filter===k||groups.other.length).map(k=>
       `<button type="button" data-wp-act="view" data-wp-value="${k}" aria-pressed="${filter===k}">${e(views[k])}</button>`).join("");
    let list;
    if(filter==="board"){
      list=`<div class="wp-board">${["available","linked","ignored"].map(k=>{
        const rows=groups[k];const emptyText={available:"已列出的表中暂无待归类项。",linked:"勾选待归类的表，关联到当前 B。",ignored:"标记为不接入的表会保存在这里。"}[k];
        return `<section class="wp-lane" aria-label="${views[k]}">${groupHeading(k,rows,false)}<div class="wp-stack">${rows.slice(0,laneSize).map(d=>docRow(d)).join("")||`<p class="wp-quiet-row">${query?"没有匹配的表。":emptyText}</p>`}</div>${btn("view","查看"+views[k]+"视图",{value:k,cls:"wp-lane-link",icon:"arrow"})}</section>`;
      }).join("")}</div>`;
    }else{
      const rows=groups[filter]||[], pages=Math.max(1,Math.ceil(rows.length/listSize));
      listPage=Math.min(listPage,pages-1);const visiblePage=rows.slice(listPage*listSize,(listPage+1)*listSize);
      list=`<section class="wp-full-list">${groupHeading(filter,visiblePage,true,rows.length)}${visiblePage.map(d=>docRow(d,filter!=="other")).join("")||empty("本视图暂无匹配的表")}
        <div class="wp-list-foot"><span>共 ${rows.length} 张</span><div>${btn("prev","上一页",{disabled:listPage===0})}<small>${listPage+1} / ${pages}</small>${btn("next","下一页",{disabled:listPage===pages-1})}</div></div></section>`;
    }
    const recent=(ui.state.jobs||[]).filter(j=>["register","register_batch"].includes(j.kind));
    const jobs=recent.filter((j,index)=>index===0 || activeJob(j) || (j.results||[]).some(r=>needsSheet(r)));
    return mainHead("表格关联","按当前 B 总表分拣客户表，决定哪些反馈参与同步。",
        btn("paste","粘贴 A 表链接",{icon:"link",disabled:lock()}) + btn("create","按模板建 A 表",{cls:"primary",icon:"plus",disabled:lock()})) +
      `<div class="wp-filterline"><div class="wp-tabs" aria-label="关联视图">${tabs}</div>
      <form class="wp-find" data-wp-form="search" role="search"><label>${ui.icon("search")}<input name="query" type="search" aria-label="搜索企微智能表" placeholder="搜索企业或表名" maxlength="256" value="${e(draft)}" data-wp-draft></label><button class="btn">搜索</button></form></div>
      <div class="wp-index-note" role="status"><span>${searching?"正在查询当前账号可搜索的智能表…":e(notice|| (query?"搜索「"+query+"」 · ":"")+"已列出 "+shown.length+" 张客户表")}</span>
      ${cursor?btn("more","加载更多企微表",{disabled:searching,cls:"quiet"}):""}${!searching&&query?btn("reset-query","清除搜索",{cls:"quiet"}):""}${!searching?btn("reload","刷新企微清单",{cls:"quiet"}):""}</div>${error?`<p class="wp-error" role="alert">${e(error)}</p>`:""}${list}${actions(docs)}
      ${jobs.length?`<section class="wp-assoc-runs"><h2>关联进度</h2>${jobs.map(job=>jobItem(job)).join("")}</section>`:""}`;
  }


  function needsSheet(r){return r.status==="needs_sheet"&&!associatedClients().some(c=>c.docid===r.docid);}
  function subtableChoice(r,job){
    if(!needsSheet(r))return "";
    const key=String(job.id)+"/"+r.docid, current=batchChoices.get(key)||"";
    return `<label class="wp-choice">要关联的数据子表<select data-wp-sheet="${e(key)}"><option value="">选择子表</option>${(r.choices||[]).map(s=>`<option value="${e(s.id)}"${s.id===current?" selected":""}>${e(s.title)}</option>`).join("")}</select></label>`;
  }
  function subtableSelections(job){
    return (job.results||[]).filter(r=>needsSheet(r)).flatMap(r=>{
      const sheet=batchChoices.get(String(job.id)+"/"+r.docid);
      return (r.choices||[]).some(s=>s.id===sheet)?[{docid:r.docid,sheet_id:sheet,expected_status:documents().get(r.docid)?.status||"available"}]:[];
    });
  }
  function jobResult(r,job) {
    if(job.kind==="register_batch"){
      return `<div class="wp-run-result"><div class="wp-result-head"><strong>${e(r.client_title||r.docid)}</strong><span>${e(r.status==="needs_sheet"&&!needsSheet(r)?"已关联":batchStatus[r.status]||r.status)}</span></div>${r.message?`<p>${e(r.message)}</p>`:""}${subtableChoice(r,job)}</div>`;
    }
    if(job.kind==="create"&&r.url)return `<div class="wp-run-result">${nativeLink(r.url,"打开新表设置行高")}</div>`;
    if(!r.counts&&!r.details)return r.url?`<div class="wp-run-result">${nativeLink(r.url,r.title||"打开表格")}</div>`:`<div class="wp-run-result">${e(r.title||r.client_title||r.message||r.error||"")}</div>`;
    const nums=Object.entries(countsNames).filter(([k])=>r.counts?.[k]>0).map(([k,t])=>`${t} <b>${e(r.counts[k])}</b>`).join(" · ");
    const lines=(r.details||[]).map(item=>{
      if(typeof item==="string")return `<li>${e(item)}</li>`;
      const label=item.message||detailNames[item.kind]||"记录处理结果";
      return `<li>${e(label)}${item.fields?.length?` · ${e(item.fields.join("、"))}`:""}${item.source_id?` <small>A 行 ${e(item.source_id)}</small>`:""}${conflictTable(item)}</li>`;
    }).join("");
    return `<div class="wp-run-result"><div class="wp-result-head"><strong>${e(r.client_title||"客户表")}</strong></div><p>${nums||"此次没有待写入的变更。"}</p>
      ${lines?`<details class="wp-log-details"><summary>查看 ${r.details.length} 条记录明细</summary><ul>${lines}</ul></details>`:""}</div>`;
  }
  function jobItem(job){
    const id=String(job.id), results=job.results||[];
    const retry=job.kind==="register_batch"&&results.some(needsSheet);
    const expanded=openJobs.has(id)||activeJob(job)||page==="associations"&&retry;
    const names=[...new Set(results.map(r=>r.client_title||r.title).filter(Boolean))];
    const summary=names.slice(0,2).join("、")+(names.length>2?` 等 ${names.length} 张表`:"");
    const options=clientFilter&&page==="jobs"?results.filter(r=>r.client_title===clientFilter||r.title===clientFilter):results;
    return `<details class="wp-job" data-wp-job="${e(id)}"${expanded?" open":""}><summary><span class="wp-time">${e(ui.displayTime(job.created_at))}</span><strong>${e(jobKinds[job.kind]||job.kind)}</strong><span class="wp-job-clients">${e(summary)}</span><span class="wp-status ${["failed","partial"].includes(job.status)?"wp-warning":""}">${e(jobStates[job.status]||job.status)}</span>${ui.icon("down",14)}</summary>
      <div class="wp-run-body"><p>${e(job.message||"等待运行结果。")}</p>${options.map(r=>jobResult(r,job)).join("")}
      ${retry?btn("retry-batch","关联已选子表",{value:id,disabled:lock()||!subtableSelections(job).length}):""}</div></details>`;
  }
  function historyPage(){
    const jobs=ui.state.jobs||[], finished=jobs.filter(j=>!activeJob(j));
    const names=[...new Set(jobs.flatMap(j=>(j.results||[]).map(r=>r.client_title||r.title)).filter(Boolean))];
    if(clientFilter&&!names.includes(clientFilter))clientFilter="";
    const shown=jobs.filter(j=>(kindFilter==="全部"||j.kind===kindFilter)&&(!clientFilter||(j.results||[]).some(r=>r.client_title===clientFilter||r.title===clientFilter)));
    return mainHead("运行记录","查看当前总表的任务、各客户的变更数量及处理明细。",
        btn("clear-jobs","清空已结束记录",{disabled:!ui.state.target||mutation||!finished.length}))+
      `<div class="wp-log-filters"><label>任务类型<select data-wp-kind><option>全部</option>${Object.entries(jobKinds).map(([k,t])=>`<option value="${k}" ${kindFilter===k?"selected":""}>${t}</option>`).join("")}</select></label>
      <label>客户表<select data-wp-client-filter><option value="">全部客户</option>${names.map(n=>`<option value="${e(n)}" ${clientFilter===n?"selected":""}>${e(n)}</option>`).join("")}</select></label>
      <span class="wp-count">最近 ${jobs.length} 次任务</span></div>
      ${shown.map(jobItem).join("")||empty("暂无符合条件的运行记录", jobs.length?"调整筛选条件查看其他任务。":"执行预览、同步或关联后可在这里查看结果。")}`;
  }
  function rowRefs(review){
    return [review.source && "A 行 "+review.source, review.target && "B 行 "+review.target].filter(Boolean).join(" · ");
  }
  function conflictValue(value){
    const text = Array.isArray(value) ? value.join("、") : value;
    return text == null || text === "" ? '<span class="wp-empty-value">空</span>' : e(text);
  }
  function conflictTable(item){
    if(item.code!=="field_conflict" || !Array.isArray(item.conflicts) || !item.conflicts.length)return "";
    const rows=item.conflicts.map(({title,a,b})=>`<tr><th scope="row">${e(title)}</th><td>${conflictValue(a)}</td><td>${conflictValue(b)}</td></tr>`).join("");
    return `<table class="wp-conflicts" aria-label="冲突字段的 A、B 原值"><thead><tr><th scope="col">字段</th><th scope="col">客户表 A</th><th scope="col">总表 B</th></tr></thead><tbody>${rows}</tbody></table>`;
  }
  function reviewCard(review){
    const id=String(review.id);
    const actions=reviewActions(review), options=actions.some(a=>a.value==="bind") ? review.candidates||[] : [];
    const client=(ui.state.clients||[]).find(c=>c.id===review.client_id);
    const selection=candidates.get(id)||"";
    return `<article class="wp-review"><div class="wp-review-top"><span class="wp-issue-kind">${e(categoryOf(review))}</span><span>${e(review.client_title||"客户反馈")}</span>
      ${client?.url?nativeLink(client.url,"打开 A 表"):""}${ui.state.target?.url?nativeLink(ui.state.target.url,"打开 B 表"):""}</div>
      <h3>${e(review.reason||"这项反馈需要核对。")}</h3>${review.preview?`<p class="wp-record">${e(review.preview)}</p>`:""}
      ${conflictTable(review)}
      <p class="wp-guidance"><b>下一步</b>${e(guidance[review.code]||"核对原表和总表中的反馈，再重新检查。")}</p>
      ${options.length?`<label class="wp-choice">候选 B 行<select data-wp-candidate="${e(id)}"><option value="">选择要配对的历史反馈</option>${options.map(c=>`<option value="${e(c.id)}" ${c.id===selection?"selected":""}>${e(c.label||c.id)}</option>`).join("")}</select></label>`:""}
      <div class="wp-review-foot"><div class="wp-actions">${actions.filter(a=>["bind","create","recheck"].includes(a.value)).map(a=>btn("resolve-"+a.value,a.label,{value:id,cls:a.value==="recheck"?"btn":"primary", disabled:lock()||a.value==="bind"&&!options.some(c=>c.id===selection)})).join("")}
      ${review.source&&actions.some(a=>a.value==="ignore")?btn("ignore-review","以后忽略此条",{value:id,cls:"quiet",disabled:lock()}):""}</div>
      <small>${e(rowRefs(review))}</small></div></article>`;
  }
  function ignoredCard(review){
    return `<article class="wp-review"><div class="wp-review-top"><span>${e(review.client_title)}</span><span>${e(categoryOf(review))}</span></div>
      <h3>${e(review.preview||review.reason||"已忽略的反馈")}</h3>${review.preview&&review.reason?`<p class="wp-record">${e(review.reason)}</p>`:""}
      <div class="wp-review-foot">${btn("restore-review","恢复检查",{value:review.id,disabled:lock()||!review.source})}<small>${e(rowRefs(review))}</small></div></article>`;
  }
  function reviewPage(){
    const reviews=ui.state.reviews||[], ignored=ui.state.ignored_reviews||[];
    const allKinds=[...new Set([...Object.values(levels),...reviews.map(categoryOf)])];
    if(!["全部","已忽略",...allKinds].includes(category))category="全部";
    const shown=reviews.filter(r=>category==="全部"||categoryOf(r)===category);
    const tabs=["全部",...allKinds].map(k=>`<button type="button" data-wp-act="category" data-wp-value="${e(k)}" aria-pressed="${category===k}">${e(k==="全部"?"全部待处理":k)} <span>${k==="全部"?reviews.length:reviews.filter(r=>categoryOf(r)===k).length}</span></button>`).join("");
    const viewingIgnored=category==="已忽略";
    const body=viewingIgnored?(ignored.map(ignoredCard).join("")||empty("当前总表没有已忽略的反馈")):
      (shown.map(reviewCard).join("")||empty(category==="全部"?"当前总表没有待处理问题":"该类型没有待处理问题"));
    return mainHead("人工队列",viewingIgnored?"本总表预览和同步时都会跳过这些反馈。恢复后，下次运行会重新检查。":"按问题类型核实受影响的记录，再决定如何处理。",
        viewingIgnored?"":btn("clear-reviews","清空本总表队列",{disabled:lock()||!reviews.length}))+
      `<div class="wp-tabs wp-issue-tabs" aria-label="问题分类">${tabs}<button type="button" class="wp-ignored-tab" data-wp-act="category" data-wp-value="已忽略" aria-pressed="${viewingIgnored}">已忽略 <span>${ignored.length}</span></button></div>`+body;
  }
  function redraw() {
    if(!root||!page)return;
    const previous=document.activeElement;
    const isSearch=previous?.hasAttribute("data-wp-draft")&&root.contains(previous);
    const position=isSearch?[previous.selectionStart,previous.selectionEnd]:null;
    const key=previous?.dataset?.wpDoc||previous?.dataset?.wpCandidate||previous?.dataset?.wpSheet;
    root.innerHTML=`<div class="wp-pages">${page==="associations"?association():page==="reviews"?reviewPage():historyPage()}</div>`;
    root.querySelectorAll("[data-wp-mixed]").forEach(el=>el.indeterminate=true);
    if(isSearch){const input=root.querySelector("[data-wp-draft]");input?.focus({preventScroll:true});if(input&&position[0]!=null)input.setSelectionRange(...position);}
    else if(key){const same=[...root.querySelectorAll("[data-wp-doc],[data-wp-candidate],[data-wp-sheet]")].find(el=>[el.dataset.wpDoc,el.dataset.wpCandidate,el.dataset.wpSheet].includes(key));same?.focus({preventScroll:true});}
  }
  function mount(container, section, ctx){
    const id=idOf(ctx.state.target);
    if(id!==targetId)resetScope(id);
    ui=ctx;root=container;page=section;
    redraw();
    if(page==="associations"&&targetId&&!searchDone&&!searching&&["available","board"].includes(filter))remoteSearch();
  }
  function leave(){
    page=""; root=null; pendingConfirmation=null;
    if(searching){generation++;searching=false;}
  }
  function rememberFilter(k){
    if(!Object.hasOwn(views,k))return;
    filter=k;listPage=0;selected.clear();
    try{localStorage.setItem(storageKey(),k)}catch{}
    redraw();
    if(!searching&&!searchDone&&["available","board"].includes(k))remoteSearch();
  }
  async function remoteSearch(more=false){
    if(!targetId||more&&(!cursor||searching))return;
    const current=++generation, ctx=ui;
    if(!more){fetched.clear(); query=draft.trim();cursor=null;listPage=0;selected.clear();notice="";}
    const payload={query,target_id:targetId};
    if(more)payload.cursor=cursor;
    error="";searching=true;redraw();
    try{
      const result=await ctx.request("/api/discovery/search",payload);
      if(current!==generation)return;
      for(const d of result.items||[]){if(d.docid&&(!query||d.source==="wecom"||String(d.title||"").toLocaleLowerCase().includes(query.toLocaleLowerCase())))fetched.set(d.docid,d);}
      cursor=result.next_cursor||null;notice=result.notice||"";searchDone=true;
      await ctx.refresh();
    }catch(err){if(current===generation){error=err.message;searchDone=true;}}
    finally{if(current===generation){searching=false;redraw();}}
  }


  function ask(title,message,action,label,destructive=false){
    const token=String(++sequence);
    pendingConfirmation={token,targetId,action};
    ui.dialog(title,`<p class="wp-dialog-copy">${e(message)}</p><div class="wp-dialog-actions">${btn("cancel","取消")} ${btn("confirm",label,{cls:destructive?"danger":"primary",value:token})}</div>`);
  }
  let sequence=0;
  async function write(path,body,options={},after){
    if(mutation)return;
    const scope=targetId,ctx=ui;
    try{
      mutation=true;redraw();
      const result=await ctx.mutate(path,{...body,target_id:scope},options);
      if(result!==false&&scope===targetId)after?.(result);
    }catch(err){if(scope===targetId)ctx.notify(err.message||"操作未完成，请刷新后重试。");}
    finally{if(scope===targetId){mutation=false;redraw();}}
  }
  function submitBatch(picks){
    if(!picks.length||picks.length>batchLimit)return;
    return write("/api/clients/batch",{selections:picks},{job:true,stay:true},()=>{selected.clear();});
  }
  function command(act,value){
    if(act==="confirm"){
      const pending=pendingConfirmation;
      if(!pending||pending.token!==value||pending.targetId!==targetId)return;
      pendingConfirmation=null;ui.closeDialog();pending.action();return;
    }
    if(act==="cancel"){pendingConfirmation=null;ui.closeDialog();return;}
    if(act==="view"){rememberFilter(value);return;}
    if(act==="category"){category=value;redraw();return;}
    if(act==="create"){ui.openCreate();return;}
    if(act==="pick-b"){ui.openB();return;}
    if(act==="client"){ui.openClient(Number(value));return;}
    if(act==="more"){remoteSearch(true);return;}
    if(act==="reload"){remoteSearch();return;}
    if(act==="reset-query"){draft="";remoteSearch();return;}
    if(act==="prev"||act==="next"){listPage+=act==="prev"?-1:1;redraw();return;}
    if(act==="uncheck"){selected.clear();redraw();return;}
    if(act==="clear-jobs"){
      const names=targetName();
      ask("清空已结束的运行记录",`清除「${names}」全部已结束任务的运行记录。正在运行的任务、客户表及历史配对将保留。`,
        ()=>write("/api/jobs/clear",{}, {},()=>{openJobs.clear();ui.notify("已清空本总表的已结束记录。");}),"清空记录",true);return;
    }
    if(lock())return;
    if(act==="paste"){
      ui.dialog("用链接关联 A 表",`<form data-wp-form="paste" data-wp-target="${e(targetId)}"><p class="wp-dialog-copy">新表将关联至「${e(targetName())}」。请在企微打开要接入的数据子表，然后复制链接。</p>
        <label class="wp-dialog-field">客户 A 表链接<input type="url" name="url" required autofocus placeholder="https://doc.weixin.qq.com/smartsheet/…"></label>
        <label class="wp-dialog-field">数据子表名称（选填）<input name="sheet_name" placeholder="例如 智能表1"></label><div class="wp-dialog-actions">${btn("cancel","取消")}<button class="primary">关联至当前 B</button></div></form>`);return;
    }
    if(act==="clear-reviews"){
      ask("清空本总表的人工队列",`清空「${targetName()}」的 ${ui.state.reviews.length} 条提示。A、B 的业务记录和配对会保留，清空不会批准新建或恢复任何记录。仍存在的问题将在下次检查时重新出现。`,
        ()=>write("/api/reviews/clear",{}, {},()=>{candidates.clear();ui.notify("本总表的队列提示已清空。");}),"清空队列",true);return;
    }
    if(act==="retry-batch"){
      const job=(ui.state.jobs||[]).find(j=>String(j.id)===value);
      if(job)submitBatch(subtableSelections(job));return;
    }
    if(act==="ignore-review"||act==="restore-review"){
      const restore=act==="restore-review";
      const records=(restore?ui.state.ignored_reviews:ui.state.reviews)||[];
      const review=records.find(r=>String(r.id)===value);
      if(!review?.source||!restore&&!reviewActions(review).some(a=>a.value==="ignore"))return;
      const body={client_id:review.client_id,source:review.source};
      const label=`「${review.client_title}」的反馈（${rowRefs(review)}）`;
      if(restore){
        ask("恢复检查这条反馈",`下次预览或同步「${targetName()}」时，会重新检查 ${label}，按现有的配对规则处理。`,
          ()=>write("/api/ignored-reviews/"+encodeURIComponent(value)+"/restore",body,{},()=>ui.notify("已恢复检查，下次预览或同步生效。")),"恢复检查");
      }else{
        body.code=review.code;
        ask("以后忽略这条反馈",`以后预览或同步「${targetName()}」时，会跳过${label}。即使修改内容，整条反馈也会继续跳过。原表记录和已有配对会保留，可在「已忽略」恢复检查。`,
          ()=>write("/api/reviews/"+encodeURIComponent(value)+"/ignore",body,{},()=>{candidates.delete(value);ui.notify("已移至「已忽略」，后续预览和同步会跳过此条。");}),"确认忽略");
      }
      return;
    }
    if(act.startsWith("resolve-")){
      const review=ui.state.reviews.find(r=>String(r.id)===value),action=act.slice(8);
      if(!review||!reviewActions(review).some(a=>a.value===action))return;
      const body={action};let message;
      if(action==="bind"){
        const id=candidates.get(value), match=review.candidates.find(c=>c.id===id);
        if(!match){ui.notify("请选择要配对的 B 表记录。");return}
        body.candidate_id=id;
        message=`将「${review.client_title}」的这条反馈配对到 B 行「${match.label||id}」。下次同步会将该 B 行的处理状态和回复写回对应的 A 行。`;
      }else if(action==="create"){
        message=`批准下次同步为「${review.client_title}」的这条反馈新增 B 行。请先核对总表中没有应当配对的现有记录。`;
      }
      const send=()=>write("/api/reviews/"+encodeURIComponent(value),body,{job:true,stay:true},()=>candidates.delete(value));
      if(message)ask(action==="bind"?"确认配对 B 行":"批准下次新增 B 行",message,send,action==="bind"?"确认配对":"批准另建");else send();
      return;
    }
    const docs=documents(), picks=validSelection(docs);
    if(!picks.length)return;
    if(act==="move"){ui.moveClients(picks.filter(d=>laneOf(d)==="linked").map(d=>d.client_id));return}
    const names=picks.slice(0,3).map(d=>d.title||d.docid).join("、")+(picks.length>3?` 等 ${picks.length} 张表`:`（${picks.length} 张）`);
    const selections=picks.map(d=>({docid:d.docid,expected_status:d.status}));
    if(act==="associate"&&picks.every(d=>["available","ignored"].includes(d.status))){
      ask("关联所选 A 表",`${names} 将关联到「${targetName()}」，下次执行同步时按该总表的配对处理。`,()=>submitBatch(selections),"确认关联");
    }else if(act==="ignore"||act==="restore"){
      const ignored=act==="ignore";
      if(ignored?picks.some(d=>["ignored","other"].includes(d.status)):picks.some(d=>d.status!=="ignored"))return;
      const send=()=>write("/api/discovery/preferences",{selections,ignored},{},()=>{selected.clear();ui.notify(ignored?"已标记为不接入，历史配对已保留。":"已恢复为待归类。");});
      if(ignored)ask("标记为不接入",`${names} 将移出同步范围。已关联 A 的历史配对会保留，之后可在「不接入」视图恢复。`,send,"标记不接入");
      else send();
    }
  }
  function eligibleElement(el){
    return root && (root.contains(el)||Boolean(el.closest("dialog[open]")));
  }
  document.addEventListener("click",ev=>{
    const b=ev.target.closest?.("[data-wp-act]");
    if(!b||b.disabled||!eligibleElement(b))return;
    command(b.dataset.wpAct,b.dataset.wpValue||"");
  });
  document.addEventListener("input",ev=>{
    if(root?.contains(ev.target)&&ev.target.hasAttribute("data-wp-draft"))draft=ev.target.value;
  });
  document.addEventListener("change",ev=>{
    const el=ev.target;if(!root?.contains(el))return;
    if(el.dataset.wpKind!=null){kindFilter=el.value;redraw();return;}
    if(el.dataset.wpClientFilter!=null){clientFilter=el.value;redraw();return;}
    if(el.dataset.wpSheet!=null){batchChoices.set(el.dataset.wpSheet,el.value);redraw();return;}
    if(el.dataset.wpCandidate!=null){candidates.set(el.dataset.wpCandidate,el.value);redraw();return;}
    if(!el.hasAttribute("data-wp-doc")&&!el.hasAttribute("data-wp-group"))return;
    const docs=documents();let picks;
    if(el.hasAttribute("data-wp-doc"))picks=[docs.get(el.dataset.wpDoc)].filter(Boolean);
    else{const group=visible(docs).filter(d=>laneOf(d)===el.dataset.wpGroup);picks=filter==="board"?group.slice(0,laneSize):group.slice(listPage*listSize,(listPage+1)*listSize);}
    const add=el.checked;
    if(picks.some(d=>d.status==="other"))return;
    if(add&&picks.filter(d=>!selected.has(d.docid)).length+selected.size>batchLimit)ui.notify(`每批最多选择 ${batchLimit} 张表。`);
    else for(const d of picks){if(add)selected.set(d.docid,d.status);else selected.delete(d.docid);}
    redraw();
  });
  document.addEventListener("toggle",ev=>{
    const el=ev.target;
    if(!root?.contains(el)||!el.hasAttribute?.("data-wp-job"))return;
    if(el.open)openJobs.add(el.dataset.wpJob);else openJobs.delete(el.dataset.wpJob);
  },true);
  document.addEventListener("submit",ev=>{
    const f=ev.target;if(!f.dataset.wpForm||!eligibleElement(f))return;
    ev.preventDefault();
    if(f.dataset.wpForm==="search"){draft=String(new FormData(f).get("query")||"").trim();remoteSearch();return;}
    if(f.dataset.wpForm==="paste"&&targetId===f.dataset.wpTarget){
      const values=new FormData(f),url=String(values.get("url")||"").trim(),sheet=String(values.get("sheet_name")||"").trim();
      if(!url)return;
      const body={url};if(sheet)body.sheet_name=sheet;
      ui.closeDialog();
      write("/api/clients",body,{job:true,stay:true});
    }
  });
  window.WorkbenchPages={mount, render:(section,ctx)=>mount(ctx.root,section,ctx), leave,onTargetChange:()=>resetScope()};
})();
