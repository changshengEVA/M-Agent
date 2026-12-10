"use strict";

// The browser renders recorded events. It never guesses missed samples or commits.
const $ = id => document.getElementById(id);
const M = window.MonitorModel;
const arr = value => Array.isArray(value) ? value : [];
let latest = null, displayed = null, projected = null;
let connected = false, paused = false, mutationPending = false;
let threshold = 10, selectedFrame = null, selectedSegment = null, selectedPart = "middle", frameTab = "diff";
let instance = null, pendingRestart = false;
const fingerprints = new Map();

function el(tag, text, cls) { const n = document.createElement(tag); if(text !== undefined && text !== null)n.textContent=String(text);if(cls)n.className=cls;return n; }
function put(id,value) { $(id).textContent = value === null || value === undefined ? "—" : String(value); }
function notice(id,message) { $(id).hidden=!message;put(id,message); }
function empty(title,text) { const n=el("div",null,"empty-state");n.append(el("strong",title));if(text)n.append(el("p",text));return n; }
function percent(value) { return typeof value==="number"&&Number.isFinite(value) ? value.toFixed(1).replace(/\.0$/,"")+"%" : "未记录"; }
function json(value) { return JSON.stringify(value,null,2); }
function short(value,n=100) { const text=String(value || "");return text.length>n?text.slice(0,n)+"…":text; }
function bytes(value) { return Number.isFinite(Number(value)) ? (Number(value)/1048576).toFixed(1)+" MiB" : "—"; }
function statusBadge(status) { return el("span",M.label(status),"status-badge "+(status||"unknown")); }
function raw(value,label="原始记录") { const d=el("details",null,"raw-details");d.append(el("summary",label),el("pre",json(value),"content-json"));return d; }
function humanText(value) {
  if(typeof value==="string")return value;
  if(!value || typeof value!=="object")return "";
  return value.payload?.input?.text || value.input?.text || value.text || value.summary || value.understanding || value.reason || humanText(value.content) || "";
}
function contentValue(value,missing="无") {
  const box=el("div",null,"content-value");
  if(value===null||value===undefined){box.append(el("span",missing,"muted"));return box;}
  const text=humanText(value);if(text)box.append(el("p",text,"human-text"));
  if(typeof value==="object")box.append(raw(value,text?"展开完整字段":"查看具体字段"));else if(!text)box.append(el("pre",json(value),"content-json"));
  return box;
}
function fact(label,value) { const n=el("span",null,"fact");n.append(el("span",label),el("strong",value));return n; }
function replace(id, key, builder) {
  const hash=json(key);if(fingerprints.get(id)===hash)return;
  fingerprints.set(id,hash);
  const container=$(id),active=document.activeElement,focusKey=container.contains(active)?active.dataset.focusKey:null;
  const x=container.scrollLeft,nearEnd=container.scrollWidth-container.clientWidth-x<50;
  container.replaceChildren(...builder());
  if(focusKey)Array.from(container.querySelectorAll("[data-focus-key]")).find(item=>item.dataset.focusKey===focusKey)?.focus({preventScroll:true});
  container.scrollLeft=nearEnd?container.scrollWidth:x;
}
function showHover(target,children,event) {
  const box=$("hover-card");box.replaceChildren(...children);box.hidden=false;
  moveHover(target,event);
}
function moveHover(target,event) {
  const box=$("hover-card");if(box.hidden)return;
  const rect=target.getBoundingClientRect(),x=event?.clientX??rect.left+rect.width/2,y=event?.clientY??rect.bottom;
  const width=box.offsetWidth,height=box.offsetHeight;
  box.style.left=Math.max(8,Math.min(window.innerWidth-width-8,x+14))+"px";
  box.style.top=Math.max(8,Math.min(window.innerHeight-height-8,y+14))+"px";
}
function hover(target,build) {
  target.addEventListener("pointerenter",event=>showHover(target,build(),event));
  target.addEventListener("pointermove",event=>moveHover(target,event));
  target.addEventListener("pointerleave",()=>$("hover-card").hidden=true);
  target.addEventListener("focus",()=>showHover(target,build()));
  target.addEventListener("blur",()=>$("hover-card").hidden=true);
}
function findFrame(id) { return projected?M.lookupFrame(projected,id):null; }
function findSegment(id) { return projected?M.findSegment(projected,id):null; }
function associated(frameId,segment) { return arr(segment.frame_ids).includes(frameId); }
function frameButton(id,label) {
  const b=el("button",label||id,"frame-link");b.type="button";b.dataset.focusKey="link:"+id;
  const f=findFrame(id);b.disabled=!f;b.setAttribute("aria-label",f?"查看 PSS "+id:"帧 "+id+" 未保留");
  if(f)b.addEventListener("click",()=>selectFrame(id,true));return b;
}

function updateControls() {
  const snapshot=latest?.monitor_snapshot,ready=connected&&latest?.status?.phase==="running"&&!snapshot&&!paused;
  $("replace-button").disabled=!ready||mutationPending||Boolean(latest?.status?.run_id);
  $("interrupt-button").disabled=!ready||mutationPending||!latest?.status?.run_id;
  $("pause-button").disabled=!displayed||Boolean(snapshot);
  $("pause-button").setAttribute("aria-pressed",String(paused));
  $("pause-button").textContent=snapshot?"静态记录":paused?"▶ 继续画面":"Ⅱ 暂停画面";
}
function connectionState() {
  $("connection").className="connection "+(!connected?"offline":latest?.monitor_snapshot?"snapshot":"online");
  put("connection-label",!connected?"连接中断":latest?.monitor_snapshot?"记录预览":paused?"画面已暂停":"实时连接");updateControls();
}
function renderHeader() {
  const snapshot=displayed.monitor_snapshot,status=displayed.status||{};
  for(const link of document.querySelectorAll('a[target="m-agent-chat"]'))link.href=snapshot?(snapshot.live_url||"http://127.0.0.1:8765/"):"/";
  put("runtime-label",snapshot?snapshot.label:status.run_id?"责任主体运行中":"主体空闲 · 持续采样");
  put("recording-label",projected.available?"采样 "+projected.sampled_count+" 次 · "+projected.unchanged_count+" 次内容未变化":"此服务尚未提供变化与推进记录");
  put("sync-label",paused?"画面暂停，运行继续":snapshot?"离散事件记录":"当前帧 "+(projected.latest_frame_id||"—"));
  notice("compatibility-note",projected.available?"":"当前服务缺少逐次采样与事务提交记录。启动更新后的服务后，将从首帧开始记录；不会从旧快照补造历史。");
  const r=projected.retention||{};
  put("retention-note","保留 "+(r.retained_frames??projected.frames.length)+" / "+(r.max_frames??128)+" 个帧事件 · "+projected.steps.length+" / "+(r.max_advances??256)+" 次推进"+(r.retained_bytes!==undefined?" · 历史数据 "+bytes(r.retained_bytes)+" / "+bytes(r.max_bytes):""));
  put("source-note",snapshot?(snapshot.source||"本地运行记录"):"M-Agent / 以事件与推进步记录");
}
function renderFrames() {
  const values=projected.frames.filter(f=>!f.baseline),baseline=projected.frames.find(f=>f.baseline);
  $("baseline-button").hidden=!baseline;$("baseline-button").disabled=!baseline;
  put("frame-count",values.length+" 个变化帧");
  put("sampling-note","未变化采样不占节点 · 相邻节点间距固定");
  replace("frame-axis",[values.map(f=>[f.id,f.frame_id,f.score,f.exceeded,f.advances]),selectedFrame,selectedSegment],()=>{
    if(!values.length)return [empty(projected.available?"尚无变化帧":"等待事件记录",projected.available?"后续采样相较紧邻的上一次发生内容变化时，才会增加节点。":"请连接已启用记录的运行时。")];
    const track=el("div",null,"frame-track");
    for(const f of values){
      const related=arr(findSegment(selectedSegment)?.frame_ids).includes(f.frame_id);
      const b=el("button",null,"frame-node"+(f.exceeded?" exceeded":"")+(selectedFrame===f.frame_id?" selected":"")+(related?" related":""));b.type="button";b.dataset.frameId=f.frame_id;b.dataset.focusKey="frame:"+f.frame_id;
      b.setAttribute("aria-pressed",String(selectedFrame===f.frame_id));b.setAttribute("aria-label",f.frame_id+"，变化 "+percent(f.score)+"，"+(f.exceeded?"超过阈值":"未超过阈值"));
      b.append(el("span","#"+f.ordinal,"frame-order"),el("span",null,"frame-shape"),el("strong",f.frame_id,"frame-id"),el("span",percent(f.score),"frame-score"));
      b.addEventListener("click",()=>selectFrame(f.frame_id));
      hover(b,()=>[el("strong",f.frame_id),el("p",(f.exceeded?"超过阈值":"未超过阈值")+" · "+percent(f.score)),el("p",arr(f.diff).length+" 项变化 · "+arr(f.advances).length+" 个关联推进"),el("small","点击查看具体帧内容")]);
      track.append(b);
    }
    return [track];
  });
  renderFrameDetail();
}
function renderFrameDetail() {
  const frame=findFrame(selectedFrame);$("frame-detail").hidden=!selectedFrame;
  if(!selectedFrame)return;
  if(!frame){put("frame-detail-title","此帧已离开保留窗口");$("frame-facts").replaceChildren();$("frame-links").replaceChildren();$("frame-diff").replaceChildren(empty("关联帧未保留","请查看当前事件窗口。"));$("frame-full").replaceChildren();$("frame-diff").hidden=false;$("frame-full").hidden=true;$("frame-tab-diff").setAttribute("aria-selected","true");$("frame-tab-full").setAttribute("aria-selected","false");return;}
  put("frame-detail-kicker",frame.baseline?"BASELINE FRAME":"SELECTED FRAME");
  put("frame-detail-title",frame.frame_id+(frame.comparison_unavailable?" · 比较记录未保留":frame.baseline?" · 初始基准":frame.score===null?" · 关联保留帧":" · "+(frame.exceeded?"超过阈值":"未超过阈值")));
  $("frame-facts").replaceChildren(fact("对比采样",frame.previous_frame_id||frame.source?.previous_frame_id||"初始基准"),fact("变化",frame.baseline?"不判定":percent(frame.score)),fact("阈值",percent(threshold)),fact("变化项",arr(frame.diff).length));
  const links=arr(frame.advances);
  replace("frame-links",[selectedFrame,links],()=>links.length?[el("span","关联事务推进","muted"),...links.map(segment=>{const b=el("button","S"+segment.step+" · "+(segment.kind==="created"?"创建":"推进")+" "+(segment.title||segment.affair_id),"frame-link");b.type="button";b.addEventListener("click",()=>selectAdvance(segment.id,"middle",true));return b;})]:[el("p","此帧没有已记录的事务创建或推进关联。","muted")]);
  replace("frame-diff",[selectedFrame,frame.diff],()=>{
    if(frame.baseline)return [empty("初始基准帧","没有上一采样可供比较，可在完整帧中查看内容。")];
    if(!arr(frame.diff).length)return [empty("未保留逐项差异","完整帧仍可在右侧标签查看。")];
    return arr(frame.diff).map(change=>{
      const kind=change.kind||change.type||"modified",row=el("article",null,"diff-item"),heading=el("div",null,"diff-heading");
      heading.append(el("span",{added:"新增",modified:"修改",removed:"移除"}[kind]||kind,"diff-kind "+kind),el("strong",String(change.category||"内容")),el("code",short(change.key,130)));
      const values=el("div",null,"diff-values"),before=el("div",null,"diff-before"),after=el("div",null,"diff-after");
      before.append(el("span","上一次采样","value-label"),contentValue(change.before,change.before_unavailable?"上次内容已超出保留容量。":"无"));after.append(el("span","本次采样","value-label"),contentValue(change.after));values.append(before,after);row.append(heading,values);return row;
    });
  });
  replace("frame-full",[selectedFrame,frame.frame],()=>{
    const content=frame.frame;
    if(!content)return [empty("该帧正文未保留","历史清理不会用当前帧替代。")];
    const nodes=[];
    for(const [key,name] of [["perception_items","感知内容"],["state_items","状态内容"],["memory_items","记忆内容"],["sources","来源状态"],["flow_observations","信息流转"]]){
      const items=arr(content[key]),block=el("section",null,"content-block");block.append(el("h4",name+" · "+items.length));
      if(!items.length)block.append(el("p","本帧为空","muted"));
      for(const item of items){const entry=el("article",null,"content-item");entry.append(el("strong",item.subsystem_id||item.flow_id||item.object_id||name),contentValue(item));block.append(entry);}nodes.push(block);
    }
    nodes.push(raw(content,"完整 PSS JSON"));return nodes;
  });
  for(const tab of ["diff","full"]){$("frame-tab-"+tab).setAttribute("aria-selected",String(frameTab===tab));$("frame-"+tab).hidden=frameTab!==tab;}
}
function selectFrame(id,scroll=false) {
  selectedFrame=id;$("hover-card").hidden=true;renderFrames();renderGantt();
  $("clear-link").hidden=!id;
  if(scroll)$("pss-section").scrollIntoView({block:"start",behavior:"instant"});
}
function segmentHover(segment,part) {
  const nodes=[el("strong","S"+segment.step+" · "+(segment.title||segment.affair_id))];
  if(part==="middle"){
    nodes.push(el("p",(segment.kind==="created"?"创建事务":"推进事务")+" · "+(arr(segment.frame_ids).join("、")||"未记录明确的关联帧")),el("p",short(segment.summary||"已提交工作空间更新",160)),el("small","点击展开依据与本次动作"));
  }else{
    const after=segment.after||{};nodes.push(el("p",M.label(after.status)+" · v"+(after.version??"—")),el("p",short(after.understanding||after.goal,170)));
    if(arr(after.concerns).length)nodes.push(el("p","待解决："+short(after.concerns.join("；"),120)));nodes.push(el("small","点击查看此次推进后的完整状态"));
  }return nodes;
}
function renderGantt() {
  const steps=projected.steps,affairs=projected.affairs;
  put("step-count",steps.length+" 次推进 · "+affairs.length+" 个事务");
  $("clear-link").hidden=!selectedFrame;
  put("step-window",steps.length?"已保留 S"+steps[0].step+"—S"+steps[steps.length-1].step+" · 一次成功的事务提交占一格":"一次成功的事务提交占一格；同一次提交可推进多个事务。");
  replace("gantt",[steps,affairs,selectedFrame,selectedSegment,selectedPart],()=>{
    if(!steps.length)return [empty("尚无事务推进记录",affairs.length?"已有事务保留在工作空间，推进图从新记录开始。":"责任主体创建或推进事务后，会按推进序号绘制线段。")];
    const table=el("div",null,"gantt-table");table.style.setProperty("--step-count",String(steps.length));
    const header=el("div",null,"gantt-row gantt-header");header.append(el("div","事务 / 推进步","gantt-label"));
    for(const step of steps)header.append(el("div","S"+step.step,"gantt-step-label"));header.append(el("div","最新状态","gantt-status"));table.append(header);
    for(const affair of affairs){
      const row=el("div",null,"gantt-row"),label=el("div",null,"gantt-label");label.append(el("strong",affair.title),el("small",affair.id));row.append(label);
      for(const step of steps){
        const segment=arr(affair.segments).find(item=>item.step===step.step),cell=el("div",null,"gantt-cell");cell.dataset.step=String(step.step);cell.dataset.affairId=affair.id;
        if(segment){
          const linked=selectedFrame&&associated(selectedFrame,segment);cell.classList.toggle("linked",Boolean(linked));cell.classList.toggle("dimmed",Boolean(selectedFrame&&!linked));cell.classList.toggle("selected",selectedSegment===segment.id);
          cell.append(el("span",null,"advance-segment"+(segment.kind==="created"?" segment-created":"")));
          const mid=el("button",null,"segment-hit");if(segment.kind==="created")mid.append(el("span","创建"));mid.type="button";mid.dataset.segmentId=segment.id;mid.dataset.part="middle";mid.dataset.focusKey="middle:"+segment.id;mid.setAttribute("aria-label","S"+segment.step+" "+affair.title+"，查看依据帧和推进内容");
          mid.addEventListener("click",()=>selectAdvance(segment.id,"middle"));hover(mid,()=>segmentHover(segment,"middle"));
          const endpoint=el("button",null,"endpoint");endpoint.type="button";endpoint.dataset.segmentId=segment.id;endpoint.dataset.part="right";endpoint.dataset.focusKey="right:"+segment.id;endpoint.setAttribute("aria-label","S"+segment.step+" "+affair.title+"，查看推进后的状态");
          endpoint.addEventListener("click",()=>selectAdvance(segment.id,"right"));hover(endpoint,()=>segmentHover(segment,"right"));cell.append(mid,endpoint);
        }
        row.append(cell);
      }
      const current=el("div",null,"gantt-status"),after=affair.after||{};current.append(statusBadge(after.status||affair.status),el("span","v"+(after.version??"—")),el("small",short(arr(after.concerns).join("；")||after.completion_basis||after.goal,50)));row.append(current);table.append(row);
    }return [table];
  });
  renderAdvanceDetail();
}
function stateCard(title,state,missing="该次状态未保留。") {
  const box=el("section",null,"state-card");box.append(el("h4",title));
  if(!state){box.append(el("p",missing,"muted"));return box;}
  box.append(statusBadge(state.status),el("span","v"+(state.version??"—"),"state-version"));
  for(const [name,value] of [["目标",state.goal],["理解",state.understanding],["待解决",arr(state.concerns).join("；")],["达成依据",state.completion_basis]])if(value){const field=el("div",null,"state-field");field.append(el("span",name),el("p",value));box.append(field);}return box;
}
function renderAdvanceDetail() {
  $("advance-detail").hidden=!selectedSegment;if(!selectedSegment)return;
  const segment=findSegment(selectedSegment);
  if(!segment){put("advance-title","该推进已离开保留窗口");$("advance-content").replaceChildren(empty("记录已清理","请查看当前保留的推进。"));return;}
  put("advance-kicker",selectedPart==="right"?"STATE AFTER ADVANCE":"BASIS & ADVANCE");
  put("advance-title","S"+segment.step+" · "+(segment.title||segment.affair_id)+" · "+(selectedPart==="right"?"推进后的状态":segment.kind==="created"?"创建事务":"推进事务"));
  replace("advance-content",[segment,selectedPart],()=>{
    const intro=el("div",null,"advance-summary");intro.append(el("p",segment.summary||"已提交事务与工作空间更新。","human-text"),el("p","主体运行 "+segment.run_id,"muted"));
    const refs=el("div",null,"advance-frames");
    for(const [ids,label] of [[segment.basis_frame_ids,"依据帧"],[segment.trigger_frame_ids,"运行触发信息所在帧"]])if(arr(ids).length){const group=el("div",null,"frame-links");group.append(el("span",label,"muted"),...arr(ids).map(id=>frameButton(id)));refs.append(group);}
    if(!arr(segment.basis_frame_ids).length&&!arr(segment.trigger_frame_ids).length){const group=el("div",null,"frame-links");group.append(el("span",arr(segment.frame_ids).length?"关联帧":"没有明确帧关联记录","muted"),...arr(segment.frame_ids).map(id=>frameButton(id)));refs.append(group);}
    if(segment.read_frame_id){const group=el("div",null,"frame-links");group.append(el("span","本次读取帧","muted"),frameButton(segment.read_frame_id));refs.append(group);}
    if(segment.frame_link_semantics==="first_read_in_run_containing_evidence")refs.append(el("small","帧关联标记本次运行首次读到相应依据的位置。","muted"));
    const states=el("div",null,"state-diff");states.append(stateCard("推进前",segment.before,segment.raw?.before_unavailable?"推进前状态已超出保留容量。":segment.kind==="created"?"此时尚未创建该事务。":"推进前状态未保留。"),stateCard("本次推进后",segment.after));
    const evidence=el("p",arr(segment.evidence_ids).length?"依据记录："+arr(segment.evidence_ids).join(" · "):"本次提交没有单独登记依据引用。","evidence-ids");
    return selectedPart==="right"?[states,intro,refs,evidence,raw(segment.raw||segment,"推进原始记录")]:[intro,refs,states,evidence,raw(segment.raw||segment,"推进原始记录")];
  });
}
function selectAdvance(id,part,scroll=false) {
  selectedSegment=id;selectedPart=part;$("hover-card").hidden=true;renderGantt();renderFrames();
  const segment=findSegment(id),ids=arr(segment?.frame_ids);
  for(const button of document.querySelectorAll("[data-frame-id]"))button.classList.toggle("related",ids.includes(button.dataset.frameId));
  if(scroll)$("affair-section").scrollIntoView({block:"start",behavior:"instant"});
}
function renderState(value) {
  if(pendingRestart&&value===latest&&!paused){selectedFrame=null;selectedSegment=null;fingerprints.clear();pendingRestart=false;}
  displayed=value;projected=M.project(value,threshold);
  renderHeader();renderFrames();renderGantt();updateControls();
}
async function request(path,body) {
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),15000);
  try{const response=await fetch(path,{cache:"no-store",credentials:"same-origin",signal:controller.signal,...(body===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:json(body)})});
    if(!response.ok){let value={};try{value=await response.json();}catch{}throw new Error(value.message||"请求失败（"+response.status+"）");}return await response.json();
  }catch(error){if(error.name==="AbortError")throw new Error(body===undefined?"状态读取超时":"请求超时，请核对操作是否已接纳");throw error;}finally{clearTimeout(timer);}
}
async function poll() {
  try{
    const value=await request("/api/state");if(value.mode!=="real"&&!(value.mode==="demo"&&value.monitor_snapshot))throw new Error("后端未提供可识别的运行记录");
    const restarted=instance&&value.runtime_instance_id&&instance!==value.runtime_instance_id;
    if(restarted){pendingRestart=true;notice("action-feedback",paused?"运行时已更换，继续画面后切换新记录。":"运行时已更换，开始展示新进程记录。");}
    instance=value.runtime_instance_id||instance;latest=value;connected=true;if(!paused)renderState(value);notice("connection-error","");
  }catch(error){connected=false;notice("connection-error","无法同步："+error.message+(displayed?"。保留最后一次观测。":"。请确认本地服务已启动。"));}
  finally{connectionState();setTimeout(poll,latest?.monitor_snapshot?10000:document.hidden?3000:1000);}
}
async function mutate(path,message) { if(mutationPending||!connected||paused||latest?.monitor_snapshot)return;mutationPending=true;updateControls();try{await request(path,{});notice("action-feedback",message);}catch(error){notice("action-feedback",error.message);}finally{mutationPending=false;updateControls();} }

$("threshold").addEventListener("change",()=>{const value=Number($("threshold").value);if($("threshold").value.trim()===""||!Number.isFinite(value)||value<0||value>100){$("threshold").value=threshold;return;}threshold=value;if(displayed)renderState(displayed);});
$("pause-button").addEventListener("click",()=>{paused=!paused;if(!paused&&latest)renderState(latest);connectionState();});
$("baseline-button").addEventListener("click",()=>{const f=projected?.frames.find(v=>v.baseline);if(f)selectFrame(f.frame_id);});
$("close-frame").addEventListener("click",()=>{selectedFrame=null;$("frame-detail").hidden=true;if(projected){renderFrames();renderGantt();}});
$("clear-link").addEventListener("click",()=>{selectedFrame=null;if(projected){renderFrames();renderGantt();}});
$("close-advance").addEventListener("click",()=>{selectedSegment=null;$("advance-detail").hidden=true;if(projected){renderGantt();renderFrames();}});
$("frames-latest").addEventListener("click",()=>$("frame-axis").scrollLeft=$("frame-axis").scrollWidth);
$("steps-latest").addEventListener("click",()=>$("gantt").scrollLeft=$("gantt").scrollWidth);
for(const tab of ["diff","full"])$("frame-tab-"+tab).addEventListener("click",()=>{frameTab=tab;if(projected)renderFrameDetail();});
$("replace-button").addEventListener("click",()=>void mutate("/api/reasoner/replace","已更换推理器。"));
$("interrupt-button").addEventListener("click",()=>void mutate("/api/interrupt","中断请求已提交，请核对实际退出状态。"));
document.addEventListener("keydown",event=>{if(event.key==="Escape")$("hover-card").hidden=true;});
window.addEventListener("resize",()=>$("hover-card").hidden=true);
updateControls();void poll();
