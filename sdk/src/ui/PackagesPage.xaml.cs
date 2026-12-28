using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Threading;

namespace BlrSdk
{
    public partial class PackagesPage : UserControl, IPage
    {
        private const int Limit = 5000;
        private const string Automatic = "Automatic";
        private readonly SdkWindow window;
        private readonly DispatcherTimer typing;
        private List<PackageRow> packages = new List<PackageRow>();
        private List<ObjectRow> rows = new List<ObjectRow>();
        private bool filling, more;
        private int search;

        /// <summary>One package file. Without a file: all packages.</summary>
        public sealed class PackageRow
        {
            public string File, Problem;
            public override string ToString() => File == null ? "All packages" : Path.GetFileName(File) + (Problem == "" ? "" : "  (damaged)");
        }

        /// <summary>One line of the class filter. Without a class: every asset, or every object.</summary>
        public sealed class ClassRow
        {
            public string Class, Text;
            public bool Assets;
            public override string ToString() => Text;
        }

        public PackagesPage(SdkWindow window)
        {
            this.window = window;
            SdkWindow.UseTheme(this);
            InitializeComponent();
            Details.Attach(window);
            Table.Changed += Count;
            Table.Opened += async o => await Details.Show(Source, o.File, o.Index);
            FormatBox.ItemsSource = new[] { Automatic, "png", "tga", "dds", "obj", "psk", "ogg", "t3d", "bin" };
            FormatBox.SelectedIndex = 0;
            typing = new DispatcherTimer(DispatcherPriority.Background, Dispatcher) { Interval = TimeSpan.FromMilliseconds(350) };
            typing.Tick += async (s, e) => { typing.Stop(); await ShowObjects(); };
        }

        public string Source => (string)SourceBox.SelectedItem == "Editor" ? "editor" : (string)SourceBox.SelectedItem;

        private string File => (PackageList.SelectedItem as PackageRow)?.File;

        public void Shown()
        {
            if (SourceBox.ItemsSource == null)
            {
                SourceBox.ItemsSource = Paths.Targets.Where(Paths.HasGame).Concat(new[] { "Editor" }).ToList();
                SourceBox.SelectedIndex = 0;
            }
        }

        private async void OnSource(object sender, SelectionChangedEventArgs e)
        {
            Table.Clear();
            await Load();
        }

        private async void OnIndex(object sender, RoutedEventArgs e)
        {
            object r = await window.Ask("index", Args.Of("source", Source));
            if (r != null)
                window.Log(string.Format("{0} packages, {1} objects. {2} packages were new or changed.", r.Text("packages"), r.Text("objects"), r.Text("read")));
            await Load();
        }

        private async Task Load()
        {
            string source = Source;
            ImportButton.IsEnabled = PortButton.IsEnabled = source != "editor";
            Details.Clear();
            window.Log("Reading the packages of " + SourceBox.SelectedItem);
            object list = await window.Ask("packages", Args.Of("source", source));
            object classes = await window.Ask("classes", Args.Of("source", source));
            if (list == null || classes == null || source != Source)
                return;
            packages = list.Items().Select(p => new PackageRow { File = p.Text("file"), Problem = p.Text("problem") })
                .OrderBy(p => Path.GetFileName(p.File), StringComparer.OrdinalIgnoreCase).ToList();
            filling = true;
            var lines = new List<ClassRow> { new ClassRow { Text = "All assets", Assets = true } };
            lines.AddRange(classes.Items().Where(c => c.Number("assets") > 0).Select(c => c.Text("class")).OrderBy(c => c, StringComparer.OrdinalIgnoreCase)
                .Select(c => new ClassRow { Text = c, Class = c, Assets = true }));
            lines.Add(new ClassRow { Text = "Every object, also inner parts" });
            ClassBox.ItemsSource = lines;
            ClassBox.SelectedIndex = 0;
            FillPackages();
            PackageList.SelectedIndex = 0;
            filling = false;
            window.Log(packages.Count + " packages");
            foreach (PackageRow p in packages.Where(p => p.Problem != ""))
                window.Log(p.File + ": " + p.Problem);
            await ShowObjects();
        }

        private void FillPackages()
        {
            string f = PackageFilter.Text.Trim();
            PackageList.ItemsSource = new[] { new PackageRow() }.Concat(packages.Where(p => p.File.IndexOf(f, StringComparison.OrdinalIgnoreCase) >= 0)).ToList();
        }

        private void OnPackageFilter(object sender, TextChangedEventArgs e)
        {
            FillPackages();
        }

        private async void OnPackage(object sender, SelectionChangedEventArgs e)
        {
            SearchBox.Tag = File == null ? "Search all packages" : "Search " + Path.GetFileName(File);
            bool damaged = !string.IsNullOrEmpty((PackageList.SelectedItem as PackageRow)?.Problem);
            RepairButton.Visibility = damaged && Source == "editor" ? Visibility.Visible : Visibility.Collapsed;
            if (!filling && PackageList.SelectedItem != null)
                await ShowObjects();
        }

        private async void OnFilter(object sender, SelectionChangedEventArgs e)
        {
            if (!filling)
                await ShowObjects();
        }

        private void OnSearch(object sender, TextChangedEventArgs e)
        {
            typing.Stop();
            typing.Start();
        }

        private async void OnSearchKey(object sender, KeyEventArgs e)
        {
            if (e.Key != Key.Enter)
                return;
            typing.Stop();
            await ShowObjects();
        }

        private async Task ShowObjects()
        {
            var c = ClassBox.SelectedItem as ClassRow;
            if (c == null)
                return;
            int now = ++search;
            string file = File, text = SearchBox.Text.Trim();
            more = false;
            if (file != null)
            {
                object d = await window.Ask("open", Args.Of("source", Source, "file", file));
                if (d == null || now != search)
                    return;
                string[] words = text.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
                rows = d.Items("objects").Select(x => ObjectRow.From(x, file)).Where(r => (r.Asset || !c.Assets) && (c.Class == null || r.Class == c.Class)
                    && words.All(w => r.Path.IndexOf(w, StringComparison.OrdinalIgnoreCase) >= 0)).ToList();
            }
            else
            {
                object r = await window.Ask("search", Args.Of("source", Source, "text", text, "classes",
                    c.Class == null ? new string[0] : new[] { c.Class }, "limit", Limit, "assets", c.Assets));
                if (r == null || now != search)
                    return;
                rows = r.Items("rows").Select(x => ObjectRow.From(x, null)).ToList();
                more = r.Flag("more");
            }
            Table.Fill(rows);
        }

        private void Count()
        {
            CountText.Text = Table.Summary + (more ? ". More exist: write words of the path." : "");
            ClearButton.IsEnabled = Table.HasChecks;
        }

        private void OnClear(object sender, RoutedEventArgs e)
        {
            Table.Clear();
        }

        private List<ObjectRow> Picked()
        {
            var s = Table.Picked();
            if (s.Count == 0)
                window.Log("Check one or more objects first.");
            return s;
        }

        private async void OnExport(object sender, RoutedEventArgs e)
        {
            var picked = Picked();
            if (picked.Count == 0)
                return;
            string folder = null, format = (string)FormatBox.SelectedItem;
            foreach (var g in picked.GroupBy(o => o.File))
            {
                object r = await window.Ask("export", Args.Of("source", Source, "file", g.Key, "paths", g.Select(o => o.Index).ToArray(),
                    "format", format == Automatic ? "" : format));
                if (r == null)
                    continue;
                folder = r.Text("folder");
                foreach (object f in r.Items("failed"))
                    window.Log("Not exported: " + f);
                window.Log(r.Items("files").Count() + " files in " + folder);
            }
            if (folder != null)
                Process.Start("explorer.exe", "\"" + folder + "\"");
        }

        private async void OnImport(object sender, RoutedEventArgs e)
        {
            var picked = Picked();
            if (picked.Count == 0)
                return;
            object r = await window.Run("Importing " + picked.Count + (picked.Count == 1 ? " object" : " objects") + " into the editor", "import_objects",
                Args.Of("source", Source, "objects", ObjectRow.Request(picked)));
            if (r == null)
                return;
            foreach (object x in r.Items("report"))
                window.Log("   " + x);
            foreach (object x in r.Items("failed"))
                window.Log("Not imported: " + x);
            string[] already = r.Items("already").Select(x => x.ToString()).ToArray(), added = r.Items("objects").Select(x => x.ToString()).ToArray();
            string[] files = r.Items("packages").Select(x => x.ToString()).ToArray();
            if (already.Length > 0)
                window.Log("The editor already has " + already.Length + ": " + string.Join(", ", already.Take(8)) + (already.Length > 8 ? ", ..." : ""));
            if (files.Length > 0)
                window.Log("Imported " + added.Length + " into " + string.Join(", ", files) + ", in the folder Content\\Imported.");
            Table.Clear();
            string[] show = files.Concat(files.Length == 0 ? already.Select(a => a.Split('.')[0]) : new string[0]).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
            if (ContentLink.IsInEditor && show.Length > 0)
                ContentLink.Show(show, r.Items("files").Select(x => x.ToString()).ToArray(), r.Items("names").Select(x => x.ToString()).ToArray(), window.Log);
        }

        private async void OnRepair(object sender, RoutedEventArgs e)
        {
            object r = await window.Ask("repair_package", Args.Of("file", File));
            if (r == null)
                return;
            window.Log("Repaired " + r.Text("objects") + " objects. The old file is " + r.Text("backup"));
            await Load();
        }

        private void OnPort(object sender, RoutedEventArgs e)
        {
            var picked = Picked();
            if (picked.Count == 0)
                return;
            window.Show("Porter");
            window.Porter.Take(Source, picked);
        }
    }
}
