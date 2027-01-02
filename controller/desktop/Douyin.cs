using System;
using System.Collections;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace DigiLive {
    sealed class DouyinAssistant : Form {
        readonly WebView2 browser=new WebView2 {Dock=DockStyle.Fill};
        readonly Label status=new Label {AutoSize=true,Padding=new Padding(6,9,0,0)};
        readonly Timer timer=new Timer {Interval=600};
        readonly JavaScriptSerializer json=new JavaScriptSerializer {MaxJsonLength=262144};
        readonly Action<string> send;
        readonly string room, script, url, shopScript;
        bool checkingShop, approved;
        bool Merchant { get { return room=="shop"; } }
        const string Control="https://fxg.jinritemai.com/ffa/content-tool/live/control";
        bool stopped, busy, ready, pick;
        int generation;
        public DouyinAssistant(string profile,Icon icon,string number,Action<string> sink) {
            room=number;send=sink;url=Merchant ? Control : "https://live.douyin.com/"+room;
            Text="DigiLive · 抖音弹幕助手（静音）";Icon=icon;Size=new Size(1190,780);
            using(var sr=new StreamReader(Assembly.GetExecutingAssembly().GetManifestResourceStream("DigiLive.Douyin.js"),Encoding.UTF8))
                script=sr.ReadToEnd();
            using(var sr=new StreamReader(Assembly.GetExecutingAssembly().GetManifestResourceStream("DigiLive.DouyinShop.js"),Encoding.UTF8))
                shopScript=sr.ReadToEnd();
            if(Merchant) Text="DigiLive · 抖店直播中控台（静音）";
            var bar=new FlowLayoutPanel {Dock=DockStyle.Top,AutoSize=true};
            var hide=new Button {Text="隐藏助手",AutoSize=true};
            var locate=new Button {Text="定位一条评论",AutoSize=true};
            var reset=new Button {Text="重新连接",AutoSize=true};
            hide.Click+=(s,e)=>Hide();
            locate.Click+=(s,e)=>{if(ready) pick=true;};
            reset.Click+=(s,e)=>{if(browser.CoreWebView2!=null) browser.CoreWebView2.Navigate(url);};
            var verify=new Button {Text="确认是我的本场中控台",AutoSize=true,Visible=Merchant};
            verify.Click+=(s,e)=>{if(ready && Allowed(browser.CoreWebView2.Source)) approved=true;};
            bar.Controls.Add(verify);
            bar.Controls.AddRange(new Control[]{hide,locate,reset,status});
            Controls.Add(browser);Controls.Add(bar);
            status.Text="正在打开已指定的抖音直播页";
            timer.Tick+=async (s,e)=>await Read();
            Shown+=async (s,e)=>await Start(profile);
            FormClosing+=(s,e)=>{if(!stopped && e.CloseReason==CloseReason.UserClosing){e.Cancel=true;Hide();}};
        }
        public void End() {
            stopped=true;timer.Stop();timer.Dispose();Close();Dispose();
        }
        public void RestoreWindow() { Show();WindowState=FormWindowState.Normal;Activate(); }
        bool Allowed(string source) {
            Uri u;
            return Uri.TryCreate(source,UriKind.Absolute,out u) && u.Scheme=="https" && u.IsDefaultPort &&
                u.UserInfo.Length==0 && (Merchant ? u.Host=="fxg.jinritemai.com" &&
                u.AbsolutePath.TrimEnd('/')=="/ffa/content-tool/live/control" :
                u.Host=="live.douyin.com" && u.AbsolutePath.TrimEnd('/')=="/"+room);
        }
        bool LoginSite(string source) {
            Uri u;
            return Merchant && Uri.TryCreate(source,UriKind.Absolute,out u) && u.Scheme=="https" &&
                u.IsDefaultPort && u.UserInfo.Length==0 &&
                (u.Host=="jinritemai.com" || u.Host.EndsWith(".jinritemai.com",StringComparison.Ordinal) ||
                 u.Host=="passport.douyin.com" || u.Host=="sso.douyin.com");
        }
        public async void CheckShop(string body) {
            if(!Merchant || checkingShop || stopped || !ready || !approved) return;
            int version=generation;
            checkingShop=true;
            try {
                var cmd=json.Deserialize<Dictionary<string,object>>(Encoding.UTF8.GetString(Convert.FromBase64String(body)));
                var core=browser.CoreWebView2;
                var op=cmd["op"] as string;
                Guid nonce;
                if(!Allowed(core.Source) || cmd["live"] as string!=room || (op!="read" && op!="take") ||
                   !Guid.TryParseExact(cmd["nonce"] as string,"N",out nonce))return;
                cmd.Remove("live");cmd.Remove("nonce");
                string raw=await core.ExecuteScriptAsync(shopScript+"("+json.Serialize(cmd)+")");
                if(stopped || !ready || !approved || version!=generation || !Allowed(core.Source))return;
                var data=json.Deserialize<Dictionary<string,object>>(raw);
                if(data!=null)send(json.Serialize(new {state="cards",live=room,nonce=nonce.ToString("N"),data=data}));
            } catch(Exception) { /* 回读失败，由控制器禁止继续切卡 */ }
            finally {checkingShop=false;}
        }
        void Publish(string phase,string label,List<object> batch=null) {
            if(stopped) return;
            status.Text=label;
            try { send(batch==null ? ChannelMessages.State(phase) :
                       json.Serialize(new {state="feed",live=room,comments=batch})); }
            catch(InvalidOperationException) { status.Text="接收队列已满，等待下一次刷新"; }
        }
        async Task Start(string profile) {
            try {
                var env=await CoreWebView2Environment.CreateAsync(null,Path.Combine(profile,"Douyin"));
                if(stopped) return;
                await browser.EnsureCoreWebView2Async(env);
                if(stopped) return;
                var core=browser.CoreWebView2;
                core.IsMuted=true;
                core.IsMutedChanged+=(s,e)=>{if(!stopped && !core.IsMuted) core.IsMuted=true;};
                core.Settings.IsWebMessageEnabled=false;
                core.Settings.AreHostObjectsAllowed=false;
                core.Settings.IsPasswordAutosaveEnabled=false;
                core.Settings.IsGeneralAutofillEnabled=false;
                core.Settings.AreDevToolsEnabled=false;
                core.NewWindowRequested+=(s,e)=>e.Handled=true;
                core.PermissionRequested+=(s,e)=>e.State=CoreWebView2PermissionState.Deny;
                core.DownloadStarting+=(s,e)=>e.Cancel=true;
                core.NavigationStarting+=(s,e)=>{
                    generation++; ready=false; pick=false;approved=false;
                    if(!Allowed(e.Uri) && !LoginSite(e.Uri)) { e.Cancel=true; Publish("offline","仅允许指定房间，点重新连接恢复");return; }
                    Publish("loading","正在加载直播页，请自行完成登录");
                };
                core.NavigationCompleted+=(s,e)=>{
                    ready=e.IsSuccess && Allowed(core.Source);
                    if(Merchant && !ready && e.IsSuccess) Publish("login","请本人登录抖店并打开直播中控台");
                    else if(!ready) Publish("network","加载失败，请检查登录和房间号后重新连接");
                };
                core.ProcessFailed+=(s,e)=>{ready=false;Publish("error","网页异常，请在工作台停收再开启");};
                timer.Start();
                core.Navigate(url);
            } catch(Exception) { Publish("error","助手启动失败，请检查 WebView2 并重新开启"); }
        }
        async Task Read() {
            if(!ready || stopped || busy) return;
            busy=true;
            int version=generation;
            try {
                var core=browser.CoreWebView2;
                if(!Allowed(core.Source)) {ready=false; Publish("offline","房间发生变化，已停止读取");return;}
                if(Merchant && !approved){Publish("login","请核对当前账号、直播和商品，点「确认是我的本场中控台」");return;}
                bool locate=pick;pick=false;
                string raw=await core.ExecuteScriptAsync(script+"('"+room+"',"+(locate?"true":"false")+")");
                if(stopped || !ready || version!=generation || !Allowed(core.Source)) return;
                var obj=json.Deserialize<Dictionary<string,object>>(raw);
                string phase=obj["state"] as string;
                if(phase=="offline"){approved=false;Publish("offline","未识别到直播中，请检查登录及场次并重新确认");return;}
                if(phase=="selecting"){Publish("waiting","请点击一条普通评论的正文，至少要有两条可见评论");return;}
                if(phase=="waiting"){Publish("waiting","等待评论，若已有多条请点击「定位一条评论」");return;}
                if(phase!="feed" || (obj["live"] as string)!=room) {
                    Publish("format","无法识别，请重新定位一条含昵称和冒号的评论");return;
                }
                // 页面不可信。重建白名单数据，禁止透传命令、昵称、货架或自报来源。
                var rows=obj["comments"] as IList;
                if(rows==null || rows.Count>160) throw new FormatException();
                var batch=new List<object>();
                foreach(var item in rows) {
                    var row=item as Dictionary<string,object>;
                    object value;
                    if(row==null || !row.TryGetValue("text",out value)) continue;
                    var text=value as string;
                    if(!String.IsNullOrWhiteSpace(text) && text.Length<=300 &&
                        !Regex.IsMatch(text,@"[@＠\r\n]")) batch.Add(new {text=text});
                }
                Publish("feed","已识别评论区 · 只读取新增文字 · 隐藏后继续接收",batch);
            } catch(Exception) { if(!stopped && version==generation) Publish("format","无法读取评论，请重新连接"); }
            finally {busy=false;}
        }
    }
}
