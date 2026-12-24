/* 弹幕点播。编辑草稿与平台授权分离，只有本场核对按钮会启用真实切卡。 */
const Showcase = (() => {
  const el = id => document.getElementById('sh-' + id);
  const bridge = window.chrome?.webview;
  const draft = () => DigiDrafts.get('shop');
  let detail, state, form, tab='links', busy=false, conflict=false, serial=0, message='';
  const dirty = () => !!draft() || !form?.revision;
  const labels = {off:'未启用',idle:'本场已启用',switching:'等待讲解卡',returning:'正在回切',video:'等待画面',
    speaking:'点播讲解中',holding:'等待续播',attention:'请人工核对'};
  const groups = () => [...new Set((form?.links || []).map(r=>r.sku).filter(Boolean))];
  const options = (values, selected) => values.map(([v,label]) =>
    '<option value="'+esc(v)+'"'+(v===selected?' selected':'')+'>'+esc(label)+'</option>').join('');
  const name = sku => detail.catalog[sku]?.name || sku;
  function reset(){
    serial++; detail=state=form=null; conflict=busy=false; message='';
    $('sh').hidden=true; el('live').hidden=true; el('verify').checked=false;
    el('m-id').value=el('m-note').value=el('input').value=''; el('m-verify').checked=false;
    el('result').hidden=true; el('legacy').hidden=false;
    tab='links';
  }
  function tabs(next){
    tab=next;
    document.querySelectorAll('[data-sh-tab]').forEach(b=>{
      const current=b.dataset.shTab===tab;
      b.setAttribute('aria-pressed',String(current));
      el(b.dataset.shTab).hidden=!current;
    });
    el('edit').hidden=tab==='check';
    controls();
  }
  function note(text='',error=false){
    message=text;
    const box=el('alert');
    box.hidden=!text;
    box.classList.toggle('error',error);
    box.textContent=text;
  }
  function change(){
    if (!form || state?.armed) return;
    el('verify').checked=false; el('result').hidden=true;
    DigiDrafts.update('shop','',structuredClone(form),form.revision);
    if(message) note();
    controls();
  }
  function updateFilm(){
    const video=form.video;
    el('enabled').checked=video.enabled;
    el('folder').value=video.folder;
    document.querySelectorAll('input[name="sh-mode"]').forEach(r=>r.checked=r.value===video.mode);
    el('position').hidden=video.mode!=='mix';
    el('show').hidden=video.mode!=='window';
    for(const field of ['scale','x','y']){
      el(field).value=video[field];
      el(field+'-value').textContent=video[field]+'%';
    }
    const size=video.scale;
    Object.assign(el('layout').firstElementChild.style,{
      width:size+'%',height:size+'%',left:video.x*(100-size)/100+'%',top:video.y*(100-size)/100+'%'});
    el('clips').innerHTML=Object.keys(detail.catalog).map(sku=>{
      const files=detail.video.files?.[sku] || [];
      return '<div><strong>'+esc(name(sku))+'</strong><span>'+esc(files.join('　')||'暂无匹配，使用中性底')+'</span></div>';
    }).join('') || '尚无已启用商品';
  }
  function editLines(){
    const products=Object.entries(detail.catalog).map(([sku,p])=>[sku,p.name+' · '+sku]);
    el('lines').innerHTML=form.links.map((r,i)=>{
      const quotes=detail.catalog[r.sku]?.quotes || [], label='第'+(i+1)+'行';
      return '<div class="sh-line" data-row="'+i+'">'+
        '<label><span>链接号</span><input type="number" min="1" max="999" aria-label="'+label+'链接号" data-field="number" value="'+esc(r.number||'')+'"></label>'+
        '<label><span>商品</span><select aria-label="'+label+'商品" data-field="sku">'+
        options([['','选择已启用商品'],...products],r.sku)+'</select></label>'+
        '<label><span>报价</span><select aria-label="'+label+'报价" data-field="quote">'+
        options([['',quotes.length?'请选择已核对的报价':'暂无有效报价'],...quotes.map(x=>[x.quote,x.quote])],r.quote)+'</select></label>'+
        '<button aria-label="移除'+label+'" data-remove="'+i+'">移除</button></div>';
    }).join('') || '<p class="hint">添加链接，选择已启用的商品及报价。尚无商品时先去导入正式讲稿。</p>';
    el('scripts').innerHTML=groups().map((sku,i)=>{
      const bound=form.links.filter(r=>r.sku===sku).map(r=>r.number+' 号').join('、');
      const p=detail.catalog[sku];
      return '<div class="sh-talk"><label for="sh-text-'+i+'"><strong>'+esc(name(sku))+'</strong>　'+
        esc(bound)+' 共用 · '+esc(p?.ready ? '讲稿有效至 '+p.script_until : '请先核对正式讲稿')+'</label>'+
        '<textarea id="sh-text-'+i+'" data-sku="'+esc(sku)+'" maxlength="280" rows="4" placeholder="只填写卖点，不写链接号或价格">'+
        esc(form.talks[sku]||'')+'</textarea></div>';
    }).join('') || '<p class="hint">请先添加链接和商品。</p>';
    el('m-link').innerHTML=options([['','选择已核对的链接'],...form.links.map(r=>[r.number,r.number+' 号 · '+name(r.sku)+' · '+r.quote])],'');
  }
  function reconcile(){
    if(!form || !state) return;
    const observed=state.observed || [];
    const lines=observed.filter(o=>form.links.some(b=>b.number===o.number));
    const html=observed.map(o=>{
      const b=form.links.find(r=>r.number===o.number);
      const label=b ? name(b.sku)+' · '+b.quote : '未绑定，不参与点播';
      const result=o.active ? badge('讲解中','ok') : o.canStart ? badge('可讲解') : badge('不可用','warn');
      return '<div><strong>'+o.number+' 号</strong><span>'+esc(o.title)+(o.price?' · ¥'+esc(o.price):'')+
        '<small>'+esc(label)+'</small></span>'+result+'</div>';
    }).join('');
    const missing=form.links.filter(r=>!lines.some(o=>o.number===r.number));
    el('observed').innerHTML=html ? html+(missing.length?'<p class="hint">助手中未找到 '+esc(missing.map(r=>r.number+' 号').join('、'))+'</p>':'') :
      '<p class="hint">尚未读取有效列表。只会操作已绑定且核对过的商品。</p>';
    let issue='', remedy='', target='';
    if(!state.armed){
      if(!state.connected){issue='请先在内置视频号助手登录并进入本场直播管理。'; remedy='前往弹幕接入';target='feed'}
      else if(conflict){issue='配置或商品资料已有更新，请重新读取。'}
      else if(dirty()){issue='请先保存点播配置，再逐行核对。'}
      else if(!form.video.enabled){issue='背景输出尚未开启。没有视频时会显示中性底。';remedy='开启背景输出';target='enable'}
      else if(!state.video.ready){issue='等待背景输出。请保持背景窗口可见，合成模式请检查虚拟摄像头。';remedy='检查背景视频';target='video'}
      else if(!form.links.length){issue='请至少绑定一个本场商品。';remedy='添加链接';target='links'}
      else if(state.read_id && !lines.some(r=>r.active)){issue='请在助手中手动讲解已绑定的主商品，再重新读取列表。'}
      else if(lines.some(r=>!(r.canStart||r.active))){issue='存在不可操作的讲解按钮，请人工核对。'}
    }
    el('remedy').hidden=!issue;
    el('remedy').firstElementChild.textContent=issue;
    el('remedy-btn').hidden=!remedy;
    el('remedy-btn').disabled=busy;
    el('remedy-btn').textContent=remedy;
    el('remedy-btn').dataset.target=target;
    el('arm').disabled=busy || dirty() || conflict || !el('verify').checked || !state.read_id ||
      !state.connected || !state.video.ready || !form.video.enabled || !lines.length ||
      missing.length>0 || !lines.some(r=>r.active) || lines.some(r=>!(r.active||r.canStart));
  }
  function controls(){
    if(!state || !form) return;
    const active=state.armed;
    el('edit').disabled=active || busy;
    el('actions').hidden=active;
    el('disable').hidden=!active;
    el('disable').disabled=busy;
    el('legacy').hidden=active;
    el('save').disabled=busy || conflict;
    el('reload').disabled=busy;
    el('read').disabled=busy || !state.connected;
    el('read').hidden=active;
    el('manual').hidden=el('confirm').hidden=active;
    el('verify').disabled=dirty() || conflict || !state.read_id || !state.video.ready || busy;
    el('verify').parentElement.title=dirty()?'请先保存点播配置':!state.video.ready?'请开启背景并等画面就绪':!state.read_id?'请先读取助手列表':'';
    el('m-ok').disabled=busy || dirty() || conflict || !el('m-verify').checked;
    el('show').disabled=dirty() || !form.video.enabled;
    if(state.armed)el('m-verify').checked=false;
    el('scan').disabled=dirty();
    el('plan').disabled=dirty() || conflict;
    el('folder-btn').hidden=!bridge?.postMessage;
    el('add').disabled=form.links.length>=100;
    el('save').textContent=(!detail.settings.video.enabled && form.video.enabled) ? '保存并开启背景' : '保存点播配置';
    el('dirty').textContent=conflict ? '已有更新，请重新读取设置并核对' :
      dirty() ? (draft()?'修改已存为本机草稿，保存后生效':'按商品资料预填，请核对后保存') :
      !form.video.enabled ? '自动切卡前请开启背景输出' : '配置已保存 · 每场单独授权';
    reconcile();
  }
  function live(data){
    if(!data) return;
    const old=state;
    state=data;
    const n=data.current, v=data.video, active=data.armed;
    const nameOfPhase=labels[data.phase] || '未启用';
    const status=v.phase==='off'?'未开启':v.phase==='loading'?'正在加载':!v.output?'等待画面回执':
      v.phase==='neutral'?'中性底':(v.clip || '播放中');
    if(active)$('mode').textContent='助手实切 · 本场已授权';
    if(!active && old?.armed)$('mode').textContent=latest?.mode==='live'?'直播模式':'本机演练';
    el('live').hidden=page==='sec-switch' || !(active || data.phase==='attention');
    el('live').classList.toggle('sh-error',data.phase==='attention');
    el('live').textContent=(active?'弹幕点播 · ':'')+(data.message || nameOfPhase)+
      (active?'　背景 '+status+(data.queue.length?'　排队 '+data.queue.map(i=>i+' 号').join('、'):''):'')+'　查看商品切换 ›';
    if(active && n && latest?.card?.confirmation_kind==='assistant'){
      $('p-card').textContent=n+' 号 · '+(latest.card.name||latest.card.sku);
    }
    el('state').className='badge '+(active?'ok':data.phase==='attention'?'bad':'');
    el('state').textContent=nameOfPhase;
    el('connection').textContent=data.connected?'助手已连接':'接入视频号助手 ›';
    const current=data.observed?.find(o=>o.number===n);
    el('current').textContent=(current?n+' 号 · '+current.title:!data.connected?'等待连接':data.observed?.find(o=>o.active)?.title || '等待核对');
    el('current').title=el('current').textContent;
    el('output').textContent=status+(v.bad?' · 已跳过 '+v.bad+' 个坏片':'');
    el('output').title=v.error||el('output').textContent;
    const next=data.queue.map(n=>n+' 号').join(' → ') || (data.home?'回到 '+data.home+' 号':active?'等待点播':'核对并启用');
    el('next').textContent=(data.seconds_left ? '至少 '+data.seconds_left+' 秒 · ':'')+next;
    el('next').title=next;
    if(!old || old.read_id!==data.read_id || old.armed!==active || !data.connected) el('verify').checked=false;
    if(old?.armed && !active || data.phase==='attention') note(data.message,true);
    else if(active) note(data.message);
    else if(!message && v.error) note(v.error,true);
    if(detail && data.revision !== detail.revision) conflict=true;
    controls();
  }
  function apply(result,restore=true){
    detail=result;
    const saved=result.settings, rec=restore && draft();
    form=structuredClone(rec?.value || saved);
    conflict=!!rec && rec.base!==saved.revision;
    if(!rec && !saved.revision){
      form.video.enabled=true;
      form.video.folder=result.default_folder||"";
      const all=[];
      for(const [sku,p] of Object.entries(result.catalog)){
        if(!p.ready) continue;
        form.talks[sku]=p.sample;
        for(const q of p.quotes) if(q.number)all.push({number:q.number,sku,quote:q.quote});
      }
      form.links=all.filter(row=>all.filter(x=>x.number===row.number).length===1).sort((a,b)=>a.number-b.number);
    }
    el('seconds').value=form.seconds;
    el('verify').checked=el('m-verify').checked=false;
    el('m-id').value=el('m-note').value='';
    editLines(); updateFilm();
    $('sh').hidden=false;
    live(result);
    tabs(tab);
    if(saved.revision && saved.catalog_version!==result.catalog_version) note('商品资料已经更新，请核对短讲和报价后重新保存。',true);
  }
  async function load(force=false){
    if(busy || !authed || page!=='sec-switch' || !lastSample?.shop) return;
    const id=++serial;
    try{
      const result=await api('/v1/showcase');
      if(id!==serial || !authed || busy)return;
      if(force)note();
      apply(result);
    }catch(err){if(id===serial)feedback('点播设置读取失败 · '+err.message,true)}
  }
  async function command(action,other={}){
    if(busy || !detail)return;
    const id=++serial;
    busy=true;note();controls();
    const commit=DigiDrafts.snapshot('shop');
    try{
      const body={...other,action,revision:form.revision};
      const out=await api('/v1/showcase',body);
      if(id!==serial||!authed)return;
      if(action==='plan'){
        el('result').hidden=false;
        el('result').textContent=(out.switch?'会切卡 · ':'')+out.plan+'　预览未操作平台，也未播音。';
        return;
      }
      if(action==='save') commit();
      apply(out);
      if(action==='read') note(out.message);
      if(action==='disable')note(out.message);
      if(action==='manual')note(out.message);
      if(action==='save'){
        feedback('点播配置已保存。');
        if(out.settings.video.enabled && !out.video.files?.[latest.card?.sku]?.length)
          note('当前商品没有匹配的视频，已选用中性底。可在「背景视频」指定素材目录。');
      }
      if(action==='refresh_video')feedback('素材匹配已更新。');
      if(action==='arm')note(out.message);
    }catch(err){
      if(id===serial){note(err.message,true);feedback(err.message,true);el('verify').checked=false;}
    }finally{
      if(id===serial){busy=false;controls();refresh();}
    }
  }
  function draw(sample){
    if(!sample.shop)return;
    live(sample.shop);
    if(detail && detail.catalog_version !== latest.stats.catalog_version && latest.stats.catalog_version!=null){
      conflict=true; controls();
    }
  }
  function mount(){
    document.querySelectorAll('[data-sh-tab]').forEach(b=>b.onclick=()=>tabs(b.dataset.shTab));
    el('add').onclick=()=>{
      const used=new Set(form.links.map(r=>r.number));let number=1;while(used.has(number)) number++;
      const sku=Object.keys(detail.catalog)[0]||'', p=detail.catalog[sku];
      form.links.push({number,sku,quote:p?.quotes.find(q=>q.number===number)?.quote || (p?.quotes.length===1?p.quotes[0].quote:'')});
      if(p && !Object.hasOwn(form.talks,sku))form.talks[sku]=p.sample;
      editLines();change();
      el('lines').lastElementChild.querySelector('input').focus();
    };
    el('lines').onclick=e=>{
      const b=e.target.closest('[data-remove]');
      if(!b)return;
      form.links.splice(Number(b.dataset.remove),1);editLines();change();
    };
    el('lines').oninput=e=>{
      const row=e.target.closest('[data-row]'),field=e.target.dataset.field;
      if(!row || !field)return;
      const r=form.links[Number(row.dataset.row)];
      r[field]=field==='number'?Number(e.target.value):e.target.value;
      if(field==='sku'){
        const p=detail.catalog[r.sku];
        r.quote=p?.quotes.find(q=>q.number===r.number)?.quote || (p?.quotes.length===1?p.quotes[0].quote:'');
        if(p&&!Object.hasOwn(form.talks,r.sku))form.talks[r.sku]=p.sample;
        editLines();
      }
      change();
    };
    el('lines').onchange=e=>{if(e.target.dataset.field==='number')editLines()};
    el('scripts').oninput=e=>{
      if(!e.target.dataset.sku)return;
      form.talks[e.target.dataset.sku]=e.target.value;change();
    };
    el('seconds').oninput=e=>{form.seconds=Number(e.target.value);change()};
    el('video').oninput=e=>{
      if(e.target.name==='sh-mode')form.video.mode=e.target.value;
      else if(e.target===el('folder'))form.video.folder=e.target.value;
      else if(e.target===el('enabled'))form.video.enabled=e.target.checked;
      else if(['sh-x','sh-y','sh-scale'].includes(e.target.id))form.video[e.target.id.slice(3)]=Number(e.target.value);
      else return;
      if(e.target!==el('folder'))updateFilm();
      change();
    };
    el('verify').onchange=el('m-verify').onchange=controls;
    for(const key of ['m-link','m-id','m-note']) el(key).oninput=()=>{el('m-verify').checked=false;controls()};
    el('save').onclick=()=>command('save',{...form,catalog_version:detail.catalog_version});
    el('read').onclick=()=>command('read');
    el('remedy-btn').onclick=()=>{
      const action=el('remedy-btn').dataset.target;
      if(action==='feed')location.hash='#sec-danmaku';
      else if(action==='enable') command('save',{...form,video:{...form.video,enabled:true},catalog_version:detail.catalog_version});
      else if(action)tabs(action);
    };
    el('plan').onclick=()=>command('plan',{text:el('input').value});
    el('input').onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing)el('plan').click()};
    el('disable').onclick=()=>command('disable');
    el('arm').onclick=()=>command('arm',{verified:el('verify').checked,card_epoch:detail.card_epoch,read_id:state.read_id});
    el('m-ok').onclick=()=>command('manual',{verified:el('m-verify').checked,number:Number(el('m-link').value),
      evidence:el('m-note').value,card_id:el('m-id').value,card_epoch:detail.card_epoch});
    el('reload').onclick=()=>{
      if(draft()&&!confirm('丢弃本机点播草稿，重新读取已保存的配置？'))return;
      DigiDrafts.saved('shop');load(true);
    };
    el('folder-btn').onclick=()=>bridge?.postMessage('choose-clips');
    el('show').onclick=()=>command('show_video');
    el('scan').onclick=()=>command('refresh_video');
    bridge?.addEventListener('message',e=>{
      if(!authed||!form||busy||state.armed||typeof e.data!=='string'||!e.data.startsWith('clips '))return;
      form.video.folder=e.data.slice(6);updateFilm();change();
    });
  }
  return {mount,draw,load,reset};
})();
