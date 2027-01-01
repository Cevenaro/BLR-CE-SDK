using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace BlrSdk
{
    /// <summary>Sends one checked mod zip to the community site. Only this window publishes, after a click of a person.</summary>
    public partial class PublishWindow : Window
    {
        private sealed class Choice
        {
            public string Id;           // null for a new mod
            public string Text;
            public string Note = "";    // the text of the moderator for the newest version
            public override string ToString() => Text;
        }

        private readonly SdkWindow window;
        private readonly object zip;
        private readonly Site site = new Site();
        private CancellationTokenSource work;
        private bool closing;

        /// <param name="zip">The answer of the command mod_zip.</param>
        public PublishWindow(SdkWindow window, object zip)
        {
            this.window = window;
            this.zip = zip;
            InitializeComponent();
            object mod = zip.Get("mod");
            ZipTitle.Text = mod.Text("name") + " " + mod.Text("version");
            ZipText.Text = System.IO.Path.GetFileName(zip.Text("file")) + ", " + (Convert.ToInt64(zip.Get("size")) / 1048576.0).ToString("0.0") + " MB, for " + site.Address.Host;
            Loaded += async (s, e) => { if (site.Member != null) await ShowForm(); };
            Closing += (s, e) =>
            {
                // A running upload first tells the site to delete the unfinished file. Then the window closes.
                if (work == null)
                    return;
                closing = e.Cancel = true;
                work.Cancel();
            };
            Closed += (s, e) => site.Dispose();
        }

        private void Say(string text)
        {
            Message.Text = text;
            Message.Visibility = text == "" ? Visibility.Collapsed : Visibility.Visible;
        }

        /// <summary>Runs one step. The close button stops it. Returns false after an error or a stop.</summary>
        private async Task<bool> Do(string text, Func<CancellationToken, Task> step)
        {
            if (work != null)
                return false;
            work = new CancellationTokenSource();
            SignInButton.IsEnabled = SignOutButton.IsEnabled = Fields.IsEnabled = PublishButton.IsEnabled = false;
            CloseButton.Content = "Cancel";
            Say(text);
            try
            {
                await step(work.Token);
                Say("");
                return true;
            }
            catch (OperationCanceledException)
            {
                Say("Stopped.");
            }
            catch (Exception ex) when (ex is SiteException || ex is System.IO.IOException || ex is UnauthorizedAccessException)
            {
                Say(ex.Message);
                window?.Log("Publish: " + ex.Message);
            }
            finally
            {
                work.Dispose();
                work = null;
                Progress.Visibility = Visibility.Collapsed;
                SignInButton.IsEnabled = SignOutButton.IsEnabled = Fields.IsEnabled = true;
                ShowParts();
                OnText(null, null);
                if (closing)
                    Close();
            }
            return false;
        }

        private void ShowParts()
        {
            bool signedIn = site.Member != null;
            SignInPart.Visibility = signedIn ? Visibility.Collapsed : Visibility.Visible;
            FormPart.Visibility = PublishButton.Visibility = signedIn ? Visibility.Visible : Visibility.Collapsed;
            MemberText.Text = "Signed in as " + site.Member;
        }

        private async void OnSignIn(object sender, RoutedEventArgs e)
        {
            if (!await Do("Your browser shows the site. Allow the BLR SDK there.", site.SignIn))
                return;
            Activate();
            await ShowForm();
        }

        private async void OnSignOut(object sender, RoutedEventArgs e)
        {
            await Do("Signing out", c => site.SignOut());
        }

        private async Task ShowForm()
        {
            var mods = new List<object>();
            ModList.ItemsSource = null;
            if (!await Do("Reading your mods", async c => mods = await site.Mods(c)))
                return;
            object own = zip.Get("mod");
            var list = new List<Choice> { new Choice { Text = "A new mod: " + own.Text("name") } };
            list.AddRange(mods.Select(m => new Choice { Id = m.Text("id"), Text = "A new version of " + m.Text("title") + State(m), Note = m.Text("note") }));
            ModList.ItemsSource = list;
            int same = mods.FindIndex(m => m.Text("package") == own.Text("id"));
            if (same < 0)       // a mod without a file, or whose first file was rejected, has no id yet
                same = mods.FindLastIndex(m => m.Text("package") == "" && m.Text("title") == own.Text("name"));
            ModList.SelectedIndex = same + 1;       // the new mod if there is none with this id
        }

        private static string State(object mod)
        {
            if (mod.Text("version") == "")
                return " (no file yet)";
            string s = mod.Text("status");
            return " (" + mod.Text("version") + ", " + (s == "pending" ? "waits for a moderator" : s == "approved" ? "approved" : s == "rejected" ? "rejected" : "not finished") + ")";
        }

        private void OnMod(object sender, SelectionChangedEventArgs e)
        {
            bool isNew = (ModList.SelectedItem as Choice)?.Id == null;
            string note = (ModList.SelectedItem as Choice)?.Note ?? "";
            Review.Text = "The moderator wrote: " + note;
            Review.Visibility = note == "" ? Visibility.Collapsed : Visibility.Visible;
            NewPart.Visibility = isNew ? Visibility.Visible : Visibility.Collapsed;
            NotesTitle.Text = isNew ? "Notes for this version (optional)" : "What changed (optional)";
            OnText(null, null);
        }

        private void OnText(object sender, TextChangedEventArgs e)
        {
            var mod = ModList.SelectedItem as Choice;
            string why = mod == null ? "Sign in again." : mod.Id != null ? null : Summary.Text.Trim().Length < 10 ? "Write a short description first."
                : Body.Text.Trim().Length < 20 ? "Write a description first." : null;
            PublishButton.IsEnabled = why == null && work == null;
            PublishButton.ToolTip = why ?? "Sends the zip to " + site.Address.Host + " for review.";
        }

        private async void OnPublish(object sender, RoutedEventArgs e)
        {
            var mod = (Choice)ModList.SelectedItem;
            object own = zip.Get("mod");
            string id = mod.Id;
            bool sent = await Do("Sending the mod", async c =>
            {
                if (id == null)
                {
                    id = await site.NewMod(own.Text("name"), Summary.Text, Body.Text, c);
                    // After a failed upload, the next try belongs to the mod that now exists.
                    var made = new Choice { Id = id, Text = "A new version of " + own.Text("name") + " (no file yet)" };
                    ModList.ItemsSource = ((List<Choice>)ModList.ItemsSource).Concat(new[] { made }).ToList();
                    ModList.SelectedItem = made;
                }
                Progress.Value = 0;
                Progress.Visibility = Visibility.Visible;
                await site.Upload(id, own.Text("id"), own.Text("version"), Notes.Text, zip.Text("file"), zip.Text("sha256"),
                    new Progress<double>(x => { Progress.Value = x; if (work != null && !work.IsCancellationRequested) Say("Sending the mod: " + (int)(x * 100) + "%"); }), c);
            });
            if (!sent)
                return;
            Fields.Visibility = PublishButton.Visibility = SignOutButton.Visibility = Visibility.Collapsed;
            CloseButton.Content = "Close";
            Say("The mod is on the site and waits for a moderator.");
            window?.Log("Published " + own.Text("name") + " " + own.Text("version") + ". It waits for a moderator: " + site.PageOf(id));
            Site.Browse(site.PageOf(id));
        }

        private void OnClose(object sender, RoutedEventArgs e)
        {
            if (work != null)
                work.Cancel();
            else
                Close();
        }
    }
}
