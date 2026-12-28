using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using Forms = System.Windows.Forms;

namespace BlrSdk
{
    public partial class SettingsPage : UserControl, IPage
    {
        private readonly SdkWindow window;

        public SettingsPage(SdkWindow window)
        {
            this.window = window;
            SdkWindow.UseTheme(this);
            InitializeComponent();
        }

        public async void Shown()
        {
            Fill(await window.Ask("status"));
            await CountFiles();
        }

        private async Task CountFiles()
        {
            foreach (string t in Paths.Targets)
            {
                object list = Paths.HasGame(t) ? await window.Ask("installed", Args.Of("target", t)) : null;
                int n = list.Items().Count();
                (t == "1.40" ? Installed140 : Installed302).Text = "Blacklight " + t + ": " + (n == 1 ? "1 file" : n + " files");
                (t == "1.40" ? Show140 : Show302).IsEnabled = (t == "1.40" ? Remove140 : Remove302).IsEnabled = n > 0;
            }
        }

        private async void OnShowFiles(object sender, RoutedEventArgs e)
        {
            object list = await window.Ask("installed", Args.Of("target", (string)((Button)sender).Tag));
            foreach (object f in list.Items())
                window.Log("   " + f);
        }

        private async void OnRemove(object sender, RoutedEventArgs e)
        {
            string target = (string)((Button)sender).Tag;
            if (MessageBox.Show("Remove all files of the SDK from Blacklight " + target + "?", "BLR SDK", MessageBoxButton.OKCancel) != MessageBoxResult.OK)
                return;
            object r = await window.Ask("uninstall", Args.Of("target", target));
            if (r != null)
                window.Log("Removed " + r.Text("removed") + " files from Blacklight " + target + ".");
            foreach (object f in r.Items("kept"))
                window.Log("   Not removed, because the file changed: " + f);
            await CountFiles();
        }

        private void Fill(object status)
        {
            if (status == null)
                return;
            EditorBox.Text = status.Text("editor");
            bool editor = File.Exists(Path.Combine(EditorBox.Text, @"Binaries\Win64\FoxGame-x64-Release.exe"));
            EditorState.Text = editor ? "Ready" : "This folder has no community editor.";
            StartEditor.IsEnabled = editor;
            Fill(status.Get("targets").Get("1.40"), Game140Box, Game140State);
            Fill(status.Get("targets").Get("3.02"), Game302Box, Game302State);
        }

        private static void Fill(object game, TextBox box, TextBlock state)
        {
            box.Text = game.Text("folder");
            state.Text = game.Text("problem") == "" ? "Ready" : game.Text("problem");
        }

        private async void Store(string key, string folder)
        {
            Fill(await window.Ask("set_folders", Args.Of(key, folder)));
        }

        private void OnBrowse(object sender, RoutedEventArgs e)
        {
            using (var d = new Forms.FolderBrowserDialog { Description = "Select the folder", ShowNewFolderButton = false })
            {
                if (d.ShowDialog() == Forms.DialogResult.OK)
                    Store((string)((Button)sender).Tag, d.SelectedPath);
            }
        }

        private void OnLeave(object sender, KeyboardFocusChangedEventArgs e)
        {
            var box = (TextBox)sender;
            string key = box == EditorBox ? "editor" : box == Game140Box ? "game140" : "game302";
            if (box.Text.Trim() != Paths.Setting(key))
                Store(key, box.Text.Trim());
        }

        private async void OnFind(object sender, RoutedEventArgs e)
        {
            Fill(await window.Ask("find_folders"));
        }

        private void OnHome(object sender, RoutedEventArgs e)
        {
            Process.Start("explorer.exe", "\"" + Paths.Home + "\"");
        }

        private void OnStartEditor(object sender, RoutedEventArgs e)
        {
            string folder = Path.Combine(EditorBox.Text, @"Binaries\Win64");
            Process.Start(new ProcessStartInfo(Path.Combine(folder, "FoxGame-x64-Release.exe"), "editor") { WorkingDirectory = folder, UseShellExecute = false });
            window.Log("The editor is starting. The first start takes some minutes.");
        }
    }
}
