/* 规则编辑只在请求时读取。选品独立于直播商品，后台轮询不覆盖当前输入。 */
const Replies=(()=>{
  const el=id=>document.getElementById('rr-'+id);
  const endpoint='/v1/qa/rules';
  const badges={default:'内置',custom:'自定义',mute:'已关闭',preset:'预设'};
  const statusName={active:'已启用',test:'演练',draft:'草稿'};
  let data,entry,mode,rows=[],pending,serial=0,reading=false,busy=false,started=false,trial=0;
  let beforeExample=null;
  const preset=()=>entry?.mode==='preset';
  const targets=()=>[...el('targets').querySelectorAll('input:checked')].map(n=>n.value);
  const label=sku=>data.products.find(p=>p.sku===sku)?.name||sku;
  const dirty=()=>!!(entry && (mode!==entry.mode || el('text').value!==entry.text ||
    (preset() ? el('questions').value!==entry.questions : targets().length>1||el('first').checked!==entry.first)));
  const canLeave=()=>!busy && (!dirty() || confirm('当前问答还没有保存。放弃这次修改并切换吗？'));
  function message(text,error=false){
    el('status').textContent=text;el('status').hidden=!text;
    el('status').classList.toggle('rr-bad',error);
  }
  function error(text){
    el('error').textContent=text;el('error').hidden=!text;
    if(text)el('error').scrollIntoView({block:'nearest'});
  }
  function selectTerm(term){
    const box=el('text'),pos=box.value.toLowerCase().indexOf(term.toLowerCase());
    box.focus({preventScroll:true});
    if(pos>=0)box.setSelectionRange(pos,pos+term.length);
    box.scrollIntoView({block:'center'});
  }
  function onlyCurrent(){
    el('targets').querySelectorAll('input').forEach(b=>{b.checked=b.value===data.sku});
    error('');paint();
    el('more').open=true;
  }
  function showIssues(e,testing=false){
    const issues=e.issues, area=el('error');
    if(!Array.isArray(issues)||!issues.length){
      if(!data?.checks && e.message.includes('请核对回答里的型号、数字或保证性用语') &&
         /[3三]\s*c\s*认证/i.test(el('text').value)){
        error('未保存。旧版后台会把“3C 认证”当成数字 3。请先复制文字，完整重启工作台后重新检查。');
      }else error(e.message);
      return;
    }
    const many=targets().length>1;
    area.innerHTML='<strong>'+(testing?'试问未通过':'未保存')+' · 请检查以下 '+issues.length+' 项</strong>'+
      issues.map(i=>{
        const products=i.skus||[data.sku];
        const affected=products.length>1 && products.length===targets().length?'全部所选商品':
          products.map(s=>label(s)+'（'+s+'）').join('、');
        const locate=i.term && el('text').value.toLowerCase().includes(i.term.toLowerCase());
        return '<div class="rr-issue"><b>'+esc(affected)+'</b><div>'+
          (locate?'<button type="button" data-word="'+esc(i.term)+'" title="选中回答里的这段文字">定位「'+esc(i.term)+'」</button>':
            i.term?'「'+esc(i.term)+'」':'')+esc(i.hint)+'</div></div>';
      }).join('')+'<div class="rr-tools">'+
      (many&&!testing?'<button type="button" data-only>仅选当前商品 · '+esc(label(data.sku))+'</button>':'')+
      (issues.some(i=>i.code==='flight')?'<button type="button" data-example>填入参考答法</button>':'')+'</div>';
    area.hidden=false;
    if(many&&!testing)el('more').open=true;
    area.scrollIntoView({block:'center'});
  }
  function reset(){
    serial++;trial++;reading=busy=started=false;
    beforeExample=null;
    data=entry=pending=null;rows=[];
    el('list').replaceChildren();el('body').hidden=true;el('sku').replaceChildren();
    el('history').textContent=el('preview').textContent=el('result').textContent='';
    for(const id of ['question','questions','text','search'])el(id).value='';
    el('body').inert=false;
  }
  function shortcut(item){
    if(!item.reply_text || ['llm','llm_cached'].includes(item.answer_provider))return '';
    let key=item.rule_key || item.reason || '';
    if(key==='airline_partial')key='airline';
    if(['grounded','link_fact','rule_disabled'].includes(key))key=item.field;
    if(key?.startsWith('missing_'))key='missing';
    const sku=item.rule_sku || item.sku;
    if(!sku || !key)return '';
    return '<button class="rr-shortcut" data-reply-sku="'+esc(sku)+'" data-reply-key="'+esc(key)+
      '" data-reply-question="'+esc(item.text)+'" data-reply-history="'+esc(item.reply_text)+'">'+
      (key==='preset'?'编辑这条预设':key==='airline'?'编辑这条规则 · 登机与托运':'编辑这条规则')+' ›</button>';
  }
  function jump(sku,key,question,history){
    if(!canLeave())return;
    pending={sku,key,question,history};
    if(page==='sec-replies')load();else location.hash='#sec-replies';
  }
  function keyOf(text){return text.normalize('NFKC').replace(/[\s!?。.,，、~～]+/g,'').toLowerCase()}
  function presets(){
    return data.presets.split('\n').filter(Boolean).map((line,i)=>{
      const cut=line.indexOf('='), parts=line.slice(0,cut).split('|').map(q=>q.trim());
      return {key:'preset-'+i,group:'精确预设',mode:'preset',title:parts[0],example:parts.join(' · '),
        questions:parts.join('\n'),text:line.slice(cut+1).trim(),index:i};
    });
  }
  async function read(request,notice=''){
    const id=++serial;reading=started=true;
    el('body').inert=true;el('sku').disabled=el('refresh').disabled=true;
    message('正在读取这款商品的回答…');
    try{
      const sku=request.sku||latest?.card.sku||(await api('/v1/catalog')).products[0]?.sku;
      if(!sku)throw Error('请先到「商品与脚本」添加商品。');
      const out=await api(endpoint,{action:'open',sku});
      if(id!==serial||!authed)return;
      data=out;
      rows=[...data.entries,...presets()];
      el('sku').replaceChildren(...data.products.map(p=>new Option(p.name+' · '+p.sku+'（'+statusName[p.status]+'）',p.sku)));
      el('sku').value=data.sku;
      const filter=['全部回答','只看自定义','只看已关闭',...new Set(data.entries.map(r=>r.group)),'精确预设'];
      el('group').replaceChildren(...filter.map(t=>new Option(t,t)));
      el('search').value='';
      const selected=request.key==='preset'?presets().find(r=>r.questions.split('\n').some(q=>keyOf(q)===keyOf(request.question||''))):
        rows.find(r=>r.key===request.key);
      if(request.key && !selected)notice='原回答已变更或预设已移除，请在左侧搜索问法。';
      const chosen=selected || rows[0];
      el('body').hidden=false;
      choose(chosen,selected?request:null);
      message(notice);
      if(page==='sec-replies' && request.key && innerWidth<=800)el('panel').scrollIntoView({block:'start'});
    }catch(e){
      if(id!==serial)return;
      if(data)el('sku').value=data.sku;
      message(e.message==='not found'||e.message==='HTTP 404'?'当前工作台仍在运行旧版。请先保存其他工作，完整退出并重新启动工作台，再打开规则回答。':e.message,true);
    }finally{
      if(id===serial){
        reading=false;el('body').inert=false;el('sku').disabled=el('refresh').disabled=false;
      }
    }
  }
  function load(){
    if(!pending && (started||reading))return;
    const request=pending||{};pending=null;read(request);
  }
  function list(){
    const term=keyOf(el('search').value),group=el('group').value;
    const visible=rows.filter(r=>(group==='全部回答'||group===r.group||group==='只看自定义'&&r.mode==='custom'||
      group==='只看已关闭'&&r.mode==='mute') && (!term||keyOf([r.title,r.example,r.text,r.default,r.preview,r.key,r.key==='airline'?'登机过安检带上飞机航空公司航司托运':''].join(' ')).includes(term)));
    el('count').textContent='显示 '+visible.length+' 条　·　内置 '+data.entries.length+'　预设 '+(rows.length-data.entries.length);
    let last='';
    el('list').innerHTML=visible.map(r=>{
      const category=r.group!==last?'<div class="rr-divider">'+esc(r.group)+'</div>':'';
      last=r.group;
      return category+'<button class="rr-item" data-item="'+esc(r.key)+'" aria-pressed="'+(entry.key===r.key)+'">'+
        '<span><b>'+esc(r.title)+'</b><i class="rr-'+r.mode+'">'+badges[r.mode]+'</i></span>'+
        '<small>'+esc(r.example)+'</small></button>';
    }).join('') || '<p class="rr-none">没有匹配的回答。试试“登机”“保修”或新建预设。</p>';
  }
  function help(r){
    if(preset()){
      const competing=data.entries.filter(e=>e.first&&e.related.some(q=>q.index===r.index));
      if(competing.length)return '部分问法设置了规则优先，保存此预设不会替换这些规则。请同时检查「'+competing.map(e=>e.title).join('、')+'」。';
      return '预设只用于本商品。按完整问法匹配，正式直播会校验商品资料。';
    }
    const extra={
      airline:'“飞机、航司、登机、托运、过安检”等问法共用此条。需要电池能量和拆装资料，缺少时另用「登机 · 缺少电池资料」。',
      airline_missing:'只有电池能量或拆装说明缺少、过期或不可口播时才用这条。',
      price:'读取有效报价并按问法选套餐。请保留报价变量，指明链接号时另用「指定链接报价」。',
      link_quote:'按本场已核对的链接号、套餐和券后价回答。请保留链接报价变量，实际金额在直播时带入。',
      general:'仅当允许其他问题、模型开启但回答失败时使用。不会覆盖成功生成的答案。',
      grounded_summary:'用本款已核对的整机重量和充电时间组合介绍。具体参数问题有独立规则。',
      missing:'商品某项资料缺失或不可播报时使用，补齐资料后会改用对应参数的回答。',
      need_model:'当有当前商品编号但还没有确认商品时使用。未选任何商品时仍用系统追问。',
    };
    if(extra[r.key])return extra[r.key];
    if(r.key.includes('compare'))return '比较多款时以首个匹配商品的规则为准。对比参数只来自条件一致、可口播的资料。';
    if(r.group==='日常互动')return '按当前商品设置。请在「弹幕接入」允许简单互动或其他问题后使用。';
    if(r.key.startsWith('link_'))return '只在问到具体链接，并且已核对相应商品卡时使用。';
    return '常见问法如“'+r.example+'”。相近问法也可命中。'+(r.variables['资料值']!==undefined?'数值和适用条件取自本款的有效资料。':'');
  }
  function choose(r,source=null){
    entry=r;mode=r.mode;trial++;error('');
    beforeExample=null;el('undo-wrap').hidden=true;
    if(el('status').textContent && document.getElementById('toast').textContent===el('status').textContent){
      document.getElementById('toast').hidden=true;
    }
    el('category').textContent=label(data.sku)+'　/　'+r.group;
    el('title').textContent=r.title;el('usage').textContent=help(r);
    el('history').hidden=!source?.history;
    el('history').textContent=source?.history?'上次实际播报　'+source.history:'';
    el('settings').hidden=el('scope').hidden=el('reset').hidden=el('insert').hidden=preset();
    el('priority').hidden=preset();
    el('first').checked=!!r.first;
    el('related').open=false;
    el('related').hidden=!r.related?.length;
    el('related-title').textContent='另有 '+(r.related?.length||0)+' 种问法设置了精确预设 · 查看并编辑';
    el('related-list').innerHTML=(r.related||[]).map(q=>'<button type="button" data-related="preset-'+q.index+'">'+esc(q.question)+' ›</button>').join('');
    el('question-row').hidden=!preset();
    el('delete').hidden=!preset()||r.index==null;
    el('text').maxLength=preset()?160:280;
    el('text').value=r.text;el('questions').value=r.questions||'';
    el('more').open=false;
    el('targets').innerHTML=data.products.map(p=>'<label><input type="checkbox" value="'+esc(p.sku)+'" '+
      (p.sku===data.sku?'checked disabled':'')+'> '+esc(p.name)+' · '+esc(statusName[p.status])+'</label>').join('');
    el('vars').innerHTML=Object.entries(r.variables||{}).map(([name,value])=>
      '<button type="button" data-insert="'+esc(name)+'" title="'+esc(value||'命中时带入')+'">＋ '+esc(name)+(value&&value.length<14?' · '+esc(value):'')+'</button>').join('');
    el('question').value=source?.question || r.example.split(' · ')[0];
    el('trial').hidden=r.key.startsWith('link_')||['compare','compare_missing','need_model','test_data_in_live'].includes(r.key);
    el('result').hidden=true;
    el('save').textContent=preset()?'保存这条预设':'保存这条规则';
    list();paint();
    const node=el('list').querySelector('[aria-pressed=true]');
    if(node)el('list').scrollTop=Math.max(0,node.offsetTop-el('list').clientHeight/3);
  }
  function paint(){
    const muted=mode==='mute', text=el('text').value;
    el('copy').hidden=muted;
    el('badge').className='rr-'+mode;el('badge').textContent=badges[mode];
    document.querySelectorAll('[data-rr-mode]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.rrMode===mode));
    el('length').textContent=text.length+' / '+el('text').maxLength;
    el('preview-title').textContent=muted?'已选择不回答':'口播预览 · 不会播放';
    const preview=text.replace(/\{([^{}]+)\}/g,(_,key)=>entry.variables?.[key]||'〔'+key+'〕');
    const condition=entry.condition||'';
    const first=el('first').checked;
    el('order').textContent=first?'相同问法将使用本条设置，原预设仍会保留。':'不勾选时，完全相同的问法先用精确预设。勾选会启用自定义。';
    el('preview').textContent=muted?'跳过命中这条规则的提问。'+(first?'相同的预设问法也会跳过。':'已单独设置的精确预设仍然优先。'):
      preset()?text:preview+(condition&&!preview.includes(condition)?condition+'。':'');
    const missing=(entry.missing||[]).map(k=>FIELDS.find(x=>x[0]===k)?.[1]||k);
    let note=missing.length?'缺少可播资料 · '+missing.join('、')+'。补齐后这条规则才能命中。':
      mode==='default'?'修改文字会切到「用我的回答」。模型策略可能影响最终回答。':
      '只对新问题生效。已进入播报队列的回答保持不变。';
    if(entry.key.startsWith('link_'))note='实际链接内容由本场商品卡决定。请在「商品切换」中核对编号和套餐。';
    if(entry.key==='general')note='这条是模型失败时的备用话术，成功生成的答案不会被替换。';
    if(entry.error && !dirty())note='当前自定义用语未通过校验，暂用内置回答。'+entry.error;
    el('detail').textContent=note;
    el('detail').classList.toggle('rr-bad',!!missing.length||!!entry.error&&!dirty());
    const count=targets().length;
    el('only').hidden=count<2;
    el('summary').textContent='应用到 '+count+' 款商品　·　'+(count===1?'仅「'+label(data.sku)+'」　可展开多选':'展开查看已勾选商品');
    el('save-note').textContent=dirty()?'有未保存的修改，保存后用于新问题':'不改变商品资料和循环讲稿';
    el('save').disabled=busy || !dirty();
    el('drop').disabled=busy||!dirty()&&entry.key!=='new';
    el('result').hidden=true;trial++;
  }

  function payload(action){
    return {action,sku:data.sku,key:entry.key,mode,first:el('first').checked,text:el('text').value.trim(),
      revision:data.revision,version:data.version};
  }
  function presetData(remove=false){
    const lines=data.presets?data.presets.split('\n'):[];
    if(remove)lines.splice(entry.index,1);
    else{
      const questions=el('questions').value.split('\n').map(q=>q.trim()).filter(Boolean);
      const text=el('text').value.trim();
      if(!questions.length || questions.some(q=>/[=|]/.test(q))||!text||/[\r\n]/.test(text))
        throw Error('请逐行填写问法，问法里不使用 = 和 |，回答请写在一行内。');
      lines[entry.index??lines.length]=questions.join('|')+' = '+text;
    }
    return lines.join('\n');
  }
  async function save(remove=false){
    if(busy||reading||!data||!entry)return;
    error('');
    const req=payload(preset()?'presets':'save');
    let key=entry.key;
    try{
      if(preset()){
        if(DigiDrafts.get('preset',data.sku))throw Error('「弹幕接入」还有这款商品的预设草稿，请先保存或放弃那份修改。');
        if(remove && !confirm('仅从「'+label(data.sku)+'」删除这条预设？内置规则会继续生效。'))return;
        req.presets=presetData(remove);
        if(remove)key='';
        else if(key==='new')key='preset-'+presets().length;
      }else{
        req.targets=targets();
        if(req.targets.length>1 && data.checks){
          busy=true;el('body').inert=true;el('sku').disabled=el('refresh').disabled=true;
          const current=serial;
          await api(endpoint,{...req,action:'check'});
          if(current!==serial||!authed||page!=='sec-replies')return;
        }
        if(req.targets.length>1 && !confirm('将「'+entry.title+'」的设置写入以下商品，覆盖各自原有的这条规则。确认保存吗？\n'+
          req.targets.map(label).join('、')))return;
      }
      busy=true;el('body').inert=true;el('sku').disabled=el('refresh').disabled=true;
      const id=serial;
      await api(endpoint,req);
      if(id!==serial || !authed)return;
      const msg=remove?'已删除本商品的预设。':'已保存 · '+(req.targets||[data.sku]).map(label).join('、')+'。新问题将使用新设置。';
      busy=false;
      await read({sku:req.sku,key},msg);
      refresh();
      feedback(msg);
    }catch(e){showIssues(e)}
    finally{
      busy=false;
      if(!reading){el('body').inert=false;el('sku').disabled=el('refresh').disabled=false}
    }
  }
  async function test(){
    if(busy||reading)return;
    error('');
    const rev=++trial, id=serial;
    const body=payload('try');
    body.question=el('question').value.trim();
    try{
      if(preset())body.presets=presetData();
      const r=await api(endpoint,body);
      if(rev!==trial||id!==serial)return;
      const match=rows.find(row=>row.key===r.key);
      const title=r.reason==='preset'?'精确预设':match?.title||(r.action==='silent'?'未回答':'未命中本条');
      const outcome=r.reason==='rule_disabled'?'这条规则已关闭，本次不回答。':r.text||'未匹配可播内容。';
      const via=r.model?'直播时会先尝试模型，这里只展示本地备用回答。':'';
      el('result').hidden=false;
      el('result').innerHTML='<strong>命中 · '+esc(title)+'</strong><p>'+esc(outcome)+'</p><small>'+esc(via)+'</small>';
      el('result').scrollIntoView({block:'nearest'});
    }catch(e){if(rev===trial&&id===serial)showIssues(e,true)}
  }
  function mount(){
    document.addEventListener('click',e=>{
      const node=e.target.closest('[data-reply-sku],[data-replies-for]');
      if(node){
        const d=node.dataset;
        jump(d.replySku||document.getElementById(d.repliesFor)?.value,d.replyKey,d.replyQuestion,d.replyHistory);
      }
    });
    el('sku').onchange=()=>{
      if(canLeave())read({sku:el('sku').value,key:preset()?null:entry.key});
      else el('sku').value=data.sku;
    };
    el('refresh').onclick=()=>{if(canLeave())read({sku:data?.sku,key:entry?.key})};
    el('search').oninput=el('group').onchange=list;
    el('list').onclick=e=>{
      const button=e.target.closest('[data-item]');
      if(!button||button.dataset.item===entry.key||!canLeave())return;
      choose(rows.find(r=>r.key===button.dataset.item));
      if(innerWidth<=800)el('panel').scrollIntoView({block:'start'});
    };
    el('new').onclick=()=>{
      if(!canLeave())return;
      choose({key:'new',group:'精确预设',title:'新建预设',text:'',questions:'',mode:'preset',example:''});
      el('questions').focus();
    };
    function changeMode(next){
      if(next==='default'){
        if(mode!=='default'&&el('text').value!==entry.default&&!confirm('恢复为系统内置回答？点保存后才会生效。'))return;
        el('text').value=entry.default;
        el('first').checked=false;
      }
      mode=next;error('');paint();
    }
    el('settings').onclick=e=>{const b=e.target.closest('[data-rr-mode]');if(b)changeMode(b.dataset.rrMode)};
    el('reset').onclick=()=>changeMode('default');
    el('vars').onclick=e=>{
      const b=e.target.closest('[data-insert]');
      if(!b)return;
      const text=el('text'),word='{'+b.dataset.insert+'}';
      if(text.value.length+word.length+text.selectionStart-text.selectionEnd>text.maxLength)return error('回答长度超出上限，请先删减一些文字。');
      text.focus();text.setRangeText(word,text.selectionStart,text.selectionEnd,'end');
      changeMode('custom');
    };
    el('text').oninput=el('questions').oninput=()=>{
      if(!preset())mode='custom';
      error('');paint();
    };
    el('targets').onchange=()=>{error('');paint()};
    el('only').onclick=onlyCurrent;
    el('error').onclick=e=>{
      const b=e.target.closest('button');
      if(!b)return;
      if(b.hasAttribute('data-only'))return onlyCurrent();
      if(b.dataset.word)return selectTerm(b.dataset.word);
      if(b.hasAttribute('data-example')){
        beforeExample={text:el('text').value,mode};
        el('text').value=entry.key==='airline'?'{商品名}的电池是{电池能量}，电池{拆装说明}。能否携带，请提前向所乘航司确认。':'能否携带，请提前向所乘航司确认。';
        el('undo-wrap').hidden=false;
        changeMode('custom');
        el('text').scrollIntoView({block:'center'});
      }
    };
    el('undo').onclick=()=>{
      if(!beforeExample)return;
      el('text').value=beforeExample.text;mode=beforeExample.mode;
      beforeExample=null;el('undo-wrap').hidden=true;error('');paint();
    };
    el('first').onchange=()=>changeMode(mode==='default'?'custom':mode);
    el('related-list').onclick=e=>{
      const b=e.target.closest('[data-related]');
      if(b&&canLeave())choose(rows.find(r=>r.key===b.dataset.related));
    };
    el('save').onclick=()=>save();
    el('delete').onclick=()=>save(true);
    el('drop').onclick=()=>choose(entry.key==='new'?rows[0]:entry);
    el('test').onclick=test;
    el('question').oninput=()=>{trial++;el('result').hidden=true};
    el('question').onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing)test()};
  }
  return {load,mount,reset,shortcut};
})();
