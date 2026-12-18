// Run a temporary copy outside the installation so the installer can replace every file.
using System;
using System.IO;
using System.Diagnostics;
using System.Security.Cryptography;
using System.Collections.Generic;
using System.Threading;
using Microsoft.Win32;

class UpdateGuard {
    const string Registration = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\ManboShot.Desktop_is1";
    static string log;
    static void Log(string text) { File.AppendAllText(log, DateTime.Now.ToString("s")+" "+text+Environment.NewLine); }
    static string Hash(string path) {
        using (var stream=File.OpenRead(path))
        using (var sha=SHA256.Create())
            return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-","").ToLowerInvariant();
    }
    static void CopyTree(string source, string target) {
        Directory.CreateDirectory(target);
        foreach(string path in Directory.GetFileSystemEntries(source)) {
            var attr = File.GetAttributes(path);
            if ((attr & FileAttributes.ReparsePoint)!=0) throw new IOException("Unsupported link");
            string dest=Path.Combine(target,Path.GetFileName(path));
            if ((attr & FileAttributes.Directory)!=0) CopyTree(path,dest);
            else File.Copy(path,dest,true);
        }
    }
    static void Snapshot(string source,string target) {
        Directory.CreateDirectory(target);
        CopyTree(Path.Combine(source,"_internal"), Path.Combine(target,"_internal"));
        File.Copy(Path.Combine(source,"ManboShot.exe"),Path.Combine(target,"ManboShot.exe"),true);
        foreach(string path in Directory.GetFiles(source,"unins*.*"))
            File.Copy(path,Path.Combine(target,Path.GetFileName(path)),true);
    }
    static Process Launch(string exe,string args,string ready) {
        var info=new ProcessStartInfo(exe,args);
        info.UseShellExecute=false;
        info.WorkingDirectory=Path.GetDirectoryName(exe);
        if (ready!=null) info.EnvironmentVariables["MANBO_READY_EVENT"]=ready;
        return Process.Start(info);
    }
    static int Main(string[] args) {
        if(args.Length!=4) return 2;
        string work=AppDomain.CurrentDomain.BaseDirectory;
        log=Path.Combine(work,"guard.log");
        string installer=Path.GetFullPath(args[0]);
        if(!String.Equals(Path.GetDirectoryName(installer),work.TrimEnd('\\'),StringComparison.OrdinalIgnoreCase)) return 3;
        string backup=Path.Combine(work,"previous");
        string dest=Path.GetFullPath(args[1]).TrimEnd('\\');
        string exe=Path.Combine(dest,"ManboShot.exe");
        bool committed=false;
        bool exited=false;
        var values=new Dictionary<string,object>();
        var kinds=new Dictionary<string,RegistryValueKind>();
        try {
            using(var key=Registry.CurrentUser.OpenSubKey(Registration)) {
                if(key==null || !String.Equals(((string)key.GetValue("InstallLocation")).TrimEnd('\\'),dest,StringComparison.OrdinalIgnoreCase))
                    throw new IOException("Unmanaged install");
                foreach(string name in key.GetValueNames()){
                    values[name]=key.GetValue(name,null,RegistryValueOptions.DoNotExpandEnvironmentNames);
                    kinds[name]=key.GetValueKind(name);
                }
            }
            try {
                using(var parent=Process.GetProcessById(Int32.Parse(args[2])))
                    if(!parent.WaitForExit(30000)) throw new TimeoutException("Old app still running");
            } catch(ArgumentException) {}
            exited=true;
            if(Hash(installer)!=args[3]) throw new IOException("Invalid installer digest");
            Snapshot(dest,backup);
            committed=true;
            Log("Backup complete");
            using(var setup=Launch(installer,"/SILENT /NORESTART /SUPPRESSMSGBOXES /MANBOUPDATE=1 /WATCHED=1 /LOG=\""+Path.Combine(work,"upgrade.log")+"\"",null)){
                setup.WaitForExit();
                if(setup.ExitCode!=0) throw new IOException("Setup failed: "+setup.ExitCode);
            }
            string id=@"Local\ManboReady-"+Guid.NewGuid().ToString("N");
            using(var ready=new EventWaitHandle(false,EventResetMode.ManualReset,id))
            using(var child=Launch(exe,"--no-admin",id)){
                for(int t=0;t<90 && !child.HasExited;t++){
                    if(ready.WaitOne(500) && !child.WaitForExit(1500)){
                        Log("New version ready");
                        try { Directory.Delete(backup,true); File.Delete(installer); } catch(Exception e) { Log(e.Message); }
                        return 0;
                    }
                }
                if(!child.HasExited){child.Kill();child.WaitForExit();}
                throw new IOException("Startup failed");
            }
        } catch(Exception e){
            Log(e.ToString());
            try {
                if(committed){
                    string failed=Path.Combine(work,"failed");
                    Directory.CreateDirectory(failed);
                    string internalDir=Path.Combine(dest,"_internal");
                    // Do not discard new or untracked files when recovering.
                    if(Directory.Exists(internalDir) && Path.GetPathRoot(dest)==Path.GetPathRoot(work))
                        Directory.Move(internalDir,Path.Combine(failed,"_internal"));
                    Snapshot(backup,dest);
                    using(var key=Registry.CurrentUser.CreateSubKey(Registration))
                        foreach(string name in values.Keys) key.SetValue(name,values[name],kinds[name]);
                    Log("Rollback complete");
                }
                if(exited) Launch(exe,"--no-admin --update-failed",null);
            } catch(Exception failure) { Log(failure.ToString()); }
            return 1;
        }
    }
}
