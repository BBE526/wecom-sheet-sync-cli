const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const moduleText = fs.readFileSync(path.join(__dirname, "../wecom_sheet_sync/ui/workbench-pages.js"), "utf8");
function fixture() {
  const events = {};
  const calls = [];
  const root = {innerHTML:"", contains:()=>true, querySelectorAll:()=>[]};
  const a = {id:1,docid:"customerA",target_id:"masterB",title:"客户甲",enabled:true};
  const state = {target:{id:"masterB",title:"总表甲"},targets:[{id:"masterB"},{id:"otherB",title:"总表乙"}],
    clients:[a],all_clients:[a,{...a,id:2,docid:"otherA",target_id:"otherB",title:"其他表"}],
    jobs:[], reviews:[], catalog:[], ignored_documents:[{docid:"ignoredA",title:"<img src=x>"}]};
  const stored = new Map();
  const env = vm.createContext({window:{}, document:{addEventListener:(name,fn)=>events[name]=fn},
    localStorage:{getItem:k=>stored.get(k), setItem:(k,v)=>stored.set(k,v)}});
  vm.runInContext(moduleText,env);
  const pages=env.window.WorkbenchPages;
  let panel="";
  const ctx={state,esc:s=>String(s).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;"),
    icon:()=>"",docLink:()=>"原表",displayTime:x=>x,notify:()=>{},dialog:(_,html)=>{panel=html;},closeDialog:()=>{panel="";},
    busy:()=>false,refresh:async()=>{},mutate:async(path,body)=>{calls.push({path,body});},request:async()=>({items:[]})};
  function click(act,value="") {
    const node={dataset:{wpAct:act,wpValue:value}};
    events.click({target:{closest:()=>node}});
  }
  function confirm() {
    const token=panel.match(/data-wp-act="confirm"[^>]*data-wp-value="(\d+)"/);
    assert.ok(token,"explicit confirmation expected");
    click("confirm",token[1]);
  }
  return {root,state,stored,calls,click,confirm,ctx,pages,events, get panel(){return panel;}, mount:page=>pages.mount(root,page,ctx)};
}

test("关联页保存每张总表的视图，忽略和其他总表分别分类",async()=>{
  const f=fixture();
  f.stored.set("wecom-association-view:masterB","ignored");
  f.mount("associations");
  assert.match(f.root.innerHTML,/&lt;img src=x&gt;/);
  assert.doesNotMatch(f.root.innerHTML,/<img src=x>|data-wp-doc="otherA"/);
  const input={dataset:{wpDoc:"ignoredA"},hasAttribute:k=>k==="data-wp-doc",checked:true};
  f.events.change({target:input});
  f.click("associate");f.confirm();
  assert.equal(f.calls[0].path,"/api/clients/batch");
  assert.equal(f.calls[0].body.target_id,"masterB");
  assert.equal(f.calls[0].body.selections[0].expected_status,"ignored");
  f.click("view","other");
  assert.equal(f.stored.get("wecom-association-view:masterB"),"other");
  assert.match(f.root.innerHTML,/其他表|总表乙/);
  assert.doesNotMatch(f.root.innerHTML,/data-wp-doc="otherA"/);
});

test("配对确认分别传入候选 B 行 ID 和 B 文档 ID",()=>{
  const f=fixture();
  f.state.reviews=[{id:23,client_id:1,source:"a-row",client_title:"客户甲",code:"historical_match",
    reason:"<script>alert(1)</script>",actions:[{value:"bind",label:"配对"}],candidates:[{id:"target-row",label:"反馈"}]}];
  f.mount("reviews");
  assert.match(f.root.innerHTML,/配对待确认/);
  assert.doesNotMatch(f.root.innerHTML,/<script>/);
  const input={dataset:{wpCandidate:"23"},value:"target-row"};
  f.events.change({target:input});f.click("resolve-bind","23");f.confirm();
  assert.equal(f.calls[0].path,"/api/reviews/23");
  assert.equal(f.calls[0].body.target_id,"masterB");
  assert.equal(f.calls[0].body.candidate_id,"target-row");
});

test("切换 B 使清空确认失效，运行中的任务不能单独清空",()=>{
  const f=fixture();
  f.state.jobs=[{id:3,kind:"sync",status:"done",results:[]}];
  f.mount("jobs");f.click("clear-jobs");
  f.state.target={id:"otherB",title:"乙总表"};
  f.pages.onTargetChange();f.mount("jobs");f.confirm();
  assert.equal(f.calls.length,0);
  f.state.jobs[0].status="running";f.mount("jobs");
  assert.match(f.root.innerHTML,/data-wp-act="clear-jobs"[^>]*disabled/);
});

test("单条忽略只操作有源行且允许忽略的问题，取消后不提交",()=>{
  const f=fixture();
  const review={id:31,client_id:1,client_title:"客户甲",source:"a-row",target:"b-row",code:"missing_a",actions:[{value:"ignore"}]};
  f.state.reviews=[review,{...review,id:32,source:""},{...review,id:33,actions:[]}];
  f.mount("reviews");
  assert.equal(f.root.innerHTML.match(/data-wp-act="ignore-review"/g).length,1);
  assert.match(f.root.innerHTML,/A 行 a-row · B 行 b-row/);
  f.click("ignore-review","32"); f.click("ignore-review","33");
  assert.equal(f.panel,"");
  f.click("ignore-review","31");
  assert.match(f.panel,/总表甲/);
  assert.match(f.panel,/即使修改内容/);
  assert.match(f.panel,/原表记录和已有配对/);
  assert.equal(f.calls.length,0);
  f.click("cancel");
  assert.equal(f.calls.length,0);
  f.click("ignore-review","31"); f.confirm();
  assert.equal(f.calls.length,1);
  assert.equal(f.calls[0].path,"/api/reviews/31/ignore");
  assert.deepEqual({...f.calls[0].body},{client_id:1,source:"a-row",code:"missing_a",target_id:"masterB"});
});

test("已忽略单独显示，恢复检查只作用于选中的 A 行和 B 总表",()=>{
  const f=fixture();
  const ignored={id:42,client_id:1,client_title:"客户甲",source:"a-row",code:"historical_match",reason:"曾有候选 B 行",preview:"<存档示例>"};
  f.state.ignored_reviews=[ignored];
  f.mount("reviews");
  assert.match(f.root.innerHTML,/已忽略 <span>1<\/span>/);
  assert.doesNotMatch(f.root.innerHTML,/&lt;存档示例&gt;|data-wp-act="restore-review"/);
  f.click("category","已忽略");
  assert.match(f.root.innerHTML,/&lt;存档示例&gt;/);
  assert.doesNotMatch(f.root.innerHTML,/data-wp-act="clear-reviews"|data-wp-act="ignore-review"/);
  f.click("restore-review","42");
  assert.match(f.panel,/下次预览或同步/);
  f.confirm();
  assert.equal(f.calls[0].path,"/api/ignored-reviews/42/restore");
  assert.deepEqual({...f.calls[0].body},{client_id:1,source:"a-row",target_id:"masterB"});
});

test("切换 B 后旧的忽略及恢复确认都不起作用",()=>{
  for(const act of ["ignore-review","restore-review"]){
    const f=fixture();
    const record={id:1,client_id:1,source:"a-row",client_title:"客户甲",code:"missing_b",actions:[{value:"ignore"}]};
    f.state.reviews=[record];f.state.ignored_reviews=[record];f.mount("reviews");
    if(act==="restore-review")f.click("category","已忽略");
    f.click(act,"1");
    f.state.target={id:"otherB",title:"总表乙"};f.mount("reviews");f.confirm();
    assert.equal(f.calls.length,0);
  }
});

test("运行记录分别统计已忽略反馈和模板预置行",()=>{
  const f=fixture();
  f.state.jobs=[{id:1,kind:"preview",status:"done",results:[{counts:{ignored:2,excluded:1},details:[{kind:"ignored",source_id:"a-row"}]}]}];
  f.mount("jobs");
  assert.match(f.root.innerHTML,/跳过已忽略反馈 <b>2<\/b>/);
  assert.match(f.root.innerHTML,/跳过预置行 <b>1<\/b>/);
});

test("字段冲突逐项对照 A、B 并只允许重新预览",()=>{
  const f=fixture();
  const conflicts=[{title:"主题",a:"需求",b:"<BUG>"},{title:"程度/优先级",a:["高"],b:null}];
  const review={id:42,client_id:1,source:"r1",target:"t1",code:"field_conflict",conflicts,
    actions:[{value:"recheck",label:"重新预览"},{value:"ignore"},{value:"create"},{value:"bind"}],
    candidates:[{id:"t2",label:"旧记录"}]};
  f.state.clients[0].url="https://doc.weixin.qq.com/smartsheet/customerA";
  f.state.target.url="https://doc.weixin.qq.com/smartsheet/masterB";
  f.ctx.docLink=(d,label)=>`<a href="${d.url}">${label}</a>`;
  f.state.reviews=[review];
  f.mount("reviews");f.click("category","字段修改冲突");
  const html=f.root.innerHTML;
  assert.match(html,/字段修改冲突 <span>1/);
  assert.match(html,/主题<\/th><td>需求<\/td><td>&lt;BUG&gt;/);
  assert.match(html,/程度\/优先级<\/th><td>高<\/td><td><span class="wp-empty-value">空/);
  assert.match(html,/customerA">打开 A 表/);assert.match(html,/masterB">打开 B 表/);
  assert.match(html,/另一侧对应单元格改成相同的值/);
  assert.doesNotMatch(html,/<BUG>|data-wp-candidate|data-wp-act="(?:ignore-review|resolve-bind|resolve-create)"/);
  for(const denied of ["ignore-review","resolve-create","resolve-bind"]) f.click(denied,"42");
  assert.equal(f.panel,"");assert.equal(f.calls.length,0);
  f.click("resolve-recheck","42");
  assert.equal(f.calls.length,1);assert.equal(f.calls[0].path,"/api/reviews/42");
  assert.equal(f.calls[0].body.action,"recheck");
  f.state.jobs=[{id:3,status:"done",kind:"preview",results:[{counts:{review:1},details:[{kind:"review",source_id:"r1",code:"field_conflict",conflicts}]}]}];
  f.mount("jobs");assert.match(f.root.innerHTML,/主题<\/th><td>需求<\/td><td>&lt;BUG&gt;/);
});
