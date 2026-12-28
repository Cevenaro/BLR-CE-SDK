using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Linq;
using System.Text;
using System.Threading;
using System.Windows.Media.Imaging;

namespace BlrSdk
{
    /// <summary>Lets the programs of this user control the SDK in the editor. The pipe "BlrSdk-(process id)" takes one JSON object in each line,
    /// {"method": ..., "params": {...}}, and answers each with {"result": ...} or {"error": ...}.</summary>
    internal static class EditorBridge
    {
        public static void Start()
        {
            new Thread(Serve) { IsBackground = true, Name = "BLR SDK bridge" }.Start();
        }

        private static void Serve()
        {
            string name = "BlrSdk-" + Process.GetCurrentProcess().Id;
            try
            {
                while (true)
                {
                    using (var pipe = new NamedPipeServerStream(name, PipeDirection.InOut, 1, PipeTransmissionMode.Byte, PipeOptions.Asynchronous))
                    {
                        pipe.WaitForConnection();
                        try
                        {
                            Talk(pipe);
                        }
                        catch (IOException)
                        {
                            // The other program closed the pipe.
                        }
                    }
                }
            }
            catch (Exception ex)
            {
                Paths.Log("bridge: " + ex);
            }
        }

        private static void Talk(Stream pipe)
        {
            var reader = new StreamReader(pipe, new UTF8Encoding(false));
            string line;
            while ((line = reader.ReadLine()) != null)
            {
                var answer = new Dictionary<string, object>();
                try
                {
                    object request = Backend.Json.DeserializeObject(line);
                    answer["result"] = Run(request.Text("method"), request.Get("params"));
                }
                catch (Exception ex)
                {
                    answer["error"] = ex.Message;
                }
                byte[] data = new UTF8Encoding(false).GetBytes(Backend.Json.Serialize(answer) + "\n");
                pipe.Write(data, 0, data.Length);
                pipe.Flush();
            }
        }

        private static string[] Texts(object p, string key)
        {
            return p.Items(key).Select(Convert.ToString).ToArray();
        }

        private static object Run(string method, object p)
        {
            switch (method)
            {
                case "show_packages":
                    return ContentLink.Wait(done => ContentLink.Show(Texts(p, "packages"), Texts(p, "files"), Texts(p, "assets"), done));
                case "open_asset":
                    return ContentLink.Wait(done => ContentLink.Open(p.Text("asset"), done));
                case "asset_picture":
                    return ContentLink.Do(() => Picture(p.Text("asset"), p.Text("file"), Math.Max(32, Math.Min(1024, p.Number("size") == 0 ? 256 : p.Number("size")))));
                case "make_levels":
                    return ContentLink.Do(() => LevelMaker.Make(p.Items("levels").ToArray(), p.Text("template"), Texts(p, "files")));
                case "open_levels":
                    return ContentLink.Do(() => LevelMaker.Open(p.Items("levels").ToArray()));
                case "open_level":
                    return ContentLink.Do(() =>
                    {
                        EditorProgram.OpenLevel(p.Text("file"));
                        return "opened";
                    });
                case "open_page":
                    return ContentLink.Do(() =>
                    {
                        SdkWindow.Open(p.Text("page"));
                        return "opened";
                    });
                default:
                    throw new ArgumentException("The editor has no command " + method + ".");
            }
        }

        private static object Picture(string asset, string file, int size)
        {
            BitmapSource picture = ContentLink.Browser().Backend.GeneratePreviewThumbnailForAsset(ContentLink.Load(asset), size, false, null);
            if (picture == null)
                throw new InvalidOperationException("The editor draws no picture of " + asset + ".");
            var png = new PngBitmapEncoder();
            png.Frames.Add(BitmapFrame.Create(picture));
            using (FileStream f = File.Create(file))
                png.Save(f);
            return file;
        }
    }
}
