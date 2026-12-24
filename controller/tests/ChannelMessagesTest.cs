using System;
using System.Collections;
using System.Collections.Generic;
using System.Web.Script.Serialization;

namespace DigiLive {
    static class ChannelMessagesTest {
        static void Check(bool ok) { if(!ok) throw new Exception("invalid channel result"); }
        public static void Main() {
            const string path="/mmfinderassistant-bin/live/msg";
            const string origin="https://channels.weixin.qq.com";
            Check(ChannelMessages.IsFeed(origin+path+"?v=1"));
            Check(ChannelMessages.IsFeed(origin+"/cgi-bin"+path+"/list"));
            foreach (string denied in new [] {
                "https://channels.weixin.qq.com.other.example"+path, "http://channels.weixin.qq.com"+path,
                origin+":8090"+path,origin+"/login?next="+path,origin+"/mmfinderassistant-bin/live/get_live_info",
                origin+"/mmfinderassistant-bin/live/msg2", "https://x@channels.weixin.qq.com"+path })
                Check(!ChannelMessages.IsFeed(denied));
            Check(!ChannelMessages.ShouldReconnect("login",false,1000,1000));
            Check(!ChannelMessages.ShouldReconnect("waiting",true,1000,1000));
            Check(ChannelMessages.ShouldReconnect("waiting",false,100,100));
            Check(!ChannelMessages.ShouldReconnect("online",false,60,5));
            Check(ChannelMessages.ShouldReconnect("online",false,60,40));
            Check(!ChannelMessages.ShouldReconnect("network",false,10,40));
            Check(ChannelMessages.ShouldReconnect("network",true,55,10));
            Check(!ChannelMessages.ShouldReconnect("offline",false,200,6));
            Check(ChannelMessages.ShouldReconnect("offline",false,200,77));
            var codec=new JavaScriptSerializer();
            var sample=new {data=new {
                liveInfo=new {liveId="9876543210987654321", onlineCount=20},
                msgList=new object[]{
                    new {type=10005,nickname="测试用户",content="进入"},
                    new {type=1,clientMsgId="test",username="private",nickname="观众甲",
                         content="观众甲：箱子充满需要多久",seq=42,createTime=1700000000},
                    new {type="1",msgId="second",content="第二条😀",seq=45},
                    new {type=1,content=12345},
                    new {type=1,content=" "}},
                appMsgList=new object[]{new {msgType=20009, content="gift"}}}};
            string output=ChannelMessages.Filter(codec.Serialize(sample));
            foreach(var blocked in new [] {"private","nickname","username","gift","观众甲","onlineCount","测试用户"})
                Check(!output.Contains(blocked));
            var clean=codec.DeserializeObject(output) as IDictionary<string,object>;
            Check((string)clean["state"]=="feed" && ((IList)clean["comments"]).Count==2);
            Check(output.Contains("箱子充满需要多久") && output.Contains("第二条") && output.Contains("1700000000"));
            Check(ChannelMessages.Filter("{}")==ChannelMessages.State("format"));
            Check(ChannelMessages.Filter("{\"data\":{}}")==ChannelMessages.State("offline"));
            Console.WriteLine("PASS: Channels origin, event type, privacy, text, timestamp and lifecycle");
        }
    }
}
