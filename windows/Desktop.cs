using System;
using System.IO;
using System.Diagnostics;
using System.Drawing.Imaging;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Windows.Media.Control;

// One Windows process supplies platform data over stdout. Only the shared
// Python service owns HID handles and decides when to send display updates.
internal static class Desktop {
    static readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = 16000000 };
    static readonly object gate = new object();
    static StreamWriter output;

    static void Send(object data) {
        lock (gate) {
            try { output.WriteLine(json.Serialize(data)); }
            catch (IOException) { Environment.Exit(0); }
        }
    }

    static void MonitorPC() {
        for (;;) {
            byte ram, used, total, gpu, temp;
            SysTelemetryHelper.ReadRam(out ram, out used, out total);
            SysTelemetryHelper.ReadGpu(out gpu, out temp);
            Send(new { stats = new int[] {SysTelemetryHelper.ReadCpuPct(),gpu,ram,0,temp,used,total} });
            Thread.Sleep(2000);
        }
    }

    static void Music() {
        GlobalSystemMediaTransportControlsSessionManager manager = null;
        string key = null, art = null;
        for (;;) {
            Thread.Sleep(250);
            try {
                if (manager == null) manager = MediaSource.AwaitOp(GlobalSystemMediaTransportControlsSessionManager.RequestAsync());
                var s = MediaSource.GetBestSession(manager);
                var state = s == null ? GlobalSystemMediaTransportControlsSessionPlaybackStatus.Closed : s.GetPlaybackInfo().PlaybackStatus;
                bool playing = state == GlobalSystemMediaTransportControlsSessionPlaybackStatus.Playing;
                if (!playing && state != GlobalSystemMediaTransportControlsSessionPlaybackStatus.Paused) {
                    Send(new { empty = true });
                    continue;
                }
                var p = MediaSource.AwaitOp(s.TryGetMediaPropertiesAsync());
                var t = s.GetTimelineProperties();
                int duration = Math.Max(0,(int)t.EndTime.TotalMilliseconds);
                double pos = t.Position.TotalMilliseconds;
                if (playing) pos += Math.Max(0,(DateTimeOffset.UtcNow-t.LastUpdatedTime).TotalMilliseconds);
                int elapsed = Math.Max(0,Math.Min(duration,(int)pos));
                string id = json.Serialize(new object[] {p.Title,p.Artist,duration});
                if (key != id) { key = id; art = null; }
                if (art == null && p.Thumbnail != null) {
                    using (var image = MediaSource.LoadThumbnail(p.Thumbnail))
                    using (var buffer = new MemoryStream()) {
                        if (image != null) {
                            image.Save(buffer,ImageFormat.Jpeg);
                            art = id;
                            Send(new { cover = art, jpeg = Convert.ToBase64String(buffer.ToArray()) });
                        }
                    }
                }
                Send(new { song = new object[] {p.Title ?? "",p.Artist ?? "",duration,playing,elapsed,art} });
            } catch (Exception) {
                manager = null;
                Send(new { empty = true });
                Thread.Sleep(1500);
            }
        }
    }

    static void Main(string[] args) {
        if (args.Length == 2 && args[0] == "--sensors") {
            Process parent;
            try { parent = Process.GetProcessById(int.Parse(args[1])); }
            catch (ArgumentException) { return; }
            output = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true };
            new Thread(Music) { IsBackground = true }.Start();
            new Thread(MonitorPC) { IsBackground = true }.Start();
            while (!parent.HasExited) {
                byte volume;
                bool mute;
                if (AudioVolumeHelper.TryRead(out volume,out mute)) Send(new { volume = new object[] { volume,mute } });
                Thread.Sleep(100);
            }
            return;
        }
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string bin = Path.Combine(root,"runtime","bin");
        var info = new ProcessStartInfo(Path.Combine(bin,"pythonw.exe"),"-I -X utf8 Ak820Control.pyz");
        info.WorkingDirectory = root;
        info.UseShellExecute = false;
        info.EnvironmentVariables["PATH"] = bin + ";" + Environment.GetEnvironmentVariable("PATH");
        foreach (string arg in args)
            if (arg == "--tray" || arg == "--live" || arg == "--paint" || arg == "--macros") info.Arguments += " " + arg;
        try { Process.Start(info); }
        catch (Exception ex) { MessageBox.Show(ex.Message,"AK820 Control"); }
    }
}