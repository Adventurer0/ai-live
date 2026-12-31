/* 整篇话术导入。只有用户主动选择 AI 整理时才提交到已配置的模型。 */
const ScriptImporter = (() => {
  const el = name => document.getElementById('imp-' + name);
  const request = (action, body) => api('/v1/catalog/import/' + action, body);
  const timed = new Set(['price','returns','warranty','repair']);
  const compact = s => s.replace(/\s+/gu,'');
  const lines = s => s.split(/\r\n?|\n/).map(t => t.trim()).filter(Boolean);
  const chars = s => Array.from(s).length;
  const sourceText = s => lines(s).map(t => t.replace(/\\$/,'').trim()).filter(Boolean).join('\n');
  const baseSummary = '粘贴原文或选择文本文件，自动分段、新建商品，也可以更新已有讲稿。';
  let preview = null, version = null, operation = null;
  let opened = false, loaded = false, archived = null, archiveKey = '', missing = '';
  let model = null, lastCatalog = null;
  const selected = () => el('target').value;
  const currentMode = () => selected() ? el('mode').value : 'new';
  const findProduct = sku => lastCatalog?.products.find(p => p.sku === sku);
  const isBusy = () => !!operation;

  function error(message='') {
    el('error').hidden = !message;
    el('error').textContent = message;
  }
  function flag(name, value=false) { el(name).checked = value; }
  function clearConsent() {
    for(const id of ['approved','permanent','edited','replace','all','qa']) flag(id);
    el('until').value = '';
    for(const input of el('facts').querySelectorAll('input')) input.checked = false;
  }
  function resetScope() {
    if(operation?.job) request('status',{job:operation.job,cancel:true}).catch(()=>{});
    preview=operation=version=archived=null;
    archiveKey=missing='';
    loaded=false;
    for(const k of ['name','sku','source','body','file','target','archive-text']) el(k).value='';
    el('mode').value='append';
    el('facts').replaceChildren();
    clearConsent();
    error();
    el('complete').hidden=true;
    el('archive').open=false;
    el('archive').hidden=true;
    expand(false);
  }
  function persist() {
    if(!authed || !loaded) return;
    const record={source:el('source').value,name:el('name').value,sku:el('sku').value,
      target:missing || selected(),mode:el('mode').value,body:el('body').value,preview,version,
      job:!preview && operation?.kind==='ai' ? operation.job : ''};
    if(!record.source && !record.name && !record.sku && !preview) DigiDrafts.saved('importer');
    else DigiDrafts.update('importer','',record);
  }
  function restore() {
    if(loaded || !lastCatalog) return;
    loaded=true;
    const rec=DigiDrafts.get('importer')?.value;
    if(!rec) return;
    for(const k of ['name','sku','source','body']){
      if(typeof rec[k]==='string') el(k).value=rec[k];
    }
    if(rec.target && !findProduct(rec.target)) missing=rec.target;
    el('target').value=missing ? '' : (rec.target || '');
    el('mode').value=rec.mode==='replace'?'replace':'append';
    if(rec.preview && Array.isArray(rec.preview.facts) && Array.isArray(rec.preview.texts) &&
        rec.preview.texts.every(t=>typeof t==='string') &&
        rec.preview.facts.every(f=>f && typeof f.quote==='string' && Array.isArray(f.questions))) {
      preview=rec.preview;
      version=rec.version;
      showFacts();
    }
    clearConsent();
    // 刷新后只查询已经提交的整理任务，不会自动再向模型发一遍原文。
    if(!preview && rec.source && typeof rec.job==='string' && /^[A-Za-z0-9_-]{32}$/.test(rec.job)){
      version=rec.version;
      prepare('ai',rec.job);
    }
  }
  function expand(on) {
    opened=on;
    el('content').hidden=!on;
    const btn=document.getElementById('btn-script-import');
    btn.setAttribute('aria-expanded',String(on));
    btn.classList.toggle('primary',!on);
    btn.textContent=on?'收起':(isBusy()?'查看进度':DigiDrafts.get('importer')?'继续导入':'AI 导入话术');
    el('summary').textContent=on ? (preview?'核对后一次保存。导入不会切换商品卡或开启播报。':'保留原稿顺序和数字，整理后可以逐段检查。') : baseSummary;
  }
  function open() {
    const toast=document.getElementById('toast');
    if(!toast.classList.contains('failure'))toast.hidden=true;
    if(!lastCatalog) loadDetails();
    restore();
    expand(true);
    el('complete').hidden=true;
    render();
    requestAnimationFrame(()=>{
      // 已经开始填写商品名称或编号时，不再把输入焦点拉回原稿。
      if(!opened || el('content').contains(document.activeElement)) return;
      el('panel').scrollIntoView({block:'start'});
      if(!isBusy()) el(preview?'body':'source').focus({preventScroll:true});
    });
  }
  function sync(cat) {
    lastCatalog=cat;
    model=cat.import_model;
    const sku=missing || selected();
    el('target').replaceChildren(new Option('新建商品和讲稿',''));
    for(const p of cat.products) el('target').add(new Option(p.name+' · '+p.sku,p.sku));
    missing=sku && !findProduct(sku) ? sku : '';
    el('target').value=missing?'':sku;
    el('until').min=cat.today || '';
    restore();
    render();
  }
  function showFacts() {
    const container=el('facts');
    container.replaceChildren();
    (preview?.facts || []).forEach((f,index)=>{
      const line=document.createElement('label'), box=document.createElement('input');
      line.className='imp-fact';
      box.type='checkbox';
      box.dataset.index=String(index);
      const label=document.createElement('b'), detail=document.createElement('span');
      label.textContent=FIELDS.find(([field])=>field===f.field)?.[1] || f.field;
      if(timed.has(f.field)) label.textContent+=' · 需日期';
      detail.textContent=(f.value!==f.quote ? f.value+(f.unit||'')+'　' : '')+f.quote;
      if(f.questions.length){
        const q=document.createElement('small');
        q.textContent='问法　'+f.questions.join(' / ');
        detail.append(q);
      }
      line.append(box,label,detail);
      container.append(line);
    });
    el('fact-box').open=false;
  }
  function chosenFacts() {
    if(selected() || !preview) return [];
    return [...el('facts').querySelectorAll('input:checked:not(:disabled)')].map(box=>preview.facts[Number(box.dataset.index)]);
  }
  function renderFacts(approved) {
    const facts=preview.facts, inputs=[...el('facts').querySelectorAll('input')];
    el('fact-box').hidden=!!selected() || !facts.length;
    el('skipped').hidden=!!selected() || !preview.skipped;
    el('skipped').textContent='有 '+preview.skipped+' 条资料依据不完整、重复或互相矛盾，未列入候选。原稿文字仍完整保留。';
    for(const box of inputs){
      const disabled=!approved && timed.has(facts[Number(box.dataset.index)].field);
      if(disabled) box.checked=false;
      box.disabled=disabled || isBusy();
      box.closest('label').classList.toggle('unavailable',disabled);
    }
    const available=inputs.filter(b=>!b.disabled), chosen=chosenFacts();
    flag('all',chosen.length>0 && chosen.length===available.length);
    el('all').indeterminate=chosen.length>0 && chosen.length<available.length;
    el('all').disabled=!available.length;
    const canQA=chosen.some(f=>f.questions.length);
    el('qa').disabled=!canQA || isBusy();
    if(!canQA) flag('qa');
    el('fact-summary').textContent='同时导入商品资料和预设问答　'+chosen.length+' / '+facts.length+' 条已选';
  }
  function differs() {
    return compact(sourceText(el('source').value))!==compact(el('body').value);
  }
  function render() {
    expand(opened);
    const busy=isBusy(), has=!!preview, target=selected(), product=findProduct(target);
    const total=chars(el('source').value), valid=total<=60000 && !!el('source').value.trim();
    const stale=has && version!==lastCatalog?.version;
    const canApprove=!target || product?.status==='active';
    if(!canApprove || stale) flag('approved');
    const approved=el('approved').checked && canApprove;
    el('name-wrap').hidden=!!target;
    el('sku-wrap').hidden=!!target;
    el('mode-wrap').hidden=!target;
    el('count').textContent=total.toLocaleString('zh-CN')+' 字'+(total>60000?' · 超过 6 万字':'');
    el('count').classList.toggle('bad',total>60000);
    const targetCount=target ? lastCatalog.scripts.filter(s=>s.sku===target).length : 0;
    el('target-note').hidden=!target && !missing;
    el('prior').hidden=!targetCount;
    if(missing)el('target').selectedIndex=-1;
    const priorKey=target+'|'+lastCatalog?.version;
    if(el('prior').dataset.key!==priorKey){
      el('prior').dataset.key=priorKey;
      el('prior').open=false;
      el('prior-text').value=targetCount?lastCatalog.scripts.filter(s=>s.sku===target).map(s=>s.text).join('\n'):'';
    }
    const broadcasting=target && latest?.card?.sku===target && latest?.playout?.loop;
    el('target-note').textContent=missing ? '原目标商品不存在，请重新选择导入位置。' :
      (broadcasting?'当前商品正在循环讲解，保存会更新后续排播。':'')+
      '原讲稿有 '+targetCount+' 段。商品资料和预设保持不变，正式使用前请重新核对整篇讲稿。';
    el('source').readOnly=has || busy;
    el('body').readOnly=busy;
    el('browse').hidden=has;
    for(const k of ['target','name','sku','mode','clear','browse','approved','until','edited','replace','edit']) el(k).disabled=busy;
    el('entry').hidden=has || busy;
    el('working').hidden=!busy || operation?.kind==='saving';
    el('cancel').disabled=!busy || operation?.kind!=='ai';
    el('ai').disabled=!valid || !model?.ready || busy;
    el('local').disabled=!valid || busy || !lastCatalog;
    el('model').textContent=model?.ready ? model.model+' · '+model.host : '还没配置大模型，可直接用本地分段';
    el('privacy').textContent=model?.ready ?
      '点「AI 整理全文」会将本次原文和填写的商品名发给'+(model.local?'本机模型。':'上方外部接口。')+'仅本地分段不会联网。' :
      '保存模型配置后，可自动识别名称和商品资料。';
    el('config').hidden=!!model?.ready;
    el('output').hidden=el('review').hidden=!has;
    el('panes').classList.toggle('comparing',has);
    el('recheck').hidden=!stale;
    if(!has) return;
    const body=el('body').value, count=lines(body).length;
    const different=differs(), overwrite=currentMode()==='replace';
    el('stats').textContent=count+' 段 · '+chars(compact(body)).toLocaleString('zh-CN')+' 字';
    el('compare').textContent=different?'正文有修改，请对照原文核对':(preview.method==='ai'?'AI 已整理':'本地已分段')+' · 全文顺序和内容一致';
    el('compare').classList.toggle('changed',different);
    el('edited-wrap').hidden=!different;
    el('replace-wrap').hidden=!overwrite;
    if(!approved)flag('permanent');
    el('permanent-wrap').hidden=!approved||!lastCatalog?.supports_permanent;
    el('permanent').disabled=busy;
    el('approved').disabled=!canApprove || busy || stale;
    el('approval-label').textContent=!canApprove?'该商品尚未启用，只能保存演练讲稿' :
      target?'已核对完整讲稿、价格和售后，保存为正式稿':'已核对全部参数、价格和售后，启用商品并作为正式稿';
    renderFacts(approved);
    const facts=chosenFacts();
    const permanent=approved && el('permanent').checked;
    el('period-note').hidden=!permanent;
    el('date-wrap').hidden=!approved || (permanent && !facts.some(f=>timed.has(f.field)));
    el('date-label').textContent=permanent?'商品资料有效至（不限制讲稿）':'核对有效至（含当天）';
    el('save-summary').textContent=(permanent?'正式稿 · 长期有效':approved?'正式稿':'演练稿')+' · '+(currentMode()==='append'?targetCount+count:count)+' 段'+
      (facts.length?' · '+new Set(facts.map(f=>f.field)).size+' 项资料':'')+
      (el('qa').checked?' · '+facts.filter(f=>f.questions.length).length+' 组预设':'');
    const draft=target && DigiDrafts.get('script',target);
    el('save-hint').textContent=stale?'目录有更新。请先重新读取，确认后保存。':draft?'所选商品有未提交的讲稿草稿。请先保存或丢弃那份草稿。':
      target?'将保留导入前的讲稿，不改变当前商品卡。':approved?'新建并启用商品，不切换当前商品卡。':'新商品以草稿保存，可用于本机演练。';
    el('save-hint').classList.toggle('bad',!!(draft || stale));
    el('save').disabled=busy || !!missing || !!draft || stale || !count || !valid;
    el('save').textContent=busy?'正在保存…':overwrite?'确认替换讲稿':target?'追加到讲稿':'一键新建并导入';
  }

  async function readFile(file) {
    if(!file || preview || isBusy()) return;
    if(!/\.(txt|md)$/i.test(file.name) || file.size>256*1024) {
      error('请选择不超过 256 KB 的 TXT 或 MD 文件，正文最多 6 万字。'); return;
    }
    const old=el('source').value;
    try {
      const bytes=new Uint8Array(await file.arrayBuffer());
      if(isBusy() || preview || old!==el('source').value) return;
      let text;
      if(bytes[0]===255 && bytes[1]===254) text=new TextDecoder('utf-16le').decode(bytes);
      else if(bytes[0]===254 && bytes[1]===255) text=new TextDecoder('utf-16be').decode(bytes);
      else {
        try { text=new TextDecoder('utf-8',{fatal:true}).decode(bytes); }
        catch { text=new TextDecoder('gb18030',{fatal:true}).decode(bytes); }
      }
      if(!text.trim() || text.includes('\0')) throw new Error();
      if(chars(text)>60000){error('文件超过 6 万字，请按段落分成两次导入。');return}
      if(old.trim() && !confirm('所选文件将替换导入框内的文字，继续吗？'))return;
      el('source').value=text;
      error();persist();render();
    }catch { error('无法读取文件，请另存为 UTF-8 纯文本，或直接粘贴原文。'); }
  }
  function progress(message, done, total) {
    el('state').textContent=message;
    if(total){
      el('progress').max=total;
      el('progress').value=done;
    }else el('progress').removeAttribute('value');
  }
  async function prepare(method, existingJob='') {
    if(isBusy() || preview || !lastCatalog) return;
    error();
    const op={kind:method,job:existingJob};
    operation=op;
    if(!existingJob) version=lastCatalog.version;
    progress(method==='ai'?'正在整理全文…':'正在本地分段…');
    persist();render();
    try {
      const data={method,source:el('source').value,name:selected()?'':el('name').value.trim()};
      if(method==='ai') data.model_ref=model?.ref;
      let result=existingJob ? {state:'working',job:existingJob} : await request('prepare',data);
      op.job=result.job;
      if(operation!==op){
        if(op.job) request('status',{job:op.job,cancel:true}).catch(()=>{});
        return;
      }
      if(op.job)persist();
      let retries=0;
      while(result.state==='working') {
        if(result.total>1) progress('正在整理第 '+(result.done+1)+' / '+result.total+' 批原文',result.done,result.total);
        await new Promise(resolve=>setTimeout(resolve,650));
        if(operation!==op)return;
        try {
          result=await request('status',{job:op.job});
          retries=0;
        }catch(e) {
          if(e instanceof TypeError && retries++<2)continue;
          throw e;
        }
        if(operation!==op)return;
      }
      if(result.state!=='ready' || !result.preview?.texts?.length) throw new Error(result.error || '未取得完整讲稿，请重新整理。');
      preview=result.preview;
      if(!el('name').value.trim() && !selected()) el('name').value=preview.name || '';
      el('body').value=preview.texts.join('\n');
      showFacts();
      clearConsent();
      if(!opened || page!=='sec-studio') feedback('话术已整理完成，请到「商品与脚本」核对。');
    }catch(e) {
      if(operation===op) error(e.message || '整理失败，原文已保留。');
    }finally {
      if(operation===op){
        operation=null;persist();render();
        if(opened && preview && page==='sec-studio') el('panel').scrollIntoView({block:'start'});
      }
    }
  }
  function cancel() {
    const op=operation;
    if(op?.kind!=='ai')return;
    operation=null;
    if(op.job) request('status',{job:op.job,cancel:true}).catch(()=>{});
    error('已取消整理，原文保留在本机。');
    persist();render();
  }
  async function recheck() {
    try {
      const fresh=await api('/v1/catalog');
      if(!preview || operation)return;
      version=fresh.version;
      catalog=fresh;
      clearConsent();error();
      renderCatalog(catalog,latest);renderStudio(catalog);
      persist();render();
    }catch(e){error(e.message)}
  }
  async function save() {
    if(isBusy() || !preview || !authed)return;
    const name=el('name').value.trim(), mode=currentMode(), sku=selected() || el('sku').value.trim().toUpperCase();
    const fail=(msg,id)=>{error(msg);el(id).focus()};
    if(!selected() && !name) return fail('请补充商品名称。','name');
    if(selected() && DigiDrafts.get('script',sku))return fail('请先处理该商品原有的讲稿草稿。','target');
    if(!selected() && sku && !/^[A-Z0-9_-]{1,24}$/.test(sku))return fail('编号仅支持字母、数字、下划线或短横线，也可以留空。','sku');
    if(!selected() && lastCatalog.products.some(p=>p.name.trim()===name || p.sku===sku)){
      return fail('该商品名称或编号已经存在。可选择追加或替换，不会自动覆盖。','target');
    }
    if(differs() && !el('edited').checked) return fail('正文有修改，请勾选确认使用编辑后的文字。','edited');
    if(mode==='replace' && !el('replace').checked) return fail('请先确认替换原有讲稿。','replace');
    const approved=el('approved').checked;
    const permanent=approved&&el('permanent').checked&&!!lastCatalog?.supports_permanent;
    const facts=chosenFacts();
    const timedFacts=facts.some(f=>timed.has(f.field));
    if(approved && (!permanent || timedFacts) && (!el('until').value || !el('until').checkValidity()))
      return fail(permanent?'讲稿已设长期有效，请单独填写价格、退换或售后资料的有效日期。':'请选择有效的核对日期。','until');
    const payload={name,sku,mode,source:el('source').value,body:el('body').value,expected_version:version,
      approved,approved_until:approved&&!permanent?el('until').value:'',
      ...(permanent?{approved_permanent:true,fact_until:timedFacts?el('until').value:''}:{}),replace_confirmed:el('replace').checked,
      edited:el('edited').checked,facts,facts_checked:facts.length>0,presets:el('qa').checked};
    const op={kind:'saving'};
    operation=op;error();render();
    const clearSaved=DigiDrafts.snapshot('importer');
    try {
      const saved=await request('save',payload);
      if(operation!==op || !saved.ok)return;
      clearSaved();
      resetScope();
      const parts=['已保存 '+saved.total+' 段讲稿'];
      if(saved.facts)parts.push(saved.facts+' 项资料');
      if(saved.presets)parts.push(saved.presets+' 组预设');
      const title=mode==='new'?name:findProduct(saved.sku)?.name || saved.sku;
      el('success-text').textContent=title+' · '+saved.sku+'　'+parts.join('，')+'。当前商品卡未切换。';
      try {
        const refreshed=await api('/v1/catalog');
        if(!authed || refreshed.version<saved.version)throw new Error();
        catalog=refreshed;
        renderCatalog(catalog,latest);renderStudio(catalog);
        const select=document.getElementById('script-sku');
        select.value=saved.sku;
        renderScriptEditor(true);
        if(mode==='new' && !DigiDrafts.get('fact',document.getElementById('fact-sku').value)){
          const fact=document.getElementById('fact-sku');
          fact.value=saved.sku;
          fact.dispatchEvent(new Event('change'));
        }
      }catch {
        el('success-text').textContent+=' 目录读取失败，请刷新查看。';
      }
      el('complete').hidden=false;
      feedback(title+' 的讲稿已导入。');
      if(page==='sec-studio') el('panel').scrollIntoView({block:'start'});
      refresh();
    }catch(e){
      if(operation===op){
        error(e.message+' 原文和预览已保留。');
        if(/已更新/.test(e.message)) loadDetails();
      }
    }finally{
      if(operation===op){operation=null;render()}
    }
  }
  function archive(sku) {
    const key=sku+'|'+lastCatalog?.version;
    if(key===archiveKey)return;
    archiveKey=key;
    archived=null;
    el('archive').open=false;
    el('archive').hidden=!findProduct(sku)?.has_import;
    el('archive-text').value='';
    el('archive-which').value='source';
    el('archive-note').textContent='';
  }
  function drawArchive() {
    if(!archived)return;
    const before=archived.previous || [];
    el('archive-which').options[1].disabled=!before.length;
    el('archive-text').value=el('archive-which').value==='source'?archived.source:before.join('\n');
    el('archive-note').textContent=archived.at.slice(0,16).replace('T',' ')+' 导入。恢复只写入本机草稿，保存后才会用于讲解。';
    el('recover').disabled=false;
  }
  async function readArchive() {
    if(!el('archive').open || archived)return;
    const sku=document.getElementById('script-sku').value, key=archiveKey;
    el('recover').disabled=true;
    try {
      const record=await request('original',{sku});
      if(key!==archiveKey || record.sku!==sku)return;
      archived=record;
      drawArchive();
    }catch(e){if(key===archiveKey)el('archive-note').textContent=e.message}
  }
  function recover() {
    if(!archived || archived.sku!==document.getElementById('script-sku').value)return;
    const sku=archived.sku;
    if(DigiDrafts.get('script',sku) && !confirm('恢复后会替换此商品的本机草稿，继续吗？'))return;
    const texts=el('archive-which').value==='source'?lines(sourceText(archived.source)):archived.previous;
    if(!texts.length)return;
    DigiDrafts.update('script',sku,texts,JSON.stringify(scriptTexts(sku)));
    renderScriptEditor(true);
    el('archive').open=false;
    feedback('内容已恢复到草稿，正式讲稿保持不变。');
  }
  function mount() {
    document.getElementById('btn-script-import').onclick=()=>opened?expand(false):open();
    el('browse').onclick=()=>el('file').click();
    el('file').onchange=()=>{readFile(el('file').files[0]);el('file').value=''};
    el('source').ondragover=e=>{e.preventDefault();if(!isBusy()&&!preview)el('source').classList.add('dragging')};
    el('source').ondragleave=()=>el('source').classList.remove('dragging');
    el('source').ondrop=e=>{
      e.preventDefault();
      el('source').classList.remove('dragging');
      if(e.dataTransfer.files.length!==1)return error('请每次拖入一个文本文件。');
      readFile(e.dataTransfer.files[0]);
    };
    el('ai').onclick=()=>prepare('ai');
    el('local').onclick=()=>prepare('local');
    el('cancel').onclick=cancel;
    el('save').onclick=save;
    el('recheck').onclick=recheck;
    el('dismiss').onclick=()=>{el('complete').hidden=true};
    el('edit').onclick=()=>{
      if(differs() && !confirm('返回原文会丢弃预览中的手动修改，继续吗？'))return;
      preview=null;version=null;
      el('body').value='';
      clearConsent();error();persist();render();
      el('source').focus();
    };
    el('clear').onclick=()=>{
      if(DigiDrafts.get('importer') && !confirm('清空本次导入草稿？已保存商品和讲稿保持不变。'))return;
      DigiDrafts.saved('importer');resetScope();open();
      archive(document.getElementById('script-sku').value);
    };
    for(const id of ['name','sku','source','body']) el(id).oninput=()=>{
      flag('edited');flag('approved');flag('replace');error();persist();render();
    };
    for(const id of ['target','mode']) el(id).onchange=()=>{
      missing='';
      clearConsent();error();persist();render();
    };
    el('all').onchange=()=>{
      for(const b of el('facts').querySelectorAll('input:not(:disabled)'))b.checked=el('all').checked;
      render();
    };
    for(const id of ['approved','permanent','until','facts','qa','replace','edited']) el(id).onchange=()=>{error();render()};
    el('archive').ontoggle=readArchive;
    el('archive-which').onchange=drawArchive;
    el('recover').onclick=recover;
  }
  return {mount,sync,archive,open,isBusy,resetScope,refreshDraftState:()=>{if(opened && preview)render()}};
})();
