using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;
using Windows.Foundation;
using Windows.Media.Control;
using Windows.Storage.Streams;

internal static class AudioVolumeHelper
{
    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    private class MMDeviceEnumeratorComObject { }

    [Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IMMDeviceEnumerator
    {
        int NotImpl1();
        [PreserveSig]
        int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice ppDevice);
    }

    [Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IMMDevice
    {
        [PreserveSig]
        int Activate(ref Guid iid, int dwClsCtx, IntPtr pActivationParams, [MarshalAs(UnmanagedType.IUnknown)] out object ppInterface);
    }

    [Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IAudioEndpointVolume
    {
        int RegisterControlChangeNotify(IntPtr pNotify);
        int UnregisterControlChangeNotify(IntPtr pNotify);
        int GetChannelCount(out uint pnChannelCount);
        int SetMasterVolumeLevel(float fLevelDB, ref Guid pguidEventContext);
        int SetMasterVolumeLevelScalar(float fLevel, ref Guid pguidEventContext);
        int GetMasterVolumeLevel(out float pfLevelDB);
        [PreserveSig]
        int GetMasterVolumeLevelScalar(out float pfLevel);
        int SetChannelVolumeLevel(uint nChannel, float fLevelDB, ref Guid pguidEventContext);
        int SetChannelVolumeLevelScalar(uint nChannel, float fLevel, ref Guid pguidEventContext);
        int GetChannelVolumeLevel(uint nChannel, out float pfLevelDB);
        int GetChannelVolumeLevelScalar(uint nChannel, out float pfLevel);
        int SetMute([MarshalAs(UnmanagedType.Bool)] bool bMute, ref Guid pguidEventContext);
        [PreserveSig]
        int GetMute([MarshalAs(UnmanagedType.Bool)] out bool pbMute);
    }

    private static IAudioEndpointVolume _ep;

    private static IAudioEndpointVolume GetEndpoint()
    {
        if (_ep != null) return _ep;
        try
        {
            var enumerator = (IMMDeviceEnumerator)(new MMDeviceEnumeratorComObject());
            IMMDevice dev;
            if (enumerator.GetDefaultAudioEndpoint(0, 1, out dev) == 0 && dev != null)
            {
                Guid iid = typeof(IAudioEndpointVolume).GUID;
                object obj;
                if (dev.Activate(ref iid, 23, IntPtr.Zero, out obj) == 0)
                    _ep = obj as IAudioEndpointVolume;
                Marshal.ReleaseComObject(dev);
            }
            Marshal.ReleaseComObject(enumerator);
        }
        catch { _ep = null; }
        return _ep;
    }

    public static bool TryRead(out byte volPct, out bool muted)
    {
        volPct = 0; muted = false;
        var ep = GetEndpoint();
        if (ep == null) return false;
        try
        {
            float scalar;
            bool m;
            if (ep.GetMasterVolumeLevelScalar(out scalar) == 0 && ep.GetMute(out m) == 0)
            {
                int p = (int)Math.Round(scalar * 100.0);
                if (p < 0) p = 0;
                if (p > 100) p = 100;
                volPct = (byte)p;
                muted = m;
                return true;
            }
        }
        catch { _ep = null; }
        return false;
    }
}

internal static class SysTelemetryHelper
{
    [StructLayout(LayoutKind.Sequential)]
    private struct FILETIME { public uint Low; public uint High; }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Auto)]
    private class MEMORYSTATUSEX
    {
        public uint dwLength = (uint)Marshal.SizeOf(typeof(MEMORYSTATUSEX));
        public uint dwMemoryLoad;
        public ulong ullTotalPhys;
        public ulong ullAvailPhys;
        public ulong ullTotalPageFile;
        public ulong ullAvailPageFile;
        public ulong ullTotalVirtual;
        public ulong ullAvailVirtual;
        public ulong ullAvailExtendedVirtual;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetSystemTimes(out FILETIME idle, out FILETIME kernel, out FILETIME user);

    [DllImport("kernel32.dll", CharSet = CharSet.Auto, SetLastError = true)]
    private static extern bool GlobalMemoryStatusEx([In, Out] MEMORYSTATUSEX lpBuffer);

    private static ulong _prevIdle, _prevKernel, _prevUser;
    private static bool _hasPrevCpu;
    private static string _nvidiaSmiPath;
    private static bool _nvidiaChecked;

    private static ulong ToU64(FILETIME ft) { return ((ulong)ft.High << 32) | ft.Low; }

    public static byte ReadCpuPct()
    {
        FILETIME idle, kernel, user;
        if (!GetSystemTimes(out idle, out kernel, out user)) return 0;
        ulong i = ToU64(idle), k = ToU64(kernel), u = ToU64(user);
        if (!_hasPrevCpu)
        {
            _prevIdle = i; _prevKernel = k; _prevUser = u;
            _hasPrevCpu = true;
            return 0;
        }
        ulong di = i - _prevIdle, dk = k - _prevKernel, du = u - _prevUser;
        _prevIdle = i; _prevKernel = k; _prevUser = u;
        ulong total = dk + du;
        if (total == 0) return 0;
        long busy = (long)(total - di);
        if (busy < 0) busy = 0;
        int pct = (int)((busy * 100L) / (long)total);
        return (byte)Math.Max(0, Math.Min(100, pct));
    }

    public static void ReadRam(out byte ramPct, out byte usedGb, out byte totalGb)
    {
        ramPct = 0; usedGb = 0; totalGb = 0;
        var m = new MEMORYSTATUSEX();
        if (GlobalMemoryStatusEx(m))
        {
            ramPct = (byte)Math.Min(100u, m.dwMemoryLoad);
            double tot = m.ullTotalPhys / (1024.0 * 1024.0 * 1024.0);
            double usd = (m.ullTotalPhys - m.ullAvailPhys) / (1024.0 * 1024.0 * 1024.0);
            totalGb = (byte)Math.Min(255, (int)Math.Round(tot));
            usedGb  = (byte)Math.Min(255, (int)Math.Round(usd));
        }
    }

    public static void ReadGpu(out byte gpuPct, out byte gpuTemp)
    {
        gpuPct = 255; gpuTemp = 0;
        if (!_nvidiaChecked)
        {
            _nvidiaChecked = true;
            string p1 = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "nvidia-smi.exe");
            string p2 = @"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe";
            if (File.Exists(p1)) _nvidiaSmiPath = p1;
            else if (File.Exists(p2)) _nvidiaSmiPath = p2;
        }
        if (string.IsNullOrEmpty(_nvidiaSmiPath)) return;
        try
        {
            var psi = new ProcessStartInfo(_nvidiaSmiPath, "--query-gpu=utilization.gpu,temperature.gpu --format=csv,noheader,nounits")
            {
                UseShellExecute = false,
                RedirectStandardOutput = true,
                CreateNoWindow = true
            };
            using (var proc = Process.Start(psi))
            {
                string line = proc.StandardOutput.ReadLine();
                proc.WaitForExit(800);
                if (!string.IsNullOrWhiteSpace(line))
                {
                    string[] parts = line.Split(',');
                    int u, t;
                    if (parts.Length >= 1 && int.TryParse(parts[0].Trim(), out u))
                        gpuPct = (byte)Math.Max(0, Math.Min(100, u));
                    if (parts.Length >= 2 && int.TryParse(parts[1].Trim(), out t))
                        gpuTemp = (byte)Math.Max(0, Math.Min(120, t));
                }
            }
        }
        catch { }
    }
}

internal static class MediaSource
{
    internal static Bitmap LoadThumbnail(IRandomAccessStreamReference thumbRef)
    {
        if (thumbRef == null) return null;
        try
        {
            using (IRandomAccessStreamWithContentType stream = AwaitOp(thumbRef.OpenReadAsync()))
            {
                uint size = (uint)stream.Size;
                if (size == 0) return null;
                using (var input = stream.GetInputStreamAt(0))
                using (var reader = new DataReader(input))
                {
                    uint loaded = AwaitOp(reader.LoadAsync(size));
                    byte[] bytes = new byte[loaded];
                    reader.ReadBytes(bytes);
                    using (var ms = new MemoryStream(bytes))
                    using (Image img = Image.FromStream(ms))
                        return new Bitmap(img);
                }
            }
        }
        catch { return null; }
    }

    internal static GlobalSystemMediaTransportControlsSession GetBestSession(GlobalSystemMediaTransportControlsSessionManager mgr)
    {
        var sessions = mgr.GetSessions();
        foreach (var s in sessions)
        {
            if (s.SourceAppUserModelId != null &&
                s.SourceAppUserModelId.IndexOf("Spotify", StringComparison.OrdinalIgnoreCase) >= 0)
                return s;
        }
        return mgr.GetCurrentSession();
    }

    internal static T AwaitOp<T>(IAsyncOperation<T> op)
    {
        using (var done = new ManualResetEventSlim(false))
        {
            op.Completed = (info, status) => done.Set();
            done.Wait();
            return op.GetResults();
        }
    }

}
