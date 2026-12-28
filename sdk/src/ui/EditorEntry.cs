using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Forms.Integration;
using System.Windows.Media;
using System.Windows.Threading;
using Forms = System.Windows.Forms;

namespace BlrSdk
{
    /// <summary>The start of the SDK inside the community editor. The loader calls it on the user interface thread.</summary>
    public static class EditorEntry
    {
        private static EditorMenu menu;

        public static int Start(string frame)
        {
            try
            {
                menu = new EditorMenu(new IntPtr(long.Parse(frame)));
                AssetMenu.Attach();
                ContentLink.Attach();
                EditorBridge.Start();
                Paths.Log("started in the editor");
                // The first start: the service looks for the games and writes the settings, which the menu rows read.
                if (!File.Exists(Path.Combine(Paths.Home, "settings.json")))
                    Backend.Shared.Call("status").ContinueWith(t => t.Exception);
                return 0;
            }
            catch (Exception ex)
            {
                Paths.Log("start failed: " + ex);
                Forms.MessageBox.Show("The BLR SDK did not start.\n\n" + ex.Message, "BLR SDK");
                return 1;
            }
        }
    }

    /// <summary>The "BLR SDK" menu in the menu bar of the editor.</summary>
    internal sealed class EditorMenu : Forms.NativeWindow
    {
        private const int WM_COMMAND = 0x111, WM_INITMENUPOPUP = 0x117, WM_MENUSELECT = 0x11F, WM_NCDESTROY = 0x82;
        private const int MF_STRING = 0, MF_POPUP = 0x10, MF_SEPARATOR = 0x800, MF_GRAYED = 1, MF_BYPOSITION = 0x400;
        // The editor gives its commands lower numbers.
        private const int FirstId = 0xE800;

        private readonly IntPtr popup;
        private readonly List<Row> rows = new List<Row>();

        private sealed class Row
        {
            public string Text, Target;
            public Action Run;
        }

        public EditorMenu(IntPtr frame)
        {
            popup = CreatePopupMenu();
            Add("Bake map for 1.40", "1.40", () => Bake("1.40"));
            Add("Bake map for 3.02", "3.02", () => Bake("3.02"));
            Add("Bake map for both games", "1.40 3.02", () => Bake("1.40", "3.02"));
            Add(null);
            Add("Play map in 1.40", "1.40", () => Play("1.40"));
            Add("Play map in 3.02", "3.02", () => Play("3.02"));
            Add(null);
            Add("Package browser...", null, () => SdkWindow.Open("Packages"));
            Add("Open a game map...", null, () => SdkWindow.Open("Maps", w => w.Maps.ShowGames()));
            Add("Asset porter...", null, () => SdkWindow.Open("Porter"));
            Add("New materials from pictures...", null, () => SdkWindow.Open("New materials"));
            Add("Script browser...", null, () => SdkWindow.Open("Scripts"));
            Add("Maps and bakes...", null, () => SdkWindow.Open("Maps"));
            Add("Navigation viewer...", null, () => SdkWindow.Open("Navigation"));
            Add(null);
            Add("Settings...", null, () => SdkWindow.Open("Settings"));
            IntPtr bar = GetMenu(frame);
            if (bar == IntPtr.Zero || !AppendMenuW(bar, MF_POPUP | MF_STRING, popup, "BLR SD&K"))
                throw new InvalidOperationException("The editor window has no menu bar.");
            AssignHandle(frame);
            DrawMenuBar(frame);
        }

        private void Add(string text, string target = null, Action run = null)
        {
            if (text == null)
                AppendMenuW(popup, MF_SEPARATOR, IntPtr.Zero, null);
            else
                AppendMenuW(popup, MF_STRING, new IntPtr(FirstId + rows.Count), text);
            rows.Add(new Row { Text = text, Target = target, Run = run });
        }

        protected override void WndProc(ref Forms.Message m)
        {
            if (m.Msg == WM_COMMAND && m.LParam == IntPtr.Zero)
            {
                int row = ((int)m.WParam.ToInt64() & 0xFFFF) - FirstId;
                if (row >= 0 && row < rows.Count)
                {
                    Guard(rows[row].Run);
                    return;
                }
            }
            else if (m.Msg == WM_INITMENUPOPUP && m.WParam == popup)
            {
                Refresh();
                return;
            }
            else if (m.Msg == WM_MENUSELECT && m.LParam == popup)
            {
                return;
            }
            base.WndProc(ref m);
            if (m.Msg == WM_NCDESTROY)
                SdkWindow.CloseAll();
        }

        // A row for a game without a folder is grey.
        private void Refresh()
        {
            for (int i = 0; i < rows.Count; i++)
            {
                if (rows[i].Target == null)
                    continue;
                bool on = rows[i].Target.Split(' ').All(Paths.HasGame);
                EnableMenuItem(popup, i, MF_BYPOSITION | (on ? 0 : MF_GRAYED));
            }
        }

        internal static void Guard(Action run)
        {
            try
            {
                run?.Invoke();
            }
            catch (Exception ex)
            {
                Paths.Log(ex.ToString());
                Forms.MessageBox.Show(ex.Message, "BLR SDK", Forms.MessageBoxButtons.OK, Forms.MessageBoxIcon.Warning);
            }
        }

        private void Bake(params string[] targets)
        {
            string map = PrepareMap();
            if (map != null)
                SdkWindow.Open("Maps", w => w.Maps.Bake(map, targets));
        }

        private void Play(string target)
        {
            string map = PrepareMap();
            if (map != null)
                SdkWindow.Open("Maps", w => w.Maps.Play(map, target));
        }

        /// <summary>The name of the open map, after the editor offers to save the changes. Null when there is no map file.</summary>
        private string PrepareMap()
        {
            string map = OpenMap();
            if (map == null)
            {
                Forms.MessageBox.Show("Save the map with a name first. A bake reads the map file.", "BLR SDK");
                return null;
            }
            int save = FindCommand(GetMenu(Handle), "Save Modified");
            if (save != 0)
                SendMessageW(Handle, WM_COMMAND, new IntPtr(save), IntPtr.Zero);
            return map;
        }

        private string OpenMap()
        {
            var title = new StringBuilder(512);
            GetWindowTextW(Handle, title, title.Capacity);
            string text = title.ToString();
            int end = text.IndexOf(" - Unreal Editor", StringComparison.Ordinal);
            if (end <= 0)
                return null;
            string name = text.Substring(0, end).Trim().TrimEnd('*').Trim();
            name = System.IO.Path.GetFileNameWithoutExtension(name);
            return name == "" || name.StartsWith("Untitled", StringComparison.OrdinalIgnoreCase) ? null : name;
        }

        private static int FindCommand(IntPtr bar, string label)
        {
            for (int i = 0; i < GetMenuItemCount(bar); i++)
            {
                IntPtr sub = GetSubMenu(bar, i);
                if (sub != IntPtr.Zero)
                {
                    int found = FindCommand(sub, label);
                    if (found != 0)
                        return found;
                    continue;
                }
                var text = new StringBuilder(256);
                GetMenuStringW(bar, i, text, text.Capacity, MF_BYPOSITION);
                if (text.ToString().Split('\t')[0].Replace("&", "").Trim('.', ' ') == label)
                    return GetMenuItemID(bar, i);
            }
            return 0;
        }

        [DllImport("user32.dll")] private static extern IntPtr GetMenu(IntPtr window);
        [DllImport("user32.dll")] private static extern IntPtr CreatePopupMenu();
        [DllImport("user32.dll")] private static extern bool DrawMenuBar(IntPtr window);
        [DllImport("user32.dll")] private static extern int GetMenuItemCount(IntPtr menu);
        [DllImport("user32.dll")] private static extern IntPtr GetSubMenu(IntPtr menu, int row);
        [DllImport("user32.dll")] private static extern int GetMenuItemID(IntPtr menu, int row);
        [DllImport("user32.dll")] private static extern int EnableMenuItem(IntPtr menu, int row, int flags);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern bool AppendMenuW(IntPtr menu, int flags, IntPtr id, string text);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern int GetMenuStringW(IntPtr menu, int row, StringBuilder text, int size, int flags);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern int GetWindowTextW(IntPtr window, StringBuilder text, int size);
        [DllImport("user32.dll")] private static extern IntPtr SendMessageW(IntPtr window, int message, IntPtr wp, IntPtr lp);
    }

    /// <summary>The rows of the SDK in the right-click menu of the Content Browser.</summary>
    internal static class AssetMenu
    {
        private const string Mark = "BlrSdk";

        public static void Attach()
        {
            EventManager.RegisterClassHandler(typeof(ContextMenu), ContextMenu.OpenedEvent, new RoutedEventHandler(OnOpened));
        }

        private static void OnOpened(object sender, RoutedEventArgs e)
        {
            var menu = (ContextMenu)sender;
            if (menu.Items.OfType<FrameworkElement>().Any(x => (x.Tag as string) == Mark))
                return;
            ContentBrowser.AssetView view = null;
            for (DependencyObject o = menu.PlacementTarget; o != null && view == null; o = VisualTreeHelper.GetParent(o))
                view = o as ContentBrowser.AssetView;
            if (view == null || view.SelectedCount == 0)
                return;
            string[] assets = view.SelectedAssets.Select(a => a.FullName).ToArray();
            menu.Items.Add(new Separator { Tag = Mark });
            foreach (string target in Paths.Targets)
            {
                string t = target;
                var row = new MenuItem { Header = "Export to " + t, Tag = Mark, IsEnabled = Paths.HasGame(t) };
                row.Click += (s, a) => EditorMenu.Guard(() =>
                {
                    if (ContentLink.SaveFirst(view, assets))
                        SdkWindow.Open("Porter", w => w.Porter.ExportAssets(assets, t));
                });
                menu.Items.Add(row);
            }
        }
    }
}
