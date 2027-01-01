using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.Drawing.Drawing2D;
using System.IO.MemoryMappedFiles;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace DigiLive {
    // 第二路只读接收。不经过直播伴侣的摄像头图层，也不接触实体摄像头和声音。
    sealed class CameraPreview : Form {
        const int W=432, H=768, Bytes=W*H*3;
        const string CaptureArgs="-nostdin -hide_banner -loglevel error -f dshow -rtbufsize 8M "+
            "-i video=\"OBS Virtual Camera\" -map 0:v:0 -an -vf scale=432:768:flags=fast_bilinear:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=432:768:(ow-iw)/2:(oh-ih)/2:color=0x00FF00,setsar=1 "+
            "-threads 1 -pix_fmt bgr24 -f rawvideo pipe:1";
        readonly string ffmpeg;
        readonly Timer timer=new Timer {Interval=20};
        readonly Stopwatch clock=Stopwatch.StartNew();
        readonly object gate=new object();
        readonly Bitmap frame=new Bitmap(W,H,PixelFormat.Format24bppRgb);
        byte[] latest=new byte[Bytes];
        Process reader;
        Task task;
        long lastFrame,retryAt;
        bool fresh,valid,stopped;
        Point grab;
        protected override bool ShowWithoutActivation { get { return true; } }

        public CameraPreview(string root,Icon icon) {
            ffmpeg=Path.Combine(root,"controller","tools","ffmpeg.exe");
            Text="DigiLive 数字人画面"; Icon=icon;
            FormBorderStyle=FormBorderStyle.None;
            BackColor=Color.FromArgb(36,44,51);
            StartPosition=FormStartPosition.Manual;
            var area=Screen.PrimaryScreen.WorkingArea;
            int unit=Math.Max(6,Math.Min(48,Math.Min(area.Width/9,(area.Height-20)/16)));
            ClientSize=new Size(unit*9,unit*16);
            Location=new Point(area.Right-Width-8,area.Top+8);
            DoubleBuffered=true;
            MouseDown+=(o,e)=>grab=e.Location;
            MouseMove+=(o,e)=>{ if(e.Button==MouseButtons.Left) Location=new Point(Left+e.X-grab.X,Top+e.Y-grab.Y); };
            KeyDown+=(o,e)=>{ if(e.KeyCode==Keys.Escape) Close(); };
            var menu=new ContextMenuStrip();
            menu.Items.Add("重新连接画面",null,(o,e)=>Disconnect());
            menu.Items.Add("关闭画面窗口（Esc）",null,(o,e)=>Close());
            ContextMenuStrip=menu;
            timer.Tick+=(o,e)=>RefreshFrame();
            timer.Start();
        }

        void ReadFrames() {
            var start=new ProcessStartInfo(ffmpeg,CaptureArgs) {
                UseShellExecute=false,CreateNoWindow=true,RedirectStandardOutput=true,
                RedirectStandardError=true,WorkingDirectory=Path.GetDirectoryName(ffmpeg)
            };
            using(var p=new Process{StartInfo=start}) {
                try {
                    lock(gate) {
                        if(stopped) return;
                        p.Start(); reader=p;
                    }
                    p.BeginErrorReadLine();
                    var stream=p.StandardOutput.BaseStream;
                    var buf=new byte[Bytes];
                    while(true) {
                        for(int n=0;n<Bytes;) {
                            int read=stream.Read(buf,n,Bytes-n);
                            if(read==0) return;
                            n+=read;
                        }
                        // 慢窗口只取最新帧，不积压，也不让旧进程在重连后继续出画。
                        lock(gate) {
                            if(stopped || reader!=p) return;
                            var old=latest; latest=buf; buf=old;
                            lastFrame=clock.ElapsedMilliseconds; fresh=true;
                        }
                    }
                } catch(IOException) {
                } catch(InvalidOperationException) {
                } catch(System.ComponentModel.Win32Exception) {
                } finally {
                    lock(gate) {
                        if(reader==p) StopReader();
                        retryAt=clock.ElapsedMilliseconds+1500;
                    }
                }
            }
        }
        void StopReader() {
            var p=reader; reader=null; fresh=false;
            try { if(p!=null && !p.HasExited) p.Kill(); }
            catch(InvalidOperationException) {}
            catch(System.ComponentModel.Win32Exception) {}
        }
        void Disconnect() {
            lock(gate) StopReader();
            valid=false; Invalidate();
        }
        void RefreshFrame() {
            lock(gate) {
                long now=clock.ElapsedMilliseconds;
                if(reader!=null && now-lastFrame>3500) StopReader();
                if(reader==null) {
                    if(valid) {valid=false; Invalidate();}
                    if(!stopped && now>=retryAt && (task==null || task.IsCompleted)) {
                        lastFrame=now; task=Task.Run((Action)ReadFrames);
                    }
                    return;
                }
                if(!fresh) return;
                var dest=frame.LockBits(new Rectangle(0,0,W,H), ImageLockMode.WriteOnly, PixelFormat.Format24bppRgb);
                try { Marshal.Copy(latest,0,dest.Scan0,Bytes); }
                finally { frame.UnlockBits(dest); }
                fresh=false; valid=true;
            }
            Invalidate();
        }
        protected override void OnPaint(PaintEventArgs e) {
            base.OnPaint(e);
            if(valid) e.Graphics.DrawImage(frame,ClientRectangle);
        }
        protected override void Dispose(bool disposing) {
            if(disposing && !stopped) {
                timer.Stop(); timer.Dispose();
                lock(gate) { stopped=true; StopReader(); }
                frame.Dispose();
                if(ContextMenuStrip!=null) ContextMenuStrip.Dispose();
            }
            base.Dispose(disposing);
        }
    }

    // 固定捕获窗口。只有画面，永远不创建音频设备。工作台和视频号助手可独立收入托盘。
    sealed class ProductBackground : Form {
        const int W=720, H=1280, Bytes=W*H*3;
        readonly Timer timer = new Timer {Interval=20};
        readonly Bitmap frame = new Bitmap(W,H,PixelFormat.Format24bppRgb);
        readonly byte[] pixels = new byte[Bytes];
        readonly MemoryMappedFile bus;
        readonly MemoryMappedViewAccessor view;
        readonly string tag;
        int lastSeq, generation;
        long stamp;
        Point grab;
        bool dragging, valid;
        protected override bool ShowWithoutActivation { get { return true; } }
        static long Now() { return DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(); }

        public ProductBackground(string id, Icon icon) {
            tag=id;
            bus=MemoryMappedFile.OpenExisting(id, MemoryMappedFileRights.ReadWrite);
            view=bus.CreateViewAccessor(0,64+Bytes);
            Text="DigiLive 商品背景"; Icon=icon;
            BackColor=Color.FromArgb(36,44,51);
            StartPosition=FormStartPosition.Manual;
            FormBorderStyle=FormBorderStyle.None;
            var area=Screen.PrimaryScreen.WorkingArea;
            int unit=Math.Max(8,Math.Min(80,Math.Min(area.Width/9,area.Height/16)));
            ClientSize=new Size(unit*9,unit*16);
            Location=new Point(area.Right-Width,area.Bottom-Height);
            DoubleBuffered=true;
            MouseDown+=(o,e)=>{ if(e.Button==MouseButtons.Left) {grab=e.Location;dragging=true;} };
            MouseMove+=(o,e)=>{ if(dragging) Location=new Point(Left+e.X-grab.X,Top+e.Y-grab.Y); };
            MouseUp+=(o,e)=>dragging=false;
            timer.Tick+=(o,e)=>RefreshFrame();
            timer.Start();
        }
        public bool Uses(string id) { return !IsDisposed && tag==id; }
        void RefreshFrame() {
            int seq=view.ReadInt32(0);
            if(seq==0 || (seq&1)!=0) return;
            if(view.ReadInt32(4)!=1 || Math.Abs(Now()-view.ReadInt64(32))>3000) {
                if(valid) {valid=false; lastSeq=0; Invalidate();}
                return;
            }
            if(lastSeq==seq) return;
            int gen=view.ReadInt32(20);
            long time=view.ReadInt64(32);
            if(view.ReadArray<byte>(64,pixels,0,Bytes)!=Bytes || view.ReadInt32(0)!=seq) return;
            var dest=frame.LockBits(new Rectangle(0,0,W,H), ImageLockMode.WriteOnly, PixelFormat.Format24bppRgb);
            try { Marshal.Copy(pixels,0,dest.Scan0,Bytes); }
            finally { frame.UnlockBits(dest); }
            generation=gen; stamp=time; lastSeq=seq; valid=true;
            Invalidate();
        }
        protected override void OnPaint(PaintEventArgs e) {
            base.OnPaint(e);
            if(!valid || Math.Abs(Now()-stamp)>3000 || generation!=view.ReadInt32(20)) return;
            e.Graphics.InterpolationMode=InterpolationMode.Bilinear;
            e.Graphics.DrawImage(frame,ClientRectangle);
            if(WindowState!=FormWindowState.Minimized && Visible && generation==view.ReadInt32(20)){
                view.Write(40,Now()); view.Write(28,lastSeq); view.Write(24,generation);
            }
        }
        protected override void Dispose(bool disposing) {
            if(disposing) {
                timer.Stop(); timer.Dispose(); frame.Dispose();
                if(view!=null) view.Dispose();
                if(bus!=null) bus.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
