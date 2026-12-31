/* 本机工作草稿与桌面窗口。草稿仅恢复编辑器，不会触发保存、授权、开播或采集。 */
const DigiDrafts = (() => {
  const el = id => document.getElementById(id);
  const groups = {
    product: ['product-sku','product-name','product-aliases','product-status'],
    fact: ['fact-field','fact-value','fact-unit','fact-condition','fact-quote','fact-from','fact-to','fact-speakable'],
    llm: ['llm-model','llm-temp','llm-mode','llm-prompt','llm-thinking'],
    tts: ['tts-model','tts-voice','tts-format','tts-rate'],
    voice: ['voice-select','voice-custom','voice-locked'],
    dm: ['dm-host','dm-port','dm-room'],
    preset: ['dm-presets'],
  };
  const labels = {shop:'商品点播',importer:'话术导入',script:'讲解稿',product:'商品信息',fact:'商品资料',llm:'问答模型',tts:'声音模型',voice:'播报音色',dm:'转发接收器',preset:'预设问答',direct:'临时播报',line:'实时改稿'};
  const targets = {shop:'switch',script:'studio',product:'studio',fact:'catalog',llm:'models',tts:'models',voice:'models',dm:'danmaku',preset:'danmaku'};
  const keyOf = (group,sku='') => group + (sku ? ':' + sku : '');
  let prefix = '', failed = false, records = new Map(), restored = new Set(), pending = null;
  const edits = new Set(), settings = new Map();
  // 仅在当前页面中比较接口和启用开关，绝不将其复制到持久化草稿。
  function applied(group,config){
    settings.set(group,{url:config.base_url||'',enabled:!!config.enabled});
  }
  function hasPendingSettings(group){
    if(!group) return ['llm','tts'].some(hasPendingSettings) || !!el('break-in-enabled').dataset.edited || !!el('reply-options').dataset.edited;
    const initial=settings.get(group);
    return !!initial && (el(group+'-base').value.trim()!==initial.url ||
      el(group+'-enabled').checked!==initial.enabled || !!el(group+'-key').value || el(group+'-clear').checked);
  }
  function notice(){
    const button = el('draft-status');
    button.classList.toggle('failed',failed);
    button.classList.toggle('stored',!failed && !!records.size);
    button.querySelector('span').textContent = failed ? '保存失败' : records.size ? '草稿已保存 · '+records.size : '自动保存';
    const stamp = Math.max(0,...[...records.values()].map(x=>x.at));
    button.title = failed ? '无法写入本机存储，请保留窗口并检查磁盘空间' :
      stamp ? '上次保存 '+new Date(stamp).toLocaleString()+' · 查看本机草稿' : '自动保存已开启 · 查看范围';
  }
  function persist(key){
    if(!prefix) return;
    edits.add(key);
    try {
      for(const k of edits){
        if(records.has(k)) localStorage.setItem(prefix+k, JSON.stringify(records.get(k)));
        else localStorage.removeItem(prefix+k);
        edits.delete(k);
      }
      failed=false;
    } catch(e){
      if(!failed) feedback('无法保存草稿，请先复制修改内容并检查本机存储。',true);
      failed=true;
    }
    notice();
  }
  function open(sample){
    const id='digilive:draft:v1:'+JSON.stringify([sample.draft_scope || 'default',sample.state.mode,sample.state.room])+':';
    if(prefix===id) return;
    ScriptImporter.resetScope();
    Showcase.reset();
    prefix=id; records.clear(); restored.clear(); edits.clear(); pending=null; failed=false;
    try {
      for(let i=0;i<localStorage.length;i++){
        const k=localStorage.key(i);
        if(!k || !k.startsWith(prefix)) continue;
        try {
          const rec=JSON.parse(localStorage.getItem(k));
          if(!rec || !Object.hasOwn(labels,rec.group) || typeof rec.sku!=='string' ||
              k!==prefix+keyOf(rec.group,rec.sku) || !Number.isFinite(rec.at)) continue;
          if(rec.group==='script' ? !(Array.isArray(rec.value) && rec.value.every(v=>typeof v==='string')) :
              !rec.value || typeof rec.value!=='object') continue;
          records.set(k.slice(prefix.length),rec);
        }catch(e){ /* 单个无效记录不应影响其他稿件 */ }
      }
    }catch(e){failed=true}
    notice();
    if(records.size) feedback('已恢复本机草稿，修改尚未应用到播报。');
  }
  function update(group,sku,value,base){
    if(!prefix || !authed || (['script','fact','preset'].includes(group)&&!sku)) return;
    const k=keyOf(group,sku);
    records.set(k,{group,sku,value,at:Date.now(),base});
    restored.add(k);
    persist(k);
  }
  function get(group,sku=''){ return records.get(keyOf(group,sku)); }
  function saved(group,sku='',snapshot=get(group,sku)){
    const k=keyOf(group,sku);
    if(records.get(k)!==snapshot) return false;
    if(records.delete(k)) persist(k);
    restored.delete(k);
    return true;
  }
  // 只清除本次已提交的版本，等待服务器时的输入保留为新草稿。
  function snapshot(group,sku=''){
    const item=get(group,sku);
    return ()=>get(group,sku)===item && saved(group,sku,item);
  }
  function rebase(sku,texts){
    const item=get('script',sku);
    if(item) update('script',sku,item.value,JSON.stringify(texts));
  }
  function writeScript(){
    const box=el('script-editor'), sku=box.dataset.sku;
    if(!sku || sku!==el('script-sku').value) return;
    const value=[...box.querySelectorAll('textarea')].map(t=>t.value);
    if(!value.length) return;
    update('script',sku,value,get('script',sku)?.base ?? box.dataset.original);
    scriptNote(sku);
  }
  function scriptNote(sku){
    const item=get('script',sku);
    const label=el('script-draft-note');
    const changed = !!item && item.base!==JSON.stringify(scriptTexts(sku));
    label.hidden = !item;
    label.classList.toggle('conflict',changed);
    label.textContent = !item ? '' : changed ? '原稿在其他位置有更新。这里保留你的草稿，保存前请核对。' :
      failed ? '草稿尚未写入，退出前请备份。' : '草稿已自动保存到本机，提交后才会用于讲解。';
    return changed;
  }
  function restore(group,sku='',force=false){
    const k=keyOf(group,sku), item=records.get(k);
    if(!item || (!force && restored.has(k))) return;
    for(const id of groups[group]){
      const control=el(id);
      if(!Object.hasOwn(item.value,id) || !control) continue;
      if(control.type==='checkbox') control.checked=item.value[id]===true;
      else if(typeof item.value[id]==='string'){
        if(control.tagName==='SELECT' && ![...control.options].some(o=>o.value===item.value[id])) continue;
        control.value=item.value[id];
      }
    }
    restored.add(k);
    if(['llm','tts','voice'].includes(group)) modelDrafts.add(group);
  }
  function rememberSelection(group,sel){
    if(!sel.options.length) return;
    if(pending?.group===group || !sel.dataset.draftReady){
      const item=pending?.group===group ? pending : [...records.values()].filter(r=>r.group===group).sort((a,b)=>b.at-a.at)[0];
      if(item && [...sel.options].some(o=>o.value===item.sku)) sel.value=item.sku;
      if(pending?.group===group) pending=null;
      sel.dataset.draftReady='1';
    }
  }
  function capture(e){
    if(!prefix || !authed) return;
    const node=e.target;
    if(node.matches('#script-editor textarea')){writeScript();return}
    const group=Object.keys(groups).find(g=>groups[g].includes(node.id));
    if(!group) return;
    const sku=group==='fact'?el('fact-sku').value:group==='preset'?el('dm-presets').dataset.sku:'';
    const values={};
    for(const id of groups[group]){
      const input=el(id);
      values[id]=input.type==='checkbox' ? input.checked : input.value;
    }
    const base=group==='preset' ? (get(group,sku)?.base ?? el('dm-presets').dataset.original) : undefined;
    update(group,sku,values,base);
  }
  function openList(){
    const list=el('draft-list');
    list.replaceChildren();
    if(!records.size) list.textContent=failed?'本机存储不可用':'暂无待提交的草稿';
    for(const item of [...records.values()].sort((a,b)=>b.at-a.at)){
      const row=document.createElement('div'), name=document.createElement('div'), time=document.createElement('small');
      name.textContent=labels[item.group]+' '+item.sku;
      time.textContent=new Date(item.at).toLocaleString();
      name.append(time);
      const jump=document.createElement('button');
      jump.textContent='继续编辑';
      jump.onclick=()=>{
        el('draft-dialog').close();
        if(item.group==='direct' || item.group==='line'){
          if(item.sku!==latest.card.sku) return feedback('切回 '+item.sku+' 后会恢复这份草稿。',true);
          location.hash='#sec-live';
          LiveTools.open(item.group);
          return;
        }
        if(item.group==='importer'){
          location.hash='#sec-studio';
          ScriptImporter.open();
          return;
        }
        if(item.group==='shop'){
          if(location.hash==='#sec-switch') Showcase.load(); else location.hash='#sec-switch';
          return;
        }
        if(item.group==='preset' && item.sku!==latest.card.sku) {
          return feedback('这份草稿属于 '+item.sku+'，请在讲解对应商品时核对，切品后会自动恢复。',true);
        }
        if(item.sku && item.group!=='preset') {
          const sel=el(item.group+'-sku');
          if(sel.options.length){
            if(![...sel.options].some(o=>o.value===item.sku)) return feedback('当前商品列表中找不到这份草稿对应的商品。',true);
            sel.value=item.sku;
            sel.dispatchEvent(new Event('change'));
          } else pending=item;
        }
        const hash='#sec-'+targets[item.group];
        if(location.hash===hash) navigate(); else location.hash=hash;
        requestAnimationFrame(()=>requestAnimationFrame(()=>{
          const id=item.group==='script'?'script-sku':groups[item.group][0];
          el(id)?.scrollIntoView({block:'center'});
        }));
      };
      const remove=document.createElement('button');
      remove.textContent='丢弃';remove.className='discard';
      remove.onclick=()=>{
        if(!confirm('丢弃这份本机草稿？已保存的正式内容不会改变。')) return;
        if(item.group==='importer' && ScriptImporter.isBusy()){
          feedback('请先完成或取消话术整理。',true);
          return;
        }
        saved(item.group,item.sku,item);
        if(item.group==='direct' || item.group==='line') LiveTools.discard(item);
        if(item.group==='shop')Showcase.load(true);
        if(item.group==='importer') {
          ScriptImporter.resetScope();
          if(catalog) ScriptImporter.sync(catalog);
          ScriptImporter.archive(el('script-sku').value);
        }
        if(item.group==='script')ScriptImporter.refreshDraftState();
        if(item.group==='script' && el('script-sku').value===item.sku) renderScriptEditor(true);
        if(item.group==='fact' && el('fact-sku').value===item.sku) el('fact-sku').dispatchEvent(new Event('change'));
        if(item.group==='product'){
          for(const id of groups.product) el(id).value=id==='product-status'?'draft':'';
        }
        if(['voice','llm','tts'].includes(item.group)){
          if(item.group==='voice') el('voice-custom').value='';
          modelDrafts.delete(item.group);
          loadDetails();
        }
        if(item.group==='dm'){dmInit=false; refresh()}
        if(item.group==='preset'){delete el('dm-presets').dataset.sku;refresh()}
        openList();
      };
      row.append(name,jump,remove);list.append(row);
    }
    if(!el('draft-dialog').open) el('draft-dialog').showModal();
  }
  function flush(){
    if(edits.size)persist(edits.values().next().value);
    return !failed;
  }
  function mount(){
    document.addEventListener('input',capture);
    document.addEventListener('change',e=>{if(e.target.matches('select,input[type=checkbox]'))capture(e)});
    el('draft-status').onclick=openList;
    window.addEventListener('pagehide',flush);
    document.addEventListener('visibilitychange',()=>{if(document.hidden)flush()});
    window.addEventListener('beforeunload',e=>{ if(!flush()){e.preventDefault(); e.returnValue=''} });
  }
  return {mount,open,get,update,restore,rememberSelection,writeScript,scriptNote,saved,snapshot,rebase,flush,applied,hasPendingSettings};
})();

window.DigiDesktop = (() => {
  const el = id=>document.getElementById(id);
  const bridge=window.chrome?.webview;
  const post=action=>bridge?.postMessage(action);
  let closeMode=0, ready=false, checking=false, lastDraw=0, sampleRef=null, rememberQuit=false;
  function setMode(n,notify=true){
    if(![0,1,2].includes(n))return;
    closeMode=n;
    el('close-behavior').value=String(n);
    if(notify)post('mode'+n);
  }
  function prepareClose(sample=lastSample){
    if(!DigiDrafts.flush()) return 'unsaved';
    if(el('llm-key').value || el('tts-key').value) return 'secret';
    if(DigiDrafts.hasPendingSettings()) return 'settings';
    if(document.querySelector('[data-busy]') || el('quick-send').querySelector('button').disabled) return 'busy';
    if(!sample) return 'unknown';
    const p=sample.state.playout;
    if(sample.desktop?.restarting) return 'busy';
    // 仅在等待新弹幕时就绪，开启自动接收不会让一键退出永远变成二次确认。
    const receiver = sample.dm?.receiver;
    if(sample.shop?.armed || p?.loop || p?.current || p?.resume_after_answer || p?.preparing_answers || sample.state.queue?.length ||
       sample.health.engine_speaking || receiver?.pending || (receiver?.running && receiver.source!=='channels')) return 'playing';
    return 'ready';
  }
  const warning={
    unknown:'暂时无法核实排播状态，退出将关闭数字人引擎。',
    secret:'密钥未提交，不会写入草稿。退出将丢失本次密钥输入。',
    settings:'接口地址、启用开关、回答范围或插播设置尚未提交，退出会丢失这些修改。',
    busy:'仍有操作正在处理，退出可能中断提交。',
    playing:'当前正在播报、接收评论或切换形象。退出将停止这些操作。',
    unsaved:'草稿写入失败，请先返回工作台备份修改内容。'
  };
  function quit(action) {
    if(rememberQuit) setMode(2);
    rememberQuit=false;
    el('close-dialog').close();
    post(action);
  }
  async function ask(quitOnly=false,remember=false) {
    if(checking) return;
    rememberQuit=remember;
    const modal=el('close-dialog');
    if(el('draft-dialog').open) el('draft-dialog').close();
    let state=prepareClose();
    // 托盘驻留期间页面轮询可能暂停。直接退出前再核对一次实际运行状态。
    if(quitOnly && (state==='ready' || state==='playing') && (Date.now()-lastDraw>3000 || document.hidden)){
      checking=true;
      const fromModal=modal.open;
      try { state=prepareClose(await api('/v1/dashboard')); }
      catch { state='unknown'; }
      finally { checking=false; }
      if(fromModal && !modal.open) return;
    }
    if(quitOnly && (state==='ready' || (state==='playing' && closeMode===2))){quit('exit'); return}
    el('close-heading').textContent=quitOnly?'确认全部退出？':'关闭工作台';
    el('close-info').textContent=(warning[state] || '本机草稿已保存。')+' 视频号直播伴侣仍需单独结束。';
    el('close-choices').hidden=quitOnly;
    el('close-confirm').hidden=!quitOnly;
    el('close-remember').checked=false;
    if(!modal.open) modal.showModal();
    (quitOnly?el('close-confirm').firstElementChild:el('close-hide')).focus();
  }
  function request(action,mode) {
    setMode(mode,false);
    if(action==='hide') {DigiDrafts.flush();post('hide')}
    else ask(action==='exit');
    return 'handled';
  }
  function mount(){
    for(const b of document.querySelectorAll('[data-dismiss]'))b.onclick=()=>b.closest('dialog').close();
    if(!bridge) return;
    el('app-tools').hidden=false;el('desktop-settings').hidden=false;
    el('close-behavior').onchange=e=>setMode(Number(e.target.value));
    el('tray-hide').onclick=()=>request('hide',closeMode);
    el('app-quit').onclick=()=>ask(true);
    el('close-hide').onclick=()=>{
      if(el('close-remember').checked)setMode(1);
      el('close-dialog').close();request('hide',closeMode);
    };
    el('close-all').onclick=()=>ask(true,el('close-remember').checked);
    el('exit-anyway').onclick=()=>quit('confirmed');
    document.addEventListener('keydown',e=>{
      if(!e.ctrlKey || !e.shiftKey || !['KeyH','KeyQ'].includes(e.code))return;
      e.preventDefault();
      if(e.code==='KeyH')el('tray-hide').click();else el('app-quit').click();
    });
    bridge.addEventListener('message',e=>{
      if(/^mode[012]$/.test(e.data))setMode(Number(e.data.slice(-1)),false);
      else if(e.data==='restore' && authed)refresh();
    });
    window.addEventListener('focus',()=>{if(authed && Date.now()-lastDraw>3000)refresh()});
    post('ready');
  }
  function draw(sample){
    if(sample!==sampleRef){lastDraw=Date.now();sampleRef=sample}
    DigiDrafts.open(sample);
    const desk=sample.desktop;
    const banner=el('startup-status');
    const isStarting=desk?.running && !sample.health.engine_reachable && desk.uptime<120;
    const timeout=desk?.running && !sample.health.engine_reachable && !isStarting;
    banner.hidden=!desk || !!desk.output || (desk.running && !isStarting && !timeout && !desk.restarting);
    if(!banner.hidden) {
      const label=desk.restarting?'正在切换形象，请稍候…':isStarting?'正在加载数字人引擎 · '+desk.uptime+' 秒':
        timeout?'数字人加载超时，请检查运行日志或重新启动引擎。':'数字人引擎已退出，请到「数字人形象」重新启动。';
      banner.firstElementChild.textContent=label;
      banner.classList.toggle('failed',(!desk.running || timeout) && !desk.restarting);
      if(isStarting || desk.restarting){el('p-engine').textContent='正在加载';el('p-engine').className=''}
      banner.querySelector('a').href=desk.running && !timeout?'#sec-system':'#sec-avatar';
      banner.querySelector('a').textContent=desk.running && !timeout?'检查输出':'查看形象';
    }
    if(desk?.output && document.body.dataset.output !== desk.output){
      const local=desk.output==='audio';
      document.body.dataset.output=desk.output;
      el('standard-intro').hidden=false;
      el('full-avatar').hidden=true;
      el('standard-avatar').hidden=false;
      el('exit-detail').textContent='停止本次排播并退出工作台。外部引擎由你管理。';
      el('engine-label').textContent=local?'语音播放':'外部引擎';
      el('output-label').textContent=local?'输出方式':'画面输出';
      const mix=document.querySelector('input[name="sh-mode"][value="mix"]');
      if(mix){mix.disabled=true;mix.closest('label').hidden=true}
      if(!local){
        el('standard-title').textContent='外部引擎模式';
        el('standard-hint').textContent='连接本机 8010 端口。形象与引擎启停由你管理，先核对画面再开始讲解。';
        el('standard-first').href='#sec-system';
        el('standard-first').textContent='检查输出';
      }
    }
    el('avatar-name').textContent=desk?.output==='audio'?'本机语音':desk?.output==='external'?'自有引擎':sample.state.config.avatar_id || '形象预览';
    el('avatar-name').parentElement.title=desk?.output?'查看如何接入自己的数字人引擎':'已选择的形象缩略图，实际画面请在直播伴侣中确认';
    if(!ready){
      ready=true;
      if(bridge) document.body.classList.add('native-studio');
    }
  }
  return {mount,draw,request,prepareClose};
})();
