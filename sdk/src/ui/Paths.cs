using System;
using System.Collections.Generic;
using System.IO;
using System.Web.Script.Serialization;

namespace BlrSdk
{
    /// <summary>The folders of the SDK, of the editor and of the games.</summary>
    public static class Paths
    {
        public static readonly string[] Targets = { "1.40", "3.02" };

        public static string Bin => Path.GetDirectoryName(new Uri(typeof(Paths).Assembly.CodeBase).LocalPath);
        public static string Home => Environment.GetEnvironmentVariable("BLRSDK_HOME") ?? Path.GetDirectoryName(Bin);
        public static string ServiceFolder => Path.Combine(Path.GetDirectoryName(Bin), "backend");
        public static string Editor => Setting("editor");

        /// <summary>The program of the service. backend-command.txt replaces it with a program for development.</summary>
        public static void Service(out string program, out string arguments)
        {
            string file = Path.Combine(Bin, "backend-command.txt");
            if (File.Exists(file))
            {
                string[] lines = File.ReadAllLines(file);
                program = lines[0];
                arguments = lines.Length > 1 ? lines[1] + " " : "";
                return;
            }
            program = Path.Combine(ServiceFolder, "blrsdk.exe");
            arguments = "";
            if (!File.Exists(program))
                throw new FileNotFoundException(program + " is missing. Install the SDK again.");
        }

        public static string Setting(string name)
        {
            try
            {
                var d = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(
                    File.ReadAllText(Path.Combine(Home, "settings.json")));
                object v;
                return d.TryGetValue(name, out v) ? v as string ?? "" : "";
            }
            catch (IOException)
            {
                return "";
            }
        }

        public static bool HasGame(string target)
        {
            string folder = Setting(target == "1.40" ? "game140" : "game302");
            return folder != "" && File.Exists(Path.Combine(folder, @"Binaries\Win32",
                target == "1.40" ? "BLR.exe" : "FoxGame-win32-Shipping.exe"));
        }

        public static void Log(string text)
        {
            try
            {
                Directory.CreateDirectory(Path.Combine(Home, "logs"));
                File.AppendAllText(Path.Combine(Home, "logs", "sdk-window.log"), DateTime.Now.ToString("s") + " " + text + "\r\n");
            }
            catch (IOException)
            {
            }
        }
    }
}
