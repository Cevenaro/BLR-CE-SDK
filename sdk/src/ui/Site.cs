using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace BlrSdk
{
    public class SiteException : Exception
    {
        public int Status { get; }
        public SiteException(string text, int status = 0, Exception cause = null) : base(text, cause) { Status = status; }
    }

    /// <summary>
    /// The community site: sign-in through the browser, and the upload of a mod zip.
    /// This is in the window and not in the service on purpose. The AI assistant tools can run every command of the service,
    /// and only a person may publish a mod.
    /// </summary>
    public sealed class Site : IDisposable
    {
        public const int Part = 32 * 1024 * 1024;      // the storage takes only this size, and a shorter last part
        private const string Online = "https://blrc-mods.blr-au.com";
        private const int Tries = 5;
        private static readonly TimeSpan SignInTime = TimeSpan.FromMinutes(5), ShortTime = TimeSpan.FromSeconds(60), PartTime = TimeSpan.FromMinutes(20);

        /// <summary>Opens the sign-in page. A test replaces it.</summary>
        internal static Action<string> Browse = url => Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
        internal static TimeSpan Pause = TimeSpan.FromSeconds(2);      // before the second try of a part. Each next pause is twice as long

        // No redirects: the token goes only to the address of the site.
        private readonly HttpClient http = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false, UseCookies = false }) { Timeout = Timeout.InfiniteTimeSpan };
        private string token;

        public Uri Address { get; }
        /// <summary>The name of the member, or null without a sign-in.</summary>
        public string Member { get; private set; }

        public Site()
        {
            string own = Environment.GetEnvironmentVariable("BLRSDK_SITE");        // a test copy of the site
            Address = new Uri(string.IsNullOrEmpty(own) ? Online : own);
            if (!Safe(Address))
                throw new SiteException("The address of the site must start with https://.");
            // The editor runs .NET with the defaults of version 4.0, which has only TLS 1.0. The site needs TLS 1.2.
            if (ServicePointManager.SecurityProtocol != SecurityProtocolType.SystemDefault)
                ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
            http.DefaultRequestHeaders.ExpectContinue = false;
            http.DefaultRequestHeaders.UserAgent.ParseAdd("BLR-SDK/" + typeof(Site).Assembly.GetName().Version.ToString(3));
            Load();
        }

        public void Dispose() => http.Dispose();

        private static bool Safe(Uri u) => u.Scheme == "https" || (u.Scheme == "http" && u.Host == "127.0.0.1");

        // The sign-in on this PC. Only this Windows user can read the file.

        private static string LoginFile => Path.Combine(Paths.Home, "site-login.bin");
        private static readonly byte[] Purpose = Encoding.ASCII.GetBytes("BLR SDK community site");

        private void Load()
        {
            try
            {
                object d = Backend.Json.DeserializeObject(Encoding.UTF8.GetString(
                    ProtectedData.Unprotect(File.ReadAllBytes(LoginFile), Purpose, DataProtectionScope.CurrentUser)));
                if (d.Text("site") != Address.AbsoluteUri || d.Text("token") == "")
                    return;     // a token is only for the site that made it
                token = d.Text("token");
                Member = d.Text("name");
            }
            catch (Exception ex) when (ex is IOException || ex is CryptographicException || ex is ArgumentException || ex is UnauthorizedAccessException)
            {
            }
        }

        private void Save()
        {
            byte[] data = Encoding.UTF8.GetBytes(Backend.Json.Serialize(Args.Of("site", Address.AbsoluteUri, "token", token, "name", Member)));
            File.WriteAllBytes(LoginFile, ProtectedData.Protect(data, Purpose, DataProtectionScope.CurrentUser));
        }

        private void Forget()
        {
            token = Member = null;
            File.Delete(LoginFile);
        }

        // Sign-in

        private static string Secret()
        {
            var b = new byte[32];
            using (var r = RandomNumberGenerator.Create())
                r.GetBytes(b);
            return Url64(b);
        }

        private static string Url64(byte[] b) => Convert.ToBase64String(b).TrimEnd('=').Replace('+', '-').Replace('/', '_');

        /// <summary>Opens the site in the browser and waits for the one-time code, which comes back to this PC only.</summary>
        public async Task SignIn(CancellationToken cancel)
        {
            string verifier = Secret(), state = Secret(), challenge;
            using (var sha = SHA256.Create())
                challenge = Url64(sha.ComputeHash(Encoding.ASCII.GetBytes(verifier)));
            var listener = new TcpListener(IPAddress.Loopback, 0);
            listener.Start();
            try
            {
                string back = "http://127.0.0.1:" + ((IPEndPoint)listener.LocalEndpoint).Port + "/callback";
                Browse(new Uri(Address, "/app/login?app=sdk&code_challenge_method=S256&code_challenge=" + challenge + "&state=" + state +
                    "&redirect_uri=" + Uri.EscapeDataString(back)).AbsoluteUri);
                string code = await WaitForCode(listener, state, cancel);
                object r = await Call(HttpMethod.Post, "/app/token", Args.Of("code", code, "code_verifier", verifier, "redirect_uri", back), cancel);
                if (r.Text("token") == "")
                    throw new SiteException("The site did not complete the sign-in. Try again.");
                token = r.Text("token");
                Member = r.Get("member").Text("name");
                Save();
            }
            finally
            {
                listener.Stop();
            }
        }

        private static async Task<string> WaitForCode(TcpListener listener, string state, CancellationToken cancel)
        {
            using (var limit = CancellationTokenSource.CreateLinkedTokenSource(cancel))
            using (limit.Token.Register(listener.Stop))
            {
                limit.CancelAfter(SignInTime);
                while (true)
                {
                    TcpClient client;
                    try
                    {
                        client = await listener.AcceptTcpClientAsync();
                    }
                    catch (Exception) when (limit.IsCancellationRequested)
                    {
                        cancel.ThrowIfCancellationRequested();
                        throw new SiteException("The sign-in took too long. Try again.");
                    }
                    using (client)
                    {
                        // Other programs and the browser itself can ask for other pages. Only the answer with our state counts.
                        Dictionary<string, string> q;
                        try
                        {
                            q = await ReadQuery(client);
                        }
                        catch (Exception ex) when (ex is IOException || ex is ObjectDisposedException)
                        {
                            continue;
                        }
                        string code = null, got = null;
                        bool ours = q != null && q.TryGetValue("state", out got) && got == state;
                        bool yes = ours && q.TryGetValue("code", out code) && code != "";
                        try
                        {
                            await Reply(client, ours ? "200 OK" : "404 Not Found", !ours ? "This page does not exist." : yes ? "You are signed in to the BLR SDK. You can close this page."
                                : "The BLR SDK is not signed in. You can close this page.");
                        }
                        catch (IOException)
                        {
                        }
                        if (yes)
                            return code;
                        if (ours)
                            throw new SiteException("The sign-in was refused in the browser.");
                    }
                }
            }
        }

        private static async Task<Dictionary<string, string>> ReadQuery(TcpClient client)
        {
            var data = new byte[8192];
            int n = 0;
            NetworkStream s = client.GetStream();
            // A connection without a request must not hold up the real answer.
            using (var timer = new CancellationTokenSource(5000))
            using (timer.Token.Register(client.Close))
                while (n < data.Length)
                {
                    int got = await s.ReadAsync(data, n, data.Length - n);
                    n += got;
                    if (got == 0 || Encoding.ASCII.GetString(data, 0, n).Contains("\r\n\r\n"))
                        break;
                }
            string[] first = Encoding.ASCII.GetString(data, 0, n).Split('\r')[0].Split(' ');
            if (first.Length != 3 || first[0] != "GET" || !first[1].StartsWith("/callback?"))
                return null;
            var q = new Dictionary<string, string>();
            foreach (string[] kv in first[1].Substring(10).Split('&').Select(p => p.Split(new[] { '=' }, 2)))
                q[kv[0]] = kv.Length > 1 ? Uri.UnescapeDataString(kv[1].Replace('+', ' ')) : "";
            return q;
        }

        private static async Task Reply(TcpClient client, string status, string text)
        {
            byte[] page = Encoding.UTF8.GetBytes("<!doctype html><meta charset=utf-8><title>BLR SDK</title>" +
                "<body style=\"font:16px Segoe UI,sans-serif;background:#1e1e1e;color:#ddd;padding:3em\">" + text);
            byte[] head = Encoding.ASCII.GetBytes("HTTP/1.1 " + status + "\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: " + page.Length +
                "\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nConnection: close\r\n\r\n");
            NetworkStream s = client.GetStream();
            await s.WriteAsync(head, 0, head.Length);
            await s.WriteAsync(page, 0, page.Length);
        }

        /// <summary>Ends the sign-in on this PC, and on the site if it answers.</summary>
        public async Task SignOut()
        {
            try
            {
                if (token != null)
                    await Call(HttpMethod.Post, "/app/logout", Args.Of(), CancellationToken.None);
            }
            catch (SiteException)
            {
            }
            Forget();
        }

        // Requests

        private async Task<object> Call(HttpMethod method, string path, object body, CancellationToken cancel)
        {
            using (var r = new HttpRequestMessage(method, new Uri(Address, path)))
            {
                if (token != null)
                    r.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
                if (body != null)
                    r.Content = new StringContent(Backend.Json.Serialize(body), new UTF8Encoding(false), "application/json");
                try
                {
                    return await Send(r, ShortTime, cancel);
                }
                catch (SiteException ex) when (ex.Status == 401)
                {
                    Forget();
                    throw new SiteException("Your sign-in has ended. Sign in again.", 401);
                }
            }
        }

        private async Task<object> Send(HttpRequestMessage r, TimeSpan time, CancellationToken cancel)
        {
            using (var limit = CancellationTokenSource.CreateLinkedTokenSource(cancel))
            {
                limit.CancelAfter(time);
                try
                {
                    using (HttpResponseMessage a = await http.SendAsync(r, limit.Token))
                    {
                        string text = await a.Content.ReadAsStringAsync();
                        object d = null;
                        try
                        {
                            d = Backend.Json.DeserializeObject(text);
                        }
                        catch (ArgumentException)
                        {
                        }
                        if (a.IsSuccessStatusCode && d != null)
                            return d;
                        string why = d.Text("message") != "" ? d.Text("message") : d.Text("error").Contains(" ") ? d.Text("error")
                            : "The site gave an answer that the SDK does not know (" + (int)a.StatusCode + "). Try again later.";
                        throw new SiteException(string.Join("\n- ", new[] { why }.Concat(d.Items("problems").Select(Convert.ToString).Where(p => p != why))), (int)a.StatusCode);
                    }
                }
                catch (Exception ex) when (ex is HttpRequestException || ex is IOException || (ex is OperationCanceledException && !cancel.IsCancellationRequested))
                {
                    throw new SiteException("The site does not answer. Check your connection and try again.", 0, ex);
                }
            }
        }

        // Mods

        public async Task<List<object>> Mods(CancellationToken cancel) => (await Call(HttpMethod.Get, "/app/mods", null, cancel)).Items("mods").ToList();

        public async Task<string> NewMod(string title, string summary, string body, CancellationToken cancel)
        {
            object r = await Call(HttpMethod.Post, "/app/mods", Args.Of("category", "maps", "title", title, "summary", summary, "body", body), cancel);
            return Number(r, "id");
        }

        /// <summary>The page where the author adds screenshots and sees the review.</summary>
        public string PageOf(string mod) => new Uri(Address, "/mods/" + mod + "/files").AbsoluteUri;

        private static string Number(object r, string key)
        {
            long n;
            if (!long.TryParse(r.Text(key), out n) || n <= 0)
                throw new SiteException("The site gave an answer that the SDK does not know. Try again later.");
            return n.ToString();
        }

        /// <summary>Sends one version of a mod. The site has it in the review queue when this ends without an error.</summary>
        /// <param name="package">The id in mod.json. The site refuses an id of another mod before the upload.</param>
        /// <param name="sha256">The hash from the check of the zip. The upload stops if the file is not the same any more.</param>
        public async Task Upload(string mod, string package, string version, string notes, string file, string sha256, IProgress<double> progress, CancellationToken cancel)
        {
            using (var f = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.Read))
            using (var sha = SHA256.Create())
            {
                long size = f.Length, sent = 0;
                object r = await Call(HttpMethod.Post, "/app/mods/" + mod + "/versions",
                    Args.Of("package", package, "version", version, "notes", notes, "filename", Path.GetFileName(file), "size", size), cancel);
                string id = Number(r, "id");
                try
                {
                    var to = new Uri(Address, r.Text("url"));
                    if (r.Text("url") == "" || !Safe(to))
                        throw new SiteException("The site gave no safe address for the upload.");
                    var data = new byte[Part];
                    for (int part = 1; sent < size; part++)
                    {
                        int n = (int)Math.Min(Part, size - sent);
                        for (int at = 0, got; at < n; at += got)
                            if ((got = await f.ReadAsync(data, at, n - at, cancel)) == 0)
                                throw new SiteException("The mod zip changed during the upload. Make it again.");
                        sha.TransformBlock(data, 0, n, null, 0);
                        long before = sent;
                        await SendPart(to.AbsoluteUri.TrimEnd('/') + "/" + part, data, n, x => progress.Report((double)(before + x) / size), cancel);
                        sent += n;
                    }
                    sha.TransformFinalBlock(data, 0, 0);
                    string hash = BitConverter.ToString(sha.Hash).Replace("-", "").ToLowerInvariant();
                    if (hash != sha256)
                        throw new SiteException("The mod zip changed after the check. Make it again.");
                    cancel.ThrowIfCancellationRequested();
                    await Finish(id, hash);
                }
                catch (Exception)
                {
                    // An unfinished upload counts against the limit of the author, so it goes at once. The site deletes it after a day in any case.
                    try
                    {
                        await Call(HttpMethod.Post, "/app/versions/" + id + "/cancel", Args.Of(), CancellationToken.None);
                    }
                    catch (SiteException)
                    {
                    }
                    throw;
                }
            }
        }

        private async Task Finish(string id, string hash)
        {
            try
            {
                await Call(HttpMethod.Post, "/app/versions/" + id + "/finish", Args.Of("sha256", hash), CancellationToken.None);
            }
            catch (SiteException ex) when (ex.Status == 0)
            {
                throw new SiteException("The site did not confirm the upload. Look at the page of your mod before you try again.", 0, ex);
            }
        }

        private async Task SendPart(string url, byte[] data, int count, Action<long> sent, CancellationToken cancel)
        {
            TimeSpan pause = Pause;
            for (int n = 1; ; n++)
            {
                try
                {
                    // The address is the key for this upload, so the token stays out of this request.
                    using (var r = new HttpRequestMessage(HttpMethod.Put, url) { Content = new Slice(data, count, sent) })
                        await Send(r, PartTime, cancel);
                    return;
                }
                catch (SiteException ex) when (n < Tries && (ex.Status == 0 || ex.Status == 408 || ex.Status == 429 || ex.Status >= 500))
                {
                    sent(0);
                    await Task.Delay(pause, cancel);
                    pause += pause;
                }
            }
        }

        /// <summary>One part of the file, which reports how much of it is on the way.</summary>
        private sealed class Slice : HttpContent
        {
            private readonly byte[] data;
            private readonly int count;
            private readonly Action<long> sent;

            public Slice(byte[] data, int count, Action<long> sent)
            {
                this.data = data;
                this.count = count;
                this.sent = sent;
                Headers.ContentType = new MediaTypeHeaderValue("application/octet-stream");
            }

            protected override async Task SerializeToStreamAsync(Stream stream, TransportContext context)
            {
                for (int at = 0; at < count;)
                {
                    int n = Math.Min(128 * 1024, count - at);
                    await stream.WriteAsync(data, at, n).ConfigureAwait(false);
                    sent(at += n);
                }
            }

            protected override bool TryComputeLength(out long length)
            {
                length = count;
                return true;
            }
        }
    }
}
