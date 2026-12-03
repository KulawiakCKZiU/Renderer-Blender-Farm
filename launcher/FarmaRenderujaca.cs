// Aplikacja „Farma renderująca” – jeden plik .exe w dwóch rolach:
//  * bez dołączonej konfiguracji: program nauczyciela (konfiguruje komputer przy pierwszym
//    uruchomieniu, startuje serwer w tle, ikona w zasobniku, otwiera panel w przeglądarce),
//  * z dołączoną konfiguracją (panel dopisuje adres i token na końcu pliku):
//    „Instalator stanowiska” – instaluje agenta na komputerze ucznia.
// Kompilacja: launcher\build.cmd (kompilator C# wbudowany w Windows, .NET Framework 4).
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("Farma renderująca Blender")]
[assembly: AssemblyProduct("Farma renderująca Blender")]
[assembly: AssemblyVersion("1.0.0.0")]

static class Program
{
    public const string AppName = "Farma renderująca";
    // Składany z części, żeby ciąg nie wystąpił dosłownie w samym pliku .exe.
    public static string Marker { get { return "BLENDERFARM" + "_STATION_" + "CONFIG:"; } }

    [STAThread]
    static int Main(string[] args)
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        try
        {
            string cfg = ReadTrailer(Application.ExecutablePath);
            if (cfg != null) return Station.Run(cfg, Array.IndexOf(args, "--sprawdz") >= 0);
            return Teacher.Run(args);
        }
        catch (Exception e)
        {
            MessageBox.Show("Nieoczekiwany błąd:\n\n" + e.Message, AppName, MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    static string ReadTrailer(string path)
    {
        byte[] data = File.ReadAllBytes(path);
        byte[] m = Encoding.ASCII.GetBytes(Marker);
        int stop = Math.Max(0, data.Length - 65536);
        for (int i = data.Length - m.Length; i >= stop; i--)
        {
            int k = 0;
            while (k < m.Length && data[i + k] == m[k]) k++;
            if (k == m.Length)
                return Encoding.UTF8.GetString(data, i + m.Length, data.Length - i - m.Length);
        }
        return null;
    }
}

// ---------------------------------------------------------------------------- narzędzia
static class Util
{
    public static bool IsAdmin()
    {
        return new WindowsPrincipal(WindowsIdentity.GetCurrent()).IsInRole(WindowsBuiltInRole.Administrator);
    }

    /// Uruchamia ten sam program z prawami administratora (okno zgody UAC) i czeka na koniec.
    /// Zwraca kod wyjścia albo -2, gdy użytkownik odmówił.
    public static int RunElevated(string args)
    {
        var psi = new ProcessStartInfo(Application.ExecutablePath, args);
        psi.Verb = "runas";
        psi.UseShellExecute = true;
        try
        {
            using (var p = Process.Start(psi))
            {
                p.WaitForExit();
                return p.ExitCode;
            }
        }
        catch (Win32Exception) { return -2; }
    }

    public static string FindPython()
    {
        var dirs = new List<string>();
        Action<string, string> add = (root, pattern) =>
        {
            try
            {
                if (!Directory.Exists(root)) return;
                var found = Directory.GetDirectories(root, pattern);
                Array.Sort(found, (a, b) => VersionOf(b).CompareTo(VersionOf(a)));
                dirs.AddRange(found);
            }
            catch (Exception) { }
        };
        add(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "Python3*");
        add("C:\\", "Python3*");
        add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs\\Python"), "Python3*");
        foreach (var d in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'))
            if (d.Trim().Length > 0 && d.IndexOf("WindowsApps", StringComparison.OrdinalIgnoreCase) < 0)
                dirs.Add(d.Trim());
        foreach (var d in dirs)
        {
            string exe = Path.Combine(d, "python.exe");
            if (File.Exists(exe) && File.Exists(Path.Combine(d, "pythonw.exe"))) return exe;
        }
        return null;
    }

    static int VersionOf(string dir)
    {
        var m = Regex.Match(Path.GetFileName(dir), @"(\d+)$");
        return m.Success ? int.Parse(m.Groups[1].Value) : 0;
    }

    /// Uruchamia skrypt PowerShell bez okna i przekazuje kolejne linie wyjścia.
    public static int RunPowerShell(string script, bool isFile, Action<string> onLine)
    {
        var psi = new ProcessStartInfo("powershell.exe");
        psi.Arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass " + (isFile
            ? "-File \"" + script + "\""
            : "-EncodedCommand " + Convert.ToBase64String(Encoding.Unicode.GetBytes(script)));
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        psi.RedirectStandardOutput = true;
        psi.RedirectStandardError = true;
        psi.RedirectStandardInput = true;
        psi.StandardOutputEncoding = Encoding.UTF8;
        psi.StandardErrorEncoding = Encoding.UTF8;
        using (var p = new Process())
        {
            p.StartInfo = psi;
            DataReceivedEventHandler h = (s, e) => { if (!string.IsNullOrEmpty(e.Data) && e.Data.Trim().Length > 1) onLine(e.Data); };
            p.OutputDataReceived += h;
            p.ErrorDataReceived += h;
            p.Start();
            p.StandardInput.Close();
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
            p.WaitForExit();
            return p.ExitCode;
        }
    }

    public static string HttpGet(string url, int timeoutMs)
    {
        var req = (HttpWebRequest)WebRequest.Create(url);
        req.Timeout = timeoutMs;
        req.ReadWriteTimeout = timeoutMs;
        req.Proxy = null;   // sieć lokalna - bez szkolnego proxy
        using (var resp = (HttpWebResponse)req.GetResponse())
        using (var r = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
            return r.ReadToEnd();
    }

    public static Icon MakeIcon()
    {
        try { return Icon.ExtractAssociatedIcon(Application.ExecutablePath); }
        catch (Exception) { }
        var bmp = new Bitmap(32, 32);
        using (var g = Graphics.FromImage(bmp))
        {
            g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
            g.Clear(Color.Transparent);
            g.FillEllipse(new SolidBrush(Color.FromArgb(234, 118, 0)), 1, 1, 30, 30);
            g.FillEllipse(Brushes.White, 9, 9, 14, 14);
            g.FillEllipse(new SolidBrush(Color.FromArgb(36, 94, 160)), 12, 12, 8, 8);
        }
        return Icon.FromHandle(bmp.GetHicon());
    }
}

/// Obiekt zadania Windows: gdy aplikacja się zamknie (nawet awaryjnie), serwer w tle zostanie zatrzymany.
static class ChildGuard
{
    [StructLayout(LayoutKind.Sequential)]
    struct BasicLimit { public long PerProcessUserTimeLimit, PerJobUserTimeLimit; public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize, MaximumWorkingSetSize; public uint ActiveProcessLimit;
        public UIntPtr Affinity; public uint PriorityClass, SchedulingClass; }
    [StructLayout(LayoutKind.Sequential)]
    struct IoCounters { public ulong a, b, c, d, e, f; }
    [StructLayout(LayoutKind.Sequential)]
    struct ExtendedLimit { public BasicLimit Basic; public IoCounters Io; public UIntPtr ProcessMemoryLimit,
        JobMemoryLimit, PeakProcessMemoryUsed, PeakJobMemoryUsed; }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern IntPtr CreateJobObject(IntPtr a, string name);
    [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(IntPtr job, int cls, ref ExtendedLimit info, int len);
    [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);

    static IntPtr job = IntPtr.Zero;

    public static void Attach(Process p)
    {
        try
        {
            if (job == IntPtr.Zero)
            {
                job = CreateJobObject(IntPtr.Zero, null);
                var info = new ExtendedLimit();
                info.Basic.LimitFlags = 0x2000;   // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                SetInformationJobObject(job, 9, ref info, Marshal.SizeOf(typeof(ExtendedLimit)));
            }
            AssignProcessToJobObject(job, p.Handle);
        }
        catch (Exception) { }
    }
}

// ------------------------------------------------------------------- okno postępu
class ProgressForm : Form
{
    Label info;
    ProgressBar bar;
    TextBox log;
    Button close;
    public bool Ok;

    public ProgressForm(string title, string text)
    {
        Text = title;
        Icon = Util.MakeIcon();
        Width = 640; Height = 420;
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        Font = new Font("Segoe UI", 9.5f);
        info = new Label { Text = text, Left = 16, Top = 14, Width = 600, Height = 44 };
        bar = new ProgressBar { Left = 16, Top = 62, Width = 592, Height = 18, Style = ProgressBarStyle.Marquee };
        log = new TextBox { Left = 16, Top = 92, Width = 592, Height = 230, Multiline = true, ReadOnly = true,
                            ScrollBars = ScrollBars.Vertical, Font = new Font("Consolas", 8.5f), BackColor = Color.White };
        close = new Button { Text = "Zamknij", Left = 508, Top = 334, Width = 100, Height = 30, Enabled = false };
        close.Click += (s, e) => Close();
        Controls.AddRange(new Control[] { info, bar, log, close });
        FormClosing += (s, e) => { if (!close.Enabled) e.Cancel = true; };
    }

    public void Log(string line)
    {
        if (InvokeRequired) { BeginInvoke(new Action<string>(Log), line); return; }
        log.AppendText(line + Environment.NewLine);
    }

    public void Status(string text)
    {
        if (InvokeRequired) { BeginInvoke(new Action<string>(Status), text); return; }
        info.Text = text;
    }

    public void Finish(bool ok, string text)
    {
        if (InvokeRequired) { BeginInvoke(new Action<bool, string>(Finish), ok, text); return; }
        Ok = ok;
        info.Text = text;
        info.ForeColor = ok ? Color.FromArgb(0, 120, 40) : Color.FromArgb(190, 0, 0);
        bar.Style = ProgressBarStyle.Continuous;
        bar.Value = ok ? 100 : 0;
        close.Enabled = true;
        close.Focus();
    }

    /// Pokazuje okno i wykonuje pracę w tle. Zwraca true, gdy praca zakończyła się powodzeniem.
    public static bool RunWork(string title, string text, Action<ProgressForm> work)
    {
        var f = new ProgressForm(title, text);
        f.Shown += (s, e) => new Thread(() =>
        {
            try { work(f); }
            catch (Exception ex) { f.Finish(false, "Błąd: " + ex.Message); }
        }) { IsBackground = true }.Start();
        Application.Run(f);
        return f.Ok;
    }
}

// ---------------------------------------------------------------- komputer nauczyciela
static class Teacher
{
    static string Here { get { return Path.GetDirectoryName(Application.ExecutablePath); } }
    static string DataDir { get { return Path.Combine(Here, "data"); } }
    static string LogPath { get { return Path.Combine(DataDir, "serwer.log"); } }
    static string SetupMarker { get { return Path.Combine(DataDir, "konfiguracja_komputera.txt"); } }

    const string PythonScript =
        "if (-not (Get-Command winget.exe -ErrorAction SilentlyContinue)) { Write-Output 'Brak programu winget.'; exit 2 }\n" +
        "winget install --id Python.Python.3.12 -e --scope machine --silent --accept-package-agreements --accept-source-agreements\n" +
        "exit $LASTEXITCODE\n";

    public static int Run(string[] args)
    {
        if (args.Length > 0 && args[0] == "--install-python") return InstallPython() ? 0 : 1;
        if (args.Length > 2 && args[0] == "--setup") return Setup(int.Parse(args[1]), args[2]) ? 0 : 1;

        if (!File.Exists(Path.Combine(Here, "master.py")))
        {
            MessageBox.Show("Ten program musi leżeć w folderze farmy (obok pliku master.py).", Program.AppName,
                            MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        bool restart = Array.IndexOf(args, "--restart") >= 0;
        using (var mutex = new Mutex(false, "BlenderFarmTeacherApp"))
        {
            bool owned;
            // Po aktualizacji poprzednia kopia aplikacji jeszcze się zamyka - poczekaj na nią.
            try { owned = mutex.WaitOne(restart ? 30000 : 0); }
            catch (AbandonedMutexException) { owned = true; }
            if (!owned)
            {
                // Aplikacja już działa - wystarczy pokazać panel.
                Process.Start("http://localhost:" + ReadPort());
                return 0;
            }
            return RunServer(restart);
        }
    }

    static bool InstallPython()
    {
        return ProgressForm.RunWork(Program.AppName, "Instaluję Pythona (potrzebny do działania farmy). To może potrwać kilka minut…", f =>
        {
            int code = Util.RunPowerShell(PythonScript, false, f.Log);
            if (Util.FindPython() != null) f.Finish(true, "Python zainstalowany.");
            else f.Finish(false, "Nie udało się zainstalować Pythona (kod " + code + "). Zainstaluj go ze strony python.org " +
                                 "(zaznacz „Add python.exe to PATH”) i uruchom aplikację ponownie.");
        });
    }

    /// Jednorazowa konfiguracja (z prawami administratora): zapora, skrót na pulpicie, agent na tym komputerze.
    static bool Setup(int port, string token)
    {
        return ProgressForm.RunWork(Program.AppName, "Pierwsze uruchomienie – konfiguruję ten komputer…", f =>
        {
            f.Log("Zapora Windows: otwieram port " + port + " (TCP) i 50506 (UDP) tylko dla sieci lokalnej…");
            string fw =
                "foreach ($r in @(@{N='BlenderFarm HTTP';P='TCP';L=" + port + "}, @{N='BlenderFarm wykrywanie';P='UDP';L=50506})) {\n" +
                "  Get-NetFirewallRule -DisplayName $r.N -ErrorAction SilentlyContinue | Remove-NetFirewallRule\n" +
                "  New-NetFirewallRule -DisplayName $r.N -Direction Inbound -Action Allow -Protocol $r.P -LocalPort $r.L -RemoteAddress LocalSubnet -Profile Any | Out-Null\n" +
                "  Write-Output ('  otwarto ' + $r.P + ' ' + $r.L)\n}\n" +
                "$s = New-Object -ComObject WScript.Shell\n" +
                "$l = $s.CreateShortcut((Join-Path ([Environment]::GetFolderPath('CommonDesktopDirectory')) 'Farma renderujaca.lnk'))\n" +
                "$l.TargetPath = '" + Application.ExecutablePath.Replace("'", "''") + "'\n" +
                "$l.WorkingDirectory = '" + Here.Replace("'", "''") + "'\n" +
                "$l.Save()\nWrite-Output 'Utworzono skrót „Farma renderujaca” na pulpicie.'\n";
            if (Util.RunPowerShell(fw, false, f.Log) != 0)
            {
                f.Finish(false, "Nie udało się skonfigurować zapory Windows.");
                return;
            }
            f.Status("Instaluję agenta na tym komputerze (renderowanie, sklejanie obrazów i składanie filmów)…");
            string script = Util.HttpGet("http://127.0.0.1:" + port + "/install.ps1?token=" + Uri.EscapeDataString(token), 10000);
            string tmp = Path.Combine(Path.GetTempPath(), "farma_instalacja_agenta.ps1");
            File.WriteAllText(tmp, script, new UTF8Encoding(true));
            var output = new StringBuilder();
            Util.RunPowerShell(tmp, true, line => { output.AppendLine(line); f.Log(line); });
            try { File.Delete(tmp); } catch (Exception) { }
            if (!output.ToString().Contains("Gotowe!"))
            {
                f.Finish(false, "Nie udało się zainstalować agenta na tym komputerze (szczegóły powyżej).");
                return;
            }
            File.WriteAllText(SetupMarker, port.ToString());
            f.Finish(true, "Gotowe! Komputer skonfigurowany. Blender pobierze się automatycznie – postęp widać w panelu.");
        });
    }

    static int ReadPort()
    {
        try
        {
            var m = Regex.Match(File.ReadAllText(Path.Combine(DataDir, "settings.json")), "\"port\"\\s*:\\s*(\\d+)");
            if (m.Success) return int.Parse(m.Groups[1].Value);
        }
        catch (Exception) { }
        return 8765;
    }

    static string ReadToken()
    {
        var m = Regex.Match(File.ReadAllText(Path.Combine(DataDir, "settings.json")), "\"token\"\\s*:\\s*\"([^\"]+)\"");
        return m.Groups[1].Value;
    }

    static int RunServer(bool restart)
    {
        string python = Util.FindPython();
        if (python == null)
        {
            if (MessageBox.Show("Do działania farmy potrzebny jest Python. Zainstalować go teraz?\n\n" +
                                "Windows zapyta o zgodę administratora.", Program.AppName,
                                MessageBoxButtons.OKCancel, MessageBoxIcon.Information) != DialogResult.OK) return 1;
            Util.RunElevated("--install-python");
            python = Util.FindPython();
            if (python == null) return 1;
        }

        Directory.CreateDirectory(DataDir);
        Process server = StartServer(python);
        int port = ReadPort();
        if (!WaitForServer(server, port)) return 1;

        string marker = File.Exists(SetupMarker) ? File.ReadAllText(SetupMarker).Trim() : "";
        if (marker != port.ToString())
        {
            MessageBox.Show("Pierwsze uruchomienie: aplikacja otworzy port w zaporze Windows (tylko dla sieci szkolnej), " +
                            "utworzy skrót na pulpicie i zainstaluje agenta na tym komputerze, żeby też mógł renderować.\n\n" +
                            "Windows zapyta teraz o zgodę administratora.", Program.AppName,
                            MessageBoxButtons.OK, MessageBoxIcon.Information);
            if (Util.RunElevated("--setup " + port + " " + ReadToken()) == -2)
                MessageBox.Show("Bez zgody administratora inne komputery nie połączą się z tym komputerem. " +
                                "Konfiguracja zostanie zaproponowana przy następnym uruchomieniu.", Program.AppName,
                                MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }

        if (!restart) Process.Start("http://localhost:" + port);
        Application.Run(new TrayContext(server, port, restart));
        return 0;
    }

    static Process StartServer(string python)
    {
        var psi = new ProcessStartInfo(python, "-u \"" + Path.Combine(Here, "master.py") + "\"");
        psi.WorkingDirectory = Here;
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        psi.RedirectStandardOutput = true;
        psi.RedirectStandardError = true;
        psi.RedirectStandardInput = true;
        psi.StandardOutputEncoding = Encoding.UTF8;
        psi.StandardErrorEncoding = Encoding.UTF8;
        psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
        psi.EnvironmentVariables["BF_LAUNCHER"] = "1";
        var logw = new StreamWriter(LogPath, false, new UTF8Encoding(false)) { AutoFlush = true };
        var p = new Process { StartInfo = psi, EnableRaisingEvents = true };
        DataReceivedEventHandler h = (s, e) => { if (e.Data != null) lock (logw) logw.WriteLine(e.Data); };
        p.OutputDataReceived += h;
        p.ErrorDataReceived += h;
        p.Start();
        ChildGuard.Attach(p);
        p.StandardInput.Close();
        p.BeginOutputReadLine();
        p.BeginErrorReadLine();
        return p;
    }

    static string LogTail()
    {
        try
        {
            using (var fs = new FileStream(LogPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
            using (var r = new StreamReader(fs, Encoding.UTF8))
            {
                var lines = r.ReadToEnd().Split('\n');
                return string.Join("\n", lines, Math.Max(0, lines.Length - 12), Math.Min(12, lines.Length)).Trim();
            }
        }
        catch (Exception) { return ""; }
    }

    static bool WaitForServer(Process server, int port)
    {
        for (int i = 0; i < 60; i++)
        {
            if (server.HasExited)
            {
                Thread.Sleep(300);
                MessageBox.Show("Serwer farmy nie wystartował.\n\n" + LogTail(), Program.AppName,
                                MessageBoxButtons.OK, MessageBoxIcon.Error);
                return false;
            }
            try { Util.HttpGet("http://127.0.0.1:" + port + "/api/state", 2000); return true; }
            catch (Exception) { Thread.Sleep(500); }
            port = ReadPort();   // przy pierwszym uruchomieniu settings.json powstaje dopiero teraz
        }
        MessageBox.Show("Serwer farmy nie odpowiada.\n\n" + LogTail(), Program.AppName, MessageBoxButtons.OK, MessageBoxIcon.Error);
        try { server.Kill(); } catch (Exception) { }
        return false;
    }

    class TrayContext : ApplicationContext
    {
        NotifyIcon tray;
        Process server;
        bool quitting;

        Control sync = new Control();

        public TrayContext(Process server, int port, bool restart)
        {
            this.server = server;
            sync.CreateControl();
            server.SynchronizingObject = sync;   // zdarzenie Exited w wątku okna
            string url = "http://localhost:" + port;
            var menu = new ContextMenuStrip();
            menu.Items.Add("Otwórz panel", null, (s, e) => Process.Start(url)).Font = new Font(menu.Font, FontStyle.Bold);
            menu.Items.Add("Otwórz folder z renderami", null, (s, e) =>
            {
                string jobs = Path.Combine(DataDir, "jobs");
                Directory.CreateDirectory(jobs);
                Process.Start("explorer.exe", "\"" + jobs + "\"");
            });
            menu.Items.Add("Pokaż dziennik serwera", null, (s, e) => Process.Start("notepad.exe", "\"" + LogPath + "\""));
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("Zakończ (wyłącz farmę)", null, (s, e) => Quit());
            tray = new NotifyIcon
            {
                Icon = Util.MakeIcon(),
                Text = "Farma renderująca – serwer działa",
                ContextMenuStrip = menu,
                Visible = true
            };
            tray.DoubleClick += (s, e) => Process.Start(url);
            tray.ShowBalloonTip(5000, Program.AppName, restart
                ? "Zainstalowano aktualizację aplikacji. Farma działa dalej."
                : "Serwer działa w tle. Panel otworzysz, klikając tę ikonę dwukrotnie.", ToolTipIcon.Info);
            server.Exited += (s, e) =>
            {
                if (quitting) return;
                if (server.ExitCode == 3)
                {
                    // Serwer zainstalował aktualizację - uruchom aplikację (być może nowy .exe) od nowa.
                    quitting = true;
                    tray.Visible = false;
                    Process.Start(Application.ExecutablePath, "--restart");
                    ExitThread();
                    return;
                }
                tray.Visible = false;
                MessageBox.Show("Serwer farmy niespodziewanie się zatrzymał.\n\n" + LogTail(), Program.AppName,
                                MessageBoxButtons.OK, MessageBoxIcon.Error);
                ExitThread();
            };
            Application.ApplicationExit += (s, e) => StopServer();
        }

        void Quit()
        {
            if (MessageBox.Show("Wyłączyć farmę? Stanowiska przestaną renderować do następnego uruchomienia aplikacji.",
                                Program.AppName, MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes) return;
            StopServer();
            tray.Visible = false;
            ExitThread();
        }

        void StopServer()
        {
            quitting = true;
            try { if (!server.HasExited) server.Kill(); } catch (Exception) { }
        }
    }
}

// ------------------------------------------------------------- instalator stanowiska
static class Station
{
    public static int Run(string cfg, bool checkOnly)
    {
        var addrs = new List<string>();
        var am = Regex.Match(cfg, "\"addresses\"\\s*:\\s*\\[([^\\]]*)\\]");
        foreach (Match m in Regex.Matches(am.Groups[1].Value, "\"([^\"]+)\"")) addrs.Add(m.Groups[1].Value);
        int port = int.Parse(Regex.Match(cfg, "\"port\"\\s*:\\s*(\\d+)").Groups[1].Value);
        string token = Regex.Match(cfg, "\"token\"\\s*:\\s*\"([^\"]+)\"").Groups[1].Value;

        if (!checkOnly && !Util.IsAdmin())
        {
            int code = Util.RunElevated("");
            if (code == -2)
                MessageBox.Show("Instalacja wymaga zgody administratora. Uruchom instalator ponownie i kliknij „Tak”.",
                                "Instalator stanowiska", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return code;
        }

        bool ok = ProgressForm.RunWork("Instalator stanowiska – farma renderująca",
                                       "Szukam komputera nauczyciela w sieci…", f =>
        {
            string script = null, found = null;
            foreach (var a in addrs)
            {
                f.Log("Próbuję " + a + ":" + port + "…");
                try { script = Util.HttpGet("http://" + a + ":" + port + "/install.ps1?token=" + Uri.EscapeDataString(token), 4000); found = a; break; }
                catch (Exception) { }
            }
            if (script == null)
            {
                f.Log("Szukam rozgłoszeniem w sieci lokalnej…");
                found = Discover(ref port);
                if (found != null)
                {
                    try { script = Util.HttpGet("http://" + found + ":" + port + "/install.ps1?token=" + Uri.EscapeDataString(token), 4000); }
                    catch (Exception e) { f.Log("  " + e.Message); }
                }
            }
            if (script == null)
            {
                f.Finish(false, "Nie znaleziono komputera nauczyciela. Sprawdź, czy działa na nim aplikacja „Farma renderująca” " +
                                "i czy oba komputery są w tej samej sieci.");
                return;
            }
            f.Log("Komputer nauczyciela: " + found + ":" + port);
            if (checkOnly)
            {
                f.Finish(true, "Połączenie z komputerem nauczyciela działa (" + found + ":" + port + "). Nic nie zainstalowano.");
                return;
            }
            f.Status("Instaluję agenta (w razie potrzeby także Pythona). To może potrwać kilka minut…");
            string tmp = Path.Combine(Path.GetTempPath(), "farma_instalacja_agenta.ps1");
            File.WriteAllText(tmp, script, new UTF8Encoding(true));
            var output = new StringBuilder();
            Util.RunPowerShell(tmp, true, line => { output.AppendLine(line); f.Log(line); });
            try { File.Delete(tmp); } catch (Exception) { }
            if (output.ToString().Contains("Gotowe!"))
                f.Finish(true, "Gotowe! Stanowisko pojawi się w panelu nauczyciela. Blender pobierze się sam z komputera nauczyciela.");
            else
                f.Finish(false, "Instalacja nie powiodła się – szczegóły powyżej.");
        });
        return ok ? 0 : 1;
    }

    static string Discover(ref int port)
    {
        using (var udp = new UdpClient())
        {
            udp.EnableBroadcast = true;
            udp.Client.ReceiveTimeout = 3000;
            byte[] req = Encoding.ASCII.GetBytes("BLENDERFARM_DISCOVER");
            try
            {
                udp.Send(req, req.Length, new IPEndPoint(IPAddress.Broadcast, 50506));
                var from = new IPEndPoint(IPAddress.Any, 0);
                string text = Encoding.ASCII.GetString(udp.Receive(ref from));
                if (!text.StartsWith("BLENDERFARM_MASTER")) return null;
                port = int.Parse(text.Split(' ')[1]);
                return from.Address.ToString();
            }
            catch (Exception) { return null; }
        }
    }
}
