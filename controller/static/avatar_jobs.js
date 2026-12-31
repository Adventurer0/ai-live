/* 上传进度来自浏览器，生成进度只采用引擎回报。复用控制台刷新节拍。 */
const AvatarJobs = (() => {
  let lastRead = 0, busy = false, uploading = false, retry = false, session = 0;
  let active = new Set(), waiting = null, lastView = '', request;
  const labels = {wav2lip:'Wav2Lip', musetalk:'MuseTalk'};
  const state = {
    pending:'排队中',queued:'排队中',waiting:'排队中',running:'生成中',processing:'生成中',
    completed:'已完成',success:'已完成',succeeded:'已完成',done:'已完成',finished:'已完成',
    failed:'生成失败',error:'生成失败',cancelled:'已取消',canceled:'已取消'
  };
  const key = t => String(t.task_id || t.id || t.avatar_id || '');
  const status = t => state[String(t.status).toLowerCase()] || '等待引擎反馈';
  const failed = t => ['生成失败','已取消'].includes(status(t));
  const finished = t => status(t)==='已完成';
  const ongoing = t => !failed(t) && !finished(t);
  function percent(t) {
    if (finished(t)) return 100;
    const raw=t.progress ?? t.percent;
    if (raw==null || !/^\d+(\.\d+)?%?$/.test(String(raw).trim())) return null;
    return Math.min(100, Math.floor(parseFloat(raw)));
  }
  function hint(t,p) {
    const msg=String(t.error_msg || t.error || t.message || '').trim();
    if (failed(t)) {
      if (/face_detection/i.test(msg)) return '缺少人脸检测组件 face_detection。'+
        (t.model_type==='musetalk'?'请选择已配置的 Wav2Lip，重新提交视频。':'请检查引擎的人脸检测组件和权重。');
      if (/out of memory|显存不足/i.test(msg)) return '显存不足，请降低每批检测帧数，或缩小视频分辨率后重试。';
      if (/face not detected|no face|未检测到人脸/i.test(msg)) return '部分画面未找到人脸，请裁掉遮挡、转场或人物离开镜头的片段。';
      return msg || (status(t)==='已取消'?'任务已取消。':'引擎没有返回失败原因，请检查引擎日志。');
    }
    if (finished(t)) return '形象已生成，可在上方列表选择。';
    if (status(t)==='排队中') return '等待引擎开始处理';
    if (p===100) return '正在等待引擎确认完成';
    if (msg) return msg;
    if (p==null) return '引擎暂未提供百分比';
    if ((t.model_type||t.model)!=='wav2lip') return '正在生成形象';
    return p>=85?'保存人脸与坐标':p>=40?'检测人脸':p>=20?'读取视频帧':p>=5?'提取视频帧':'准备视频';
  }
  function card(title, label, p, detail, meta, tone='') {
    const meter=p==null && tone==='error' ? '' :
      '<progress max="100" '+(p==null?'':'value="'+p+'"')+' aria-label="'+esc(title+' '+label)+'"></progress>';
    return '<div role="listitem" class="avatar-job '+tone+'"><div class="job-label">'+
      '<strong>'+esc(title)+'</strong><span>'+esc(label)+'</span><b>'+(p==null?'':p+'%')+'</b></div>'+
      meter+'<div class="job-detail"><span>'+esc(detail)+'</span><small>'+esc(meta)+'</small></div></div>';
  }
  function report(text, error=false) {
    $('avatar-task-msg').textContent=text;
    $('avatar-task-msg').classList.toggle('job-error',error);
  }
  function render(tasks) {
    const body=$('avatar-tasks-body');
    const rows=tasks.slice().sort((a,b)=>Number(ongoing(b))-Number(ongoing(a)) || (b.start_time||0)-(a.start_time||0));
    const html=rows.map(t=>{
      const p=percent(t), model=t.model_type||t.model;
      const meta=[labels[model]||model, t.task_id||t.id ? '任务 '+key(t):''].filter(Boolean).join(' · ');
      return card(t.avatar_id||'新形象',status(t),p,hint(t,p),meta,failed(t)?'error':finished(t)?'complete':'');
    }).join('') || '<p class="hint">当前引擎暂无任务。提交视频后，进度会显示在这里。</p>';
    if (lastView!==html) {body.innerHTML=html;lastView=html}
  }
  function refreshGrid() {
    resource('models',async()=>{
      const c=await api('/v1/config');
      if (authed && page==='sec-avatar') {renderAvatarGrid(c.avatars,c.avatar_id);models(c.avatar_limits)}
    },true);
  }
  async function poll(force=false) {
    if (!authed || page!=='sec-avatar') return;
    TrialPanel.refresh(force);
    if (busy) {retry ||= force;return}
    if (!force && !active.size && !waiting && Date.now()-lastRead<8000) return;
    const version=session;
    busy=true;lastRead=Date.now();
    try {
      const r=await api('/v1/avatars/tasks');
      if (!authed || session!==version) return;
      const tasks=r.tasks;
      if (!Array.isArray(tasks)) throw Error('任务列表格式有误');
      const mine=waiting && tasks.find(t=>waiting.id?key(t)===waiting.id:t.avatar_id===waiting.name);
      const completed=tasks.some(t=>finished(t) && active.has(key(t)));
      if (mine) {
        waiting=null;$('avatar-upload').hidden=true;report('');
      } else if (waiting && Date.now()-waiting.at>20000) {
        report('已提交，但引擎暂未返回对应记录。请刷新进度并检查形象列表，避免重复上传。',true);
        $('avatar-upload').hidden=true;waiting=null;
      }
      if (completed || (mine && finished(mine))) refreshGrid();
      active=new Set(tasks.filter(ongoing).map(key));
      restartGuard();
      $('avatar-jump').textContent=active.size?'训练中 · '+active.size+' 个任务':'查看训练任务';
      $('avatar-poll').classList.remove('job-error');
      $('avatar-poll').textContent=active.size?active.size+' 个进行中 · 每 2 秒刷新':'已同步 '+new Date().toTimeString().slice(0,8);
      render(tasks);
    } catch(e) {
      if (authed && session===version) {
        $('avatar-poll').textContent=(lastView?'保留上次进度，':'')+'暂时无法同步 · '+e.message;
        $('avatar-poll').classList.add('job-error');
      }
    } finally {
      busy=false;
      if (retry) {retry=false;poll(true)}
    }
  }
  function restartGuard() {
    const button=$('btn-engine-restart');
    button.disabled=!!(active.size || uploading || waiting);
    button.title=button.disabled?'正在生成形象，重启会中断任务，请等待任务结束':'';
  }
  function models(limits={}) {
    const select=$('avatar-model');
    for (const o of select.options) {
      o.disabled=!!limits[o.value];
      o.textContent=labels[o.value]+(o.disabled?(o.value==='musetalk'?'（请用上方试验）':'（当前不可用）'):'');
    }
    if (select.selectedOptions[0]?.disabled) select.value='wav2lip';
    $('avatar-model-note').textContent=limits.musetalk ||
      '用已有模型提取视频帧和人脸坐标。请选用直播引擎已配置的模型。';
    modelChanged();
  }
  function modelChanged() {
    const muse=$('avatar-model').value==='musetalk';
    $('avatar-id').placeholder=muse?'如 musetalk_host2':'如 wav2lip256_host2';
    $('avatar-bbox').closest('label').hidden=!muse;
    for (const id of ['size','pads','facedet']) $('avatar-'+id).closest('label').hidden=muse;
  }
  function upload(form, show) {
    return new Promise((resolve,reject)=>{
      const xhr=request=new XMLHttpRequest();
      xhr.open('POST','/v1/avatars/generate');
      xhr.responseType='json';
      xhr.timeout=300000;
      xhr.upload.onprogress=e=>show(e.lengthComputable && e.total ? Math.floor(100*e.loaded/e.total):null);
      xhr.upload.onload=()=>show(100);
      xhr.onload=()=>{
        const r=xhr.response;
        if (xhr.status===401) showLogin('登录已失效，请重新输入口令。');
        if (xhr.status<200 || xhr.status>=300 || !r || r.ok===false || r.success===false ||
            (r.code!=null && ![0,200].includes(Number(r.code)))) {
          reject(Error(r?.error || r?.msg || r?.message || '引擎未确认提交，请先检查任务列表。'));
        } else resolve(r.data||r);
      };
      xhr.onabort=xhr.ontimeout=xhr.onerror=()=>reject(Error('上传中断，请先刷新进度，避免重复提交。'));
      xhr.send(form);
    });
  }
  async function submit(e) {
    e.preventDefault();
    if (uploading || !authed) return;
    const file=$('avatar-video').files[0], model=$('avatar-model').value;
    if (!file) return report('请选择一段正脸说话视频。',true);
    if (!file.size || file.size>=500*1024*1024) return report('请选择小于 500 MB 的非空视频。',true);
    const typed=$('avatar-id').value.trim();
    const name=typed || (model==='wav2lip'?'wav2lip256_':'musetalk_')+Date.now().toString(36);
    if (!/^[a-z0-9_-]{1,64}$/i.test(name)) return report('形象 ID 请用 1 至 64 位英文字母、数字、短横线或下划线。',true);
    if ([...document.querySelectorAll('[data-avatar]')].some(b=>b.dataset.avatar.toLowerCase()===name.toLowerCase()))
      return report('已有同名形象，请换一个 ID，或留空自动生成。',true);
    const form=new FormData(), box=$('avatar-upload'), version=session;
    form.append('avatar_id',name);form.append('model',model);form.append('video_file',file);
    for (const [k,id] of Object.entries({img_size:'size',bbox_shift:'bbox',pads:'pads',face_det_batch_size:'facedet'}))
      form.append(k,$('avatar-'+id).value || $('avatar-'+id).defaultValue);
    const show=p=>{
      if (version!==session) return;
      box.hidden=false;
      box.innerHTML=card(name,p===100?'等待提交确认':'上传视频',p,'正在发送到本机工作台',labels[model]);
    };
    report('');uploading=true;restartGuard();show(0);
    const controls=Array.from($('avatar-form').elements).filter(c=>!c.disabled);
    controls.forEach(c=>c.disabled=true);
    box.scrollIntoView({block:'nearest'});
    try {
      const result=await upload(form,show);
      if (session!==version) return;
      const id=String(result.task_id||result.id||'');
      waiting={id,name,at:Date.now()};
      box.innerHTML=card(name,'已提交',null,'等待引擎返回进度',id);
      $('avatar-id').value='';
      poll(true);
    } catch(e) {
      if (session===version) {box.hidden=true;report('提交失败 · '+e.message,true)}
    } finally {
      uploading=false;request=null;controls.forEach(c=>c.disabled=false);restartGuard();
    }
  }
  function reset() {
    TrialPanel.reset();
    session++;request?.abort();waiting=null;active.clear();lastRead=0;lastView='';
    restartGuard();
    $('avatar-tasks-body').replaceChildren();$('avatar-upload').hidden=true;
    $('avatar-poll').textContent='';report('');
  }
  function mount() {
    TrialPanel.mount();
    $('avatar-form').onsubmit=submit;
    $('avatar-model').onchange=modelChanged;
    $('avatar-jump').onclick=()=>$('avatar-jobs').scrollIntoView({block:'center'});
    $('avatar-refresh-jobs').onclick=()=>poll(true);
  }
  return {mount,reset,poll,models};
})();

const TrialPanel=(()=>{
  const titles={feathertalk:'FeatherTalk',musetalk15:'MuseTalk 1.5',ultralight:'Ultralight'};
  const stages={running:'处理中',queued:'等待中',completed:'已完成',failed:'失败',canceled:'已取消'};
  let jobs=[],models={},busy=false,pending=null,reading=false,again=false,playing='',last='',generation=0;
  const model=()=>document.querySelector('[name="lab-kind"]:checked').value;
  const live=()=>jobs.some(j=>['queued','running','canceling'].includes(j.status));
  function note(msg,bad=false) {
    $('lab-state').textContent=msg;
    $('lab-state').classList.toggle('job-error',bad);
  }
  function closeVideo(){
    const video=$('lab-video');
    if(video.hasAttribute('src')) {video.pause();video.removeAttribute('src');video.load()}
    $('lab-view').hidden=true;
    playing='';
    $('lab-list').querySelector('.selected')?.classList.remove('selected');
  }
  function controls() {
    const kind=model(), muse=kind==='musetalk15', select=$('lab-base'), old=select.value;
    const ready=jobs.filter(j=>j.model===kind && !j.base && j.status==='completed');
    const choices=ready.map(j=>j.id).join('/')+kind;
    if (select.dataset.ids!==choices) {
      select.dataset.ids=choices;
      select.replaceChildren(new Option('上传新的视频',''));
      ready.forEach(j=>select.add(new Option(j.name+' · '+new Date(j.start_time*1000).toLocaleString(),j.id)));
      if(ready.some(j=>j.id===old)) select.value=old;
    }
    const reuse=!!select.value;
    $('lab-new-name').hidden=$('lab-source-wrap').hidden=reuse;
    $('lab-rounds').hidden=reuse||muse;
    $('lab-drive-label').textContent=reuse?'新的试音文件（必填，取前 15 秒）':'试音文件（可选，取前 15 秒）';
    $('lab-hint').textContent=!models[kind]?'当前环境未就绪。请先按《桌面工作台》的模型试验安装说明配置本机环境。':
      reuse?'复用已保存的人物和模型。选择新的 WAV、MP3 或有声视频即可重做口型。':
      (muse?'使用已训练的通用模型，读取前 18 秒正脸画面。无声视频需要另选一段试音。':
       '用带清晰人声的正脸视频单独训练，建议 3–5 分钟，最多读取前 5 分钟。短片适合先试流程。')+
       ' 不选试音时，会取原声中的一段驱动开头画面，最长 6 秒。';
    $('lab-submit').disabled=busy||live()||!models[kind];
    $('lab-submit').textContent=busy?'正在上传…':live()?'试验进行中':reuse?'换声音生成预览':muse?'生成口型预览':'训练并生成预览';
  }
  function draw(){
    controls();
    if (playing && !jobs.some(j=>j.id===playing)) closeVideo();
    const html=jobs.map(j=>{
      const ready=j.status==='completed',failed=j.status==='failed';
      const desc=[titles[j.model],j.base?'换声试验':j.model==='musetalk15'?'免训练':j.epochs+' 轮',new Date(j.start_time*1000).toLocaleString()];
      if (ready) desc.push(j.seconds+' 秒');
      const button=(op,title,primary=false)=>'<button '+(primary?'class="primary" ':'')+'data-op="'+op+'">'+title+'</button>';
      const actions=ready?button('play','查看预览',true)+button('reuse','换声音再试'): '';
      return '<div data-job="'+esc(j.id)+'" class="avatar-job '+(failed?'error ':'')+(j.id===playing?'selected':'')+'">'+
        '<div class="job-label"><strong>'+esc(j.name)+'</strong><span>'+esc(stages[j.status])+'</span><b>'+esc(j.progress)+'%</b></div>'+
        '<progress max="100" value="'+esc(j.progress)+'" aria-label="'+esc(j.name)+' 试验进度"></progress>'+
        '<div class="job-detail"><span>'+esc(j.message)+'</span><small>'+esc(desc.join(' · '))+'</small></div>'+
        '<div class="row">'+actions+(['queued','running'].includes(j.status)?button('cancel','取消任务'):button('delete','删除记录'))+'</div></div>';
    }).join('') || '<p class="hint">暂无试验记录。选择模型和正脸视频，生成第一条口型预览。</p>';
    if(last!==html){$('lab-list').innerHTML=html;last=html}
  }
  async function refresh(force=false) {
    if(!authed || page!=='sec-avatar' || $('lab-panel').hidden || (!force && !live()))return;
    if(reading){again ||= force;return}
    reading=true;
    const current=generation;
    try {
      const data=await api('/v1/avatars/trial');
      if(current!==generation||!authed)return;
      jobs=data.jobs;models=data.models;
      if(!busy && $('lab-state').dataset.offline){note('');delete $('lab-state').dataset.offline}
      draw();
    } catch(e){
      $('lab-state').dataset.offline='1';note('暂时无法刷新记录 · '+e.message,true);
    } finally {
      reading=false;
      if(again){again=false;refresh(true)}
    }
  }
  async function action(e) {
    const button=e.target.closest('button[data-op]');
    if(!button)return;
    const id=button.closest('[data-job]').dataset.job;
    const j=jobs.find(t=>t.id===id),op=button.dataset.op;
    if(!j)return;
    if(op==='play'){
      closeVideo();playing=id;
      const url='/v1/avatars/trial/'+id+'.mp4';
      $('lab-video').muted=true;
      $('lab-video').src=url;
      $('lab-download').href=url;
      $('lab-download').download=j.name+'-'+titles[j.model]+'.mp4';
      $('lab-now').textContent=j.name+' · '+titles[j.model];
      $('lab-view').hidden=false;
      draw();
      $('lab-view').scrollIntoView({block:'center'});
      return;
    }
    if(op==='reuse') {
      document.querySelector('[name="lab-kind"][value="'+j.model+'"]').checked=true;
      controls();$('lab-base').value=j.base||id;$('lab-drive').value='';controls();
      $('lab-form').scrollIntoView({block:'center'});$('lab-drive').focus();
      return;
    }
    if(!confirm(op==='cancel'?'确定中止本次试验？':'删除这条记录及其本机素材、预览和训练结果？已选的直播形象不受影响。'))return;
    if(playing===id)closeVideo();
    try{
      await api('/v1/avatars/trial/actions',{id,action:op,confirmed:true});
      note('');await refresh(true);
    }catch(e){note(e.message,true)}
  }
  function submit(e){
    e.preventDefault();
    if(busy||live()||!authed)return;
    const base=$('lab-base').value,source=$('lab-source').files[0],drive=$('lab-drive').files[0];
    if(!base&&!source)return note('请先选择正脸视频。',true);
    if(base&&!drive)return note('请先选择新的试音文件。',true);
    if((drive?.size||0)>32*1024*1024)return note('试音文件请控制在 32 MB 内。',true);
    if((base?0:source.size)+(drive?.size||0)>=500*1024*1024)return note('文件合计请控制在 500 MB 以内。',true);
    if(latest?.playout && !latest.playout.paused && (latest.playout.loop || latest.playout.current) &&
        !confirm('正在排播，试验会占用显卡，可能造成直播卡顿。继续试验吗？'))return;
    const fd=new FormData();
    fd.append('model',model());fd.append('base',base);fd.append('name',base?'':$('lab-name').value.trim());
    fd.append('epochs',$('lab-epochs').value);
    if(!base)fd.append('source',source);
    if(drive)fd.append('drive',drive);
    const xhr=pending=new XMLHttpRequest();
    busy=true;controls();note('准备上传…');
    xhr.open('POST','/v1/avatars/trial');xhr.responseType='json';xhr.timeout=300000;
    xhr.upload.onprogress=e=>{if(e.lengthComputable&&e.total)note('本机上传 '+Math.floor(100*e.loaded/e.total)+'%')};
    xhr.onloadend=()=>{
      if(pending!==xhr)return;
      pending=null;busy=false;
      if(xhr.status===401){showLogin('请重新登录');return}
      if(xhr.status===202&&xhr.response?.id)note('任务已提交，进度见下方。');
      else note(xhr.response?.error||'未确认任务，请检查试验记录。',true);
      controls();refresh(true);
    };
    xhr.send(fd);
  }
  function reset(){
    generation++;
    closeVideo();
    const xhr=pending;pending=null;xhr?.abort();jobs=[];models={};last='';busy=false;
    $('lab-list').replaceChildren();$('lab-form').reset();controls();note('');
  }
  function mount(){
    $('lab-open').onclick=()=>{
      const p=$('lab-panel');p.hidden=!p.hidden;
      $('lab-open').textContent=p.hidden?'试用三种模型':'收起试验';
      $('lab-open').setAttribute('aria-expanded',String(!p.hidden));
      if(p.hidden)closeVideo();else {controls();refresh(true)}
    };
    $('lab-options').onchange=()=>{controls();note('')};
    $('lab-base').onchange=controls;
    $('lab-close').onclick=closeVideo;
    $('lab-refresh').onclick=()=>refresh(true);
    $('lab-list').onclick=action;
    $('lab-form').onsubmit=submit;
    document.addEventListener('visibilitychange',()=>{if(document.hidden)$('lab-video').pause();else refresh(true)});
  }
  return {refresh,mount,reset,closeVideo};
})();
