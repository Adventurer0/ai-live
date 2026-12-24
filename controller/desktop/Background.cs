using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.Drawing.Drawing2D;
using System.IO.MemoryMappedFiles;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace DigiLive {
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
