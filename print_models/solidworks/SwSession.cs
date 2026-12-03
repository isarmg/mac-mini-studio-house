using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Threading;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

// Only a dedicated process started by this session is ever controlled.
internal sealed class SwSession : IDisposable
{
    private readonly Dictionary<int, bool> savedToggles = new Dictionary<int, bool>();
    private readonly Dictionary<int, int> savedIntegers = new Dictionary<int, int>();
    private readonly Dictionary<int, double> savedDoubles = new Dictionary<int, double>();
    private Process process;
    public SldWorks App { get; private set; }

    [DllImport("ole32.dll")]
    private static extern int GetRunningObjectTable(int reserved, out IRunningObjectTable table);

    [DllImport("ole32.dll")]
    private static extern int CreateBindCtx(int reserved, out IBindCtx context);

    [StructLayout(LayoutKind.Sequential)]
    private sealed class MemoryStatus
    {
        public uint Length = (uint)Marshal.SizeOf(typeof(MemoryStatus));
        public uint Load;
        public ulong TotalPhysical, FreePhysical, TotalCommit, FreeCommit;
        public ulong TotalVirtual, FreeVirtual, FreeExtended;
    }

    [DllImport("kernel32.dll")]
    private static extern bool GlobalMemoryStatusEx([In, Out] MemoryStatus status);

    public static void RequireHeadroom()
    {
        var memory = new MemoryStatus();
        if (!GlobalMemoryStatusEx(memory) || Math.Min(memory.FreePhysical, memory.FreeCommit) < 1073741824)
            throw new InvalidOperationException("Need at least 1 GiB of physical and commit memory for SolidWorks export.");
    }

    public static void Release(object value)
    {
        if (value == null || !Marshal.IsComObject(value)) return;
        try { Marshal.FinalReleaseComObject(value); }
        catch (InvalidComObjectException) { }
        catch (COMException e) { Console.Error.WriteLine("COM release: " + e.Message); }
    }

    public static void ReleaseAll(object[] values)
    {
        if (values != null) foreach (var value in values) Release(value);
    }

    private static SldWorks FindApplication(int pid)
    {
        IRunningObjectTable table = null;
        IBindCtx context = null;
        IEnumMoniker items = null;
        var item = new IMoniker[1];
        try
        {
            Marshal.ThrowExceptionForHR(GetRunningObjectTable(0, out table));
            Marshal.ThrowExceptionForHR(CreateBindCtx(0, out context));
            table.EnumRunning(out items);
            while (items.Next(1, item, IntPtr.Zero) == 0)
            {
                object matched = null;
                try
                {
                    string name;
                    item[0].GetDisplayName(context, null, out name);
                    if (name.IndexOf("SolidWorks_PID_" + pid, StringComparison.OrdinalIgnoreCase) < 0) continue;
                    table.GetObject(item[0], out matched);
                    var candidate = matched as SldWorks;
                    if (candidate != null && candidate.GetProcessID() == pid)
                    {
                        matched = null; // Transfer this RCW to the caller.
                        return candidate;
                    }
                }
                catch (COMException) { /* Stale ROT entries can disappear during enumeration. */ }
                finally
                {
                    Release(matched);
                    Release(item[0]);
                    item[0] = null;
                }
            }
        }
        finally
        {
            Release(item[0]);
            Release(items);
            Release(context);
            Release(table);
        }

        SldWorks active = null;
        try
        {
            active = (SldWorks)Marshal.GetActiveObject("SldWorks.Application");
            if (active.GetProcessID() != pid) return null;
            var result = active;
            active = null;
            return result;
        }
        catch (COMException) { return null; }
        finally { Release(active); }
    }

    public void Open(string executable)
    {
        var existing = Process.GetProcessesByName("SLDWORKS");
        foreach (var other in existing) other.Dispose();
        if (existing.Length != 0) throw new InvalidOperationException("SolidWorks is already open. A dedicated export session is required.");
        RequireHeadroom();
        process = Process.Start(new ProcessStartInfo(executable) {
            WindowStyle = ProcessWindowStyle.Hidden, UseShellExecute = true
        });
        if (process == null) throw new InvalidOperationException("The dedicated SolidWorks process could not start.");
        int pid = process.Id;
        Console.WriteLine("SolidWorks started in isolated PID " + pid);
        var timer = Stopwatch.StartNew();
        while (timer.Elapsed.TotalSeconds < 180)
        {
            if (process.HasExited) throw new InvalidOperationException("Dedicated SolidWorks has exited.");
            try { App = FindApplication(pid); }
            catch (COMException) { }
            if (App != null) break;
            Thread.Sleep(1000);
        }
        if (App == null) throw new InvalidOperationException("Dedicated SolidWorks did not publish its COM application.");
        if (App.GetDocumentCount() != 0)
            throw new InvalidOperationException("The dedicated SolidWorks startup opened unexpected documents.");
        App.Visible = false;
        App.UserControl = false;
        App.CommandInProgress = true;

        // Import a self-contained boundary representation without healing or simplification.
        foreach (var preference in new[] {
            swUserPreferenceToggle_e.swMultiCAD_Enable3DInterconnect,
            swUserPreferenceToggle_e.swImportAutoRunImportDiagnosticsPersist,
            swUserPreferenceToggle_e.swImportAutoRunImportDiagnostics,
            swUserPreferenceToggle_e.swImportNeutralRunDiagnostics,
            swUserPreferenceToggle_e.swForceEnableImportDiagnosis,
            swUserPreferenceToggle_e.swImportNeutralAnalyticalConversion
        })
        {
            int key = (int)preference;
            savedToggles[key] = App.GetUserPreferenceToggle(key);
            App.SetUserPreferenceToggle(key, false);
            if (App.GetUserPreferenceToggle(key)) throw new InvalidOperationException("Import toggle could not be disabled: " + preference);
        }
        SetInteger(swUserPreferenceIntegerValue_e.swCreateBodyFromSurfacesOption,
            (int)swGeneralImportSurfaceSolidEntityOptions_e.swGeneralImportByBrep);
        SetInteger(swUserPreferenceIntegerValue_e.swImportUseBrep, 0);
        SetInteger(swUserPreferenceIntegerValue_e.swImportCheckAndRepair, 0);
        SetInteger(swUserPreferenceIntegerValue_e.swUseCustomizedImportTolerance, 1);
        int tolerance = (int)swUserPreferenceDoubleValue_e.swCustomizedImportTolerance;
        savedDoubles[tolerance] = App.GetUserPreferenceDoubleValue(tolerance);
        if (!App.SetUserPreferenceDoubleValue(tolerance, 1e-8) ||
            Math.Abs(App.GetUserPreferenceDoubleValue(tolerance) - 1e-8) > 1e-16)
            throw new InvalidOperationException("SolidWorks rejected the STEP import tolerance.");
        Console.WriteLine("SolidWorks " + App.RevisionNumber() + " ready for STEP BREP import");
    }

    private void SetInteger(swUserPreferenceIntegerValue_e preference, int value)
    {
        int key = (int)preference;
        savedIntegers[key] = App.GetUserPreferenceIntegerValue(key);
        if (!App.SetUserPreferenceIntegerValue(key, value) || App.GetUserPreferenceIntegerValue(key) != value)
            throw new InvalidOperationException("Import setting could not be applied: " + preference);
    }

    private static void ShutdownStep(Action action)
    {
        try { action(); }
        catch (COMException e) { Console.Error.WriteLine("SolidWorks cleanup: " + e.Message); }
    }

    public void Dispose()
    {
        try
        {
            if (App != null)
            {
                foreach (var pair in savedToggles) ShutdownStep(() => App.SetUserPreferenceToggle(pair.Key, pair.Value));
                foreach (var pair in savedIntegers) ShutdownStep(() => App.SetUserPreferenceIntegerValue(pair.Key, pair.Value));
                foreach (var pair in savedDoubles) ShutdownStep(() => App.SetUserPreferenceDoubleValue(pair.Key, pair.Value));
                ShutdownStep(() => App.CommandInProgress = false);
                ShutdownStep(() => App.ExitApp());
            }
        }
        finally
        {
            Release(App);
            App = null;
            if (process != null)
            {
                try
                {
                    if (!process.HasExited && !process.WaitForExit(15000))
                    {
                        process.Kill();
                        if (!process.WaitForExit(15000))
                            throw new InvalidOperationException("Dedicated export process could not shut down.");
                    }
                }
                finally { process.Dispose(); process = null; }
            }
        }
    }
}
