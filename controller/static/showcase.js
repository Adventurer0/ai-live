/* 弹幕点播。编辑草稿与平台授权分离，只有本场核对按钮会启用真实切卡。 */
const Showcase = (() => {
  const el = id => document.getElementById('sh-' + id);
  const bridge = window.chrome?.webview;
  const draft = () => DigiDrafts.get('shop');
  let detail, state, form, tab='links', busy=false, conflict=false, serial=0, message='';
  let shelfStamp='',selectedSku='',library=null,clipRequest=0;
  let reference=null,requested=false;
  let reviewedNotice='';
  let checking=null;
  const pendingCoupons=new Map(); // 本场人工回执不写入本机草稿或参考清单
  const dirty = () => !!draft() || !form?.revision;
  const labels = {off:'未启用',idle:'本场已启用',switching:'等待讲解卡',returning:'正在回切',video:'等待画面',
    speaking:'点播讲解中',holding:'等待续播',attention:'请人工核对'};
  const groups = () => [...new Set((form?.links || []).map(r=>r.sku).filter(Boolean))];
  const options = (values, selected) => values.map(([v,label]) =>
    '<option value="'+esc(v)+'"'+(v===selected?' selected':'')+'>'+esc(label)+'</option>').join('');
  const name = sku => detail.catalog[sku]?.name || sku;
  function reset(){
    reviewedNotice='';
    pendingCoupons.clear();checking=null;el('coupon').close();
    serial++; detail=state=form=null; conflict=busy=false; message='';
    $('sh').hidden=true; el('live').hidden=true; el('verify').checked=false;
    el('m-id').value=el('m-note').value=el('input').value=''; el('m-verify').checked=false;
    el('result').hidden=true; el('legacy').hidden=false;
    tab='links';shelfStamp=selectedSku='';library=null;clipRequest++;
    reference=null;requested=false;el('ref-file').value='';
  }
  function tabs(next){
    tab=next;
    document.querySelectorAll('[data-sh-tab]').forEach(b=>{
      const current=b.dataset.shTab===tab;
      b.setAttribute('aria-pressed',String(current));
      el(b.dataset.shTab).hidden=!current;
    });
    el('edit').hidden=tab==='check';
    if(tab==='video'&&detail&&form)drawPlaylist();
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
  const byNo = n => form.links.find(b=>b.number===n);
  function reviewBanner(){
    const panel=el('reviews');
    const html=groups().map(sku=>{
      const p=detail.catalog[sku];
      if(!p)return '';
      const price=!p.quotes.length;
      const today=catalog?.today;
      if(!price && p.ready && (p.script_permanent||!today||p.script_until>today))return '';
      const reason=price?'缺少有效报价':p.ready&&p.script_until===today?'正式稿今天到期':
        p.script_until&&p.script_until<today?'正式稿已于 '+p.script_until+' 到期':'正式稿待核对';
      return '<div><span><strong>'+esc(p.name)+'</strong> · '+esc(reason)+'</span>'+
        '<button type="button" data-fix="'+(price?'price':'script')+'" data-sku="'+esc(sku)+'">'+
        (price?'填写报价':'核对正式稿')+' ›</button></div>';
    }).join('');
    if(panel.innerHTML!==html)panel.innerHTML=html;
    panel.hidden=!html||state.armed;
  }
  function goFix(kind,sku){
    // 返回时恢复所有链接、短讲和视频。核价凭据只保留在本场内存中。
    if(!draft())DigiDrafts.update('shop','',structuredClone(form),form.revision);
    el('verify').checked=false;
    openCorrection(kind,sku);
    return true;
  }
  function checkFields(error=''){
    if(!form||state.armed||page!=='sec-switch')return false;
    const guide=(tab,field,text)=>{
      tabs(tab);
      note(text,true);
      pointAt(field,text);
      return true;
    };
    if(!Number.isInteger(form.seconds)||form.seconds<5||form.seconds>180)
      return guide('talks',el('seconds'),'最短讲解时长请填 5 到 180 之间的整数秒。');
    const seen=new Set();
    for(const [i,b] of form.links.entries()){
      const n=b.number,p=detail.catalog[b.sku];
      const field=k=>el('lines').querySelector('[data-row="'+i+'"] [data-field="'+k+'"]');
      if(!Number.isInteger(n)||n<1||n>999||seen.has(n))
        return guide('links',field('number'),seen.has(n)?n+' 号重复，请改成未使用的编号或移除重复行。':'请填写 1 至 999 的链接号。');
      seen.add(n);
      if(!p)return guide('links',field('sku'),n+' 号请先选择已启用的商品。');
      if(!p.quotes.length)return goFix('price',b.sku);
      if(!p.quotes.some(q=>q.quote===b.quote))
        return guide('links',field('quote'),n+' 号请从商品资料中选择对应套餐的有效报价。');
      if(!p.ready || (!p.script_permanent && catalog?.today && p.script_until<catalog.today) ||
          error.includes('核对「'+p.name+'」的正式稿'))return goFix('script',b.sku);
      if(!form.talks[b.sku]?.trim() || error.includes('「'+p.name+'」需要 1 到 280 字')){
        const text=[...el('scripts').querySelectorAll('textarea')].find(t=>t.dataset.sku===b.sku);
        return guide('talks',text,'请为「'+p.name+'」填写 1 到 280 字的共用短讲，只写卖点，不写链接、价格和联系方式。');
      }
      const row=state.observed?.find(o=>o.number===n);
      if(row && b.product_id && b.product_id!==row.id){
        const target=el('shelf').querySelector('[data-shelf="'+n+'"]');
        const input=target?.querySelector('[data-coupon],[data-confirm-id]')||target?.querySelector('[data-bind="quote"]');
        return guide('links',input||field('quote'),n+' 号商品 ID 已变化。请核对新套餐和报价，再确认匹配。');
      }
    }
    return false;
  }
  function reviewed(sku,until){
    reviewedNotice='「'+name(sku)+'」正式稿'+(until?'已核对至 '+until:'长期有效')+'。请核对链接、报价和短讲，再点「保存点播配置」。';
    tab='links';
  }
  const cents = v => /^\d{1,9}(?:\.\d{1,2})?$/.test(v) ? Math.round(Number(v)*100) : NaN;
  const amount = q => cents(String(q||'').match(/(\d+(?:\.\d{1,2})?)\s*元/)?.[1]);
  const yuan = v => String(v/100);
  const findOffer = (quote,row) => Number.isFinite(amount(quote)) && (!row.price || amount(quote)===cents(row.price));
  const priceLabel = o => o.priceKind==='pair'?'请核对 ¥'+o.price+'、¥'+o.originalPrice:
    !o.price?'未读到明确价格':(o.priceKind==='coupon'?'券后 ':'')+'¥'+o.price+
      (o.priceKind==='from'?' 起':o.priceKind==='promotion'?' 活动价':'');
  const sameBinding = (a,b) => !!a && !!b && ['number','product_id','sku','quote'].every(k=>a[k]===b[k]);
  function couponFor(o,b){
    if(!b||b.product_id!==o.id||offlineRows())return null;
    const check=pendingCoupons.get(o.number);
    if(sameBinding(check,b)&&check.read_id===state.read_id)return check;
    return sameBinding(detail.settings.links.find(l=>l.number===o.number),b) && state.coupons?.[o.number] || null;
  }
  const matchedRow=(o,b)=>!!(b && b.product_id && b.product_id===o.id && (couponFor(o,b) ||
    (!['unknown','from','pair'].includes(o.priceKind)&&findOffer(b.quote,o))));
  const couponLabel=c=>'原价 ¥'+c.original+' − 券 ¥'+c.discount+' = 券后 ¥'+c.final;
  function calculateCoupon(reset=true){
    if(!checking)return;
    if(reset)el('coupon-verified').checked=false;
    const {row:o,read}=checking;
    const original=cents(el('original').value), discount=cents(el('discount').value), final=amount(el('coupon-quote').value);
    let error='';
    if(!read||read!==state.read_id||state.armed||conflict)error='货架已过期或配置有更新，请重新读取后核对';
    else if(!(final>0))error='请选择有效的商品和券后报价';
    else if(!(original>final))error='原价应高于券后报价，请核对套餐';
    else if(o.priceKind!=='fixed' && o.price && cents(o.price)!==final)error='所选报价与页面金额不符';
    else if(!(discount>0) || original-discount!==final)error='原价减优惠券应为 ¥'+yuan(final)+'，请核对金额';
    const out=el('equation');
    out.classList.toggle('error',!!error);
    out.textContent=error||couponLabel({original:yuan(original),discount:yuan(discount),final:yuan(final)});
    el('coupon-ok').disabled=!!error||!el('coupon-verified').checked||busy;
    return !el('coupon-ok').disabled;
  }
  function fillDiscount(){
    const delta=cents(el('original').value)-amount(el('coupon-quote').value);
    el('discount').value=delta>0?yuan(delta):'';
    calculateCoupon();
  }
  function fillOffers(){
    const o=checking.row,b=byNo(o.number),sku=el('coupon-sku').value;
    const quotes=detail.catalog[sku]?.quotes||[];
    const pick=quotes.find(q=>o.price && findOffer(q.quote,o) && o.priceKind!=='fixed') ||
      quotes.find(q=>q.number===o.number) || quotes.find(q=>b?.sku===sku&&b.product_id===o.id&&b.quote===q.quote);
    el('coupon-quote').innerHTML=options([['','选择报价'],...quotes.map(q=>[q.quote,q.quote])],pick?.quote||'');
    fillDiscount();
  }
  async function openCoupon(o){
    if(offlineRows()||state.armed||!o.id)return;
    if(!state.coupons){note('请重启工作台加载券后价核对功能。',true);return}
    if(!state.read_id){
      await command('read');
      if(!state?.read_id||state.armed)return;
      const current=state.observed.find(r=>r.number===o.number);
      if(current?.id!==o.id){note('货架已变化，请重新选择商品。',true);return}
      o=current;
    }
    if(!['pair','unknown','fixed','coupon'].includes(o.priceKind)){note('货架价格已更新，请核对最新金额。',true);return}
    const b=byNo(o.number),c=couponFor(o,b), products=Object.entries(detail.catalog);
    checking={row:o,read:state.read_id};
    el('coupon-title').textContent=o.number+' 号 · 核对券后价';
    el('coupon-item').textContent=o.title+'\nID '+o.id+'　'+priceLabel(o)+
      (b?.product_id && b.product_id!==o.id?'\n将替换旧绑定 '+b.product_id+' · '+b.quote:'');
    el('coupon-hint').textContent=(['unknown','fixed'].includes(o.priceKind)?
      '页面没有显示可核实的券后金额。本场仅人工核价，不能自动切卡。':'只在本场有效，换场或金额变化后需重新核对。')+' 确认后请保存点播配置。';
    el('coupon-sku').innerHTML=options([['','选择商品'],...products.map(([k,v])=>[k,v.name])],
      b?.sku||(products.length===1?products[0][0]:''));
    const original=o.originalPrice||(o.priceKind==='fixed'?o.price:'');
    el('original').readOnly=!!original;
    el('original').value=original||c?.original||'';
    fillOffers();
    el('coupon').showModal();
  }
  function acceptCoupon(){
    if(!calculateCoupon(false))return;
    const {row:o,read}=checking,sku=el('coupon-sku').value,quote=el('coupon-quote').value;
    const b={number:o.number,product_id:o.id,sku,quote};
    const check={...b,verified:true,read_id:read,original:el('original').value,
      discount:el('discount').value,final:yuan(amount(quote)),manual:['fixed','unknown'].includes(o.priceKind)};
    pendingCoupons.set(o.number,check);
    form.links=form.links.filter(r=>r.number!==o.number).concat(b).sort((x,y)=>x.number-y.number);
    form.talks[sku]??=detail.catalog[sku].sample;
    el('coupon').close();checking=null;shelfStamp='';editLines();change();
    note(o.number+' 号已核对，'+couponLabel(check)+'。请点「保存点播配置」。');
  }
  // 参考文件只能为本机编辑提供选项。禁止将文件内容写回接收状态、授权凭证或本场核对页。
  const offlineRows = () => !state?.observed?.length && !state?.armed && reference;
  const editorRows = () => offlineRows()?.rows || state?.observed || [];
  function safeRows(list){
    if(!Array.isArray(list)||!list.length||list.length>200)throw Error();
    const no=new Set(),ids=new Set();
    return list.map(({number,id,title,price,priceKind,originalPrice})=>{
      if(!Number.isSafeInteger(number)||number<1||number>999||no.has(number)||ids.has(id)||
         typeof id!=='string'||!/^[\w.-]{1,96}$/.test(id)||typeof title!=='string'||!title.trim()||
         title.length>180||/[\x00-\x1f\u202a-\u202e\u2066-\u2069]/.test(title))throw Error();
      no.add(number);ids.add(id);
      priceKind=priceKind??(price?'fixed':'unknown');
      originalPrice=originalPrice??'';
      const money=s=>typeof s==='string'&&/^\d{1,9}(?:\.\d{1,2})?$/.test(s);
      if(!['fixed','promotion','coupon','pair','from','unknown'].includes(priceKind)||
         (priceKind==='unknown'?price!=='':!money(price))||
         (priceKind==='pair'&&!originalPrice)||
         (originalPrice!==''&&(!money(originalPrice)||!['promotion','coupon','pair'].includes(priceKind)||+originalPrice<=+price)))throw Error();
      return {number,id,title,price,priceKind,originalPrice};
    }).sort((a,b)=>a.number-b.number);
  }
  async function readReference(){
    const input=el('ref-file'),file=input.files?.[0],request=serial;
    input.value='';
    if(!file||busy||!form||state.armed||state.observed?.length)return;
    try{
      if(file.size>512*1024)throw Error();
      const data=JSON.parse((await file.text()).replace(/^\uFEFF/,''));
      if(data.format!=='DigiLive-shelf-1')throw Error();
      const rows=safeRows(data.rows);
      if(request!==serial||!authed||!form||busy||state.armed||state.observed?.length)return;
      reference={name:file.name,rows};shelfStamp='';el('verify').checked=false;
      note();controls();
    }catch(e){if(request===serial)note('无法读取这份清单。请选择 DigiLive 导出的商品清单，最多 200 件、512 KB。',true)}
  }
  function exportReference(){
    if(busy||!state?.observed?.length||!state.read_id||state.armed)return;
    try{
      const data={format:'DigiLive-shelf-1',rows:safeRows(state.observed)};
      const link=document.createElement('a');
      link.download='DigiLive-货架-'+new Date().toISOString().slice(0,10)+'.json';
      link.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
      document.body.append(link);link.click();link.remove();
      setTimeout(()=>URL.revokeObjectURL(link.href),30000);
    }catch(e){note('这份货架缺少可核对的商品 ID 或价格，无法导出。',true)}
  }
  function readWhenReady(){
    if(page!=='sec-switch'||tab!=='links'||requested||busy||!authed||!form||
       !state?.connected||state.armed||state.observed?.length||state.read_id||
       el('edit').contains(document.activeElement))return;
    requested=true;
    command('read');
  }
  function drawShelf(){
    if (!form || !state) return;
    const offline=offlineRows(),rows=editorRows();
    el('shelf-title').textContent=offline?'离线参考货架':'本场货架';
    el('ref-open').hidden=!!state.observed?.length;
    el('ref-clear').hidden=!offline;
    el('ref-save').hidden=!state.observed?.length||!state.read_id;
    el('reference').hidden=!!state.observed?.length&&!state.read_id;
    el('reference').classList.toggle('is-offline',!!offline);
    el('file-note').textContent=offline?offline.name+' · 仅供编辑。需重新读取本场货架才能核对和授权。':
      !rows.length?(state.connected?'读取仅用于核对商品，不会点击讲解。':'登录接通后可直接读取，也可先载入本机清单。'):'清单只包含商品编号、标题、ID 和页面价格。';
    el('sync-list').disabled=busy||!state.connected||state.armed;
    el('shelf-panel').hidden=state.armed;
    const key=JSON.stringify([!!offline,rows,form.links,form.video.playlists,form.video.folder,detail.catalog,detail.video.files,state.read_id,state.coupons,form.revision]);
    if(shelfStamp===key) return;
    shelfStamp=key;
    const verified=rows.filter(o=>matchedRow(o,byNo(o.number))).length;
    el('shelf-count').textContent=rows.length?'共 '+rows.length+' 件 · '+(offline?'已选 ':'已匹配 ')+verified+' 件'+(!offline&&!state.read_id&&!state.armed?' · 列表待刷新':''):'只读取，不操作讲解';
    const skuList=Object.entries(detail.catalog).map(([k,p])=>[k,p.name+(p.ready?'':' · 待核稿')]);
    el('shelf').innerHTML=rows.map(o=>{
      const n=o.number,b=byNo(n),product=b && detail.catalog[b.sku], moved=!!b?.product_id&&b.product_id!==o.id;
      const matched=b && !moved && findOffer(b.quote,o);
      const fixed=!['from','unknown','pair'].includes(o.priceKind);
      const ok=matchedRow(o,b),c=couponFor(o,b);
      const canCheck=!offline&&o.id&&(['unknown','pair'].includes(o.priceKind)||o.priceKind==='coupon'&&o.originalPrice||
        o.priceKind==='fixed'&&b?.quote&&cents(o.price)>amount(b.quote));
      const conflict=ok?'':moved?'商品 ID 变化':!fixed?(o.priceKind==='from'?'起价 · 仅人工':'需人工核价'):b&&!matched&&b.quote?'报价不符':b&&!ok?'待确认':'';
      const playlist=product?form.video.playlists?.[b.sku]:null;
      const length=product?(playlist??detail.video.files?.[b.sku]??[]).length:0;
      const liveClass=conflict&&b?' is-conflict':ok?' is-bound':'';
      const quotes=(product?.quotes||[]).map(v=>[v.quote,v.quote+(findOffer(v.quote,o)||c&&v.quote===b.quote?'':' · 价不同')]);
      return '<div class="shelf-row'+liveClass+'" data-shelf="'+n+'">'+
        '<div class="shelf-no"><b>'+n+'</b><small>'+(o.active?'讲解中':'号链接')+'</small></div>'+
        '<div class="shelf-name"><strong>'+esc(o.title)+'</strong><small>'+(o.id?'ID '+esc(o.id):'无商品 ID')+'</small>'+
        (c?'<span>'+esc(couponLabel(c))+'</span>':
          '<span class="'+(!fixed?'shelf-unpriced':'')+'">'+esc(priceLabel(o))+'</span>'+(fixed&&o.originalPrice?' <del>¥'+esc(o.originalPrice)+'</del>':''))+'</div>'+
        '<div class="shelf-pair"><label><span>本机商品</span><select aria-label="'+n+'号本机商品" data-bind="sku">'+
        options([['','不绑定'],...skuList],b?.sku||'')+'</select></label><label><span>已核对报价</span>'+
        '<select aria-label="'+n+'号报价" data-bind="quote" '+(!product?'disabled':'')+'>'+
        options([['','选择报价'],...quotes],b?.quote||'')+'</select></label></div>'+
        '<div class="shelf-options"><small>'+(ok?(offline?'待现场复核':c?.read_id?'已核价 · 待保存':c?.manual?'已核价 · 仅人工':c?'本场已核价':'已匹配'):esc(conflict||'未绑定'))+'</small>'+
        (canCheck?'<button type="button" data-coupon>'+(c?'重新核价':'核对券后价')+'</button>':'')+
        (b&&o.id&&!ok&&fixed&&!canCheck&&findOffer(b.quote,o)?'<button type="button" data-confirm-id>'+(offline?'选作参考':moved?'重新匹配':'确认匹配')+'</button>':'')+
        (product?'<button type="button" data-pick-video>'+ (playlist?'自选':'视频')+' · '+length+' 条</button>':
        '<a href="#sec-studio">录入商品 ›</a>')+'</div></div>';
    }).join('');
    el('shelf').hidden=!rows.length;
  }
  function editShelf(event){
    const row=event.target.closest('[data-shelf]');
    if(!row||busy||state.armed)return;
    const n=Number(row.dataset.shelf),o=editorRows().find(r=>r.number===n);
    if(!o)return;
    let b=byNo(n);
    if(event.target.closest('[data-coupon]')){openCoupon(o);return}
    if(event.target.closest('[data-pick-video]') && b){
      selectedSku=b.sku;tabs('video');drawPlaylist();listVideos();return;
    }
    if(event.target.closest('[data-confirm-id]')&&b&&o.id&&findOffer(b.quote,o)){
      if(b.product_id && b.product_id!==o.id && !confirm(n+' 号商品 ID 已变更。确认将「'+name(b.sku)+'」匹配到「'+o.title+'」（ID '+o.id+'）？'))return;
      b.product_id=o.id;
    }else if(event.target.dataset.bind==='sku'){
      const sku=event.target.value, product=detail.catalog[sku];
      form.links=form.links.filter(l=>l.number!==n);
      if(product){
        const choices=product.quotes.filter(q=>findOffer(q.quote,o));
        const quote=choices.length===1 && o.price ? choices[0].quote : '';
        b={number:n,sku,quote,product_id:o.id};
        form.links.push(b);
        form.links.sort((x,y)=>x.number-y.number);
        form.talks[sku]??=product.sample;
      }
    }else if(event.target.dataset.bind==='quote'&&b){
      b.quote=event.target.value;
      if(o.id&&!b.product_id&&findOffer(b.quote,o)) b.product_id=o.id;
    }else return;
    pendingCoupons.delete(n);editLines();change();
  }
  function drawPlaylist(){
    if(!form || !detail) return;
    const ids=Object.keys(detail.catalog);
    if(!ids.includes(selectedSku))selectedSku=ids.includes(latest?.card?.sku)?latest.card.sku:ids[0];
    const sku=selectedSku, list=form.video.playlists?.[sku];
    el('clip-sku').innerHTML=options(ids.map(k=>[k,name(k)+' · '+k]),sku);
    el('clip-sku').disabled=!sku;
    el('auto-clips').disabled=!sku||!list;
    const clips=list??(form.video.folder===detail.settings.video.folder?detail.video.files?.[sku]:[])??[];
    const linked=form.links.filter(b=>b.sku===sku).map(b=>b.number+' 号').join('、')||'尚未绑定链接';
    el('clip-state').textContent=!sku?'请先启用商品':linked+' · '+(list?'手动顺序':'按商品名自动匹配')+' · '+clips.length+' 条';
    el('clip-order').innerHTML=clips.map((file,i)=>'<div><span><b>'+(i+1)+'</b>'+esc(file)+
      (library!==null&&!library.includes(file)?' （已缺失）':'')+'</span><div>'+
      '<button type="button" aria-label="上移第'+(i+1)+'条" data-move="'+i+'" data-step="-1" '+(!i?'disabled':'')+'>↑</button>'+
      '<button type="button" aria-label="下移第'+(i+1)+'条" data-move="'+i+'" data-step="1" '+(i===clips.length-1?'disabled':'')+'>↓</button>'+
      '<button type="button" data-delete-clip="'+i+'">移除</button></div></div>').join('') ||
       '<p class="hint">暂无视频。启用输出后，无可用视频时显示中性底。</p>';
    const q=el('clip-search').value.trim().toLowerCase();
    const choices=(library||[]).filter(f=>f.toLowerCase().includes(q));
    el('clip-available').innerHTML=choices.map(file=>'<label><input type="checkbox" value="'+esc(file)+'" '+
      (clips.includes(file)?'checked ':'')+(!sku?'disabled':'')+'><span>'+esc(file)+'</span></label>').join('')||
      '<p class="hint">'+(library===null?'选择素材目录后，点击「读取视频」。':q?'未找到匹配文件。':'目录里还没有视频，可放入 MP4、MOV、MKV 等文件。')+'</p>';
  }
  function changePlaylist(fn){
    if(!form || !selectedSku || state.armed || busy)return;
    const p=form.video.playlists??={};
    const clips=p[selectedSku]??(form.video.folder===detail.settings.video.folder?detail.video.files?.[selectedSku]:[])??[];
    const next=[...clips];fn(next);
    p[selectedSku]=next;drawPlaylist();change();
  }
  async function listVideos(){
    const seq=++clipRequest,folder=form?.video.folder;
    if(!folder){library=[];drawPlaylist();return}
    el('clip-list').disabled=true;
    try{
      const result=await api('/v1/showcase',{action:'list_video',folder});
      if(seq!==clipRequest||!form||form.video.folder!==folder)return;
      library=result.files;drawPlaylist();
    }catch(err){
      if(seq===clipRequest)note(err.message,true);
    }finally{if(seq===clipRequest)el('clip-list').disabled=false}
  }
  function setFolder(value){
    if(value===form.video.folder)return;
    form.video.folder=value;library=null;
    // 不将旧目录里手选的文件名带到另一个目录，防止同名错片。
    form.video.playlists={};clipRequest++;el('clip-list').disabled=false;
  }
  function updateFilm(){
    const video=form.video;
    drawPlaylist();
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
        esc(bound)+' 共用 · '+esc(p?.ready ? (p.script_permanent?'讲稿长期有效':'讲稿有效至 '+p.script_until) : '请先核对正式讲稿')+'</label>'+
        '<textarea id="sh-text-'+i+'" data-sku="'+esc(sku)+'" maxlength="280" rows="4" placeholder="只填写卖点，不写链接号或价格">'+
        esc(form.talks[sku]||'')+'</textarea></div>';
    }).join('') || '<p class="hint">请先添加链接和商品。</p>';
    el('m-link').innerHTML=options([['','选择已核对的链接'],...form.links.map(r=>[r.number,r.number+' 号 · '+name(r.sku)+' · '+r.quote])],'');
  }
  function reconcile(){
    if(!form || !state) return;
    drawShelf();
    const issues=Object.values(state.conflicts||{});
    const warnings=[...new Set([...issues,...Object.values(state.script_warnings||{})])];
    const headline=el('warning');
    headline.hidden=!warnings.length;
    headline.textContent=warnings.length?'已保存配置需核对　'+warnings.join('。'):'';
    const observed=state.observed || [];
    const lines=observed.filter(o=>form.links.some(b=>b.number===o.number));
    const html=observed.map(o=>{
      const b=form.links.find(r=>r.number===o.number);
      const c=couponFor(o,b);
      const label=b ? name(b.sku)+' · '+b.quote+(c?' · '+couponLabel(c):'') : '未绑定，不参与点播';
      const result=c?.manual?badge('仅人工','warn'):state.conflicts?.[o.number]?badge('待核对','warn'):o.active ? badge('讲解中','ok') : o.canStart ? badge('可讲解') : badge('不可用','warn');
      return '<div><strong>'+o.number+' 号</strong><span>'+esc(o.title)+' · '+esc(priceLabel(o))+(o.id?' · ID '+esc(o.id):'')+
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
      else if(warnings.length){issue=warnings[0];remedy='核对货架';target='links'}
      else if(lines.some(o=>couponFor(o,byNo(o.number))?.manual)){issue='助手未显示可核实的券后金额。请重新读取货架，或使用人工讲解。';remedy='核对货架';target='links'}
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
    el('arm').disabled=busy || warnings.length>0 || dirty() || conflict || !el('verify').checked || !state.read_id ||
      !state.connected || !state.video.ready || !form.video.enabled || !lines.length ||
      missing.length>0 || !lines.some(r=>r.active) || lines.some(r=>couponFor(r,byNo(r.number))?.manual||!(r.active||r.canStart));
  }
  function controls(){
    if(!state || !form) return;
    reviewBanner();
    const active=state.armed||!!state.dual?.armed;
    el('edit').disabled=active || busy;
    el('actions').hidden=active;
    el('disable').hidden=!state.armed;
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
      !form.video.enabled ? '视频号单端自动切卡前请开启背景输出' : '配置已保存 · 每场单独授权';
    reconcile();
  }
  function live(data){
    if(!data) return;
    const old=state;
    state=data;
    if(old && old.read_id!==data.read_id){
      if(pendingCoupons.size)note('货架已刷新或过期，尚未保存的券后价需要重新核对。',true);
      pendingCoupons.clear();shelfStamp='';
      if(checking)calculateCoupon();
    }
    if(!data.connected)requested=false;
    if(data.armed||data.observed?.length){reference=null;requested=true}
    const n=data.current, v=data.video, active=data.armed;
    const nameOfPhase=labels[data.phase] || '未启用';
    const status=v.phase==='off'?'未开启':v.phase==='loading'?'正在加载':!v.output?'等待画面回执':
      v.phase==='neutral'?'中性底':(v.clip || '播放中');
    if(active)$('mode').textContent='助手实切 · 本场已授权';
    if(!active && old?.armed)$('mode').textContent=latest?.mode==='live'?'直播模式':'本机演练';
    const caution=data.script_warnings?.[latest?.card?.sku] || Object.values(data.conflicts||{})[0];
    el('live').hidden=page==='sec-switch' || !(caution||active || data.phase==='attention');
    el('live').classList.toggle('sh-error',!!caution||data.phase==='attention');
    el('live').textContent=(active?'弹幕点播 · ':'')+(caution || data.message || nameOfPhase)+
      (active?'　背景 '+status+(data.queue.length?'　排队 '+data.queue.map(i=>i+' 号').join('、'):''):'')+'　查看商品切换 ›';
    const review=page==='sec-live' && !active && latest?.card?.needs_review;
    el('live').href=review?'#sec-studio':'#sec-switch';
    if(review){
      el('live').hidden=false;
      el('live').classList.add('sh-error');
      el('live').textContent='「'+(latest.card.name||latest.card.sku)+'」正式稿未核对或已过期　核对正式稿 ›';
    }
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
    const beforeFolder=form?.video?.folder;
    form=structuredClone(rec?.value || saved);
    if(beforeFolder!==form.video.folder){library=null;clipRequest++;el('clip-list').disabled=false}
    form.video.playlists??={};
    shelfStamp='';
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
      if(reviewedNotice){
        note(reviewedNotice);reviewedNotice='';
        requestAnimationFrame(()=>el('alert').scrollIntoView({block:'center'}));
      }else readWhenReady();
    }catch(err){if(id===serial)feedback('点播设置读取失败 · '+err.message,true)}
  }
  async function command(action,other={}){
    if(busy || !detail)return;
    clearFieldIssue();
    if(['save','arm','plan'].includes(action) && checkFields())return;
    const id=++serial;
    if(action==='read')requested=true;
    busy=true;note(action==='read'?'正在读取本场货架…':'');controls();
    const commit=DigiDrafts.snapshot('shop');
    try{
      const body={...other,action,revision:form.revision};
      if(action==='save' && pendingCoupons.size){
        body.read_id=state.read_id;
        body.coupon_checks=[...pendingCoupons.values()].filter(c=>c.read_id===state.read_id&&sameBinding(c,byNo(c.number)));
      }
      const out=await api('/v1/showcase',body);
      if(id!==serial||!authed)return;
      if(action==='plan'){
        el('result').hidden=false;
        el('result').textContent=(out.switch?'会切卡 · ':'')+out.plan+'　预览未操作平台，也未播音。';
        return;
      }
      if(action==='save'){pendingCoupons.clear();commit()}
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
      if(id===serial){
        el('verify').checked=false;
        const guided=['save','arm','plan'].includes(action)&&checkFields(err.message);
        if(!guided){note(err.message,true);feedback(err.message,true);}
      }
    }finally{
      if(id===serial){busy=false;controls();refresh();}
    }
  }
  function draw(sample){
    if(!sample.shop)return;
    live(sample.shop);
    if(detail)readWhenReady();
    if(detail && detail.catalog_version !== latest.stats.catalog_version && latest.stats.catalog_version!=null){
      conflict=true; controls();
    }
  }
  function mount(){
    el('live').onclick=e=>{
      if(el('live').hash!=='#sec-studio' || !latest?.card?.needs_review)return;
      e.preventDefault();
      openCorrection('script',latest.card.sku,!!latest.card.shelf_warning);
    };
    el('reviews').onclick=e=>{
      const button=e.target.closest('[data-fix]');
      if(button&&!busy&&!state.armed)goFix(button.dataset.fix,button.dataset.sku);
    };
    el('coupon-sku').onchange=fillOffers;
    el('coupon-quote').onchange=el('original').oninput=fillDiscount;
    el('discount').oninput=()=>calculateCoupon();
    el('coupon-verified').onchange=()=>calculateCoupon(false);
    el('coupon-close').onclick=el('coupon-cancel').onclick=()=>el('coupon').close();
    el('coupon').onclose=()=>{checking=null};
    el('coupon-ok').onclick=acceptCoupon;
    document.querySelectorAll('[data-sh-tab]').forEach(b=>b.onclick=()=>tabs(b.dataset.shTab));
    el('add').onclick=()=>{
      const used=new Set(form.links.map(r=>r.number));let number=1;while(used.has(number)) number++;
      const sku=Object.keys(detail.catalog)[0]||'', p=detail.catalog[sku];
      form.links.push({number,sku,quote:p?.quotes.find(q=>q.number===number)?.quote || (p?.quotes.length===1?p.quotes[0].quote:'')});
      if(p && !Object.hasOwn(form.talks,sku))form.talks[sku]=p.sample;
      editLines();change();
      el('lines').lastElementChild.querySelector('input').focus();
    };
    el('sync-list').onclick=()=>command('read');
    el('ref-open').onclick=()=>el('ref-file').click();
    el('ref-file').onchange=readReference;
    el('ref-clear').onclick=()=>{reference=null;shelfStamp='';controls()};
    el('ref-save').onclick=exportReference;
    el('shelf').onchange=editShelf;
    el('shelf').onclick=e=>{if(e.target.closest('button'))editShelf(e)};
    el('clip-sku').onchange=e=>{selectedSku=e.target.value;drawPlaylist()};
    el('clip-search').oninput=drawPlaylist;
    el('clip-list').onclick=listVideos;
    el('clip-available').onchange=e=>{
      if(e.target.type!=='checkbox')return;
      changePlaylist(list=>{
        const file=e.target.value, i=list.indexOf(file);
        if(e.target.checked && i===-1)list.push(file);
        if(!e.target.checked && i!==-1)list.splice(i,1);
      });
    };
    el('clip-order').onclick=e=>{
      const b=e.target.closest('button');if(!b)return;
      changePlaylist(list=>{
        if('deleteClip' in b.dataset)list.splice(Number(b.dataset.deleteClip),1);
        else {
          const i=Number(b.dataset.move),j=i+Number(b.dataset.step);
          if(j>=0&&j<list.length)[list[i],list[j]]=[list[j],list[i]];
        }
      });
    };
    el('auto-clips').onclick=()=>{
      if(!selectedSku || !form || busy || state.armed)return;
      delete form.video.playlists[selectedSku];drawPlaylist();change();
    };
    el('lines').onclick=e=>{
      const b=e.target.closest('[data-remove]');
      if(!b)return;
      pendingCoupons.delete(form.links[Number(b.dataset.remove)].number);
      form.links.splice(Number(b.dataset.remove),1);editLines();change();
    };
    el('lines').oninput=e=>{
      const row=e.target.closest('[data-row]'),field=e.target.dataset.field;
      if(!row || !field)return;
      const r=form.links[Number(row.dataset.row)];
      pendingCoupons.delete(r.number);
      r[field]=field==='number'?Number(e.target.value):e.target.value;
      if(field==='number'||field==='sku')delete r.product_id;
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
      else if(e.target===el('folder'))setFolder(e.target.value);
      else if(e.target===el('enabled'))form.video.enabled=e.target.checked;
      else if(['sh-x','sh-y','sh-scale'].includes(e.target.id))form.video[e.target.id.slice(3)]=Number(e.target.value);
      else return;
      if(e.target!==el('folder'))updateFilm();
      change();
    };
    el('folder').onchange=()=>{drawPlaylist();listVideos()};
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
      pendingCoupons.clear();DigiDrafts.saved('shop');load(true);
    };
    el('folder-btn').onclick=()=>bridge?.postMessage('choose-clips');
    el('show').onclick=()=>command('show_video');
    el('scan').onclick=()=>command('refresh_video');
    bridge?.addEventListener('message',e=>{
      if(!authed||!form||busy||state.armed||typeof e.data!=='string'||!e.data.startsWith('clips '))return;
      setFolder(e.data.slice(6));updateFilm();change();listVideos();
    });
  }
  return {mount,draw,load,reset,reviewed};
})();
