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

// 双播复用本机输出，客户端进程、画面可读和平台已开播分开表述。
window.DigiPair = (() => {
  const el=id=>document.getElementById('pair-'+id);
  let proof='', rows=[], busy=false, armed=false;
  const selected=()=>rows.filter(r=>r.box.checked).map(({wx,dy})=>({wx,dy}));
  function controls(){
    el('read').disabled=armed||busy;
    el('verified').disabled=armed||busy;
    el('arm').disabled=armed||busy||!proof||!selected().length||!el('verified').checked;
    for(const r of rows){
      r.box.disabled=armed||busy;
      r.button.disabled=armed||busy||!proof||!r.box.checked;
    }
  }
  function clear(){
    el('options').hidden=true;
    el('shelves').replaceChildren();el('list').replaceChildren();
    el('verified').checked=false;proof='';rows=[];
  }
  function draw(shop){
    if(!shop)return;
    const wasFollowing=!el('stop').hidden;
    armed=!!(shop.armed||shop.dual?.armed);
    el('stop').hidden=!shop.dual?.armed;
    if(!busy&&(shop.dual?.armed||wasFollowing)&&shop.dual?.message)el('note').textContent=shop.dual.message;
    el('state').textContent=shop.dual?.armed?'双向跟随中':armed?'视频号单独点播中':'未联动';
    if(armed&&proof)clear();
    controls();
  }
  function add(parent,tag,value){
    const item=document.createElement(tag);item.textContent=value;parent.append(item);return item;
  }
  function fill(data){
    proof=data.proof;
    for(const [name,list] of [['视频号',data.wx],['抖音',data.dy]]){
      const col=add(el('shelves'),'div','');
      add(col,'b',name+' · '+list.length+' 件');
      for(const r of list){
        const data=add(col,'p',r.number+' 号 · '+(r.price?'¥'+r.price:'价格待核对')+
          (r.active?' · 讲解中':'')+'　'+r.title);
        if(r.issue)add(data,'span','\n'+r.issue).className='dy-error';
      }
    }
    for(const r of data.pairs){
      const line=add(el('list'),'div',''), label=add(line,'label','');
      label.className='dy-choice';
      const box=add(label,'input','');box.type='checkbox';
      add(label,'span','视频号 '+r.wx+' 号 ↔ 抖音 '+r.dy+' 号 · '+r.quote+'\n'+r.title+' / '+r.other);
      const button=add(line,'button','同步讲解');
      button.onclick=()=>run('dual_switch',r.wx);
      box.onchange=()=>{el('verified').checked=false;controls()};
      rows.push({box,button,wx:r.wx,dy:r.dy});
    }
    el('options').hidden=!rows.length;
  }
  async function run(action,number){
    if(busy||armed)return;
    if(DigiDrafts.get('shop')||DigiDouyin.pending()){
      el('note').textContent='请先保存商品切换和抖音的改动，再读取两边货架。';return;
    }
    const read=action==='dual_read';
    const body=read?{action}:{action,proof,number,verified:action==='dual_switch'||el('verified').checked,
      pairs:selected().filter(r=>number===undefined||r.wx===number)};
    busy=true;clear();controls();
    el('note').className='hint';
    el('note').textContent=read?'正在读取两个助手…':'正在核对讲解状态，请勿重复操作…';
    try{
      const result=await api('/v1/showcase',body);
      if(read)fill(result);
      el('note').textContent=result.message;
    }catch(e){el('note').textContent=e.message;el('note').className='dy-error'}
    finally{busy=false;controls();refresh()}
  }
  function mount(){
    el('read').onclick=()=>run('dual_read');
    el('verified').onchange=controls;
    el('arm').onclick=()=>run('dual_follow');
    el('stop').onclick=async()=>{
      el('stop').disabled=true;
      try{
        const result=await api('/v1/showcase',{action:'dual_stop'});
        el('note').textContent=result.message;
        draw({dual:result});
      }catch(e){el('note').textContent=e.message}
      finally{el('stop').disabled=false;refresh()}
    };
  }
  return {mount,draw};
})();

window.DigiDouyin = (() => {
  const el = id => document.getElementById('dy-'+id);
  const phases = {login:'请登录或确认本场', opening:'正在打开', loading:'正在加载', waiting:'等待识别评论', online:'已识别评论区',
    format:'请重新定位评论', network:'页面加载失败', offline:'房间已变化', error:'助手异常', stale:'数据已中断'};
  const reasons = {dy_facts:'仅答已核实的商品参数，当前问题无可用资料', dy_unbound:'链接未绑定、商品不符或缺少默认商品', dy_price:'缺少核对价或问题超出报价范围',
    dy_changed:'商品资料已变化，请重新核对保存', dy_multiple:'每次只问一个抖音链接', private:'包含联系方式或昵称'};
  let saved, running=false, busy=false, dirty=false;
  function message(text='', bad=false){
    el('message').textContent=text;
    el('message').hidden=!text;
    el('message').className=bad?'dy-error':'hint';
  }
  function controls(){
    el('edit').disabled=busy||running;
    el('activate').hidden=running;
    el('start').disabled=busy||dirty||!saved?.desktop||!el('review').checked||!saved?.settings.room;
    el('review').disabled=busy||dirty||!saved?.desktop;
    el('test').disabled=busy||dirty||!saved;
    el('show').hidden=el('stop').hidden=!running;
    for(const id of ['show','stop','open'])el(id).disabled=busy;
  }
  function change(){
    dirty=true;el('review').checked=false;el('answer').textContent='';
    message('抖音设置有修改，保存后才能试答和开启接收。');controls();
  }
  function draw(r){
    if(busy)return;
    if(r?.running){
      const wx=document.getElementById('p-receiver');
      if(wx && !wx.textContent.includes('抖音')){
        wx.textContent='视频号 '+wx.textContent+' · 抖音 '+(phases[r.phase]||'等待数据');
        if(r.phase!=='online')wx.className='';
      }
    }
    if(running!==!!r?.running)el('review').checked=false;
    running=!!r?.running;
    el('state').textContent=running?phases[r.phase]||'等待数据':'未启动';
    el('state').className=r?.phase==='online'?'ok-text':'';
    el('info').textContent=running?
      '收到 '+(r.received||0)+' · 处理中 '+(r.pending||0)+' · 已生成 '+(r.answered||0)+' · 最近评论 '+(r.last_comment||'—')+
      (r.phase==='online'?' · 隐藏后继续接收': ' · 请在助手内检查登录或定位评论'):
      '独立管理抖音商品。两边弹幕共用一个数字人，也会听到彼此的回答。';
    controls();
  }
  function add(row={}){
    const node=document.createElement('div');node.className='dy-item';
    node.innerHTML='<label>链接号<input class="dy-number" inputmode="numeric" type="number" min="1" max="999"></label>'+
      '<label>本机商品<select class="dy-sku"></select></label>'+
      '<label>抖音价（元）<input class="dy-price" inputmode="decimal" placeholder="不报价"></label>'+
      '<label class="dy-choice"><input type="checkbox">已核价</label>'+
      '<label class="dy-choice"><input type="radio" name="dy-default">默认</label><button>移除</button>';
    const select=node.querySelector('select'),check=node.querySelector('[type=checkbox]');
    select.add(new Option(row.sku?'商品已失效，请重选':'请选择商品',''));
    for(const p of saved.products)select.add(new Option(p.name+' · '+p.sku,p.sku));
    if(saved.products.some(p=>p.sku===row.sku))select.value=row.sku;
    node.querySelector('.dy-number').value=row.number??'';
    node.querySelector('.dy-price').value=row.price||'';
    check.checked=!!row.confirmed;
    node.querySelector('[type=radio]').checked=!!row.number && saved.settings.current===row.number;
    node.oninput=e=>{if(e.target.matches('select,.dy-number,.dy-price'))check.checked=false};
    node.querySelector('button').onclick=()=>{node.remove();change()};
    el('rows').append(node);
  }
  function source(){
    const shop=el('merchant').checked, label=el('room').closest('label');
    label.hidden=label.nextElementSibling.hidden=shop;
    el('merchant-help').hidden=!shop;
  }
  function fill(data){
    saved=data;dirty=false;
    el('merchant').checked=data.settings.room==='shop';
    el('facts').checked=data.settings.facts_only??!data.settings.revision;
    el('room').value=el('merchant').checked?'':data.settings.room;
    source();
    el('review').checked=false;
    el('rows').replaceChildren();data.settings.links.forEach(add);
    el('answer').textContent='';
    if(data.settings.links.length && data.settings.catalog_version!==data.catalog_version)
      message('商品资料已更新，请核对每个抖音链接并重新保存。',true);
    else if(!data.desktop)message('当前为浏览器或旧版工作台，可以编辑和试答。接收请用新版桌面工作台。');
  }
  function payload(){
    let current=0;
    const links=[...el('rows').children].map(node=>{
      const number=Number(node.querySelector('.dy-number').value);
      if(node.querySelector('[type=radio]').checked)current=number;
      return {number, sku:node.querySelector('select').value, price:node.querySelector('.dy-price').value.trim(),
        confirmed:node.querySelector('[type=checkbox]').checked};
    });
    return {facts_only:el('facts').checked,room:el('merchant').checked?'shop':el('room').value.trim(),revision:saved.settings.revision,catalog_version:saved.catalog_version,links,current};
  }
  async function run(action){
    if(busy)return;
    busy=true;controls();message();
    let reply;
    try{
      const args=action==='save'?payload():action==='test'?{question:el('question').value}:
        action==='start'?{revision:saved.settings.revision,reviewed:el('review').checked}:{};
      reply=await api('/v1/douyin',action==='load'?undefined:{action,...args});
      if(action==='test'){
        const r=reply.result;
        el('answer').textContent=reply.model?'直播时会请求模型，本次没有联网。':r.spoken||reasons[r.reason]||'此问题不会触发回答。';
      }else{
        if(action==='save')message('已保存抖音设置，视频号绑定保持不变。');
        if(['load','save','start','stop'].includes(action))fill(reply);
        if(action==='load'){el('form').hidden=false;el('open').textContent='收起设置'}
        if(action==='stop')message('已停止抖音接收。视频号和当前播报保持不变。');
      }
    }catch(e){message(e.message,true)}
    finally{busy=false;if(reply?.receiver)draw(reply.receiver);else controls()}
  }
  function open(){
    if(!saved)return run('load');
    el('form').hidden=false;el('open').textContent='收起设置';
  }
  function mount(){
    el('merchant').onchange=source;
    el('edit').oninput=change;
    el('open').onclick=()=>{if(el('form').hidden)return open();el('form').hidden=true;el('open').textContent=dirty?'设置抖音 · 未保存':'设置抖音与商品'};
    el('add').onclick=()=>{add();change()};
    el('none').onclick=()=>{el('rows').querySelectorAll('[type=radio]').forEach(r=>r.checked=false);change()};
    el('review').onchange=controls;
    el('reload').onclick=()=>run('load');
    for(const action of ['save','start','show','stop','test'])el(action).onclick=()=>run(action);
    document.getElementById('cast-bind').onclick=()=>open();
  }
  return {mount,draw,pending:()=>dirty||busy};
})();

window.DigiCast = (() => {
  const el=id=>document.getElementById(id);
  const host=window.chrome?.webview;
  let enabled=false, busy=false, camera=false, timer, checkedAt=0, session='';
  const ids=['cast-test','cast-open','cast-screen'];
  function result(message,bad=false){
    const box=el('cast-result');
    box.textContent=message;
    box.classList.toggle('cast-error',bad);
  }
  function controls(){
    for(const id of ids)el(id).disabled=!enabled || busy || (id==='cast-screen'&&!camera);
    el('cast-test').textContent=busy?'正在处理…':camera?'检查双路输出':'检查伴侣与声音';
  }
  function label(id,text,ok){
    const node=el(id);node.textContent=text;
    if(ok==null)delete node.dataset.ok;else node.dataset.ok=String(ok);
  }
  function clear(){
    checkedAt=0;
    label('cast-wx','未检测');label('cast-dy','未检测');
    label('cast-camera',camera?'等待检测':'未检测到虚拟摄像头');
    el('cast-frames').textContent=camera?'OBS Virtual Camera':'请先检查虚拟摄像头输出';
    label('cast-sound','等待检测');el('cast-device').textContent='两边选择同一个扬声器';
  }
  function draw(sample){
    const h=sample.health||{}, st=sample.state.stage||{};
    const available=h.transport==='virtualcam' && h.engine_reachable===true && st.state==='live' && st.leased && sample.state.lease_age!=null && sample.state.lease_age<=45;
    const key=String(st.session_epoch)+'/'+String(st.sessionid)+'/'+String(sample.state.config?.avatar_id);
    if(!h.engine_reachable && h.engine_reachable!==false && session===key)return;
    if(session!==key || !!available!==camera || (checkedAt && Date.now()-checkedAt>120000)){
      const outdated=!!checkedAt;
      session=key;camera=!!available;
      clear();
      if(outdated)result('上次检查已过期或输出有变化，请重新检查。');
    }
    controls();
  }
  function show(data){
    const {sound,readers,shared}=data;
    const seen=data.video&&camera;
    label('cast-wx',data.wechat?'进程已启动':'未检测到进程',data.wechat);
    label('cast-dy',data.douyin?'进程已启动':data.installed?'已安装 · 未启动':'未找到启动器',data.douyin);
    const match=seen && readers===2 && shared>1;
    label('cast-camera',match?'两路画面一致':seen?(readers===2?'未确认画面变化':'仅 '+readers+' 路可读'):'未检测到虚拟摄像头',match);
    el('cast-frames').textContent=seen?'OBS Virtual Camera · '+shared+' 帧画面匹配':'请先检查数字人引擎和舞台';
    label('cast-sound',!sound?'未找到引擎声道':sound.muted?'引擎已静音':sound.active?'检测到声音':'当前无电平',!!sound?.active&&!sound?.muted);
    el('cast-device').textContent=sound?.device || '请在 Windows 音量合成器核对输出设备';
    checkedAt=Date.now();
    const msg=!seen?'画面未检测，请先检查引擎输出方式。':!match?'请先核对摄像头，必要时使用下方备用画面。':
      !sound?.active||sound.muted?'请在数字人说话时再测一次，检查引擎输出与静音。':'本机两路可读、有声音。请分别核对两边的预览和电平。';
    result(new Date().toLocaleTimeString()+' · '+msg+' 不代表平台开播状态。',!match||!sound?.active||sound.muted);
  }
  function request(action){
    if(!enabled||busy||!authed)return;
    busy=true;controls();
    if(action==='cast-test'||action==='cast-audio')clear();
    result(action==='cast-open'?'正在核对抖音启动器…':'正在检查本机输出…');
    timer=setTimeout(()=>{busy=false;controls();result('桌面端未响应，请稍后重试。',true)},15000);
    host.postMessage(action);
  }
  function mount(){
    if(!host)return;
    el('cast-test').onclick=()=>request(camera?'cast-test':'cast-audio');
    el('cast-open').onclick=()=>request('cast-open');
    el('cast-screen').onclick=()=>request('cast-screen');
    host.addEventListener('message',e=>{
      if(e.data==='cast-enabled'){
        enabled=true;controls();
        result('检测只读本机画面与电平，不录音、不开播。请在数字人说话时检查。');
      } else if(typeof e.data==='string' && e.data.startsWith('cast ') && busy){
        clearTimeout(timer); busy=false; controls();
        if(!authed)return;
        const payload=e.data.slice(5);
        if(!payload.startsWith('{')){ result(payload); return; }
        try{show(JSON.parse(payload))}catch(_){clear();result('无法读取检查结果，请重试。',true)}
      }
    });
  }
  return {mount,draw};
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
    if(DigiDrafts.hasPendingSettings() || DigiDouyin.pending()) return 'settings';
    if(document.querySelector('[data-busy]') || el('quick-send').querySelector('button').disabled) return 'busy';
    if(!sample) return 'unknown';
    const p=sample.state.playout;
    if(sample.desktop?.restarting) return 'busy';
    // 仅在等待新弹幕时就绪，开启自动接收不会让一键退出永远变成二次确认。
    const receiver = sample.dm?.receiver;
    if(sample.shop?.armed || p?.loop || p?.current || p?.resume_after_answer || p?.preparing_answers || sample.state.queue?.length ||
       sample.health.engine_speaking || sample.douyin?.pending || receiver?.pending || (receiver?.running && receiver.source!=='channels')) return 'playing';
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
    el('close-info').textContent=(warning[state] || '本机草稿已保存。')+' 视频号和抖音直播伴侣仍需分别结束。';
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
    DigiDouyin.mount();
    DigiPair.mount();
    DigiCast.mount();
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
    DigiDouyin.draw(sample.douyin);
    DigiPair.draw(sample.shop);
    DigiCast.draw(sample);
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
