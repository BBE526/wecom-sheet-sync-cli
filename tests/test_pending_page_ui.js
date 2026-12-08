const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname,"../wecom_sheet_sync/ui/pending-page.js"),"utf8");
const tick = () => new Promise(done=>setImmediate(done));
const escapeHtml = value => String(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;");
const client = (id, target, title) => ({id,target_id:target,title,enabled:id!==2,docid:"doc"+id,sheet_id:"sheet",url:"link"+id});
function fixture() {
  const listeners = new Map(), parts = new Map(), calls = [];
  const root = {innerHTML:"", addEventListener:(type,fn)=>listeners.set(type,fn), querySelector(key) {
    if (!parts.has(key)) parts.set(key,{innerHTML:"",textContent:"",hidden:true,focus(){},setAttribute(){}});
    return parts.get(key);
  }};
  let now=Date.now();
  const env = vm.createContext({window:{},document:{addEventListener(){}},AbortController,Date:{now:()=>now}});
  vm.runInContext(script,env);
  const page = env.window.PendingPage;
  const ctx = {targetId:"b",state:{clients:[],ignored_reviews:[]},esc:escapeHtml,icon:()=>"",
    docLink:(c,label)=>`<a href="${escapeHtml(c.url)}">${label}</a>`,displayTime:t=>t,
    request(endpoint,body) {return new Promise((resolve,reject)=>calls.push({endpoint,cid:body.client_id,target:ctx.targetId,resolve,reject}));}};
  const mount = () => page.mount(root,ctx);
  function click(name, data={}) {
    const button={disabled:false,dataset:{pfAct:name,...data}};
    listeners.get("click")({target:{closest:()=>button}});
  }
  const change = (dataset,value,checked) => listeners.get("change")({target:{dataset,value,checked}});
  const part = key => root.querySelector("[data-pf-part='"+key+"']");
  function success(index, buckets) {
    const {resolve,cid,target}=calls[index];resolve({client_id:cid,target_id:target,buckets,checked_at:"2026-12-08T12:00:00+08:00"});
  }
  return {root,calls,page,ctx,mount,click,change,part,success,advance:ms=>{now+=ms;}};
}
const bucket = (date,unhandled,blank) => ({date,unhandled,blank});

test("已关联的全部 A 含暂停表，逐表读取并区分未处理、空状态和读取失败",async()=>{
  const f=fixture();
  f.ctx.state.clients=[client(1,"b","甲"),client(2,"b","<乙>"),client(3,"other","不属本总表")];
  f.mount();f.mount();
  assert.equal(f.calls.length,1);
  assert.equal(f.calls[0].endpoint,"/api/pending/table");
  assert.match(f.part("options").innerHTML,/&lt;乙&gt;.*已暂停/s);
  assert.doesNotMatch(f.part("options").innerHTML,/不属本总表/);
  f.success(0,[bucket(null,1,0),bucket("2026-12-07",1,1)]);
  await tick();
  assert.deepEqual(f.calls.map(c=>c.cid),[1,2]);
  assert.match(f.part("stats").innerHTML,/已读取反馈小计<\/span><strong>3/);
  assert.match(f.part("result").innerHTML,/href="link1"/);
  f.calls[1].reject(new Error("<权限>"));await tick();
  assert.match(f.part("progress").textContent,/已读取 1 \/ 2 张.*1 张读取失败/);
  assert.match(f.part("failures").innerHTML,/&lt;权限&gt;/);
  assert.match(f.part("failures").innerHTML,/href="link2"/);
  f.click("retry",{client:"2"});f.success(2,[bucket("2026-12-08",0,2)]);await tick();
  assert.match(f.part("stats").innerHTML,/未处理反馈合计<\/span><strong>5/);
  assert.match(f.part("stats").innerHTML,/状态空白<\/span><strong>3/);
  assert.doesNotMatch(f.part("failures").innerHTML,/权限/);
});

test("日期边界、清除日期、显示零条表和多选在已读结果上立即汇总",async()=>{
  const f=fixture();
  f.ctx.state.clients=[client(1,"b","甲"),client(2,"b","乙")];f.mount();
  f.success(0,[bucket(null,2,1),bucket("2026-12-01",4,1),bucket("2026-12-08",1,2)]);
  await tick();f.success(1,[]);await tick();
  f.change({pfField:"from"},"2026-12-08");f.change({pfField:"to"},"2026-12-08");
  assert.match(f.part("stats").innerHTML,/未处理反馈合计<\/span><strong>3/);
  assert.match(f.part("progress").textContent,/3 条未填日期/);
  assert.doesNotMatch(f.part("result").innerHTML,/href="link2"/);
  f.change({pfField:"zeros"},null,true);assert.match(f.part("result").innerHTML,/href="link2"/);
  f.change({pfField:"to"},"2026-12-07");assert.equal(f.part("validation").hidden,false);
  assert.doesNotMatch(f.part("result").innerHTML,/<table/);
  f.click("clear-date");assert.match(f.part("stats").innerHTML,/未处理反馈合计<\/span><strong>11/);
  f.change({pfClient:"1"},null,false);assert.match(f.part("stats").innerHTML,/未处理反馈合计<\/span><strong>0/);
  f.click("none");assert.match(f.part("result").innerHTML,/请选择/);
  f.click("all");assert.match(f.part("stats").innerHTML,/未处理反馈合计<\/span><strong>11/);
  assert.equal(f.calls.length,2);
});

test("快照按 B、客户、关联身份及最近同步和忽略决定隔离，刷新可重读",async()=>{
  const f=fixture();
  const c=client(1,"b","甲");
  f.ctx.state.clients=[c];f.mount();f.success(0,[bucket(null,2,0)]);await tick();
  f.page.leave();f.mount();assert.equal(f.calls.length,1);
  assert.match(f.part("stats").innerHTML,/合计<\/span><strong>2/);
  f.ctx.state.ignored_reviews=[{client_id:1,source:"r"}];f.mount();assert.equal(f.calls.length,2);
  c.last_run="2026-12-08";f.mount();
  f.success(1,[bucket(null,99,0)]);await tick();assert.equal(f.calls.length,3);
  assert.doesNotMatch(f.part("stats").innerHTML,/>99</);
  f.success(2,[bucket(null,1,0)]);await tick();
  f.click("refresh");
  f.page.onTargetChange(); f.ctx.targetId="other";f.ctx.state.clients=[client(1,"other","乙")];
  f.mount();assert.equal(f.calls.length,5);
  f.success(3,[bucket(null,99,0)]);await tick();assert.doesNotMatch(f.part("stats").innerHTML,/>99</);
  f.success(4,[bucket(null,7,0)]);await tick();assert.match(f.part("stats").innerHTML,/合计<\/span><strong>7/);
  f.ctx.state.clients=[];f.mount();assert.match(f.part("result").innerHTML,/还没有关联/);
});

test("重新打开超过五分钟的快照会重读，未选择的表不会继续请求",async()=>{
  const f=fixture();
  f.ctx.state.clients=[client(1,"b","甲"),client(2,"b","乙")];f.mount();
  f.click("none");f.success(0,[bucket(null,3,0)]);await tick();
  assert.equal(f.calls.length,1);
  f.change({pfClient:"1"},null,true);
  assert.match(f.part("stats").innerHTML,/合计<\/span><strong>3/);
  f.page.leave();f.advance(301000);f.mount();
  assert.deepEqual(f.calls.map(c=>c.cid),[1,1]);
  f.calls[1].resolve({client_id:2,target_id:"b",buckets:[]});await tick();
  assert.match(f.part("failures").innerHTML,/统计结果与当前表不符/);
  assert.doesNotMatch(f.part("stats").innerHTML,/>3</);
});
