"""Isolated local render process. Only reads the input job and fixed model directories."""
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

BASE = Path(__file__).resolve().parents[2] / "build" / "avatar-lab"
FEATHER = BASE / "feather"
WEIGHTS = BASE / "weights"
FPS = 25


def update(progress, message, **fields):
    print(json.dumps(dict(progress=int(progress), message=message, **fields), ensure_ascii=False), flush=True)


def media(*args):
    inputs=[]
    for arg in args:
        if arg=="-i":
            inputs.extend(["-protocol_whitelist","file,pipe","-format_whitelist",
                           "mov,avi,matroska,webm,wav,flac,mp3,ogg,aac,asf,mpeg,mpegts,aiff"])
        inputs.append(str(arg))
    subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-y", "-threads", "3", *inputs],
                   check=True, timeout=900, stdin=subprocess.DEVNULL)


def audio(source, name, seconds, required=True, offset=0):
    out = JOB / name
    try:
        media("-ss", offset, "-i", source, "-map", "0:a:0", "-t", seconds,
              "-ac", 1, "-ar", 16000, "-c:a", "pcm_s16le", out)
        a, rate = sf.read(out, dtype="float32")
        if rate != 16000 or len(a)<16000 or not np.isfinite(a).all() or np.max(np.abs(a))<.002:
            raise ValueError("无清晰声音")
        return a
    except (ValueError, subprocess.CalledProcessError, RuntimeError) as exc:
        if required:
            raise ValueError("请选带清晰人声的视频或音频，至少 1 秒，不能是静音文件。") from exc
        return None


def video_landmarks(source, limit):
    update(3, "视频转换为 25 帧/秒")
    path = JOB / "frames.mp4"
    media("-i", source, "-map", "0:v:0", "-an", "-t", limit,
          "-vf", "fps=25,scale='min(960,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2",
          "-c:v", "libx264", "-preset", "veryfast", "-crf", 16, "-threads", 4, path)
    cap = cv2.VideoCapture(str(path))
    count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if not cap.isOpened() or count<25:
        raise ValueError("视频太短或无法读取，请选择至少 1 秒的正脸视频。")
    from get_landmark import face_det, Landmark
    detector = Landmark()
    coords = []
    update(6, "定位人脸")
    with torch.inference_mode():
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            crops, boxes, _, _ = face_det(frame, detector.det_net)
            if not crops:
                raise ValueError(f"第 {len(coords)+1} 帧没有识别到人脸，请裁掉遮挡和转场后再试。")
            idx = max(range(len(crops)), key=lambda i:crops[i].size)
            face = crops[idx]
            h, w = face.shape[:2]
            image = cv2.resize(face,(192,192)).transpose(2,0,1).copy()
            points = detector.pfld_backbone(torch.from_numpy(image)[None].to(device).float()/255)[0]
            points = (points.cpu().numpy()+detector.mean_face).reshape(-1,2)*[w,h]+boxes[idx][:2]
            coords.append(points)
            if len(coords)%15 == 0:
                update(6+16*len(coords)/count, f"检测人脸 · {len(coords)}/{count} 帧")
    cap.release()
    if len(coords)<25:
        raise ValueError("未能读取足够的有效视频帧。")
    points=np.array(coords, dtype=np.float32)
    # Use a short symmetric filter on face boxes to reduce camera jitter.
    np.save(JOB/"landmarks.npy", points)
    return points


def boxes_for(points, width, height):
    if MODEL=="musetalk15":
        lo,hi = points.min(1), points.max(1)
        half=(hi[:,0]-lo[:,0])*.56
        mid=(lo[:,0]+hi[:,0])*.5
        boxes=np.stack([mid-half, hi[:,1]-half*2.22, mid+half, hi[:,1]+half*.14],axis=1)
    else:
        left=points[:,1,0];top=points[:,52,1];right=points[:,31,0]
        boxes=np.stack([left,top,right,top+right-left],axis=1)
    buf=np.pad(boxes,((1,1),(0,0)),mode="edge")
    boxes=np.rint(.25*buf[:-2]+.5*buf[1:-1]+.25*buf[2:]).astype(int)
    boxes=np.clip(boxes,0,[width,height,width,height])
    if np.any(boxes[:,2:]-boxes[:,:2]<36):
        raise ValueError("人脸区域太小或超出画面，请选择更近的正脸视频。")
    return boxes


def crops_from(path, points, size):
    cap=cv2.VideoCapture(str(path))
    width,height=[int(cap.get(k)) for k in (cv2.CAP_PROP_FRAME_WIDTH,cv2.CAP_PROP_FRAME_HEIGHT)]
    boxes=boxes_for(points,width,height)
    crop=np.empty((len(boxes),size,size,3),dtype=np.uint8)
    for i,(x,y,x1,y1) in enumerate(boxes):
        ok,frame=cap.read()
        if not ok:
            raise ValueError("无法解码视频，请换一段完整的视频。")
        if size==256:
            crop[i]=cv2.resize(frame[y:y1,x:x1],(size,size))
        else:
            crop[i]=cv2.resize(frame[y:y1,x:x1],(size+8,size+8))[4:-4,4:-4]
    cap.release()
    if size!=256:
        margin=np.rint((boxes[:,2:]-boxes[:,:2])*4/(size+8)).astype(int)
        boxes[:,:2]+=margin
        boxes[:,2:]-=margin
    return boxes,torch.from_numpy(crop).permute(0,3,1,2).contiguous()


def hubert(samples, encoder, half):
    from data_utils.feather_hubert.feather_hubert import get_feather_hubert_from_16k_speech
    hidden=get_feather_hubert_from_16k_speech(samples,encoder,device)
    length=len(samples)//640
    feature=torch.nn.functional.pad(hidden,(0,0,2*half,max(0,2*length-len(hidden))+2*half))
    windows=feature.unfold(0,4*half,2).transpose(1,2)[:length]
    if MODEL=="ultralight":
        windows=windows.reshape(length,16,32,32)
    return windows


def masked(img):
    out=img.clone()
    scale=img.shape[-1]/160
    y=round(5*scale)
    out[:,:,y:y+round(145*scale),y:y+round(150*scale)]=0
    return out


def personal(images, reference, driving, epochs, previous):
    from data_utils.feather_hubert.feather_hubert import load_feather_hubert
    if MODEL=="ultralight":
        from unet import Model
        net=Model(6,"hubert")
        half=4
    else:
        from model import create_model
        net=create_model()
        half=10
    update(25, "提取 FeatherHuBERT 语音特征")
    encoder=load_feather_hubert(FEATHER/"feather_hubert.pth",device)
    prompt=hubert(driving, encoder, half)
    net.to(device)
    if previous:
        net.load_state_dict(torch.load(previous/"visual.pt", map_location="cpu",weights_only=True))
    else:
        features=hubert(reference,encoder,half)
        n=min(len(features),len(images))
        if n<75:
            raise ValueError("训练需要至少 3 秒有声人像，建议录制 3 到 5 分钟。")
        batch=12
        loss_zone=torch.ones(1,1,*images.shape[-2:],device=device)
        h=images.shape[-1]
        loss_zone[:,:,int(.37*h):int(.84*h),int(.18*h):int(.82*h)]=3
        opt=torch.optim.AdamW(net.parameters(),lr=.001)
        scheduler=torch.optim.lr_scheduler.CosineAnnealingLR(opt,epochs,eta_min=.00008)
        net.train()
        steps=n//batch
        last=0
        for epoch in range(epochs):
            perm=torch.randperm(n)
            for k in range(steps):
                ids=perm[k*batch:(k+1)*batch]
                target=images[ids].to(device).float()/255
                other=images[torch.randint(n,(batch,))].to(device).float()/255
                inp=torch.cat((other,masked(target)),dim=1)
                opt.zero_grad(set_to_none=True)
                with torch.autocast("cuda",dtype=torch.bfloat16,enabled=torch.cuda.is_bf16_supported()):
                    pred=net(inp,features[ids].to(device))
                err=((pred.float()-target).abs()*loss_zone).mean()
                err.backward()
                opt.step()
                if time.monotonic()-last>1:
                    if not torch.isfinite(err):
                        raise ValueError("模型训练数值异常，请检查素材和声音。")
                    update(27+55*(epoch+k/steps)/epochs,f"人物训练 · 第 {epoch+1}/{epochs} 轮 · {k+1}/{steps} 批")
                    last=time.monotonic()
            scheduler.step()
        torch.save(net.state_dict(),JOB/"visual.pt")
    net.eval()
    return net,prompt


def small_render(images, reference, driving, epochs, previous):
    net,prompt=personal(images,reference,driving,epochs,previous)
    with torch.inference_mode():
        for start in range(0,len(prompt),8):
            audio=prompt[start:start+8].to(device)
            indices=[frame_index(i,len(images)) for i in range(start,start+len(audio))]
            target=images[indices].to(device).float()/255
            pred=net(torch.cat((target,masked(target)),dim=1),audio)
            yield from to_pixels(pred)


def to_pixels(batch):
    return (batch.permute(0,2,3,1).float().clamp(0,1)*255).byte().cpu().numpy()


def frame_index(n,count):
    index=n%(count*2-2)
    return index if index<count else count*2-2-index


def muse_render(images, driving):
    update(25, "载入 MuseTalk 1.5 · 语音编码")
    from diffusers import AutoencoderKL, UNet2DConditionModel
    from transformers import WhisperFeatureExtractor, WhisperModel
    from musetalk.models.unet import PositionalEncoding
    dtype=torch.float16
    with torch.inference_mode():
        processor=WhisperFeatureExtractor.from_pretrained(WEIGHTS/"whisper",local_files_only=True)
        whisper=WhisperModel.from_pretrained(WEIGHTS/"whisper",local_files_only=True,
                                              use_safetensors=True).encoder.to(device,dtype).eval()
        sound=processor(driving,sampling_rate=16000,return_tensors="pt").input_features
        states=whisper(sound.to(device,dtype),output_hidden_states=True).hidden_states
        feature=torch.stack(states,dim=2)[:,:len(driving)//320]
        feature=torch.nn.functional.pad(feature,(0,0,0,0,4,12))
        n=len(driving)//640
        windows=torch.cat([feature[:,2*i:2*i+10] for i in range(n)]).reshape(n,50,384)
        condition=PositionalEncoding().to(device,dtype)(windows)
        del whisper,feature,states,windows
        update(29, "加载 MuseTalk 1.5 · 人脸生成网络")
        config=json.loads((WEIGHTS/"unet/musetalk.json").read_text())
        with torch.device("meta"):
            net=UNet2DConditionModel.from_config(config)
        params=torch.load(WEIGHTS/"unet/unet.pth",map_location="cpu",weights_only=True,mmap=True)
        net.load_state_dict(params,assign=True)
        del params
        net.to(device,dtype).eval()
        vae=AutoencoderKL.from_pretrained(WEIGHTS/"vae",local_files_only=True,
                                         use_safetensors=True).eval().to(device,dtype)
        scale=vae.config.scaling_factor
        timesteps=torch.zeros(1,dtype=torch.long,device=device)
        update(34, "合成嘴型和下半脸")
        for start in range(0,n,2):
            batch=condition[start:start+2]
            ids=[frame_index(i,len(images)) for i in range(start,start+len(batch))]
            face=images[ids].flip(1).to(device,dtype)/127.5-1
            half=face.clone()
            half[:,:,128:,:]=-1
            latents=vae.encode(torch.cat((half,face))).latent_dist.mode()*scale
            inputs=torch.cat(latents.chunk(2),dim=1)
            pred=net(inputs,timesteps,encoder_hidden_states=batch).sample
            output=vae.decode(pred/scale).sample
            if not torch.isfinite(output).all():
                raise ValueError("MuseTalk 半精度输出异常，请尝试缩短素材或释放显存。")
            yield from to_pixels((output.flip(1)+1)*.5)


def render(path, boxes, frames, count, prompt):
    cap=cv2.VideoCapture(str(path))
    w,h=[int(cap.get(k)) for k in (cv2.CAP_PROP_FRAME_WIDTH,cv2.CAP_PROP_FRAME_HEIGHT)]
    movie=JOB/"render.mp4"
    writer=cv2.VideoWriter(str(movie),cv2.VideoWriter_fourcc(*"mp4v"),FPS,(w,h))
    if not writer.isOpened():
        raise ValueError("无法创建预览视频，请检查可用磁盘空间。")
    mask=np.zeros((256,256),np.float32)
    cv2.ellipse(mask,(128,175 if MODEL=="musetalk15" else 148),(84,61),0,0,360,1,-1)
    mask=cv2.GaussianBlur(mask,(49,49),11)
    last=-1;done=0
    try:
        for i,pred in enumerate(frames):
            idx=frame_index(i,len(boxes))
            if idx!=last+1:
                cap.set(cv2.CAP_PROP_POS_FRAMES,idx)
            ok,frame=cap.read()
            if not ok:
                raise ValueError("原始视频读取中断。")
            x,y,x1,y1=boxes[idx]
            patch=frame[y:y1,x:x1]
            size=(x1-x,y1-y)
            alpha=cv2.resize(mask,size)[:,:,None]
            patch[:]=(patch*(1-alpha)+cv2.resize(pred,size)*alpha).clip(0,255).astype(np.uint8)
            writer.write(frame)
            last=idx;done+=1
            if not i%5:
                start=35 if MODEL=="musetalk15" else 83
                update(start+(96-start)*done/count,f"生成口型 · {done}/{count} 帧")
    finally:
        cap.release();writer.release()
    if done!=count:
        raise ValueError(f"仅生成 {done}/{count} 帧，未保存不完整的预览。")
    update(97,"合并画面和声音")
    media("-i",movie,"-i",prompt,"-map","0:v:0","-map","1:a:0","-shortest","-c:v","libx264",
          "-pix_fmt","yuv420p","-crf",16,"-threads",3,"-c:a","aac","-movflags","+faststart",JOB/"preview.mp4")
    movie.unlink(missing_ok=True)


def run():
    torch.manual_seed(618)
    torch.set_num_threads(3)
    cv2.setNumThreads(2)
    if not torch.cuda.is_available():
        raise ValueError("未检测到可用的 CUDA 显卡，请检查 NVIDIA 驱动。")
    cfg=json.loads((JOB/"request.json").read_text(encoding="utf8"))
    previous=None
    if cfg.get("base"):
        import re
        if not re.fullmatch("[a-f0-9]{32}", cfg["base"]):
            raise ValueError("无效的训练记录")
        previous=JOB.parent/cfg["base"]
    source=previous or JOB
    size={"feathertalk":144,"ultralight":160,"musetalk15":256}[MODEL]
    if previous:
        points=np.load(previous/"landmarks.npy",allow_pickle=False)
    else:
        points=video_landmarks(JOB/"source.media",300 if size!=256 else 18)
    frames=source/"frames.mp4"
    update(23,"整理人脸帧")
    ref=None
    if not previous and size!=256:
        ref=audio(JOB/"source.media","reference.wav",300)
    custom=JOB/"drive.media"
    if custom.exists():
        drive=audio(custom,"drive.wav",15)
    else:
        # Use a different clip to drive the first frames so the source mouth cannot stand in for inference.
        offset=min(4,max(0,len(points)/25-6))
        drive=audio(source/"source.media","drive.wav",6,offset=offset)
    boxes,images=crops_from(frames,points,size)
    writer=muse_render(images,drive) if size==256 else small_render(images,ref,drive,cfg["epochs"],previous)
    render(frames,boxes,writer,len(drive)//640,JOB/"drive.wav")
    update(100,"预览已生成",frames=len(points),seconds=round(len(drive)/16000,2),
           peak_mb=int(torch.cuda.max_memory_allocated()/1048576))


if __name__=="__main__":
    JOB=Path(sys.argv[1]).resolve()
    MODEL=sys.argv[2]
    FFMPEG=sys.argv[3]
    sys.path[:0]=[str(BASE/("ultra" if MODEL=="ultralight" else "feather")),str(FEATHER),str(FEATHER/"data_utils"),str(BASE/"muse")]
    os.chdir(FEATHER/"data_utils")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    try:
        import torch
        import numpy as np
        import cv2
        import soundfile as sf
        device=torch.device("cuda")
        run()
    except Exception as exc:
        traceback.print_exc()
        message=str(exc) if isinstance(exc,ValueError) else "处理失败，请检查视频格式和模型安装。"
        if "out of memory" in str(exc).lower():
            message="显存不足，请先关闭其他占用显卡的程序再重试。"
        update(0,message[:240],error=True)
        sys.exit(1)
