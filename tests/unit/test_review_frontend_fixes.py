"""审查缺陷回归：执行真实前端函数而非复写实现。"""

from pathlib import Path
import subprocess


SCRIPTS = Path(__file__).resolve().parents[2] / "src/engine_agent/web/static/js/app"


def _run_node(node, script):
    result = subprocess.run(
        [node, "-e", script, str(SCRIPTS)], capture_output=True,
        text=True, encoding="utf-8", timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "verified" in result.stdout.splitlines()


def test_full_access_late_failure_cannot_change_new_session_or_newer_choice(node_executable):
    _run_node(node_executable, r"""
const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert/strict');
const read=name=>fs.readFileSync(path.join(process.argv[1],name),'utf8');
const core=read('core.js'),progress=read('progress.js');
const saved=new Map([['engine_agent_full_access_mode_old','true']]);
const pending=[],posts=[],alerts=[];
const context=vm.createContext({
  sessionId:'old',isConfigured:true,isProcessing:false,activeProgressTurnId:null,
  activeComponentId:'performance',planningMode:'fast',console,
  sessionStorage:{getItem:key=>saved.get(key),setItem:(key,value)=>saved.set(key,value)},
  document:{getElementById:()=>null},alert:message=>alerts.push(message),
  userInput:{value:'design'},sendButton:{},statusIndicator:{},statusText:{},
  flushTaskResultReveals(){},finalizeAgentUpdateGroup(){},addMessage(){},
  closeProgressStream(){},connectProgressStream(){},createProgressTurnId:()=> 'turn',
  fetch:(url,options)=>{
    posts.push({url,body:JSON.parse(options.body)});
    if(url==='/api/conversation')return Promise.resolve({ok:false,status:503,json:async()=>({error:'mock response'})});
    return new Promise((resolve,reject)=>pending.push({resolve,reject}));
  }
});
vm.runInContext(core.slice(core.indexOf('function fullAccessModeStorageKey('),core.indexOf('async function toggleFullAccessMode(')),context);
vm.runInContext(progress.slice(progress.indexOf('async function sendMessage('),progress.indexOf('// 在 sendMessage 定义后绑定发送事件')),context);
(async()=>{
  const old=context.setFullAccessMode(false);
  assert.equal(posts[0].body.session_id,'old');
  context.sessionId='new';
  await context.setFullAccessMode(false,{persist:false});
  pending.shift().reject(Error('old failure'));await old;
  assert.equal(vm.runInContext('fullAccessMode',context),false);
  assert.equal(saved.get('engine_agent_full_access_mode_new'),'false');
  assert.equal(alerts.length,0);
  await context.sendMessage();
  assert.equal(posts.at(-1).url,'/api/conversation');
  assert.equal(posts.at(-1).body.session_id,'new');
  assert.equal(Object.hasOwn(posts.at(-1).body,'full_access_mode'),false);
  const earlier=context.setFullAccessMode(true);
  await context.setFullAccessMode(true,{persist:false});
  pending.shift().reject(Error('superseded failure'));await earlier;
  assert.equal(vm.runInContext('fullAccessMode',context),true);
  assert.equal(alerts.length,0);
  const current=context.setFullAccessMode(false);
  pending.shift().reject(Error('current failure'));await current;
  assert.equal(vm.runInContext('fullAccessMode',context),true);
  assert.equal(saved.get('engine_agent_full_access_mode_new'),'true');
  assert.equal(alerts.length,1);
  console.log('verified');
})().catch(error=>{console.error(error);process.exitCode=1});
""")


def test_full_access_save_requires_confirmation_and_preserves_current_request(node_executable):
    _run_node(node_executable, r"""
const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert/strict');
const core=fs.readFileSync(path.join(process.argv[1],'core.js'),'utf8');
const progress=fs.readFileSync(path.join(process.argv[1],'progress.js'),'utf8');
const saved=new Map(),pending=[],posts=[],alerts=[];
const button={disabled:false,classList:{toggle(){}},setAttribute(){}};
const context=vm.createContext({sessionId:'s',isConfigured:true,isProcessing:false,
  activeProgressTurnId:null,activeComponentId:'performance',planningMode:'fast',console,
  sessionStorage:{getItem:k=>saved.get(k),setItem:(k,v)=>saved.set(k,v)},
  document:{getElementById:id=>id==='fullAccessModeButton'?button:null},
  alert:m=>alerts.push(m),userInput:{value:'保留草稿'},sendButton:{disabled:false},
  statusIndicator:{},statusText:{},flushTaskResultReveals(){},finalizeAgentUpdateGroup(){},
  addMessage(){},closeProgressStream(){},connectProgressStream(){},createProgressTurnId:()=> 'turn',
  fetch:(url,options)=>{
    posts.push({url,body:JSON.parse(options.body)});
    if(url==='/api/conversation')return Promise.resolve({ok:false,status:503,json:async()=>({
      full_access_mode: saved.get('engine_agent_full_access_mode_s') !== 'true'
    })});
    return new Promise((resolve,reject)=>pending.push({resolve,reject}));
  }
});
const end=core.indexOf('\nsyncFullAccessModeControl();',core.indexOf('async function toggleFullAccessMode('));
vm.runInContext(core.slice(core.indexOf('function fullAccessModeStorageKey('),end),context);
vm.runInContext(progress.slice(progress.indexOf('async function sendMessage('),progress.indexOf('// 在 sendMessage 定义后绑定发送事件')),context);
const mode=()=>vm.runInContext('fullAccessMode',context);
const succeed=(request,value)=>request.resolve({ok:true,json:async()=>({status:'success',full_access_mode:value})});
(async()=>{
  await context.setFullAccessMode(false,{persist:false});
  // 409与网络错误都不能发布尚未确认的开启状态；重复点击不能发起第二次保存。
  for(const failure of ['409','network']){
    const saving=context.toggleFullAccessMode();
    assert.equal(mode(),false);
    assert.equal(saved.get('engine_agent_full_access_mode_s'),'false');
    assert.equal(button.disabled,true);assert.equal(context.sendButton.disabled,true);
    const before=posts.length;
    await context.toggleFullAccessMode();
    await context.setFullAccessMode(false);
    await context.sendMessage();
    assert.equal(posts.length,before);assert.equal(context.userInput.value,'保留草稿');
    const request=pending.shift();
    if(failure==='409')request.resolve({ok:false,status:409,json:async()=>({status:'error'})});
    else request.reject(Error('Failed to fetch'));
    await saving;
    assert.equal(mode(),false);assert.equal(button.disabled,false);
    assert.equal(context.sendButton.disabled,false);
  }
  await context.sendMessage();
  assert.equal(Object.hasOwn(posts.at(-1).body,'full_access_mode'),false);
  assert.equal(mode(),false);
  context.userInput.value='成功后发送';
  const enabling=context.toggleFullAccessMode();
  succeed(pending.shift(),true);await enabling;
  assert.equal(mode(),true);assert.equal(saved.get('engine_agent_full_access_mode_s'),'true');
  await context.sendMessage();assert.equal(mode(),true);
  context.userInput.value='成功后发送';
  const disabling=context.toggleFullAccessMode();
  const before=posts.length;await context.sendMessage();
  assert.equal(posts.length,before);assert.equal(context.userInput.value,'成功后发送');
  succeed(pending.shift(),false);await disabling;
  await context.sendMessage();assert.equal(mode(),false);
  // 旧请求成功/失败均不能覆盖新会话或同会话恢复，也不能解除新请求的保存状态。
  for(const switchSession of [false,true])for(const lateSuccess of [false,true]){
    await context.setFullAccessMode(false,{persist:false});
    const old=context.setFullAccessMode(true),oldRequest=pending.shift();
    if(switchSession)context.sessionId+='new';
    await context.setFullAccessMode(false,{persist:false});
    const current=context.setFullAccessMode(true),currentRequest=pending.shift();
    const alertsBefore=alerts.length;
    if(lateSuccess)succeed(oldRequest,true);else oldRequest.reject(Error('late'));
    await old;
    assert.equal(alerts.length,alertsBefore);assert.equal(mode(),false);
    assert.equal(context.sendButton.disabled,true);assert.equal(button.disabled,true);
    succeed(currentRequest,true);await current;
    assert.equal(mode(),true);assert.equal(context.sendButton.disabled,false);
  }
  // 保存结束时不能解除另一个正在处理的聊天所持有的禁用状态。
  const saving=context.setFullAccessMode(false);
  context.isProcessing=true;
  pending.shift().reject(Error('busy'));await saving;
  assert.equal(context.sendButton.disabled,true);
  console.log('verified');
})().catch(error=>{console.error(error);process.exitCode=1});
""")


def test_workspace_restore_does_not_replay_earlier_permission(node_executable):
    _run_node(node_executable, r"""
const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert/strict');
const read=name=>fs.readFileSync(path.join(process.argv[1],name),'utf8');
const core=read('core.js'),sessions=read('sessions.js');
const accessKey='engine_agent_full_access_mode_s';
const saved=new Map([[accessKey,'true']]);
const requests=new Map();
const context=vm.createContext({sessionId:'s',isProcessing:false,sessionViewEpoch:0,
  sessionRestoreRequest:0, activeComponentId:'compressor',COMPONENT_CONFIG:{compressor:{}},
  SESSION_ID_PATTERN:/^[a-z]+$/,sessionStorage:{getItem:k=>saved.get(k),setItem:(k,v)=>saved.set(k,v)},
  document:{getElementById:()=>null},sendButton:{},console,alert(){},persistActiveSession(){},
  updateComponentWorkspace(){},fetch:url=>new Promise(resolve=>requests.set(url,resolve))});
vm.runInContext(core.slice(core.indexOf('function fullAccessModeStorageKey('),core.indexOf('async function toggleFullAccessMode(')),context);
vm.runInContext(sessions.slice(sessions.indexOf('async function tryRestoreSession('),sessions.indexOf('async function startNewSession(')),context);
const mode=()=>vm.runInContext('fullAccessMode',context);
const restore=()=>context.tryRestoreSession('s',{skipExistenceCheck:true,restoreConversation:false,workspaceAlreadyReset:true});
const respond=(url,data)=>requests.get(url)({ok:true,json:async()=>({status:'success',...data})});
(async()=>{
  for(const stage of ['before_save','during_save','while_pending']) {
    await context.setFullAccessMode(true,{persist:false});
    const existing=stage==='before_save' ? restore() : null;
    const saving=context.setFullAccessMode(false);
    const restoring=existing || restore();
    const restored=()=>respond('/api/sessions/s/restore',{component_id:'compressor',full_access_mode:true});
    if(stage==='while_pending') {
      restored();assert.equal(await restoring,true);
      assert.equal(mode(),true);assert.equal(context.sendButton.disabled,true);
    }
    respond('/api/sessions/save',{full_access_mode:false});assert.equal(await saving,true);
    if(stage!=='while_pending') {restored();assert.equal(await restoring,true);}
    assert.equal(mode(),false);assert.equal(saved.get(accessKey),'false');
  }
  const current=restore();
  respond('/api/sessions/s/restore',{component_id:'compressor',full_access_mode:true});
  assert.equal(await current,true);assert.equal(mode(),true);
  console.log('verified');
})().catch(error=>{console.error(error);process.exitCode=1});
""")


def test_viewer_card_activates_then_opens_and_retries_without_using_stale_view(node_executable):
    _run_node(node_executable, r"""
const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert/strict');
const source=fs.readFileSync(path.join(process.argv[1],'visualization.js'),'utf8');
class Element {
  constructor(){this.children=[];this.style={};this.dataset={};this.listeners={};}
  appendChild(child){this.children.push(child);}
  replaceChildren(){this.children=[];}
  addEventListener(event,listener){this.listeners[event]=listener;}
}
const placeholder=new Element(),requests=[],popups=[];
const context=vm.createContext({sessionId:'old',activeComponentId:'turbine',URL,
  activeHistoryFilter:'flowfield_interactive',runningSolves:{},
  SIMULATION_TERMINAL_STATUSES:new Set(['completed']),
  componentDisplayName:()=> 'Turbine',artifactUrlFromPayload:()=> '',updateSimulationPauseButton(){},
  document:{getElementById:id=>id==='galleryPlaceholder'?placeholder:null,createElement:()=>new Element()},
  window:{location:{origin:'http://127.0.0.1:5002'},open:url=>{
    assert.equal(url,'about:blank');
    const popup={opened:'',closed:false,opener:{},close(){this.closed=true;},
      location:{replace(url){popup.opened=url;}}};
    popups.push(popup);return popup;
  }},fetch:(url,options)=>new Promise(resolve=>requests.push({url,options,resolve}))});
vm.runInContext(source.slice(0,source.indexOf('function requiredGalleryDom(')),context);
vm.runInContext(source.slice(source.indexOf('let simulationRunsById ='),source.indexOf('let runningSolves =')),context);
const runId='r_0000000000000001',artifactId='a_0000000000000001';
const readyUrl='http://127.0.0.1:9000/?artifact_id='+artifactId;
const restore=(id=artifactId)=>context.restoreSimulationRuns([{run_id:runId,analysis_type:'structural',
  computation:{status:'completed'},presentation:{status:'ready',artifact_id:id,visualization_url:readyUrl}}]);
const card=()=>placeholder.children[0];
const button=()=>card().children.at(-1).children[0];
const run=()=>context.window.simulationRunsById[runId];
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const respond=(request,ok,payload)=>request.resolve({ok,json:async()=>payload});
(async()=>{
  restore();
  assert.equal(button().textContent,'打开结构后处理');
  button().listeners.click();
  assert.equal(popups.length,1);assert.equal(popups[0].opener,null);
  assert.equal(popups[0].opened,'');assert.equal(run().viewerStatus,'activating');
  assert.equal(requests[0].url,`/api/visualization/${artifactId}/activate`);
  assert.equal(requests[0].options.method,'POST');
  assert.deepEqual(JSON.parse(requests[0].options.body),{session_id:'old'});
  respond(requests.shift(),false,{message:'启动失败'});await tick();
  assert.equal(popups[0].closed,true);assert.equal(popups[0].opened,'');
  assert.match(card().children[1].textContent,/启动失败/);
  assert.equal(button().textContent,'重试 Viewer');
  button().listeners.click();
  respond(requests.shift(),true,{presentation:{visualization_url:readyUrl}});await tick();
  assert.equal(popups[1].opened,readyUrl);assert.equal(run().viewerStatus,'ready');
  assert.equal(run().retryable,false);

  button().listeners.click();
  vm.runInContext('visualizationViewGeneration += 1; sessionId = "new"',context);
  const currentArtifact='a_0000000000000002';
  restore(currentArtifact);
  respond(requests.shift(),true,{presentation:{visualization_url:readyUrl}});await tick();
  assert.equal(popups[2].closed,true);assert.equal(popups[2].opened,'');
  assert.equal(run().artifactId,currentArtifact);assert.equal(run().viewerStatus,'ready');
  console.log('verified');
})().catch(error=>{console.error(error);process.exitCode=1});
""")


def test_history_rebuild_keeps_messages_and_notification_dedup(node_executable):
    _run_node(node_executable, r"""
const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert/strict');
const read=name=>fs.readFileSync(path.join(process.argv[1],name),'utf8');
class Element {
  constructor(){this.children=[];this.style={};this.classList={add(){},remove(){}};}
  appendChild(item){this.children.push(item);}
  replaceChildren(){this.children=[];}
  querySelector(){return null;}
}
const chat=new Element(),status=new Element(),action=new Element(),display=new Element();
display.querySelector=()=>status;
const context=vm.createContext({chatContainer:chat,renderMarkdownSafe:x=>x,
  document:{createElement:()=>new Element(),querySelectorAll:()=>[],
    getElementById:id=>({currentTaskDisplay:display,currentTaskAction:action})[id]},
  endLLMStream(){},getCurrentLang:()=> 'zh',console,Date});
const progress=read('progress.js'),sessions=read('sessions.js'),collaboration=read('collaboration.js');
vm.runInContext(progress.slice(progress.indexOf('const displayedMessageIds =')),context);
vm.runInContext(sessions.slice(sessions.indexOf('function restoreConversationMessages('),sessions.indexOf('async function tryRestoreSession(')),context);
vm.runInContext(collaboration.slice(collaboration.indexOf('function finalizeAgentWorkflowStatus('),collaboration.indexOf('// 添加新会话分隔符')),context);
const messages=[{role:'user',content:'question',message_id:'u'},{role:'assistant',content:'answer',message_id:'a'}];
context.restoreConversationMessages(messages);assert.equal(chat.children.length,2);
context.restoreConversationMessages(messages);assert.equal(chat.children.length,2);
context.addMessage('assistant','duplicate notification',{messageId:'a'});assert.equal(chat.children.length,2);
context.addMessage('assistant','new notification',{messageId:'new'});assert.equal(chat.children.length,3);
for(const stopped of ['stopped','cancelled']){
  context.finalizeAgentWorkflowStatus(stopped);
  assert.equal(status.textContent,'已取消');assert.equal(action.textContent,'任务已取消');
}
console.log('verified');
""")


def test_trash_result_displays_actual_reclaimed_bytes(node_executable):
    _run_node(node_executable, r"""
const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert/strict');
const source=fs.readFileSync(path.join(process.argv[1],'sessions.js'),'utf8');
const summary={textContent:''};
const context=vm.createContext({sessionHistoryIsEnglish:()=>false,
  document:{getElementById:id=>id==='sessionHistorySummary'?summary:null},
  formatSessionBytes:n=>n+' bytes',refreshSessionHistory:async()=>{summary.textContent='0 个会话';},
  fetch:async()=>({status:200,json:async()=>({reclaimed_bytes:1049224})}),console,alert(){}});
vm.runInContext(source.slice(source.indexOf('async function emptySessionTrash('),source.indexOf('// ==================== 查看历史会话列表')),context);
(async()=>{
  assert.equal(await context.emptySessionTrash(),true);
  assert.ok(summary.textContent.includes('实际回收：1049224 bytes'));
  console.log('verified');
})().catch(error=>{console.error(error);process.exitCode=1});
""")
