// Build with build-launcher.ps1. The installation path is embedded at build time.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("SpringsReturn")]
[assembly: AssemblyProduct("SpringsReturn")]
[assembly: AssemblyVersion("0.5.0.0")]

internal static class Launcher
{
    [STAThread]
    private static int Main(string[] args)
    {
        bool smoke = args.Length == 1 && args[0] == "--smoke-test";
        if (!smoke && args.Length != 0) return 2;
        try
        {
            string root = Installation.Root;
            string python = Path.Combine(root, @".venv\Scripts", smoke ? "python.exe" : "pythonw.exe");
            if (!File.Exists(python) || !File.Exists(Path.Combine(root, @"src\zhuangfy\__main__.py")))
                throw new FileNotFoundException();
            var spec = new ProcessStartInfo(python, "-B -m zhuangfy desktop" + (smoke ? " --smoke-test" : ""));
            spec.WorkingDirectory = root;
            spec.UseShellExecute = false;
            spec.CreateNoWindow = true;
            spec.EnvironmentVariables["PYTHONPATH"] = Path.Combine(root, "src");
            spec.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
            using (Process process = Process.Start(spec))
            {
                if (!smoke) return 0;
                return process.WaitForExit(30000) ? process.ExitCode : 3;
            }
        }
        catch (Exception)
        {
            if (!smoke)
                MessageBox.Show("无法启动 SpringsReturn。请检查程序目录和根目录下的 .venv。", "SpringsReturn",
                                MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return 1;
        }
    }
}
