using System;
using System.Collections;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace DigiLive {
    // 只读取用户已登录的视频号助手自身返回的直播评论。没有请求重放、凭据读取或页面脚本。
    static class ChannelMessages {
        public const int Limit = 2 * 1024 * 1024;
        public static bool IsAssistant(string url) {
            Uri u;
            return Uri.TryCreate(url,UriKind.Absolute,out u) && u.Scheme=="https" &&
                u.IsDefaultPort && u.Host=="channels.weixin.qq.com" && u.UserInfo.Length==0;
        }
        public static bool IsFeed(string url) {
            if(!IsAssistant(url)) return false;
            string path=new Uri(url).AbsolutePath;
            const string segment="/mmfinderassistant-bin/live/msg";
            return path.EndsWith(segment,StringComparison.Ordinal) || path.Contains(segment+"/");
        }
        public static bool ShouldReconnect(string phase, bool visible, double sinceAttempt, double sinceData) {
            // 只重试自己的直播管理页。扫码、手动确认和正常返回数据时不刷新页面。
            if(sinceAttempt<50 || phase=="login" || phase=="format") return false;
            if(phase=="network") return true;
            if(phase=="online") return sinceData>32;
            if(phase=="offline") return sinceData>60;
            return !visible && phase=="waiting" && sinceAttempt>90 && sinceData>90;
        }
        static object Value(IDictionary<string,object> obj, string key) {
            object v;
            return obj!=null && obj.TryGetValue(key,out v) ? v : null;
        }
        static string Field(IDictionary<string,object> obj, string name) {
            object value=Value(obj,name);
            if(!(value is string || value is int || value is long || value is decimal)) return "";
            return Convert.ToString(value,CultureInfo.InvariantCulture);
        }
        public static string State(string phase) { return "{\"state\":\""+phase+"\"}"; }
        public static string Filter(string json) {
            if(String.IsNullOrWhiteSpace(json) || json.Length>Limit) return State("format");
            var codec=new JavaScriptSerializer{MaxJsonLength=Limit,RecursionLimit=64};
            var root=codec.DeserializeObject(json) as IDictionary<string,object>;
            var data=Value(root,"data") as IDictionary<string,object>;
            if(data==null) return State("format");
            var info=Value(data,"liveInfo") as IDictionary<string,object>;
            string live=Field(info,"liveId");
            if(live.Length==0 || live=="0") return State("offline");
            var list=Value(data,"msgList") as IList;
            if(list==null || live.Length>160) return State("format");
            var comments=new List<object>();
            for(int i=Math.Max(0,list.Count-256);i<list.Count;i++) {
                var msg=list[i] as IDictionary<string,object>;
                if(Field(msg,"type")!="1") continue;  // 1 = 观众评论，忽略进场、礼物及系统通知。
                var body=Value(msg,"content") as string;
                if(String.IsNullOrWhiteSpace(body) || body.Length>300) continue;
                string name=Field(msg,"nickname").Trim();
                body=body.Trim();
                if(name.Length>0 && body.StartsWith(name,StringComparison.Ordinal)) {
                    string tail=body.Substring(name.Length).TrimStart();
                    if(tail.StartsWith(":") || tail.StartsWith("：")) body=tail.Substring(1).Trim();
                }
                if(body.Length==0) continue;
                string id=Field(msg,"clientMsgId");
                if(id.Length==0 || id=="0") id=Field(msg,"msgId");
                string seq=Field(msg,"seq"), time=Field(msg,"createTime");
                if(time.Length==0) time=Field(msg,"msgTime");
                if(id.Length>160 || seq.Length>160 || time.Length>48) continue;
                comments.Add(new { id=id, seq=seq, text=body, time=time });
            }
            return codec.Serialize(new { state="feed", live=live, comments=comments });
        }
    }

    sealed class ChannelAssistant : Form {
        const string Address="https://channels.weixin.qq.com/platform/live/liveBuild";
        WebView2 browser=new WebView2();
        readonly Label status=new Label();
        readonly Timer timer=new Timer {Interval=5000};
        readonly Action<string> send;
        readonly string profile;
        DateTime lastPacket=DateTime.MinValue, lastAttempt=DateTime.MinValue;
        bool stopped, loading, initialized, replaceBrowser;
        int version;
        string lastState="", liveId="";
        bool checkingShop;
        static readonly Lazy<string> ShopScript=new Lazy<string>(() => {
            using(var resource=typeof(ChannelAssistant).Assembly.GetManifestResourceStream("DigiLive.Shop.js"))
            using(var reader=new StreamReader(resource, Encoding.UTF8)) return reader.ReadToEnd().Trim();
        });
        // 只接受控制进程同一条匿名管道上的本场核验或单次讲解请求。
        public async void CheckShop(string encoded) {
            if(stopped || checkingShop || !initialized || lastState!="online" || liveId.Length==0 ||
               (DateTime.UtcNow-lastPacket).TotalSeconds>25 || encoded.Length>512*1024) return;
            checkingShop=true;
            var view=browser; int ticket=version;
            string observed=liveId;
            try {
                var codec=new JavaScriptSerializer{MaxJsonLength=512*1024,RecursionLimit=15};
                var request=codec.DeserializeObject(Encoding.UTF8.GetString(Convert.FromBase64String(encoded))) as IDictionary<string,object>;
                Guid guid;
                if(request==null || !Guid.TryParseExact(request["nonce"] as string,"N",out guid) ||
                   request["live"] as string!=observed || !ChannelMessages.IsAssistant(view.CoreWebView2.Source) ||
                   !new Uri(view.CoreWebView2.Source).AbsolutePath.StartsWith("/platform/live/",StringComparison.Ordinal)) return;
                var op=request["op"] as string;
                if(op!="read" && op!="take") return;
                // 不将场次标识、管道令牌、弹幕或账号数据放入页面。
                request.Remove("live");request.Remove("nonce");
                var result=await view.CoreWebView2.ExecuteScriptAsync(ShopScript.Value+"("+codec.Serialize(request)+")");
                if(stopped || ticket!=version || observed!=liveId || lastState!="online" || browser!=view ||
                   !ChannelMessages.IsAssistant(view.CoreWebView2.Source)) return;
                var data=codec.DeserializeObject(result) as IDictionary<string,object>;
                if(data!=null) send(codec.Serialize(new {state="cards",live=observed,nonce=guid.ToString("N"),data=data}));
            } catch(Exception) { /* 无法确认时由控制器超时转人工，绝不重复点击。 */ }
            finally { checkingShop=false; }
        }
        public ChannelAssistant(string directory, Icon icon, Action<string> push) {
            profile=Path.Combine(directory,"Channels");
            Text="DigiLive  ·  视频号助手";
            Icon=icon; send=push;
            Font=new Font("Microsoft YaHei UI",10f);
            StartPosition=FormStartPosition.CenterScreen;
            var area=Screen.PrimaryScreen.WorkingArea;
            Size=new Size(Math.Min(1210,area.Width),Math.Min(850,area.Height));
            MinimumSize=new Size(Math.Min(720,area.Width),Math.Min(540,area.Height));
            var bar=new Panel{Dock=DockStyle.Top,Height=56,Padding=new Padding(16,8,12,8),
                              BackColor=Color.FromArgb(18,31,40)};
            status.Dock=DockStyle.Fill; status.TextAlign=ContentAlignment.MiddleLeft;
            status.ForeColor=Color.FromArgb(132,235,201);status.AutoEllipsis=true;
            var refresh=new Button{Text="重新接入",Dock=DockStyle.Right,Width=102,FlatStyle=FlatStyle.Flat,ForeColor=Color.White};
            var hide=new Button{Text="后台运行",Dock=DockStyle.Right,Width=102,FlatStyle=FlatStyle.Flat,ForeColor=Color.White};
            refresh.Click+=(o,e)=>Reconnect();
            hide.Click+=(o,e)=>Hide();
            bar.Controls.Add(status);bar.Controls.Add(refresh);bar.Controls.Add(hide);
            browser.Dock=DockStyle.Fill;
            Controls.Add(browser);Controls.Add(bar);
            Resize+=(o,e)=>{ if(WindowState==FormWindowState.Minimized) Hide(); };
            Shown+=async (o,e)=>await Init();
            timer.Tick+=(o,e)=>{
                var now=DateTime.UtcNow;
                if(stopped || loading) return;
                double since=(now-lastAttempt).TotalSeconds;
                if(replaceBrowser && since>=10) { Reconnect(); return; }
                if(!initialized || !ChannelMessages.ShouldReconnect(lastState, Visible, since,
                        (now-lastPacket).TotalSeconds)) return;
                if(lastState=="online") Set("network","直播消息已中断，正在重新接入…");
                Reconnect();
            };
            timer.Start();
        }
        public void RestoreWindow() { Show();WindowState=FormWindowState.Normal;Activate();BringToFront(); }
        void Set(string phase,string text) {
            if(stopped) return;
            status.Text=text;
            if(lastState==phase) return;
            lastState=phase;
            if(phase!="online") {
                liveId="";
                try { send(ChannelMessages.State(phase)); }
                catch(InvalidOperationException) { status.Text="处理队列繁忙，正在等待下一批消息。"; }
            }
        }
        async Task Init() {
            if(stopped || loading || initialized) return;
            loading=true;
            Set("opening","正在打开视频号助手…");
            try {
                var env=await CoreWebView2Environment.CreateAsync(null,profile);
                if(stopped) return;
                await browser.EnsureCoreWebView2Async(env);
                if(stopped) return;
                var activeView=browser;
                var core=activeView.CoreWebView2;
                core.IsMuted=true;
                core.Settings.IsWebMessageEnabled=false;
                core.Settings.AreHostObjectsAllowed=false;
                core.Settings.IsPasswordAutosaveEnabled=false;
                core.Settings.IsGeneralAutofillEnabled=false;
                core.Settings.AreDevToolsEnabled=false;
                core.NewWindowRequested+=(s,e)=>{
                    e.Handled=true;
                    if(ChannelMessages.IsAssistant(e.Uri)) core.Navigate(e.Uri);
                };
                core.NavigationStarting+=(s,e)=>{
                    if(stopped || activeView!=browser || replaceBrowser) return;
                    version++;
                    Set("loading","正在连接视频号助手…");
                };
                core.NavigationCompleted+=(s,e)=>{
                    if(stopped || activeView!=browser || lastState=="online" || replaceBrowser) return;
                    if(!e.IsSuccess) Set("network","网络异常，稍后自动重连。也可以点「重新接入」。");
                    else if(core.Source.IndexOf("/login",StringComparison.OrdinalIgnoreCase)>=0)
                        Set("login","请使用本场视频号的微信扫码登录。");
                    else Set("waiting","如有二维码请扫码，登录后进入本场直播管理。正在等待直播数据。");
                };
                core.ProcessFailed+=(s,e)=>{
                    if(stopped || activeView!=browser) return;
                    if(e.ProcessFailedKind==CoreWebView2ProcessFailedKind.RenderProcessExited)
                        Set("network","助手页面中断，正在重连。");
                    else if(e.ProcessFailedKind==CoreWebView2ProcessFailedKind.BrowserProcessExited) {
                        ++version;
                        initialized=false; replaceBrowser=true; lastAttempt=DateTime.UtcNow;
                        Set("loading","助手进程已退出，正在恢复连接…");
                    }
                };
                core.WebResourceResponseReceived+=OnResponse;
                initialized=true;
                lastAttempt=DateTime.UtcNow;
                core.Navigate(Address);
            } catch(Exception) {
                Set("error","助手初始化失败，请点「重新接入」或检查 WebView2。");
            } finally { loading=false; }
        }
        async void Reconnect() {
            if(stopped || loading) return;
            if(replaceBrowser) {
                replaceBrowser=false;
                var previous=browser;
                browser=new WebView2 { Dock=DockStyle.Fill };
                Controls.Remove(previous);previous.Dispose();
                Controls.Add(browser);browser.BringToFront();
            }
            if(!initialized) { await Init();return; }
            lastAttempt=DateTime.UtcNow;
            try { browser.CoreWebView2.Navigate(Address); }
            catch(Exception) { Set("error","无法重新连接，请停止后重新开启自动接收。"); }
        }
        async void OnResponse(object sender,CoreWebView2WebResourceResponseReceivedEventArgs e) {
            int ticket=version;
            try {
                if(stopped || replaceBrowser || !ChannelMessages.IsAssistant(browser.CoreWebView2.Source) ||
                   !ChannelMessages.IsFeed(e.Request.Uri)) return;
                if(e.Response.StatusCode==401 || e.Response.StatusCode==403) {
                    Set("login","请在视频号助手确认登录及账号权限。"); return;
                }
                if(e.Response.StatusCode!=200) {
                    Set("network","直播消息接口未就绪，稍后自动重试。");return;
                }
                using(var input=await e.Response.GetContentAsync())
                using(var bytes=new MemoryStream()) {
                    if(stopped || ticket!=version || input==null) return;
                    var buffer=new byte[16384];
                    int n;
                    while((n=await input.ReadAsync(buffer,0,buffer.Length))>0) {
                        if(stopped || ticket!=version) return;
                        if(bytes.Length+n>ChannelMessages.Limit) { Set("format","消息过大，已跳过此批。");return; }
                        bytes.Write(buffer,0,n);
                    }
                    var json=Encoding.UTF8.GetString(bytes.ToArray());
                    string packet=await Task.Run(()=>ChannelMessages.Filter(json));
                    if(stopped || ticket!=version) return;
                    lastPacket=DateTime.UtcNow;
                    if(packet==ChannelMessages.State("offline")) {
                        Set("offline","正在等待本场直播数据，请核对账号和直播管理页面。"); return;
                    }
                    if(packet==ChannelMessages.State("format")) {
                        Set("format","返回数据中没有可识别的评论列表，请检查直播管理页面。");return;
                    }
                    var feed=new JavaScriptSerializer{MaxJsonLength=ChannelMessages.Limit}.DeserializeObject(packet) as IDictionary<string,object>;
                    liveId=feed["live"] as string ?? "";
                    send(packet);
                    Set("online","直播消息已接通  ·  "+DateTime.Now.ToString("HH:mm:ss")+"  ·  关闭此窗口后仍在后台接收");
                }
            } catch(Exception) {
                if(!stopped && ticket==version) Set("format","本次消息无法读取，正在等待下一批。");
            }
        }
        protected override void OnFormClosing(FormClosingEventArgs e) {
            if(!stopped && e.CloseReason==CloseReason.UserClosing) { e.Cancel=true;Hide(); }
            base.OnFormClosing(e);
        }
        public void End() {
            if(stopped) return;
            stopped=true;version++;
            timer.Stop();timer.Dispose();
            Close();Dispose();
        }
    }
}
