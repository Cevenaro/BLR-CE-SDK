using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

namespace BlrSdk
{
    public partial class MapsPage : UserControl, IPage
    {
        private const string EditorMaps = "the editor";
        private readonly SdkWindow window;
        private int wanted;
        private string modMap;      // the map of the details in the mod fields

        public sealed class GameRow
        {
            public string Name { get; set; }
            public int Sublevels { get; set; }
            public string File;
            public string Level => File == "" ? "" : Path.GetFileNameWithoutExtension(File);
            public override string ToString() => Name;
        }

        public sealed class Row
        {
            public object Data;
            public string Name { get; set; }
            public int Sublevels { get; set; }
            public string State140 { get; set; }
            public string State302 { get; set; }
            public override string ToString() => Name;
        }

        public MapsPage(SdkWindow window)
        {
            this.window = window;
            SdkWindow.UseTheme(this);
            InitializeComponent();
            SourceBox.ItemsSource = new[] { EditorMaps }.Concat(Paths.Targets.Select(t => "Blacklight " + t)).ToArray();
            SourceBox.SelectedIndex = 0;
            OpenMap.IsEnabled = ContentLink.IsInEditor;
            Actions.IsEnabled = false;
            ShowFiles(null);
        }

        public async void Shown()
        {
            if (Source == null)
                await Load(null);
        }

        private async void OnRefresh(object sender, RoutedEventArgs e)
        {
            if (Source == null)
                await Load((List.SelectedItem as Row)?.Name);
            else
                await LoadGames((Games.SelectedItem as GameRow)?.Name);
        }

        // Maps of a game

        /// <summary>The game whose maps the page shows. Null for the maps of the editor.</summary>
        private string Source => SourceBox.SelectedIndex <= 0 ? null : Paths.Targets.ElementAt(SourceBox.SelectedIndex - 1);

        public void ShowGames()
        {
            if (Source == null)
                SourceBox.SelectedIndex = 1 + Math.Max(0, Array.FindIndex(Paths.Targets.ToArray(), Paths.HasGame));
        }

        private async void OnSource(object sender, SelectionChangedEventArgs e)
        {
            bool game = Source != null;
            Visibility on = Visibility.Visible, off = Visibility.Collapsed;
            Games.Visibility = GameActions.Visibility = game ? on : off;
            GameShaders.Visibility = Source == "3.02" ? on : off;
            List.Visibility = Actions.Visibility = ModeNote.Visibility = FilesTitle.Visibility = Files.Visibility = ModTitle.Visibility = ModPart.Visibility = game ? off : on;
            SourceHint.Text = game ? "Finished maps of the game. The SDK makes an editable level from one."
                : "Maps in the folder Content\\Maps. A bake cooks the saved map file, converts it for the game and checks the result.";
            ReportTitle.Text = game ? "The new level" : "Report of the last bake";
            MapTitle.Text = "Select a map";
            Report.Text = GameNote.Text = "";
            if (!IsLoaded && !game)
                return;
            if (game)
                await LoadGames(null);
            else
                await Load(null);
        }

        private async Task LoadGames(string select)
        {
            int now = ++wanted;
            string source = Source;
            Games.ItemsSource = null;
            GameActions.IsEnabled = false;
            if (!Paths.HasGame(source))
            {
                window.Log("Set the folder of Blacklight " + source + " on the Settings page first.");
                return;
            }
            object maps = await window.Ask("game_maps", Args.Of("source", source));
            if (maps == null || now != wanted)
                return;
            var rows = maps.Items().Select(m => new GameRow
            {
                Name = m.Text("name"),
                Sublevels = m.Items("files").Count() - 1,
                File = m.Text("level")
            }).ToList();
            Games.ItemsSource = rows;
            Games.SelectedItem = rows.FirstOrDefault(r => r.Name == select);
            if (Games.SelectedItem != null)
                Games.ScrollIntoView(Games.SelectedItem);
        }

        private async void OnGameSelect(object sender, SelectionChangedEventArgs e)
        {
            var row = Games.SelectedItem as GameRow;
            GameActions.IsEnabled = row != null;
            GameOpen.IsEnabled = ContentLink.IsInEditor;
            GameNote.Text = ContentLink.IsInEditor ? "" : "Start the community editor to open a map. Its menu BLR SDK has this page too.";
            Report.Text = "";
            if (row == null)
                return;
            MapTitle.Text = row.Name;
            GameAgain.IsEnabled = row.File != "" && ContentLink.IsInEditor;
            if (row.File == "")
                return;
            object level = await window.Ask("opened_level", Args.Of("source", Source, "name", row.Name));
            if (level != null && Games.SelectedItem == row)
                ShowLevel(level);
        }

        private void ShowLevel(object level)
        {
            object actors = level.Get("actors");
            Report.Text = string.Join(Environment.NewLine, level.Items("report").Select(Convert.ToString)
                .Concat(new[] { "", "What it has:" }).Concat(actors.Names().Select(n => "   " + n + ": " + actors.Text(n))));
        }

        private async void OnGameOpen(object sender, RoutedEventArgs e)
        {
            var row = Games.SelectedItem as GameRow;
            if (row == null || !GameOpen.IsEnabled)
                return;
            if (row.File == "")
                await Make(row, false);
            else
                await OpenLevel(row.File);
        }

        private async void OnGameAgain(object sender, RoutedEventArgs e)
        {
            await Make((GameRow)Games.SelectedItem, true);
        }

        private async void OnGameShaders(object sender, RoutedEventArgs e)
        {
            var row = (GameRow)Games.SelectedItem;
            object done = await window.Run("Adding the missing shaders of " + row.Name, "add_shaders", Args.Of("name", row.Name));
            if (done == null || Games.SelectedItem != row)
                return;
            object[] levels = done.Items("levels").ToArray();
            Report.Text = levels.Length == 0 ? "Blacklight 3.02 has all shaders of this map for DirectX 9 and DirectX 11."
                : "New files in the game: " + done.Text("installed") + ". To remove them, open Settings and select Remove for 3.02." + Environment.NewLine
                + string.Join(Environment.NewLine, levels.SelectMany(l => new[] { "", l.Text("level") + ": the game had no shaders for" }
                    .Concat(l.Items("objects").Select(o => "   " + o))));
        }

        private async void OnOpen(object sender, RoutedEventArgs e)
        {
            await OpenLevel(((Row)List.SelectedItem).Data.Text("file"));
        }

        /// <summary>Runs `work` on the thread of the editor windows, after the editor offers to save the open level.</summary>
        private async Task<bool> InEditor(Func<string> work)
        {
            if (window.IsBusy)
            {
                window.Log("The SDK works on another job. Wait for its end.");
                return false;
            }
            try
            {
                string text = await Task.Run(() => (string)ContentLink.Do(work));
                window.Log(text);
                return true;
            }
            catch (Exception ex)
            {
                window.Log(ex.Message);
                return false;
            }
        }

        private Task<bool> OpenLevel(string file)
        {
            return InEditor(() =>
            {
                if (!EditorProgram.SaveChanges())
                    throw new InvalidOperationException("The editor keeps the open level.");
                EditorProgram.OpenLevel(file);
                return "The editor has the level " + Path.GetFileNameWithoutExtension(file) + " open.";
            });
        }

        private async Task Make(GameRow row, bool again)
        {
            string source = Source;
            if (!await InEditor(() => EditorProgram.SaveChanges() ? "The editor is ready." : throw new InvalidOperationException("The editor keeps the open level.")))
                return;
            object level = await window.Run("Converting " + row.Name + " of Blacklight " + source, "open_level",
                Args.Of("source", source, "name", row.Name, "replace", again));
            if (level == null)
                return;
            window.Log("The editor makes the levels. It does not answer for up to a minute.");
            object[] levels = level.Items("levels").ToArray();
            if (await InEditor(() => LevelMaker.Make(levels, level.Text("template"), level.Items("files").Select(Convert.ToString))))
            {
                object kismet = await window.Run("Adding the Kismet of " + row.Name, "add_kismet", Args.Of("source", source, "name", row.Name));
                if (kismet != null)
                    await InEditor(() => LevelMaker.Open(levels));
            }
            await LoadGames(row.Name);
        }

        // Maps of the editor

        private async Task Load(string select)
        {
            object maps = await window.Ask("maps");
            if (maps == null)
                return;
            List.ItemsSource = maps.Items().Select(m => new Row
            {
                Data = m,
                Name = m.Text("name"),
                Sublevels = m.Get("sublevels").Items().Count(),
                State140 = State(m, "1.40"),
                State302 = State(m, "3.02")
            }).ToList();
            foreach (var b in new[] { Bake140, Play140 })
                b.IsEnabled = Paths.HasGame("1.40");
            foreach (var b in new[] { Bake302, Play302 })
                b.IsEnabled = Paths.HasGame("3.02");
            BakeBoth.IsEnabled = Paths.HasGame("1.40") && Paths.HasGame("3.02");
            if (select != null)
            {
                List.SelectedItem = List.Items.Cast<Row>().FirstOrDefault(r => r.Name.Equals(select, StringComparison.OrdinalIgnoreCase));
                if (List.SelectedItem != null)
                    List.ScrollIntoView(List.SelectedItem);
            }
        }

        private static string[] Modes(Row row, string target)
        {
            return row == null ? new string[0] : row.Data.Get("modes").Items(target).Select(Convert.ToString).ToArray();
        }

        private void ShowModes(Row row)
        {
            string last = Mode.SelectedItem as string ?? "TDM";
            string[] modes = Paths.Targets.SelectMany(t => Modes(row, t)).Distinct().ToArray();
            Mode.ItemsSource = modes;
            Mode.SelectedItem = modes.Contains(last) ? last : modes.Contains("TDM") ? "TDM" : modes.FirstOrDefault();
            ModeNote.Text = "One bake contains all modes of the map. The play mode sets only what \"Play\" starts." + Environment.NewLine +
                string.Join(Environment.NewLine, Paths.Targets.Select(t => "Modes in " + t + ": " + string.Join(", ", Modes(row, t))));
        }

        private void OnMode(object sender, SelectionChangedEventArgs e)
        {
            var row = List.SelectedItem as Row;
            string mode = Mode.SelectedItem as string;
            Play140.IsEnabled = Paths.HasGame("1.40") && Modes(row, "1.40").Contains(mode);
            Play302.IsEnabled = Paths.HasGame("3.02") && Modes(row, "3.02").Contains(mode);
        }

        private static string State(object map, string target)
        {
            object b = map.Get("builds").Get(target);
            if (b == null)
                return "";
            if (b.Flag("old"))
                return "The map changed";
            int n = b.Number("problems");
            return n == 0 ? "OK, " + b.Text("time") : n + " problems";
        }

        private static void Allow(Button button, string why, string help)
        {
            button.IsEnabled = why == null;
            button.ToolTip = why ?? help;
        }

        /// <summary>Allows only what the last bake of the map and the installed games make possible.</summary>
        private void ShowFiles(Row row)
        {
            foreach (string t in Paths.Targets)
            {
                string n = t.Replace(".", ""), game = "Blacklight " + t;
                object b = row?.Data.Get("builds").Get(t);
                string state = row?.Data.Get("in_game").Text(t) ?? "";
                string noBake = row == null ? "Select a map first." : b == null ? "Bake the map for " + t + " first." : null;
                string noGame = Paths.HasGame(t) ? null : "The folder of " + game + " is not set. Select it on the Settings page.";
                Allow((Button)FindName("Add" + n), noGame ?? noBake, (b.Flag("old") ? "The map changed after the bake. Bakes it again, then copies it into "
                    : "Copies the " + t + " bake into ") + Paths.Setting(t == "1.40" ? "game140" : "game302"));
                Allow((Button)FindName("Remove" + n), noGame ?? (row == null ? noBake : state == "" ? "The map is not in your game." : null), "Takes the map out of " + game + ". The bake stays here.");
                Allow((Button)FindName("Zip" + n), noBake ?? (b.Text("zip") == "" ? "The zip is missing. Bake the map again." : null),
                    "Marks the zip for other players. They extract it into their folder of " + game + ".");
                ((Button)FindName("Folder" + n)).IsEnabled = noBake == null;
                ((TextBlock)FindName("InGame" + n)).Text = noGame != null ? "No game folder" : row == null ? "" :
                    state == "yes" ? "In your game" : state == "old" ? "In your game, not up to date" : "Not in your game";
            }
            object bake = row?.Data.Get("builds").Get("1.40");
            bool old = bake != null && bake.Flag("old");
            string noZip = row == null ? "Select a map first." : bake == null ? "Bake the map for 1.40 first."
                : old && !Paths.HasGame("1.40") ? "The map changed after the bake. Set the folder of Blacklight 1.40 on the Settings page to bake it again." : null;
            Allow(Publish, noZip, "Makes the mod zip, then sends it to the community site after you sign in. A moderator looks at it before others can download it.");
            Allow(MakeMod, noZip, (old ? "The map changed after the bake. Bakes it again, then packs" : "Packs") + " the 1.40 bake as one zip for the community site, and checks it. Players and servers use the same file. It needs a launcher and a server with map mods.");
        }

        private async void OnSelect(object sender, SelectionChangedEventArgs e)
        {
            var row = List.SelectedItem as Row;
            Actions.IsEnabled = row != null;
            ShowFiles(row);
            Report.Text = "";
            if (row == null)
                return;
            MapTitle.Text = row.Name;
            ShowModes(row);
            await ShowMod(row);
            if (List.SelectedItem != row)
                return;
            var text = new StringBuilder();
            foreach (string t in Paths.Targets.Where(t => row.Data.Get("builds").Get(t) != null))
            {
                object b = await window.Ask("build", Args.Of("map", row.Name, "target", t));
                if (b == null || List.SelectedItem != row)
                    return;
                text.AppendLine(t + ": baked " + b.Text("time"));
                foreach (string k in b.Get("counts").Names())
                    text.AppendLine("   " + k + ": " + b.Get("counts").Text(k));
                string[] problems = b.Items("problems").Select(Convert.ToString).ToArray();
                text.AppendLine(problems.Length == 0 ? "   No problems." : "   Problems:");
                foreach (string p in problems)
                    text.AppendLine("   - " + p);
                foreach (string h in b.Items("hints").Select(Convert.ToString))
                    text.AppendLine("   " + h);
                foreach (string r in b.Items("report").Select(Convert.ToString).Take(200))
                    text.AppendLine("   " + r);
                text.AppendLine();
            }
            Report.Text = text.ToString();
        }

        private void OnBake(object sender, RoutedEventArgs e)
        {
            Bake(((Row)List.SelectedItem).Name, ((string)((Button)sender).Tag).Split(' '));
        }

        private void OnPlay(object sender, RoutedEventArgs e)
        {
            Play(((Row)List.SelectedItem).Name, (string)((Button)sender).Tag);
        }

        private void OnFolder(object sender, RoutedEventArgs e)
        {
            string folder = Path.Combine(Paths.Home, "builds", ((Row)List.SelectedItem).Name, (string)((Button)sender).Tag);
            if (Directory.Exists(folder))
                Process.Start("explorer.exe", "\"" + folder + "\"");
            else
                window.Log("The map has no bake for this game.");
        }

        private void OnZip(object sender, RoutedEventArgs e)
        {
            string target = (string)((Button)sender).Tag, zip = ((Row)List.SelectedItem).Data.Get("builds").Get(target).Text("zip");
            if (!File.Exists(zip))
            {
                window.Log("The zip is missing. Bake the map again.");
                return;
            }
            Process.Start("explorer.exe", "/select,\"" + zip + "\"");
            window.Log("Send " + Path.GetFileName(zip) + " to the other players. They extract it into their folder of Blacklight " + target +
                ", the folder with Binaries and FoxGame. The server needs the same files.");
        }

        /// <summary>Fills the mod fields. The text of the user stays while the same map is selected.</summary>
        private async Task ShowMod(Row row)
        {
            if (modMap == row.Name)
                return;
            object d = await window.Ask("mod_details", Args.Of("map", row.Name));
            if (d == null || List.SelectedItem != row)
                return;
            modMap = row.Name;
            ModName.Text = d.Text("name");
            ModId.Text = d.Text("id");
            ModAuthor.Text = d.Text("author");
            ModVersion.Text = d.Text("version");
        }

        private async void OnMod(object sender, RoutedEventArgs e)
        {
            object r = await MakeZip();
            if (r != null)
                Process.Start("explorer.exe", "/select,\"" + r.Text("file") + "\"");
        }

        private async void OnPublish(object sender, RoutedEventArgs e)
        {
            object r = await MakeZip();
            if (r != null)
                new PublishWindow(window, r) { Owner = window }.ShowDialog();
        }

        /// <summary>Makes and checks the mod zip of the selected map. Returns null after an error.</summary>
        private async Task<object> MakeZip()
        {
            var row = (Row)List.SelectedItem;
            var details = Args.Of("map", row.Name, "name", ModName.Text, "id", ModId.Text, "author", ModAuthor.Text, "version", ModVersion.Text);
            if (!await HasNewBake(row, "1.40"))
                return null;
            object r = await window.Run("Making the mod zip of " + row.Name, "mod_zip", details);
            if (r == null)
                return null;
            foreach (string n in r.Items("notes").Select(Convert.ToString))
                window.Log("Note: " + n);
            window.Log("The mod zip passed the check: " + r.Text("file"));
            return r;
        }

        private async void OnAdd(object sender, RoutedEventArgs e)
        {
            var row = (Row)List.SelectedItem;
            string target = (string)((Button)sender).Tag;
            if (!await HasNewBake(row, target))
                return;
            object r = await window.Run("Adding " + row.Name + " to Blacklight " + target, "install", Args.Of("map", row.Name, "target", target));
            if (r != null)
                window.Log(row.Name + " is now in " + Paths.Setting(target == "1.40" ? "game140" : "game302") + ". Press \"Play\" to start it.");
            await Load(row.Name);
        }

        private async void OnRemove(object sender, RoutedEventArgs e)
        {
            string map = ((Row)List.SelectedItem).Name, target = (string)((Button)sender).Tag;
            object r = await window.Run("Removing " + map + " from Blacklight " + target, "remove", Args.Of("map", map, "target", target));
            if (r != null)
            {
                window.Log(map + " is no longer in Blacklight " + target + ". The bake is still here.");
                foreach (string f in r.Items("kept").Select(Convert.ToString))
                    window.Log("This file stays, because it changed after the SDK copied it: " + f);
            }
            await Load(map);
        }

        /// <summary>Bakes the map again when it has no bake for the game or changed after it.</summary>
        private async Task<bool> HasNewBake(Row row, string target)
        {
            object build = row.Data.Get("builds").Get(target);
            if (build != null && !build.Flag("old"))
                return true;
            window.Log(build == null ? "The map has no bake for " + target + "." : "The map changed after the last bake.");
            return await BakeNow(row.Name, new[] { target });
        }

        public async void Bake(string map, string[] targets)
        {
            await BakeNow(map, targets);
        }

        private async Task<bool> BakeNow(string map, string[] targets)
        {
            object r = await window.Run("Baking " + map + " for " + string.Join(" and ", targets), "bake",
                Args.Of("map", map, "targets", targets));
            if (r == null)
                return false;
            int problems = targets.Sum(t => r.Get("targets").Get(t).Get("problems").Items().Count());
            window.Log(string.Format("{0}: the bake took {1} s, with {2} problems.", map, r.Number("seconds"), problems));
            window.Log("The map is ready. Press \"Play\", \"Add to my game\" or \"Show the zip\".");
            await Load(map);
            return true;
        }

        public async void Play(string map, string target)
        {
            await Load(map);
            var row = List.SelectedItem as Row;
            if (row == null)
            {
                window.Log("The map " + map + " is not in the Content\\Maps folder of the editor.");
                return;
            }
            if (!await HasNewBake(row, target))
                return;
            int bots;
            int.TryParse(Bots.Text, out bots);
            object r = await window.Run("Starting Blacklight " + target + " with " + map, "play",
                Args.Of("map", map, "target", target, "mode", (string)Mode.SelectedItem, "bots", bots));
            if (r != null)
                window.Log("The game is starting. Close it before the next bake for " + target + ".");
            await Load(map);
        }
    }
}
