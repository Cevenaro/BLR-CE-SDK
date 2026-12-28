using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace BlrSdk
{
    public partial class NavPage : UserControl, IPage
    {
        private readonly SdkWindow window;
        private string open;
        private object saved;
        private int wanted;
        private readonly Stack<Action> undo = new Stack<Action>();

        private sealed class MapRow
        {
            public string File;
            public int Pylons;
            public override string ToString() => System.Text.RegularExpressions.Regex.Replace(Path.GetFileNameWithoutExtension(File), "_pathing$", "", System.Text.RegularExpressions.RegexOptions.IgnoreCase);
        }

        public NavPage(SdkWindow window)
        {
            this.window = window;
            SdkWindow.UseTheme(this);
            InitializeComponent();
            View.Changed += Count;
        }

        private string Source => (string)SourceBox.SelectedItem;

        public void Shown()
        {
            if (SourceBox.ItemsSource != null)
                return;
            SourceBox.ItemsSource = Paths.Targets.Where(Paths.HasGame).Concat(new[] { "editor" }).ToList();
            SourceBox.SelectedIndex = 0;
        }

        private async void OnSource(object sender, SelectionChangedEventArgs e)
        {
            Clear("Select a map.");
            object list = await window.Ask("nav_maps", Args.Of("source", Source));
            MapList.ItemsSource = list?.Items().Select(m => new MapRow { File = m.Text("file"), Pylons = m.Number("pylons") })
                .OrderBy(m => m.ToString(), StringComparer.OrdinalIgnoreCase).ToList();
        }

        private void Clear(string text)
        {
            wanted++;
            open = null;
            saved = null;
            undo.Clear();
            View.Show(new List<NavPoly>(), new List<NavPoint>(), new List<Tuple<string, Point, Point>>());
            EmptyText.Text = text;
            EmptyText.Visibility = Visibility.Visible;
            Report.Text = "";
            HeightBar.IsEnabled = InstallButton.IsEnabled = false;
        }

        private async void OnMap(object sender, SelectionChangedEventArgs e)
        {
            var row = MapList.SelectedItem as MapRow;
            if (row == null)
                return;
            Clear("Reading " + row + "…");
            await Open(row.File);
        }

        private async Task Open(string file)
        {
            int now = wanted;
            object d = await window.Ask("nav_open", Args.Of("source", Source, "file", file));
            if (now != wanted)
                return;
            if (d == null)
            {
                EmptyText.Text = "This map does not open. See the log.";
                return;
            }
            Func<object, double> number = Convert.ToDouble;
            var polys = d.Items("polys").Select(x =>
            {
                var p = x.Items().ToArray();
                double[] c = p[3].Items().Select(number).ToArray();
                return new NavPoly
                {
                    Pylon = Convert.ToInt32(p[0]), Index = Convert.ToInt32(p[1]), State = Convert.ToInt32(p[2]),
                    Corners = Enumerable.Range(0, c.Length / 3).Select(i => new Point(c[3 * i], c[3 * i + 1])).ToArray(),
                    Height = Enumerable.Range(0, c.Length / 3).Average(i => c[3 * i + 2])
                };
            }).ToList();
            var points = d.Items("points").Select(x =>
            {
                double[] c = x.Items("at").Select(number).ToArray();
                return new NavPoint { Kind = x.Text("kind"), State = x.Text("state"), Text = x.Text("name") + " (" + x.Text("file") + ")", At = new Point(c[0], c[1]), Height = c[2] };
            }).ToList();
            var links = d.Items("links").Select(x =>
            {
                double[] c = x.Items().Last().Items().Select(number).ToArray();
                return Tuple.Create((string)x.Items().First(), new Point(c[0], c[1]), new Point(c[3], c[4]));
            }).ToList();
            open = file;
            EmptyText.Visibility = Visibility.Collapsed;
            View.Show(polys, points, links);
            HeightBar.Value = 1;
            HeightBar.IsEnabled = true;
            Report.Text = string.Join("\n\n", d.Items("report"));
            Count();
        }

        private void Count()
        {
            int n = View.Selected.Count();
            CountText.Text = open == null ? "" : n == 0 ? "Nothing selected" : n + (n == 1 ? " polygon selected" : " polygons selected");
            LooseButton.IsEnabled = open != null;
            NoneButton.IsEnabled = n > 0;
            bool mine = Source == "editor";
            ConnectButton.IsEnabled = n == 2 && !mine;
            RemoveButton.IsEnabled = n > 0 && !mine;
            UndoButton.IsEnabled = undo.Count > 0;
            SaveButton.IsEnabled = undo.Count > 0;
            SaveButton.ToolTip = mine ? "Change a map of the editor in the editor, and build its paths there."
                : "Writes a copy of the map file with your changes. The file of the game does not change.";
        }

        private void OnHeight(object sender, RoutedPropertyChangedEventArgs<double> e)
        {
            if (open != null)
                View.Limit = HeightBar.Value >= HeightBar.Maximum ? double.MaxValue : View.Low + (View.High - View.Low) * HeightBar.Value;
        }

        private void OnLoose(object sender, RoutedEventArgs e)
        {
            View.Select(p => p.State == 2);
        }

        private void OnNone(object sender, RoutedEventArgs e)
        {
            View.Select(p => false);
        }

        private void OnConnect(object sender, RoutedEventArgs e)
        {
            NavPoly[] two = View.Selected.ToArray();
            var join = Tuple.Create(two[0], two[1]);
            View.Joins.Add(join);
            undo.Push(() => View.Joins.Remove(join));
            View.Select(p => false);
        }

        private void OnRemove(object sender, RoutedEventArgs e)
        {
            List<NavPoly> gone = View.Selected.Where(p => !p.Removed).ToList();
            gone.ForEach(p => p.Removed = true);
            undo.Push(() => gone.ForEach(p => p.Removed = false));
            View.Select(p => false);
            View.Build();
        }

        private void OnUndo(object sender, RoutedEventArgs e)
        {
            undo.Pop()();
            View.Build();
        }

        private async void OnSave(object sender, RoutedEventArgs e)
        {
            object r = await window.Run("Writing a repaired copy", "nav_repair", Args.Of("source", Source, "file", open,
                "remove", View.Removed.Select(p => new object[] { p.Pylon, p.Index }).ToArray(),
                "connect", View.Joins.Select(j => new object[] { j.Item1.Pylon, j.Item1.Index, j.Item2.Pylon, j.Item2.Index }).ToArray()));
            if (r == null)
                return;
            saved = r;
            InstallButton.IsEnabled = true;
            string links = string.Join(", ", r.Items("links"));
            Report.Text = "The repaired copy:\n" + r.Text("file") + "\n\nRemoved polygons: " + r.Text("removed") + "\nNew links: " + (links == "" ? "none" : links)
                + "\nTest the copy with bots: a prop or an invisible wall can block a new link.\n\n" + Report.Text;
            window.Log("The repaired copy is in " + r.Text("folder"));
        }

        private async void OnInstall(object sender, RoutedEventArgs e)
        {
            object r = await window.Ask("nav_install", Args.Of("name", saved.Text("name"), "target", saved.Text("target")));
            if (r != null)
                window.Log("Blacklight " + saved.Text("target") + " now has the repaired copy of " + saved.Text("name") + ".");
        }
    }
}
