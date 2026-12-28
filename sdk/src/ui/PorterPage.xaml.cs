using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Threading;

namespace BlrSdk
{
    public partial class PorterPage : UserControl, IPage
    {
        private static readonly string[] Classes = { "Material", "MaterialInstanceConstant", "Texture2D", "StaticMesh", "SkeletalMesh", "ParticleSystem", "AnimSet" };
        private const string Rest = "Other";
        private const int Limit = 5000;
        private readonly DispatcherTimer typing;
        private readonly SdkWindow window;
        private List<ObjectRow> rows = new List<ObjectRow>();
        private bool filling, named, more;
        private int search;
        private object last;

        public PorterPage(SdkWindow window)
        {
            this.window = window;
            SdkWindow.UseTheme(this);
            InitializeComponent();
            Table.Changed += Count;
            Table.Hint = Start;
            typing = new DispatcherTimer(DispatcherPriority.Background, Dispatcher) { Interval = TimeSpan.FromMilliseconds(350) };
            typing.Tick += async (s, e) => { typing.Stop(); await SearchAll(); };
            foreach (string c in Classes.Concat(new[] { Rest }))
            {
                var box = new CheckBox { Content = c, IsChecked = true };
                box.Click += (s, e) => Filter();
                ClassPanel.Children.Add(box);
            }
        }

        private const string Start = "Choose a package, or search all packages.";

        private string Source => (string)SourceBox.SelectedItem;

        private string File => (PackageBox.SelectedItem as PackagesPage.PackageRow)?.File;

        public void Shown()
        {
            if (SourceBox.ItemsSource != null)
                return;
            SourceBox.ItemsSource = Paths.Targets.Where(Paths.HasGame).ToList();
            TargetBox.ItemsSource = Paths.Targets.Where(Paths.HasGame).ToList();
            SourceBox.SelectedItem = "3.02";
            TargetBox.SelectedItem = "1.40";
        }

        private async void OnSource(object sender, SelectionChangedEventArgs e)
        {
            Table.Clear();
            rows.Clear();
            Filter();
            if (!filling)
                await LoadPackages();
        }

        private async Task LoadPackages()
        {
            if (Source == null)
                return;
            TargetBox.SelectedItem = Paths.Targets.First(t => t != Source);
            object list = await window.Ask("packages", Args.Of("source", Source));
            if (list == null)
                return;
            filling = true;
            PackageBox.ItemsSource = new[] { new PackagesPage.PackageRow() }.Concat(list.Items()
                .Select(p => new PackagesPage.PackageRow { File = p.Text("file"), Problem = p.Text("problem") })
                .OrderBy(p => p.ToString(), StringComparer.OrdinalIgnoreCase)).ToList();
            PackageBox.SelectedIndex = 0;
            filling = false;
        }

        private async void OnPackage(object sender, SelectionChangedEventArgs e)
        {
            var p = PackageBox.SelectedItem as PackagesPage.PackageRow;
            if (p == null || filling)
                return;
            FilterBox.Tag = p.File == null ? "Search all packages" : "Search " + System.IO.Path.GetFileName(p.File);
            int now = ++search;
            rows.Clear();
            more = false;
            if (p.File == null)
            {
                Filter();
                return;
            }
            object d = await window.Ask("open", Args.Of("source", Source, "file", p.File));
            if (d == null || now != search)
                return;
            rows = d.Items("objects").Select(x => ObjectRow.From(x, p.File)).Where(r => r.Asset).ToList();
            Filter();
        }

        private void OnFilter(object sender, TextChangedEventArgs e)
        {
            if (!filling)
                Filter();
        }

        private async Task SearchAll()
        {
            string text = FilterBox.Text.Trim();
            int now = ++search;
            more = false;
            if (text == "")
            {
                rows.Clear();
                Fill(rows);
                return;
            }
            var on = Checked();
            object r = await window.Ask("search", Args.Of("source", Source, "text", text, "classes",
                on.Contains(Rest) ? new string[0] : on.ToArray(), "limit", Limit, "assets", true));
            if (r == null || now != search)
                return;
            rows = r.Items("rows").Select(x => ObjectRow.From(x, null)).ToList();
            more = r.Flag("more");
            Fill(rows.Where(x => on.Contains(Classes.Contains(x.Class) ? x.Class : Rest)));
        }

        private void Fill(IEnumerable<ObjectRow> list)
        {
            Table.Hint = File == null && FilterBox.Text.Trim() == "" ? Start : "No objects match.";
            Table.Fill(list);
        }

        private HashSet<string> Checked()
        {
            return new HashSet<string>(ClassPanel.Children.Cast<CheckBox>().Where(b => b.IsChecked == true).Select(b => (string)b.Content));
        }

        private void Filter()
        {
            if (File == null)
            {
                typing.Stop();
                typing.Start();
                return;
            }
            var on = Checked();
            string[] words = FilterBox.Text.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
            Fill(rows.Where(r => on.Contains(Classes.Contains(r.Class) ? r.Class : Rest)
                && words.All(w => r.Path.IndexOf(w, StringComparison.OrdinalIgnoreCase) >= 0)));
        }

        private void Count()
        {
            CountText.Text = Table.Summary + (more ? ". More exist: write words of the path." : "");
            var picked = Table.Picked();
            if (!named && picked.Count > 0)
                SetName(picked[0].Path.Split('.')[0], "V" + Source.Replace(".", ""));
        }

        private void SetName(string package, string end)
        {
            filling = true;
            NameBox.Text = Regex.Replace(package, "[^A-Za-z0-9_]", "_") + "_" + end;
            filling = false;
        }

        private void OnName(object sender, TextChangedEventArgs e)
        {
            if (!filling)
                named = NameBox.Text.Trim() != "";
        }

        /// <summary>Shows objects that the package browser sent, with a check on each.</summary>
        public async void Take(string source, List<ObjectRow> picked)
        {
            filling = true;
            Shown();
            SourceBox.SelectedItem = source;
            filling = false;
            await LoadPackages();
            rows = picked;
            search++;
            typing.Stop();
            filling = true;
            FilterBox.Text = "";
            filling = false;
            foreach (CheckBox b in ClassPanel.Children)
                b.IsChecked = true;
            Fill(rows);
            Table.SetChecked(rows, true);
        }

        private Dictionary<string, object> Request()
        {
            var picked = Table.Picked();
            if (picked.Count == 0)
            {
                window.Log("Check one or more assets first.");
                return null;
            }
            return Args.Of("source", Source, "target", (string)TargetBox.SelectedItem, "name", NameBox.Text.Trim(),
                "shaders", ShaderBox.IsChecked == true, "objects", ObjectRow.Request(picked));
        }

        private async void OnAnalyse(object sender, RoutedEventArgs e)
        {
            var q = Request();
            if (q != null)
                Show(await window.Run("Reading the assets", "port_analyse", q));
        }

        private async void OnPort(object sender, RoutedEventArgs e)
        {
            var q = Request();
            if (q != null)
                Show(await window.Run("Porting", "port", q));
        }

        private void Show(object r)
        {
            if (r == null)
                return;
            var t = new StringBuilder();
            bool written = r.Text("folder") != "";
            if (written)
            {
                last = r;
                t.AppendLine("Package " + r.Text("name") + " for " + r.Text("target") + ":").AppendLine("   " + r.Text("folder")).AppendLine();
                t.AppendLine("Problems: " + r.Items("problems").Count());
                foreach (object x in r.Items("problems"))
                    t.AppendLine("   " + x);
                t.AppendLine();
            }
            InstallButton.IsEnabled = FolderButton.IsEnabled = last != null;
            t.AppendLine("Objects of the new package:");
            foreach (string c in r.Get("classes").Names())
                t.AppendLine(string.Format("   {0,-44} {1}", c, r.Get("classes").Text(c)));
            var shaders = new Dictionary<string, string> {
                { "target", "the game has the shaders" }, { "source", "converted shaders" }, { "SM3 only", "converted shaders, only for DirectX 9" },
                { "SM5 only", "converted shaders, only for DirectX 11" }, { "missing", "NO SHADERS: the material is grey in the game" } };
            t.AppendLine().AppendLine("Materials: " + r.Items("materials").Count());
            foreach (object m in r.Items("materials"))
                t.AppendLine("   " + m.Text("path") + ": " + shaders[m.Text("shaders")]);
            foreach (var part in new[] { new[] { "failed", "Not copied" }, new[] { "report", "Report" }, new[] { "uses", "Assets that the game already has" } })
            {
                if (!r.Items(part[0]).Any())
                    continue;
                t.AppendLine().AppendLine(part[1] + ":");
                foreach (object x in r.Items(part[0]))
                    t.AppendLine("   " + x);
            }
            Report.Text = t.ToString();
            window.Log(written ? "The package is ready in " + r.Text("folder") : "The report shows what a port copies.");
        }

        private async void OnInstall(object sender, RoutedEventArgs e)
        {
            object r = await window.Ask("port_install", Args.Of("name", last.Text("name"), "target", last.Text("target")));
            if (r != null)
                window.Log(r.Text("installed") + " files are now in the folder of Blacklight " + last.Text("target") + ".");
        }

        private void OnFolder(object sender, RoutedEventArgs e)
        {
            Process.Start("explorer.exe", "\"" + last.Text("folder") + "\"");
        }

        /// <summary>Exports assets of the editor, which the user selected in the Content Browser.</summary>
        public async void ExportAssets(string[] assets, string target)
        {
            Shown();
            if (!named && assets.Length > 0)
                SetName(Regex.Match(assets[0], "[^' ]+?(?=\\.)").Value, "SDK");
            object r = await window.Run("Exporting " + assets.Length + (assets.Length == 1 ? " asset" : " assets") + " to " + target, "export_assets",
                Args.Of("assets", assets, "target", target, "name", NameBox.Text.Trim()));
            Show(r?.Get("targets").Get(target));
        }
    }
}
