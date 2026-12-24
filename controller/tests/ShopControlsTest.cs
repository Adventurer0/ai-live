// 与产品相同的 .NET WebView2 和内嵌脚本。创建独立测试资料夹，所有资源请求就地返回，禁止访问真实站点。
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace DigiLive {
    static class ShopControlsTest {
        const string URL="https://channels.weixin.qq.com/platform/live/liveBuild";
        const string Sample=@"<!doctype html><meta charset=""utf-8""><title>离线夹具</title>
          <div class=""goods-list"">
          <div class=""goods-item"" data-product-id=""P01""><span class=""index"">1</span>
          <span class=""title"">样例甲</span><span class=""price"">¥100</span><button>结束讲解</button></div>
          <div class=""goods-item"" data-product-id=""P02""><span class=""index"">2</span>
          <span class=""title"">样例乙</span><span class=""price"">¥200</span>
          <button onclick=""this.innerText='结束讲解';document.querySelector('button').innerText='讲解';"">开始讲解</button></div>
          </div>";
        static TaskCompletionSource<string> next;
        static readonly JavaScriptSerializer Codec=new JavaScriptSerializer();
        static void SetField(ChannelAssistant form,string name,object value){
            typeof(ChannelAssistant).GetField(name,BindingFlags.Instance|BindingFlags.NonPublic).SetValue(form,value);
        }
        static async Task<IDictionary<string,object>> Send(ChannelAssistant form,string op,object expected){
            var nonce=Guid.NewGuid().ToString("N");
            var json=Codec.Serialize(new {op=op,nonce=nonce,live="private-fixture",expected=expected,
                until=DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()+2000, previous=1,target=2});
            next=new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
            form.CheckShop(Convert.ToBase64String(Encoding.UTF8.GetBytes(json)));
            if(await Task.WhenAny(next.Task,Task.Delay(3200))!=next.Task)throw new Exception("missing assistant receipt");
            var obj=Codec.DeserializeObject(await next.Task) as IDictionary<string,object>;
            if(obj==null || (string)obj["nonce"]!=nonce || (string)obj["live"]!="private-fixture") throw new Exception("unexpected reply");
            var data=obj["data"] as IDictionary<string,object>;
            if(data==null || data.ContainsKey("error"))throw new Exception("control check failed "+Codec.Serialize(data));
            return data;
        }
        static async Task Run(string root){
            var profile=Path.Combine(root,Guid.NewGuid().ToString("N"));
            var env=await CoreWebView2Environment.CreateAsync(null,profile,new CoreWebView2EnvironmentOptions(
                "--disable-background-networking --host-resolver-rules=\"MAP * ~NOTFOUND\""));
            using(var assistant=new ChannelAssistant(profile,SystemIcons.Application,s=>{ if(next!=null)next.TrySetResult(s); })){
                SetField(assistant,"initialized",true);
                var view=assistant.Controls.OfType<WebView2>().Single();
                assistant.Opacity=.01;assistant.ShowInTaskbar=false;
                assistant.Show();assistant.Hide();
                await view.EnsureCoreWebView2Async(env);
                var core=view.CoreWebView2;
                core.Settings.IsWebMessageEnabled=false;
                core.Settings.AreHostObjectsAllowed=false;
                core.Settings.AreDevToolsEnabled=false;
                core.AddWebResourceRequestedFilter("*",CoreWebView2WebResourceContext.All);
                core.WebResourceRequested+=(s,e)=>{
                    var bytes=Encoding.UTF8.GetBytes(e.Request.Uri==URL?Sample:"");
                    e.Response=env.CreateWebResourceResponse(new MemoryStream(bytes),200,"OK","Content-Type: text/html; charset=utf-8");
                };
                var loaded=new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
                core.NavigationCompleted+=(s,e)=>loaded.TrySetResult(e.IsSuccess);
                core.Navigate(URL);
                if(await Task.WhenAny(loaded.Task,Task.Delay(6000))!=loaded.Task || !loaded.Task.Result)
                    throw new Exception("offline HTML not loaded");
                SetField(assistant,"lastState","online");SetField(assistant,"liveId","private-fixture");
                SetField(assistant,"lastPacket",DateTime.UtcNow);
                if(assistant.Visible)throw new Exception("host should be hidden");
                var first=await Send(assistant,"read",null);
                var rows=(object[])first["rows"];
                if(rows.Length!=2||!(bool)((IDictionary<string,object>)rows[0])["active"])throw new Exception("initial card");
                var take=await Send(assistant,"take",rows);
                if(!(bool)take["clicked"])throw new Exception("button");
                for(int i=0;i<2;i++){
                    var result=await Send(assistant,"read",null);
                    var final=(object[])result["rows"];
                    if((bool)((IDictionary<string,object>)final[0])["active"]||
                       !(bool)((IDictionary<string,object>)final[1])["active"])throw new Exception("wrong selection");
                }
                assistant.End();
                Console.WriteLine("PASS: hidden WebView2 host, embedded Shop.js, one click and two verified UI reads, offline fixture");
            }
        }
        [STAThread] static int Main(string[] args){
            Application.EnableVisualStyles();
            int code=1;
            var timer=new Timer{Interval=100};
            timer.Tick+=async (s,e)=>{
                timer.Stop();
                try { await Run(args[0]);code=0; } catch(Exception ex){ Console.WriteLine(ex); }
                finally { Application.ExitThread(); }
            };
            timer.Start();Application.Run();timer.Dispose();return code;
        }
    }
}
