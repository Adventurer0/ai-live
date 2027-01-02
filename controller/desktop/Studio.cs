using System;
using System.IO;
using System.Collections.Concurrent;
using System.Diagnostics;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace DigiLive {
    // No port-based termination. The job contains only our child controller and its descendants.
    sealed class ChildJob : IDisposable {
        [StructLayout(LayoutKind.Sequential)]
        struct Limit {
            public long perProcess, perJob;
            public uint flags;
            public UIntPtr minWork, maxWork;
            public uint processCount;
            public UIntPtr affinity;
            public uint priority, scheduling;
            public ulong readOps, writeOps, otherOps, readBytes, writeBytes, otherBytes;
            public UIntPtr memory, jobMemory, peakMemory, peakJobMemory;
        }
        [DllImport("kernel32.dll", CharSet=CharSet.Unicode)] static extern IntPtr CreateJobObject(IntPtr a, string name);
        [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(IntPtr h, int cls, ref Limit info, int len);
        [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr h, IntPtr child);
        [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
        IntPtr job;
        public void Own(Process child) {
            job = CreateJobObject(IntPtr.Zero,null);
            var info = new Limit { flags=0x2000 };
            if(job == IntPtr.Zero || !SetInformationJobObject(job,9,ref info,Marshal.SizeOf(info)) ||
                !AssignProcessToJobObject(job,child.Handle))
                throw new InvalidOperationException("无法托管子进程，请退出旧的启动工具后重试。");
        }
        public void Dispose(){ if(job != IntPtr.Zero){ CloseHandle(job); job = IntPtr.Zero; } }
    }

    class Studio : Form {
        const string Home = "http://127.0.0.1:8030/control.html";
        static readonly Color Bg = Color.FromArgb(17,22,31), Ink = Color.FromArgb(242,246,252),
            Mint = Color.FromArgb(88,226,190);
        // 安装版独立使用自己的配置、登录目录和退出事件，不能误关原来的工作台。
        static readonly string HomeDir=AppDomain.CurrentDomain.BaseDirectory;
        static readonly bool Installed=File.Exists(Path.Combine(HomeDir,"DigiLive.install"));
        static readonly bool Standard=Installed && File.Exists(Path.Combine(HomeDir,"DigiLive.standard"));
        static bool useExternal;
        static readonly string WorkEvent=Standard ? @"Local\DigiLive.Standard.8030" : Installed ? @"Local\DigiLive.Installed.8030" : @"Local\DigiLive.Workspace.8030";
        static readonly string profile = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "DigiLive",Standard ? "Studio-Standard" : Installed ? "Studio-Installed" : "Studio");
        readonly string root, python;
        readonly WebView2 view = new WebView2();
        readonly Label status = new Label();
        readonly NotifyIcon tray = new NotifyIcon();
        readonly ChildJob job = new ChildJob();
        readonly ToolStripMenuItem[] modes = new ToolStripMenuItem[3];
        readonly string[] options = { "每次询问", "隐藏到托盘", "全部退出" };
        Process server;
        ChannelAssistant channels;
        ProductBackground background;
        CameraPreview preview;
        bool castBusy;
        async void CastCommand(string action) {
            if(castBusy || closing) return;
            castBusy=true;
            string answer;
            try {
                if(action=="cast-screen") {
                    ShowCamera();
                    answer="在抖音添加「窗口捕获」，选择 DigiLive 数字人画面。声音仍需单独选择。";
                } else if(action=="cast-open") {
                    answer=await Task.Run(()=>DualCast.Open());
                } else {
                    var result=await Task.Run(()=>DualCast.Check(root,action=="cast-test",Standard && !useExternal ? server.Id : 0));
                    answer=new System.Web.Script.Serialization.JavaScriptSerializer().Serialize(result);
                }
            } catch(Exception) { answer="无法完成操作。请检查本机客户端或手动打开直播伴侣。"; }
            finally { castBusy=false; }
            if(closing || view.IsDisposed) return;
            try {
                if(IsConsole(view.CoreWebView2.Source))
                    view.CoreWebView2.PostWebMessageAsString("cast "+answer);
            } catch(InvalidOperationException) {}
        }

        void ShowCamera() {
            if(closing) return;
            if(!File.Exists(Path.Combine(root,"controller","tools","ffmpeg.exe"))) {
                MessageBox.Show(this,"工作台缺少画面读取组件 ffmpeg.exe。请检查安装目录。","DigiLive");
                return;
            }
            if(preview==null || preview.IsDisposed) {
                preview=new CameraPreview(root,Icon);
                preview.Show();
            } else {
                preview.WindowState=FormWindowState.Normal;
                preview.BringToFront();
            }
        }
        void SetBackground(string tag) {
            try {
                if(background!=null && !background.Uses(tag)) {
                    background.Dispose(); background=null;
                }
                Guid id;
                const string prefix="DigiLiveFrames";
                if(tag.StartsWith(prefix,StringComparison.Ordinal) && Guid.TryParseExact(tag.Substring(prefix.Length),"N",out id)) {
                    if(background==null) background=new ProductBackground(tag,Icon);
                    background.WindowState=FormWindowState.Normal;
                    background.Show();
                }
            } catch(Exception) { if(background!=null) background.Dispose(); background=null; }
        }
        void ChooseClips() {
            using(var folder=new FolderBrowserDialog { Description="选择本机商品视频目录，按商品名匹配，原视频不会被修改。",ShowNewFolderButton=false }) {
                if(folder.ShowDialog(this)==DialogResult.OK && !closing)
                    view.CoreWebView2.PostWebMessageAsString("clips "+folder.SelectedPath);
            }
        }
        string channelsToken;
        readonly BlockingCollection<string> outgoing=new BlockingCollection<string>(40);
        readonly ToolStripMenuItem assistantItem=new ToolStripMenuItem("打开视频号助手"){Enabled=false};
        int mode;
        bool finished, closing, dispatching, initialized, failed, hiddenOnce;
        FormWindowState previousState=FormWindowState.Normal;
        string Setting { get { return Path.Combine(profile,"close-mode.txt"); } }
        [STAThread] static void Main(string[] args) {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            if(args.Length==1 && args[0]=="--read-shelf") {
                // 只读检查只使用工作台自己的助手，无引擎、无播报、无操作员命令管道。
                Environment.ExitCode=ChannelAssistant.ReadShelf(profile);
                return;
            }
            if(Installed) {
                if(args.Length==1 && (args[0]=="--stop" || args[0]=="--tray")) {
                    string name=WorkEvent+(args[0]=="--stop" ? ".Stop" : ".Hide");
                    try { using(var cmd=EventWaitHandle.OpenExisting(name)) cmd.Set(); }
                    catch(WaitHandleCannotBeOpenedException) { }
                    return;
                }
                useExternal=Standard && args.Length==1 && args[0]=="--external";
                var local=Path.Combine(HomeDir,@"build\local-runtime\python\python.exe");
                if(!File.Exists(local) || (!Standard && !File.Exists(Path.Combine(HomeDir,@"tools\LocalEngine.exe")))) {
                    MessageBox.Show("工作台组件不完整，请重新运行安装程序修复。","DigiLive");
                    return;
                }
                args=new[]{HomeDir,local};
            }
            bool first;
            using(var running=Installed ? new Mutex(false,Standard ? @"Local\DigiLive.Studio.Standard.Running" : @"Local\DigiLive.Studio.Installed.Running") : null)
            using(var activate=new EventWaitHandle(false,EventResetMode.AutoReset,WorkEvent,out first)) {
                if(!first){ activate.Set(); return; }
                try {
                    if(args.Length!=2) throw new ArgumentException("请从项目的 Start-DigiLive-Controller.cmd 或桌面快捷方式启动。");
                    using(var stop=new EventWaitHandle(false,EventResetMode.AutoReset,WorkEvent+".Stop"))
                    using(var hide=new EventWaitHandle(false,EventResetMode.AutoReset,WorkEvent+".Hide"))
                    using(var form=new Studio(args[0],args[1])) {
                        // 控制命令仅作用于当前会话里运行的这一份工作台。
                        var handle=form.Handle;
                        var showWait=ThreadPool.RegisterWaitForSingleObject(activate,(o,t)=>form.OnUi(form.Restore),null,-1,false);
                        var stopWait=ThreadPool.RegisterWaitForSingleObject(stop,(o,t)=>form.OnUi(()=>form.Request("exit")),null,-1,false);
                        var hideWait=ThreadPool.RegisterWaitForSingleObject(hide,(o,t)=>form.OnUi(form.HideWindow),null,-1,false);
                        try { Application.Run(form); }
                        finally {
                            showWait.Unregister(null); stopWait.Unregister(null); hideWait.Unregister(null);
                            form.Release();
                        }
                    }
                } catch(Exception e) { MessageBox.Show(e.Message,"DigiLive 启动失败",MessageBoxButtons.OK,MessageBoxIcon.Error); }
            }
        }
        void OnUi(Action action) {
            try { if(IsHandleCreated && !IsDisposed) BeginInvoke(action); } catch(InvalidOperationException){}
        }
        Studio(string directory,string interpreter) {
            root=Path.GetFullPath(directory); python=Path.GetFullPath(interpreter);
            Directory.CreateDirectory(profile);
            Directory.CreateDirectory(Path.Combine(root,"logs"));
            Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            Text=Standard ? (useExternal ? "DigiLive   ·   外部引擎" : "DigiLive   ·   独立工作台") : "DigiLive   ·   数字人直播工作台";
            BackColor=Bg; ForeColor=Ink; Font=new Font("Microsoft YaHei UI",10f);
            StartPosition=FormStartPosition.CenterScreen;
            var screen=Screen.PrimaryScreen.WorkingArea;
            Size=new Size(Math.Min(1440,screen.Width),Math.Min(940,screen.Height));
            MinimumSize=new Size(Math.Min(850,screen.Width),Math.Min(580,screen.Height));
            if(screen.Width<=1440 || screen.Height<=880) WindowState=FormWindowState.Maximized;
            view.Dock=DockStyle.Fill; view.DefaultBackgroundColor=Bg; view.Visible=false;
            status.Dock=DockStyle.Fill; status.TextAlign=ContentAlignment.MiddleCenter;
            status.ForeColor=Mint; status.Font=new Font("Microsoft YaHei UI",14f);
            status.Text=Standard ? "DigiLive\r\n\r\n正在启动独立工作台…" : "DigiLive\r\n\r\n正在准备工作台和数字人引擎…";
            Controls.Add(view); Controls.Add(status);
            var menu=new ContextMenuStrip();
            menu.Items.Add("打开直播工作台",null,(o,e)=>Restore());
            menu.Items.Add("隐藏到托盘",null,(o,e)=>HideWindow());
            assistantItem.Click+=(o,e)=>{ if(channels!=null) channels.RestoreWindow(); };
            menu.Items.Add(assistantItem);
            menu.Items.Add("打开数字人画面（静音）",null,(o,e)=>ShowCamera());
            var pref=new ToolStripMenuItem("关闭窗口时");
            for(int i=0;i<modes.Length;i++) {
                int idx=i;
                modes[i]=new ToolStripMenuItem(options[i],null,(o,e)=>Mode(idx,true));
                pref.DropDownItems.Add(modes[i]);
            }
            menu.Items.Add(pref);
            int saved=0;
            if(File.Exists(Setting)) int.TryParse(File.ReadAllText(Setting),out saved);
            Mode(saved,false);
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("全部退出 DigiLive",null,(o,e)=>Request("exit"));
            tray.Text="DigiLive · 数字人直播工作台";
            tray.Icon=Icon; tray.ContextMenuStrip=menu;
            tray.MouseDoubleClick+=(o,e)=>{ if(e.Button==MouseButtons.Left) Restore(); };
            tray.Visible=true;
            previousState=WindowState;
            Resize+=(o,e)=>{
                if(WindowState!=FormWindowState.Minimized) previousState=WindowState;
                else HideWindow();
            };
            Shown+=async (o,e)=>await StartStudio();
        }
        void Mode(int selected,bool persist) {
            mode=(selected>=0 && selected<3)?selected:0;
            for(int i=0;i<modes.Length;i++) modes[i].Checked=(mode==i);
            SyncMode();
            if(persist) try {
                File.WriteAllText(Setting+".tmp",mode.ToString());
                if(File.Exists(Setting)) File.Replace(Setting+".tmp",Setting,null);
                else File.Move(Setting+".tmp",Setting);
            } catch(Exception){ MessageBox.Show(this,"本次选择已生效，偏好写入失败。","DigiLive"); }
        }
        void SyncMode() {
            if(!initialized || failed || closing) return;
            try { view.CoreWebView2.PostWebMessageAsString("mode"+mode); }
            catch(InvalidOperationException) { }
        }
        void Restore() {
            if(closing) return;
            Show();
            if(WindowState==FormWindowState.Minimized) WindowState=previousState;
            Activate(); BringToFront();
            if(view.Visible) {
                view.Focus();
                if(initialized && !failed) {
                    try { view.CoreWebView2.PostWebMessageAsString("restore"); }
                    catch(InvalidOperationException) { }
                }
            }
        }
        void HideWindow(){
            if(closing || !Visible) return;
            Hide();
            if(channels!=null) channels.Hide();
            if(!hiddenOnce) {
                hiddenOnce=true;
                tray.ShowBalloonTip(2200,"DigiLive 正在后台运行","讲解和回答继续。双击图标恢复，右键可全部退出。",ToolTipIcon.Info);
            }
        }
        DouyinAssistant douyin;
        string douyinToken;
        void EndDouyin() {
            douyinToken=null;
            if(douyin!=null) {douyin.End();douyin=null;}
        }
        void OpenDouyin(string line) {
            if(line=="DOUYIN STOP"){EndDouyin();return;}
            string[] parts=line.Split(' ');
            Guid guid;
            if(parts.Length!=3 || !Guid.TryParseExact(parts[1],"N",out guid) ||
               !System.Text.RegularExpressions.Regex.IsMatch(parts[2],"^(?:shop|[1-9][0-9]{0,19})$")) return;
            string id=parts[1];
            if(douyin==null || id!=douyinToken) {
                EndDouyin();douyinToken=id;
                douyin=new DouyinAssistant(profile,Icon,parts[2],json=>SendFeed(id,json));
            }
            douyin.RestoreWindow();
        }
        void EndChannels() {
            assistantItem.Enabled=false;
            channelsToken=null;
            if(channels!=null){ channels.End();channels=null; }
        }
        void SendFeed(string token,string message) {
            if(closing || (token!=channelsToken && token!=douyinToken)) return;
            var line="FEED "+token+" "+Convert.ToBase64String(Encoding.UTF8.GetBytes(message));
            if(line.Length>1024*1024 || !outgoing.TryAdd(line))
                throw new InvalidOperationException("评论队列已满");
        }
        void ForwardFeed() {
            try {
                foreach(string line in outgoing.GetConsumingEnumerable()) {
                    if(closing) break;
                    server.StandardInput.WriteLine(line);server.StandardInput.Flush();
                }
            }catch(IOException){}catch(InvalidOperationException){}
        }
        async void WatchChannels() {
            try {
                while(!closing) {
                    var line=await server.StandardOutput.ReadLineAsync();
                    if(line==null || closing) return;
                    if(line.StartsWith("DOUYIN ",StringComparison.Ordinal)) {OpenDouyin(line);continue;}
                    if(line=="CHANNELS STOP"){ EndChannels(); continue; }
                    if(line.StartsWith("VIDEO ",StringComparison.Ordinal)){ SetBackground(line.Substring(6)); continue; }
                    if(line.StartsWith("SHOP ",StringComparison.Ordinal)){
                        string[] fields=line.Split(new[]{' '},3);
                        if(fields.Length==3 && channels!=null && fields[1]==channelsToken) channels.CheckShop(fields[2]);
                        else if(fields.Length==3 && douyin!=null && fields[1]==douyinToken) douyin.CheckShop(fields[2]);
                        continue;
                    }
                    if(!line.StartsWith("CHANNELS OPEN ",StringComparison.Ordinal)) continue;
                    string id=line.Substring("CHANNELS OPEN ".Length);
                    Guid guid;
                    if(!Guid.TryParseExact(id,"N",out guid)) continue;
                    bool opened=channels==null || id!=channelsToken;
                    if(opened) {
                        EndChannels(); channelsToken=id;
                        channels=new ChannelAssistant(profile,Icon,json=>SendFeed(id,json));
                        assistantItem.Enabled=true;
                    }
                    if(opened && !Visible) {
                        channels.Show();channels.Hide();
                    } else channels.RestoreWindow();
                }
            } catch(Exception) { if(!closing) {EndChannels();EndDouyin();} }
        }
        async Task StartStudio() {
            try {
                var start=new ProcessStartInfo(python,"-B -u -X utf8 -m "+(Installed ? "ctl.installed"+(useExternal ? " --external" : "") : "ctl.desktop")) {
                    WorkingDirectory=Path.Combine(root,"controller"),UseShellExecute=false,CreateNoWindow=true,
                    RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,
                    StandardOutputEncoding=Encoding.UTF8,StandardErrorEncoding=Encoding.UTF8
                };
                start.EnvironmentVariables["PYTHONUTF8"]="1";
                start.EnvironmentVariables["PYTHONIOENCODING"]="utf-8";
                // Python 单独直连本机引擎。这里不能设置 NO_PROXY，否则会遮蔽 Windows 的 HTTPS 代理。
                server=new Process{StartInfo=start,EnableRaisingEvents=true};
                server.ErrorDataReceived+=(s,e)=>{
                    if(!String.IsNullOrEmpty(e.Data)) try {
                        File.AppendAllText(Path.Combine(root,"logs","desktop-controller.log"),e.Data+Environment.NewLine,Encoding.UTF8);
                    } catch(IOException){}
                };
                server.Exited+=(s,e)=>OnUi(()=>{ if(initialized && !closing) Failure("控制器意外退出，请关闭本窗口后重新启动。"); });
                server.Start(); job.Own(server); server.BeginErrorReadLine();
                server.StandardInput.WriteLine("DIGILIVE/1"); server.StandardInput.Flush();
                var ready=server.StandardOutput.ReadLineAsync();
                if(await Task.WhenAny(ready,Task.Delay(30000))!=ready) throw new Exception("控制器初始化超时，请检查 logs 目录。");
                string msg=await ready;
                if(closing) return;
                if(msg==null || !msg.StartsWith("READY ")) throw new Exception(msg!=null && msg.StartsWith("ERROR ")?msg.Substring(6):"控制器启动失败，请检查 logs/desktop-controller.log。");
                string session=msg.Substring(6);
                var env=await CoreWebView2Environment.CreateAsync(null,Path.Combine(profile,"WebView"));
                if(closing) return;
                await view.EnsureCoreWebView2Async(env);
                if(closing) return;
                var core=view.CoreWebView2;
                var cookie=core.CookieManager.CreateCookie("ctl_session",session,"127.0.0.1","/");
                cookie.IsHttpOnly=true;
                cookie.SameSite=CoreWebView2CookieSameSiteKind.Strict;
                core.CookieManager.AddOrUpdateCookie(cookie);
                core.Settings.IsPasswordAutosaveEnabled=false;
                core.Settings.IsGeneralAutofillEnabled=false;
                core.Settings.AreDefaultContextMenusEnabled=false;
                core.Settings.IsStatusBarEnabled=false;
                core.Settings.IsWebMessageEnabled=true;
                core.NavigationStarting+=(o,e)=>{ if(!IsConsole(e.Uri)) e.Cancel=true; };
                core.NewWindowRequested+=(o,e)=>{
                    e.Handled=true;
                    if(e.Uri.StartsWith("http://127.0.0.1:8030/stage?",StringComparison.Ordinal))
                        Process.Start(new ProcessStartInfo(e.Uri){UseShellExecute=true});
                };
                core.WebMessageReceived+=(o,e)=>{
                    if(!IsConsole(e.Source) || closing) return;
                    string action;
                    try { action=e.TryGetWebMessageAsString(); } catch(ArgumentException) { return; }
                    if(action=="hide") HideWindow();
                    else if(action=="choose-clips") ChooseClips();
                    else if(action=="cast-test" || action=="cast-audio" || action=="cast-open" || action=="cast-screen")
                        CastCommand(action);
                    else if(action=="exit" || action=="confirmed") ExitAll();
                    else if(action=="mode0" || action=="mode1" || action=="mode2") Mode(action[4]-'0',true);
                    else if(action=="ready"){
                        status.Visible=false; view.Visible=true; view.BringToFront(); SyncMode();
                        view.CoreWebView2.PostWebMessageAsString("cast-enabled");
                    }
                };
                core.NavigationCompleted+=(o,e)=>{
                    if(!e.IsSuccess && !closing) Failure("无法加载控制台。请检查控制器状态后重新启动。");
                    else if(e.IsSuccess && !failed){status.Visible=false;view.Visible=true;view.BringToFront();}
                };
                core.ProcessFailed+=(o,e)=>{if(!closing && (e.ProcessFailedKind==CoreWebView2ProcessFailedKind.BrowserProcessExited ||
                    e.ProcessFailedKind==CoreWebView2ProcessFailedKind.RenderProcessExited)) Failure("界面进程中断，请全部退出后重新启动。");};
                initialized=true;
                if(server.HasExited) throw new Exception("控制器已退出，请查看日志。");
                core.Navigate(Home);
                new Thread(ForwardFeed){IsBackground=true,Name="Channels pipe"}.Start();
                WatchChannels();
            } catch(Exception e){ if(!closing) Failure(e.Message); }
        }
        bool IsConsole(string address) {
            return address==Home || address.StartsWith(Home+"#",StringComparison.Ordinal);
        }
        void Failure(string message) {
            if(failed || closing) return;
            failed=true; SetBackground(""); EndChannels();EndDouyin();Restore(); view.Visible=false;
            status.Visible=true; status.BringToFront();
            status.Text="DigiLive  ·  启动或运行异常\r\n\r\n"+message+"\r\n\r\n请关闭本窗口后重试。";
            status.ForeColor=Color.FromArgb(250,187,139);
            StopChild();
        }
        // 保留一个窗口和一个焦点范围，关闭选择和草稿提示都在工作台显示。
        async void Request(string action) {
            if(closing || finished || dispatching) return;
            if(!initialized || failed) { ExitAll(); return; }
            Restore();
            dispatching=true;
            try {
                var script="window.DigiDesktop ? window.DigiDesktop.request('"+action+"',"+mode+") : 'missing'";
                var check=view.CoreWebView2.ExecuteScriptAsync(script);
                if(await Task.WhenAny(check,Task.Delay(3500))==check && (await check).Trim('"')=="handled") return;
            } catch(Exception) { }
            finally { dispatching=false; }
            if(closing || finished) return;
            var result=MessageBox.Show(this,"工作台暂时没有响应，无法确认草稿是否保存。仍要停止本机排播并全部退出吗？",
                "DigiLive",MessageBoxButtons.YesNo,MessageBoxIcon.Warning,MessageBoxDefaultButton.Button2);
            if(result==DialogResult.Yes) ExitAll();
        }
        protected override void OnFormClosing(FormClosingEventArgs e) {
            if(!finished && e.CloseReason!=CloseReason.WindowsShutDown && e.CloseReason!=CloseReason.TaskManagerClosing) {
                e.Cancel=true;
                if(!closing) OnUi(()=>{
                    if(failed || !initialized) ExitAll();
                    else if(mode==1) HideWindow();
                    else Request(mode==2?"exit":"ask");
                });
            }
            base.OnFormClosing(e);
        }
        async void ExitAll() {
            if(closing || finished) return;
            closing=true; SetBackground(""); EndChannels();EndDouyin();
            view.Visible=false;status.Visible=true;status.BringToFront();
            status.Text="正在结束排播并关闭工作台…"; tray.Text="DigiLive · 正在退出";
            await Task.Run((Action)StopChild);
            finished=true; Close();
        }
        readonly object stopLock=new object();
        void StopChild() {
            lock(stopLock) {
                outgoing.CompleteAdding();
                var child=server;
                if(child==null) return;
                try {
                    if(!child.HasExited){
                        try { child.StandardInput.WriteLine("EXIT"); child.StandardInput.Close(); }catch(Exception){}
                        if(!child.WaitForExit(12000) && !child.HasExited) child.Kill();
                    }
                }catch(InvalidOperationException){}finally{job.Dispose();}
            }
        }
        void Release() {
            if(preview!=null && !preview.IsDisposed) preview.Dispose();
            closing=true; SetBackground(""); EndChannels();EndDouyin();tray.Visible=false; tray.Dispose();
            StopChild();
            if(server!=null)server.Dispose();
            job.Dispose();
        }
    }
}
