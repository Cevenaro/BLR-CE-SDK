using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;

namespace BlrSdk
{
    /// <summary>Makes a package with materials and textures from picture files.</summary>
    public partial class MaterialsPage : UserControl
    {
        private const string Pictures = "Pictures|*.png;*.tga;*.jpg;*.jpeg;*.bmp;*.dds;*.tif;*.tiff";
        private static readonly string[] Uses = { "colour", "normal", "specular", "glow" };
        private static readonly string[] LookNames = { "Solid", "Cut-out", "Glass", "Light" };
        private static readonly string[] Blends = { "opaque", "masked", "translucent", "additive" };

        private readonly SdkWindow window;
        private readonly ObservableCollection<Row> rows = new ObservableCollection<Row>();
        private bool filling, named;

        public sealed class Row
        {
            internal readonly Dictionary<string, string> Files = new Dictionary<string, string>();
            public string Name { get; set; }
            public string Look { get; set; }
            public bool BothSides { get; set; }
            public string[] Looks => LookNames;
            public string Colour => FileName("colour");
            public string Normal => FileName("normal");
            public string Specular => FileName("specular");
            public string Glow => FileName("glow");

            private string FileName(string use) => Files.TryGetValue(use, out string f) ? Path.GetFileName(f) : "";
        }

        public MaterialsPage(SdkWindow window)
        {
            this.window = window;
            SdkWindow.UseTheme(this);
            InitializeComponent();
            List.ItemsSource = rows;
        }

        private async void Add(string[] files)
        {
            object found = await window.Ask("pictures", Args.Of("files", files));
            if (found == null)
                return;
            foreach (object m in found.Items())
            {
                var row = new Row { Name = m.Text("name"), Look = LookNames[Array.IndexOf(Blends, m.Text("blend"))] };
                // A cut-out is thin, so a player sees its back.
                row.BothSides = m.Text("blend") == "masked";
                foreach (string use in Uses.Where(u => m.Text(u) != ""))
                    row.Files[use] = m.Text(use);
                Row old = rows.FirstOrDefault(r => r.Name.Equals(row.Name, StringComparison.OrdinalIgnoreCase));
                if (old != null)
                    rows[rows.IndexOf(old)] = row;
                else
                    rows.Add(row);
            }
            if (!found.Items().Any())
                window.Log("There is no picture in " + string.Join(", ", files) + ".");
            else if (!named)
                SetName(Directory.Exists(files[0]) ? files[0] : Path.GetDirectoryName(files[0]));
            Count();
        }

        private void SetName(string folder)
        {
            string name = Regex.Replace(Path.GetFileName(folder.TrimEnd('\\')), "[^A-Za-z0-9_]+", "_").Trim('_');
            filling = true;
            PackageBox.Text = name.Length > 0 && char.IsLetter(name[0]) ? name : "My_" + name;
            filling = false;
        }

        private void Count()
        {
            EmptyText.Visibility = rows.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
            CreateButton.IsEnabled = rows.Count > 0;
            CountText.Text = rows.Count == 0 ? "" : rows.Count + (rows.Count == 1 ? " material, " : " materials, ")
                + rows.Sum(r => r.Files.Count) + " pictures";
        }

        private void OnName(object sender, TextChangedEventArgs e)
        {
            if (!filling)
                named = PackageBox.Text.Trim() != "";
        }

        private void OnAdd(object sender, RoutedEventArgs e)
        {
            var d = new Microsoft.Win32.OpenFileDialog { Multiselect = true, Filter = Pictures, Title = "Choose the pictures" };
            if (d.ShowDialog(window) == true)
                Add(d.FileNames);
        }

        private void OnAddFolder(object sender, RoutedEventArgs e)
        {
            using (var d = new System.Windows.Forms.FolderBrowserDialog { Description = "Choose the folder with the pictures", ShowNewFolderButton = false })
                if (d.ShowDialog() == System.Windows.Forms.DialogResult.OK)
                    Add(new[] { d.SelectedPath });
        }

        private void OnDragOver(object sender, DragEventArgs e)
        {
            e.Effects = e.Data.GetDataPresent(DataFormats.FileDrop) ? DragDropEffects.Copy : DragDropEffects.None;
            e.Handled = true;
        }

        private void OnDrop(object sender, DragEventArgs e)
        {
            if (e.Data.GetData(DataFormats.FileDrop) is string[] files)
                Add(files);
        }

        private void OnSelect(object sender, SelectionChangedEventArgs e)
        {
            RemoveButton.IsEnabled = List.SelectedItems.Count > 0;
        }

        private void OnKey(object sender, KeyEventArgs e)
        {
            if (e.Key == Key.Delete && !(e.OriginalSource is TextBox))
                OnRemove(sender, e);
        }

        private void OnRemove(object sender, RoutedEventArgs e)
        {
            foreach (Row r in List.SelectedItems.Cast<Row>().ToList())
                rows.Remove(r);
            Count();
        }

        private async void OnCreate(object sender, RoutedEventArgs e)
        {
            if (!double.TryParse(TilingBox.Text.Replace(',', '.'), NumberStyles.Float, CultureInfo.InvariantCulture, out double tiling) || tiling <= 0)
            {
                window.Log("Write a number above 0 for Repeat.");
                return;
            }
            var uses = new[] { MapsBox, CharactersBox, EffectsBox, DecalsBox }.Zip(new[] { "maps", "characters", "effects", "decals" },
                (box, use) => box.IsChecked == true ? use : null).Where(u => u != null).ToArray();
            var materials = rows.Select(r =>
            {
                var m = Args.Of("name", r.Name, "blend", Blends[Array.IndexOf(LookNames, r.Look)], "two_sided", r.BothSides);
                foreach (var f in r.Files)
                    m[f.Key] = f.Value;
                return m;
            }).ToArray();
            object done = await window.Run("Making the package " + PackageBox.Text.Trim(), "new_materials",
                Args.Of("package", PackageBox.Text.Trim(), "materials", materials, "group", GroupBox.Text.Trim(), "tiling", tiling, "uses", uses));
            if (done == null)
                return;
            string[] assets = done.Items("assets").Select(x => x.ToString()).ToArray();
            window.Log("Made " + assets.Length + " assets in " + done.Text("file"));
            rows.Clear();
            named = false;
            Count();
            if (ContentLink.IsInEditor)
                ContentLink.Show(new[] { done.Text("package") }, new[] { done.Text("file") }, assets.Where(a => a.StartsWith("Material ")).ToArray(), window.Log);
        }
    }
}
