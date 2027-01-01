using System;
using System.IO;
using System.Text;
using System.Diagnostics;
using System.Threading;
using System.Threading.Tasks;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using Microsoft.Win32;

namespace DigiLive {
    // 只检查本机信号和客户端。没有开播、结束直播或读取账号的接口。
    static class DualCast {
        static bool Running(string name) {
            var list=Process.GetProcessesByName(name);
            foreach(var p in list) p.Dispose();
            return list.Length!=0;
        }
        internal static string FindLauncher() {
            const string path=@"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall";
            foreach(var hive in new[]{RegistryHive.CurrentUser, RegistryHive.LocalMachine})
            foreach(var view in new[]{RegistryView.Registry64,RegistryView.Registry32}) {
                try {
                    using(var b=RegistryKey.OpenBaseKey(hive,view))
                    using(var all=b.OpenSubKey(path)) {
                        if(all==null) continue;
                        foreach(var k in all.GetSubKeyNames()) {
                            try {
                                using(var sub=all.OpenSubKey(k)) {
                                    if(sub==null || !(sub.GetValue("DisplayName","") as string ?? "").StartsWith("直播伴侣",StringComparison.Ordinal)) continue;
                                    var dir=sub.GetValue("InstallLocation") as string;
                                    if(string.IsNullOrEmpty(dir) || !System.Text.RegularExpressions.Regex.IsMatch(dir,@"^[a-zA-Z]:\\")) continue;
                                    var exe=Path.GetFullPath(Path.Combine(dir,"直播伴侣 Launcher.exe"));
                                    if(new DriveInfo(Path.GetPathRoot(exe)).DriveType==DriveType.Fixed && File.Exists(exe)) return exe;
                                }
                            } catch(Exception) { continue; }
                        }
                    }
                } catch(Exception) { continue; }
            }
            return null;
        }
        internal static bool Verified(string file) {
            // 不接收网页传入的路径或命令。只允许固定文件名且签名有效的发行商。
            if(string.IsNullOrEmpty(file) || Path.GetFileName(file)!="直播伴侣 Launcher.exe") return false;
            const string cmd=@"$ErrorActionPreference='Stop'
$s=Get-AuthenticodeSignature -LiteralPath $env:DIGILIVE_DY_LAUNCHER
if($s.Status -eq 'Valid' -and $s.SignerCertificate.GetNameInfo('SimpleName',$false) -in @('Douyin Vision Co., Ltd.','Beijing Bytedance Technology Co., Ltd.','北京抖音科技有限公司','北京微播视界科技有限公司')){exit 0}
exit 1";
            var ps=Path.Combine(Environment.SystemDirectory,@"WindowsPowerShell\v1.0\powershell.exe");
            var start=new ProcessStartInfo(ps,"-NoLogo -NoProfile -NonInteractive -EncodedCommand "+Convert.ToBase64String(Encoding.Unicode.GetBytes(cmd))){
                UseShellExecute=false,CreateNoWindow=true,WorkingDirectory=Environment.SystemDirectory
            };
            start.EnvironmentVariables["PSModulePath"]=Path.Combine(Path.GetDirectoryName(ps),"Modules");
            start.EnvironmentVariables["DIGILIVE_DY_LAUNCHER"]=file;
            using(var p=Process.Start(start)) {
                if(!p.WaitForExit(10000)){p.Kill();return false;}
                return p.ExitCode==0;
            }
        }
        internal static string Open() {
            if(Running("直播伴侣") || Running("直播伴侣 Launcher")) return "抖音直播伴侣已启动，请切到伴侣查看预览。";
            string file=FindLauncher();
            if(file==null) return "未找到抖音直播伴侣，请从开始菜单打开或安装官方客户端。";
            if(!Verified(file)) return "未能核实抖音启动器的数字签名，请从开始菜单手动打开。";
            using(var proc=Process.Start(new ProcessStartInfo(file) {UseShellExecute=true,WorkingDirectory=Path.GetDirectoryName(file)})) {}
            return "已请求打开抖音直播伴侣。请在伴侣确认登录和预览。";
        }
        static HashSet<string> Camera(string exe) {
            var hashes=new HashSet<string>();
            if(!File.Exists(exe)) return hashes;
            const string args="-nostdin -hide_banner -loglevel error -f dshow -rtbufsize 8M "+
                "-i video=\"OBS Virtual Camera\" -map 0:v:0 -an -frames:v 32 -vf scale=120:160:flags=fast_bilinear,format=gray "+
                "-threads 1 -f framemd5 pipe:1";
            var start=new ProcessStartInfo(exe,args) {UseShellExecute=false,CreateNoWindow=true,
                RedirectStandardOutput=true,RedirectStandardError=true,WorkingDirectory=Path.GetDirectoryName(exe)};
            try {
                using(var p=Process.Start(start)) {
                    var output=p.StandardOutput.ReadToEndAsync();
                    p.BeginErrorReadLine();
                    if(!p.WaitForExit(8000)){p.Kill();return hashes;}
                    if(p.ExitCode!=0 || !output.Wait(1000)) return hashes;
                    foreach(var line in output.Result.Split('\n')) {
                        if(!line.StartsWith("0,")) continue;
                        string hash=line.Substring(line.LastIndexOf(',')+1).Trim();
                        if(hash.Length==32) hashes.Add(hash);
                    }
                }
            } catch(Exception) { hashes.Clear(); }
            return hashes;
        }
        public static object Check(string root,bool withCamera,int audioProcess=0) {
            var exe=Path.Combine(root,"controller","tools","ffmpeg.exe");
            var a=withCamera ? Task.Run(()=>Camera(exe)) : null;
            var b=withCamera ? Task.Run(()=>Camera(exe)) : null;
            var sound=OutputSound.Read(audioProcess);
            bool dy=Running("直播伴侣") || Running("直播伴侣 Launcher");
            bool wx=Running("finderlive") || Running("finderliveobs");
            int readers=0,common=0;
            if(withCamera) {
                var left=a.Result; var right=b.Result;
                readers=(left.Count>0 ? 1 : 0)+(right.Count>0 ? 1 : 0);
                left.IntersectWith(right);
                common=left.Count;
            }
            return new {wechat=wx,douyin=dy,installed=dy || FindLauncher()!=null,
                        video=withCamera,readers=readers,shared=common,sound=sound};
        }
    }

    // Windows Core Audio。只读引擎或独立工作台的输出设备和峰值，不打开麦克风、不录音。
    static class OutputSound {
        [ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface Devices { void EnumAudioEndpoints(int flow, int mask, out Collection list); }
        [ComImport, Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface Collection { void GetCount(out int n); void Item(int i,out Endpoint value); }
        [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface Endpoint {
            void Activate(ref Guid id,int context,IntPtr args,[MarshalAs(UnmanagedType.IUnknown)]out object value);
            void OpenPropertyStore(int flags,out Properties data);
        }
        [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface Properties { void Skip1(); void Skip2(); void GetValue(ref Key key,out Prop data); }
        [StructLayout(LayoutKind.Sequential)] struct Key {public Guid fmt; public uint index;}
        [StructLayout(LayoutKind.Explicit, Size=24)] struct Prop {
            [FieldOffset(0)] public ushort type;
            [FieldOffset(8)] public IntPtr value;
        }
        [DllImport("ole32.dll")] static extern int PropVariantClear(ref Prop item);
        [ComImport, Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface Manager { void Skip1(); void Skip2(); void GetSessionEnumerator(out Sessions list); }
        [ComImport, Guid("E2F5BB11-0570-40CA-ACDD-3AA01277DEE8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface Sessions { void GetCount(out int n); void GetSession(int i,[MarshalAs(UnmanagedType.IUnknown)]out object s); }
        [ComImport, Guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface Session {
            void GetState(out int active);
            void Skip2(); void Skip3(); void Skip4(); void Skip5(); void Skip6();
            void Skip7(); void Skip8(); void Skip9(); void Skip10(); void Skip11();
            void GetProcessId(out int pid);
        }
        [ComImport, Guid("C02216F6-8C67-4B5B-9D00-D008E73E0064"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface Meter { void GetPeakValue(out float peak); }
        [ComImport, Guid("87CE5498-68D6-44E5-9215-6DA47EF883D8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface Volume {
            void Skip1(); void GetMasterVolume(out float value); void Skip3(); void GetMute([MarshalAs(UnmanagedType.Bool)]out bool muted);
        }
        static string Name(Endpoint endpoint) {
            Properties store; endpoint.OpenPropertyStore(0,out store);
            var key=new Key {fmt=new Guid("A45C254E-DF1C-4EFD-8020-67D146A850E0"),index=14};
            Prop value;store.GetValue(ref key,out value);
            try {return value.type==31 ? Marshal.PtrToStringUni(value.value) : "";}
            finally {PropVariantClear(ref value);}
        }
        public static object Read(int audioProcess) {
            try {
                var ids=new HashSet<int>();
                if(audioProcess>0) ids.Add(audioProcess);
                else foreach(var proc in Process.GetProcessesByName("LocalEngine")) using(proc) ids.Add(proc.Id);
                if(ids.Count==0) return null;
                var cls=Type.GetTypeFromCLSID(new Guid("BCDE0395-E52F-467C-8E3D-C4579291692E"));
                var devices=(Devices)Activator.CreateInstance(cls);
                Collection all; devices.EnumAudioEndpoints(0,1,out all);
                int count; all.GetCount(out count);
                for(int i=0;i<count;i++) {
                    try {
                        Endpoint endpoint; all.Item(i,out endpoint);
                        var iid=typeof(Manager).GUID; object obj;
                        endpoint.Activate(ref iid,23,IntPtr.Zero,out obj);
                        Sessions list; ((Manager)obj).GetSessionEnumerator(out list);
                        int n;list.GetCount(out n);
                        for(int j=0;j<n;j++) {
                            object s; list.GetSession(j,out s);
                            int pid,state; ((Session)s).GetProcessId(out pid);
                            if(!ids.Contains(pid)) continue;
                            ((Session)s).GetState(out state); if(state!=1) continue;
                            float peak=0,level; bool muted;
                            ((Volume)s).GetMute(out muted);
                            ((Volume)s).GetMasterVolume(out level);
                            var meter=(Meter)s;
                            for(int t=0;t<30;t++) {
                                float value;meter.GetPeakValue(out value);
                                peak=Math.Max(peak,value); Thread.Sleep(35);
                            }
                            return new {device=Name(endpoint),muted=muted || level<=0,active=peak>.001f};
                        }
                    } catch(COMException) { continue; }
                }
            } catch(Exception) { return null; }
            return null;
        }
    }
}
