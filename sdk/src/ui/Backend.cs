using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace BlrSdk
{
    public class BackendException : Exception
    {
        public BackendException(string text) : base(text) { }
    }

    /// <summary>One process of the SDK service. It answers one request at a time.</summary>
    public sealed class Backend : IDisposable
    {
        internal static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue, RecursionLimit = 400 };
        private static Backend shared;

        private readonly Dictionary<int, TaskCompletionSource<object>> waiting = new Dictionary<int, TaskCompletionSource<object>>();
        private readonly Dictionary<int, Action<string>> logs = new Dictionary<int, Action<string>>();
        private readonly object gate = new object();
        private readonly StringBuilder errors = new StringBuilder();
        private Process process;
        private int next;

        /// <summary>The process for short requests. A bake or a port gets its own process.</summary>
        public static Backend Shared
        {
            get { return shared ?? (shared = new Backend()); }
        }

        public static void CloseShared()
        {
            shared?.Dispose();
            shared = null;
        }

        public Task<object> Call(string method, object parameters = null, Action<string> log = null)
        {
            var answer = new TaskCompletionSource<object>(TaskCreationOptions.RunContinuationsAsynchronously);
            lock (gate)
            {
                try
                {
                    if (process == null || process.HasExited)
                        Start();
                    int id = ++next;
                    waiting[id] = answer;
                    if (log != null)
                        logs[id] = log;
                    byte[] line = new UTF8Encoding(false).GetBytes(Json.Serialize(new Dictionary<string, object> {
                        { "id", id }, { "method", method }, { "params", parameters ?? new Dictionary<string, object>() } }) + "\n");
                    process.StandardInput.BaseStream.Write(line, 0, line.Length);
                    process.StandardInput.BaseStream.Flush();
                }
                catch (Exception ex)
                {
                    answer.TrySetException(new BackendException("The SDK service did not start. " + ex.Message));
                }
            }
            return answer.Task;
        }

        private void Start()
        {
            string program, arguments;
            Paths.Service(out program, out arguments);
            var p = new Process
            {
                StartInfo = new ProcessStartInfo(program, arguments + "--home \"" + Paths.Home + "\" serve")
                {
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardInput = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    StandardOutputEncoding = Encoding.UTF8,
                    StandardErrorEncoding = Encoding.UTF8,
                    WorkingDirectory = Paths.ServiceFolder
                },
                EnableRaisingEvents = true
            };
            p.StartInfo.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            p.StartInfo.EnvironmentVariables["PYTHONPATH"] = "";
            p.Start();
            process = p;
            new Thread(() => ReadAnswers(p)) { IsBackground = true }.Start();
            new Thread(() => ReadErrors(p)) { IsBackground = true }.Start();
        }

        private void ReadErrors(Process p)
        {
            string line;
            while ((line = p.StandardError.ReadLine()) != null)
            {
                lock (errors)
                {
                    errors.AppendLine(line);
                    if (errors.Length > 20000)
                        errors.Remove(0, 10000);
                }
            }
        }

        private void ReadAnswers(Process p)
        {
            string line;
            while ((line = p.StandardOutput.ReadLine()) != null)
            {
                Dictionary<string, object> d;
                try
                {
                    d = (Dictionary<string, object>)Json.DeserializeObject(line);
                }
                catch (ArgumentException)
                {
                    continue;
                }
                int id = Convert.ToInt32(d["id"] ?? 0);
                Action<string> log = null;
                TaskCompletionSource<object> answer = null;
                object text;
                lock (gate)
                {
                    logs.TryGetValue(id, out log);
                    if (!d.ContainsKey("log") && waiting.TryGetValue(id, out answer))
                    {
                        waiting.Remove(id);
                        logs.Remove(id);
                    }
                }
                if (d.TryGetValue("log", out text))
                    log?.Invoke((string)text);
                else if (d.TryGetValue("error", out text))
                    answer?.TrySetException(new BackendException(((string)text).StartsWith("There is no command ")
                        ? "The last update of the SDK is not complete: the folder SDK\\backend is from another version. Close the editor and "
                        + "the AI assistants that use the SDK. Then delete the folder SDK\\backend and extract the zip of the SDK again." : (string)text));
                else
                    answer?.TrySetResult(d["result"]);
            }
            p.WaitForExit();
            string last;
            lock (errors)
                last = errors.ToString().Trim();
            lock (gate)
            {
                foreach (var w in waiting.Values)
                    w.TrySetException(new BackendException(p.ExitCode == 0 || stopped
                        ? "Stopped." : "The SDK service ended with code " + p.ExitCode + ". " + last));
                waiting.Clear();
                logs.Clear();
            }
        }

        private volatile bool stopped;

        /// <summary>Lets the process end after its last answer. A game that it started stays open.</summary>
        public void Finish()
        {
            Process p = process;
            if (p != null && !p.HasExited)
                p.StandardInput.Close();
        }

        /// <summary>Ends the process and every program that it started.</summary>
        public void Dispose()
        {
            stopped = true;
            Process p = process;
            if (p == null || p.HasExited)
                return;
            try
            {
                using (var kill = Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "taskkill.exe"),
                    "/PID " + p.Id + " /T /F") { UseShellExecute = false, CreateNoWindow = true }))
                    kill.WaitForExit(5000);
            }
            catch (Exception)
            {
                p.Kill();
            }
        }
    }

    /// <summary>Reads the untyped answers of the service.</summary>
    public static class Answer
    {
        public static object Get(this object o, string key)
        {
            object v = null;
            (o as Dictionary<string, object>)?.TryGetValue(key, out v);
            return v;
        }

        public static string Text(this object o, string key)
        {
            object v = o.Get(key);
            return v == null ? "" : Convert.ToString(v, System.Globalization.CultureInfo.InvariantCulture);
        }

        public static int Number(this object o, string key)
        {
            object v = o.Get(key);
            return v == null ? 0 : Convert.ToInt32(v);
        }

        public static bool Flag(this object o, string key)
        {
            return o.Get(key) is bool b && b;
        }

        public static IEnumerable<object> Items(this object o, string key = null)
        {
            var list = (key == null ? o : o.Get(key)) as IEnumerable;
            if (list == null)
                yield break;
            foreach (object x in list)
                yield return x;
        }

        public static IEnumerable<string> Names(this object o)
        {
            var d = o as Dictionary<string, object>;
            return d == null ? new string[0] : (IEnumerable<string>)d.Keys;
        }
    }
}
