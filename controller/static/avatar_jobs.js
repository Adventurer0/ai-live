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
      o.textContent=labels[o.value]+(o.disabled?'（当前不可用）':'');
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
    session++;request?.abort();waiting=null;active.clear();lastRead=0;lastView='';
    restartGuard();
    $('avatar-tasks-body').replaceChildren();$('avatar-upload').hidden=true;
    $('avatar-poll').textContent='';report('');
  }
  function mount() {
    $('avatar-form').onsubmit=submit;
    $('avatar-model').onchange=modelChanged;
    $('avatar-jump').onclick=()=>$('avatar-jobs').scrollIntoView({block:'center'});
    $('avatar-refresh-jobs').onclick=()=>poll(true);
  }
  return {mount,reset,poll,models};
})();
