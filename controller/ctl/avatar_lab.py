"""Local trial queue. Isolate training from the playout process and from the on-air avatar."""
import atexit
from email.message import Message
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
import uuid

from . import store, tts

ROOT = Path(__file__).resolve().parents[2]
LAB = ROOT / "build" / "avatar-lab"
PYTHON = LAB / "env/Scripts/python.exe"
WORKER = ROOT / "controller/tools/avatar_trial.py"
MODELS = {"feathertalk":"FeatherTalk", "musetalk15":"MuseTalk 1.5", "ultralight":"Ultralight"}
ACTIVE = {"queued", "running", "canceling"}
LOCK = threading.RLock()
_jobs = {}


def directory():
    return store.DATA / "avatar-lab"


def capabilities():
    shared = [PYTHON, WORKER, LAB/"feather/data_utils/scrfd_2.5g_kps.onnx",
              LAB/"feather/data_utils/checkpoint_epoch_335.pth.tar", LAB/"env/Lib/site-packages/torch/__init__.py",
              LAB/"env/Lib/site-packages/cv2/__init__.py", LAB/"env/Lib/site-packages/soundfile.py"]
    def ready(*paths):
        return all(f.is_file() for f in shared + [LAB/p for p in paths])
    return {"feathertalk":ready("feather/model.py", "feather/feather_hubert.pth"),
            "ultralight":ready("ultra/unet.py", "feather/feather_hubert.pth"),
            "musetalk15":ready("muse/musetalk/models/unet.py", "weights/unet/unet.pth", "weights/unet/musetalk.json",
                              "weights/vae/config.json", "weights/vae/diffusion_pytorch_model.safetensors",
                              "weights/whisper/config.json", "weights/whisper/preprocessor_config.json",
                              "weights/whisper/model.safetensors", "env/Lib/site-packages/diffusers/__init__.py")}


def parts(raw, content_type):
    msg=Message()
    msg["Content-Type"]=content_type
    boundary=msg.get_boundary()
    if msg.get_content_type()!="multipart/form-data" or not boundary or not re.fullmatch(r"[\w.+-]{1,100}",boundary,re.ASCII):
        raise ValueError("请使用表单上传视频")
    marker=b"--"+boundary.encode("ascii")
    if not raw.startswith(marker+b"\r\n"):
        raise ValueError("上传数据不完整")
    fields={}
    pos=len(marker)+2
    while True:
        end=raw.find(b"\r\n\r\n",pos,pos+8192)
        if end<0:
            raise ValueError("文件信息不完整")
        name=re.search(br'(?i)content-disposition:\s*form-data;\s*name="([a-z_]+)"',raw[pos:end])
        key=name[1].decode() if name else ""
        if key not in {"model","name","epochs","source","drive","base"} or key in fields:
            raise ValueError("上传字段不正确")
        pos=raw.find(b"\r\n"+marker,end+4)
        if pos<0:
            raise ValueError("上传未完成")
        value=memoryview(raw)[end+4:pos]
        if key in {"source","drive"}:
            fields[key]=value
        else:
            if len(value)>256:
                raise ValueError("输入过长")
            fields[key]=bytes(value).decode("utf8").strip()
        pos+=len(marker)+2
        if raw[pos:pos+2]==b"--":
            return fields
        if raw[pos:pos+2]!=b"\r\n":
            raise ValueError("上传格式无效")
        pos+=2


def folder(ident):
    if not isinstance(ident,str) or not re.fullmatch("[a-f0-9]{32}",ident):
        raise ValueError("任务编号无效")
    path=directory()/ident
    if path.resolve().parent!=directory().resolve():
        raise ValueError("任务目录无效")
    return path


def _read(ident):
    path=folder(ident)
    try:
        with LOCK:
            row=json.loads((path/"state.json").read_text("utf8"))
            if row.get("status") in ACTIVE and ident not in _jobs:
                row.update(status="failed",message="上次任务中断，请重新提交。")
    except (OSError,ValueError):
        return {}
    return row


def history():
    with LOCK:
        rows=[_read(p.parent.name) for p in directory().glob("*/state.json")
              if re.fullmatch("[a-f0-9]{32}",p.parent.name) and not p.parent.is_symlink()]
        return {"models":capabilities(), "jobs":sorted(filter(None, rows),key=lambda t:t["start_time"],reverse=True)}


def _write(row, **fields):
    with LOCK:
        row.update(fields)
        root=folder(row["id"])
        tmp=root/"state.tmp"
        tmp.write_text(json.dumps(row,ensure_ascii=False),encoding="utf8")
        for attempt in range(5):
            try:
                tmp.replace(root/"state.json")
                break
            except PermissionError:
                if attempt==4:
                    raise
                time.sleep(.04)


def _run(row, stop):
    ident=row["id"]
    path=folder(ident)
    done=False
    try:
        with LOCK:
            if stop.is_set():
                return
            _write(row,status="running",message="正在加载模型环境")
            env={**os.environ,"HF_HOME":str(LAB/"hf"),"PYTHONUTF8":"1","HF_HUB_OFFLINE":"1"}
            cmd=[str(PYTHON),"-I","-B","-u","-X","utf8",str(WORKER),str(path),row["model"],str(tts.ffmpeg())]
            with (path/"worker.log").open("w",encoding="utf8") as log:
                proc=subprocess.Popen(cmd,cwd=path,env=env,stdout=subprocess.PIPE,stderr=log,stdin=subprocess.DEVNULL,
                                      encoding="utf8",errors="replace",creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            _jobs[ident]=(stop,proc)
        with proc:
            for line in proc.stdout:
                try:
                    data=json.loads(line)
                except ValueError:
                    continue
                if not isinstance(data,dict) or "progress" not in data or stop.is_set():
                    continue
                pct=int(data["progress"])
                done=pct==100 and not data.get("error")
                _write(row,progress=min(99,max(row["progress"],pct)),message=str(data.get("message",""))[:240],
                       **{k:data[k] for k in ("frames","seconds","peak_mb","error") if k in data})
        if not stop.is_set():
            if proc.returncode==0 and done and (path/"preview.mp4").is_file():
                _write(row,status="completed",progress=100,message="预览已生成",elapsed=round(time.time()-row["start_time"]))
            else:
                message=row["message"] if row.get("error") else "处理进程中断，请检查模型安装、磁盘空间和显存。"
                _write(row,status="failed",message=message)
    except Exception as exc:
        _write(row,status="failed",message=f"任务未完成，请检查本地运行环境和存储空间（{type(exc).__name__}）。")
    finally:
        with LOCK:
            if stop.is_set():
                _write(row,status="canceled",message="任务已取消")
            _jobs.pop(ident,None)


def submit(fields):
    model=fields.get("model")
    name=fields.get("name") or MODELS.get(model)
    base=fields.get("base","")
    if model not in MODELS or not capabilities().get(model):
        raise ValueError("尚未安装这套模型的本地运行环境，请查看安装说明。")
    if not re.fullmatch(r"[\w \-.·]{1,48}",name):
        raise ValueError("名称限 48 字，可用中文、英文字母、数字、空格、短横线和下划线。")
    if not re.fullmatch(r"[0-9]{1,3}",str(fields.get("epochs",30))):
        raise ValueError("请填写 1 至 300 轮")
    epochs=int(fields.get("epochs",30))
    if not 1<=epochs<=300:
        raise ValueError("训练轮数须在 1 至 300 之间")
    if len(fields.get("drive",b""))>32*1024**2:
        raise ValueError("试音文件不能超过 32 MB。")
    if not base and not fields.get("source"):
        raise ValueError("请先选择人像视频。")
    with LOCK:
        if _jobs:
            raise ValueError("正在处理另一个口型任务，请等当前任务完成或取消后再试。")
        if base:
            prior=_read(base)
            if prior.get("status")!="completed" or prior.get("base") or prior.get("model")!=model:
                raise ValueError("这条训练记录不可复用，请重新选择")
            if not fields.get("drive"):
                raise ValueError("复用人物时请提供新的试音文件。")
            name=prior["name"]
        directory().mkdir(parents=True,exist_ok=True)
        if shutil.disk_usage(directory()).free < 2*1024**3:
            raise ValueError("可用空间不足 2 GB，请先清理旧试验。")
        ident=uuid.uuid4().hex
        row={"id":ident,"base":base,"name":name,"model":model,"epochs":epochs,"start_time":time.time(),
             "status":"queued","progress":0,"message":"等待启动"}
        path=folder(ident)
        path.mkdir()
        try:
            for key in (("drive",) if base else ("source","drive")):
                if fields.get(key):
                    (path/(key+".media")).write_bytes(fields[key])
            (path/"request.json").write_text(json.dumps({"base":base,"epochs":epochs}),encoding="utf8")
            _write(row)
            stop=threading.Event()
            _jobs[ident]=(stop,None)
            threading.Thread(target=_run,args=(row,stop),daemon=True,name="avatar-trial").start()
        except Exception:
            _jobs.pop(ident,None)
            shutil.rmtree(path,ignore_errors=True)
            raise
        return {"ok":True,"id":ident}


def change(payload):
    ident=payload.get("id")
    path=folder(ident)
    with LOCK:
        row=_read(ident)
        if not row:
            raise ValueError("任务不存在")
        if payload.get("action")=="cancel" and ident in _jobs:
            stop,proc=_jobs[ident]
            stop.set()
            if proc and proc.poll() is None:
                proc.terminate()
        elif payload.get("action")=="delete" and ident not in _jobs and payload.get("confirmed") is True:
            if any(item["base"]==ident for item in history()["jobs"]):
                raise ValueError("请先删除复用这个人物的试音记录。")
            shutil.rmtree(path)
        else:
            raise ValueError("请检查任务状态和操作")
    return 200, {"ok":True}


def preview(ident):
    with LOCK:
        if _read(ident).get("status")!="completed":
            raise ValueError("视频暂不可用")
        path=folder(ident)/"preview.mp4"
        if not path.is_file() or path.is_symlink():
            raise ValueError("找不到预览文件")
        return path


@atexit.register
def close():
    with LOCK:
        for stop,proc in _jobs.values():
            stop.set()
            if proc and proc.poll() is None:
                proc.terminate()
