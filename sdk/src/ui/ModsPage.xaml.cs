using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace BlrSdk
{
    /// <summary>The mods in a game folder, with a check of their files.</summary>
    public partial class ModsPage : UserControl, IPage
    {
        private readonly SdkWindow window;
        private int wanted;

        public sealed class Row : INotifyPropertyChanged
        {
            private string state = "";
            public string Name { get; set; }
            public int Packages { get; set; }
            public string Size { get; set; }
            public string Sdk { get; set; }
            public string Folder;
            public string[] Conflicts;
            public string Report = "";
            public event PropertyChangedEventHandler PropertyChanged;
            public string State
            {
                get => state;
                set
                {
                    state = value;
                    PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(State)));
                }
            }
            public override string ToString() => Name;
        }

        public ModsPage(SdkWindow window)
        {
            this.window = window;
            SdkWindow.UseTheme(this);
            InitializeComponent();
            GameBox.ItemsSource = Paths.Targets.Select(t => "Blacklight " + t).ToArray();
            Enable();
        }

        private string Target => Paths.Targets.ElementAt(Math.Max(0, GameBox.SelectedIndex));

        private Row[] Chosen => List.SelectedItems.Cast<Row>().ToArray();

        public async void Shown()
        {
            if (GameBox.SelectedIndex < 0)
                GameBox.SelectedIndex = Math.Max(0, Array.FindIndex(Paths.Targets.ToArray(), Paths.HasGame));
            else
                await Load();
        }

        private async void OnGame(object sender, SelectionChangedEventArgs e)
        {
            await Load();
        }

        private async void OnRefresh(object sender, RoutedEventArgs e)
        {
            await Load();
        }

        private async Task Load()
        {
            int now = ++wanted;
            string target = Target;
            var before = List.Items.Cast<Row>().Where(r => r.Report != "" && (string)List.Tag == target).ToDictionary(r => r.Name + r.Size);
            List.ItemsSource = null;
            if (!Paths.HasGame(target))
            {
                window.Log("Set the folder of Blacklight " + target + " on the Settings page first.");
                return;
            }
            object mods = await window.Ask("mods", Args.Of("target", target));
            if (mods == null || now != wanted)
                return;
            var rows = new List<Row>();
            foreach (object m in mods.Items())
            {
                var row = new Row
                {
                    Name = m.Text("name"), Packages = m.Items("files").Count(), Folder = m.Text("folder"),
                    Size = (Convert.ToDouble(m.Get("size")) / 1048576).ToString("0.0") + " MB", Sdk = m.Flag("sdk") ? "Yes" : "",
                    Conflicts = m.Items("conflicts").Select(Convert.ToString).ToArray()
                };
                if (row.Conflicts.Length > 0)
                    row.State = "Conflict";
                Row old;
                if (before.TryGetValue(row.Name + row.Size, out old))
                {
                    row.State = old.State;
                    row.Report = old.Report;
                }
                rows.Add(row);
            }
            List.Tag = target;
            List.ItemsSource = rows;
        }

        private void Enable()
        {
            CheckButton.IsEnabled = Chosen.Length > 0;
            CheckButton.Content = Chosen.Length > 1 ? "Check " + Chosen.Length + " mods" : "Check";
            FolderButton.IsEnabled = Chosen.Length == 1;
            RemoveButton.IsEnabled = Chosen.Length > 0 && Chosen.All(r => r.Sdk != "");
        }

        private void OnSelect(object sender, SelectionChangedEventArgs e)
        {
            Enable();
            ShowReport();
        }

        private void ShowReport()
        {
            ModTitle.Text = Chosen.Length == 0 ? "Select a mod" : Chosen.Length == 1 ? Chosen[0].Name : Chosen.Length + " mods";
            Report.Text = string.Join(Environment.NewLine + Environment.NewLine, Chosen.Select(r => string.Join(Environment.NewLine,
                (Chosen.Length > 1 ? new[] { r.Name } : new string[0]).Concat(r.Conflicts)
                .Concat(new[] { r.Report != "" ? r.Report : "Not checked yet." }))));
        }

        private async void OnCheck(object sender, RoutedEventArgs e)
        {
            string target = Target;
            foreach (Row row in Chosen)
            {
                object r = await window.Run("Checking " + row.Name, "check_mod", Args.Of("target", target, "name", row.Name));
                if (r == null)
                    return;
                string[] problems = r.Items("problems").Select(Convert.ToString).ToArray();
                object counts = r.Get("counts");
                var text = new StringBuilder();
                text.AppendLine(problems.Length == 0 ? "The files have no problems." : problems.Length + " problems:");
                foreach (string p in problems)
                    text.AppendLine("- " + p);
                foreach (string h in r.Items("hints").Select(Convert.ToString))
                    text.AppendLine(h);
                text.AppendLine();
                foreach (string k in counts.Names())
                    text.AppendLine("   " + k + ": " + counts.Text(k));
                row.Report = text.ToString();
                row.State = (problems.Length == 0 ? "OK" : problems.Length + " problems") + (row.Conflicts.Length > 0 ? ", conflict" : "");
                ShowReport();
            }
        }

        private void OnFolder(object sender, RoutedEventArgs e)
        {
            if (Chosen.Length == 1 && Directory.Exists(Chosen[0].Folder))
                Process.Start("explorer.exe", "\"" + Chosen[0].Folder + "\"");
        }

        private async void OnRemove(object sender, RoutedEventArgs e)
        {
            string names = string.Join(", ", Chosen.Select(r => r.Name));
            if (MessageBox.Show("Remove " + names + " from Blacklight " + Target + "?", "BLR SDK", MessageBoxButton.OKCancel) != MessageBoxResult.OK)
                return;
            object r = await window.Ask("remove_mods", Args.Of("target", Target, "names", Chosen.Select(x => x.Name).ToArray()));
            if (r != null)
                window.Log("Removed " + r.Text("removed") + " files from Blacklight " + Target + ".");
            foreach (object f in r.Items("kept"))
                window.Log("   Not removed, because the file changed: " + f);
            await Load();
        }
    }
}
