using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Documents;
using System.Windows.Input;
using System.Windows.Media;

namespace BlrSdk
{
    public partial class ScriptsPage : UserControl, IPage
    {
        private static readonly Regex Tokens = new Regex(
            @"(?<comment>//[^\n]*|/\*.*?\*/)|(?<text>""(?:\\.|[^""\\\n])*""|'[^'\n]*')|(?<word>\b(?:abstract|array|auto|bool|break|byte|case|class|coerce|config|const|continue|default|defaultproperties|defined|delegate|dependson|do|else|enum|event|exec|extends|false|final|float|for|foreach|function|goto|if|ignores|int|latent|local|name|native|new|none|optional|out|placeable|private|protected|public|reliable|replication|repnotify|return|self|server|client|simulated|singular|state|static|stop|string|struct|super|switch|transient|true|unreliable|until|var|while)\b)",
            RegexOptions.IgnoreCase | RegexOptions.Compiled | RegexOptions.Singleline);
        private static readonly Brush Comment = Frozen(0x7C, 0x98, 0x6A), Literal = Frozen(0xCE, 0x9B, 0x78), Word = Frozen(0x86, 0xA8, 0xD0),
            Added = Frozen(0x8F, 0xBF, 0x8F), Removed = Frozen(0xD0, 0x8A, 0x8A);

        private readonly SdkWindow window;
        private List<ClassRow> classes = new List<ClassRow>();
        private ClassRow shown;
        private string file;

        public sealed class ClassRow
        {
            public string Package, Name, Super, Text;
            public int Line;
            public override string ToString() => Text ?? Name + "   (" + Package + ")";
        }

        private static Brush Frozen(byte r, byte g, byte b)
        {
            var x = new SolidColorBrush(Color.FromRgb(r, g, b));
            x.Freeze();
            return x;
        }

        public ScriptsPage(SdkWindow window)
        {
            this.window = window;
            SdkWindow.UseTheme(this);
            InitializeComponent();
        }

        private string Source => (string)SourceBox.SelectedItem == "Editor" ? "editor" : (string)SourceBox.SelectedItem;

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
            await Load();
        }

        private async Task Load()
        {
            object d = await window.Ask("script_classes", Args.Of("source", Source));
            if (d == null)
                return;
            classes = d.Items("classes").Select(c => new ClassRow { Package = c.Text("package"), Name = c.Text("name"), Super = c.Text("super") }).ToList();
            DecompileButton.Content = classes.Count == 0 ? "Decompile" : "Decompile again";
            FillTree();
            Show(classes.Count == 0 ? "Press Decompile to read the scripts of this version." : "", "");
        }

        private async void OnDecompile(object sender, RoutedEventArgs e)
        {
            object r = await window.Run("Decompiling the scripts of " + SourceBox.SelectedItem, "decompile",
                Args.Of("source", Source, "all_packages", AllBox.IsChecked == true));
            if (r == null)
                return;
            foreach (object x in r.Items("errors"))
                window.Log("Not decompiled: " + x);
            window.Log(r.Text("classes") + " classes in " + r.Text("folder"));
            await Load();
        }

        // The tree shows each class below its parent. With a filter it is a flat list.
        private void FillTree()
        {
            Tree.Items.Clear();
            Found.Visibility = Visibility.Collapsed;
            Tree.Visibility = Visibility.Visible;
            string f = FilterBox.Text.Trim();
            if (f != "")
            {
                foreach (var c in classes.Where(c => c.Name.IndexOf(f, StringComparison.OrdinalIgnoreCase) >= 0).OrderBy(c => c.Name).Take(1000))
                    Tree.Items.Add(new TreeViewItem { Header = c.ToString(), Tag = c });
                return;
            }
            var children = classes.ToLookup(c => c.Super, StringComparer.OrdinalIgnoreCase);
            var names = new HashSet<string>(classes.Select(c => c.Name), StringComparer.OrdinalIgnoreCase);
            foreach (var c in classes.Where(c => c.Super == "" || !names.Contains(c.Super)).OrderBy(c => c.Name))
                Tree.Items.Add(Node(c, children, c.Super == ""));
        }

        private static TreeViewItem Node(ClassRow c, ILookup<string, ClassRow> children, bool open)
        {
            var node = new TreeViewItem { Header = c.Name, Tag = c, ToolTip = c.Package };
            var kids = children[c.Name].Where(k => k != c).OrderBy(k => k.Name).ToList();
            if (kids.Count == 0)
                return node;
            node.Items.Add("");
            RoutedEventHandler fill = null;
            fill = (s, e) =>
            {
                node.Expanded -= fill;
                node.Items.Clear();
                foreach (var k in kids)
                    node.Items.Add(Node(k, children, false));
            };
            node.Expanded += fill;
            node.IsExpanded = open;
            return node;
        }

        private void OnFilter(object sender, TextChangedEventArgs e)
        {
            FillTree();
        }

        private async void OnTree(object sender, RoutedPropertyChangedEventArgs<object> e)
        {
            var c = (Tree.SelectedItem as TreeViewItem)?.Tag as ClassRow;
            if (c != null)
                await Open(c);
        }

        private async void OnFound(object sender, SelectionChangedEventArgs e)
        {
            var c = Found.SelectedItem as ClassRow;
            if (c != null)
                await Open(c);
        }

        private async Task Open(ClassRow c)
        {
            object r = await window.Ask("script", Args.Of("source", Source, "package", c.Package, "name", c.Name));
            if (r == null)
                return;
            shown = c;
            file = r.Text("file");
            Show(r.Text("text"), c.Package + "." + c.Name, c.Line);
        }

        private async void OnSearchKey(object sender, KeyEventArgs e)
        {
            if (e.Key != Key.Enter || SearchBox.Text.Trim() == "")
                return;
            object r = await window.Ask("script_search", Args.Of("source", Source, "text", SearchBox.Text.Trim(), "limit", 2000));
            if (r == null)
                return;
            Found.ItemsSource = r.Items("rows").Select(x => new ClassRow
            {
                Package = x.Text("package"), Name = x.Text("name"), Line = x.Number("line"),
                Text = x.Text("name") + ":" + x.Text("line") + "  " + x.Text("text")
            }).ToList();
            Found.Visibility = Visibility.Visible;
            Tree.Visibility = Visibility.Collapsed;
            window.Log(Found.Items.Count + (r.Flag("more") ? " lines, and more" : " lines"));
        }

        private async void OnCompare(object sender, RoutedEventArgs e)
        {
            if (shown == null)
            {
                window.Log("Select a class first.");
                return;
            }
            object r = await window.Ask("script_compare", Args.Of("package", shown.Package, "name", shown.Name));
            if (r == null)
                return;
            string text = r.Text("text");
            Show(text == "" ? "The class is equal in 1.40 and 3.02." : text, shown.Name + ": 1.40 (-) and 3.02 (+)", 0, true);
        }

        private void OnOpenFile(object sender, RoutedEventArgs e)
        {
            if (file != null)
                Process.Start("explorer.exe", "/select,\"" + file + "\"");
        }

        private void Show(string text, string heading, int line = 0, bool diff = false)
        {
            Heading.Text = heading;
            text = text.Replace("\r", "").Replace("\t", "    ");
            var block = new Paragraph { Margin = new Thickness(0) };
            if (diff)
            {
                foreach (string l in text.Split('\n'))
                {
                    var run = new Run(l + "\n");
                    if (l.StartsWith("+"))
                        run.Foreground = Added;
                    else if (l.StartsWith("-"))
                        run.Foreground = Removed;
                    block.Inlines.Add(run);
                }
            }
            else
            {
                int at = 0;
                foreach (Match m in Tokens.Matches(text))
                {
                    if (m.Index > at)
                        block.Inlines.Add(new Run(text.Substring(at, m.Index - at)));
                    block.Inlines.Add(new Run(m.Value) { Foreground = m.Groups["comment"].Success ? Comment : m.Groups["text"].Success ? Literal : Word });
                    at = m.Index + m.Length;
                }
                block.Inlines.Add(new Run(text.Substring(at)));
            }
            int widest = text.Split('\n').Max(l => l.Length);
            Code.Document = new FlowDocument(block) { PageWidth = Math.Max(400, widest * 6.7 + 40), PagePadding = new Thickness(6) };
            if (line > 0)
                Dispatcher.BeginInvoke(new Action(() => GoTo(text, line)), System.Windows.Threading.DispatcherPriority.Background);
            else
                Code.ScrollToHome();
        }

        private void GoTo(string text, int line)
        {
            int start = 0;
            for (int i = 1; i < line && start >= 0; i++)
                start = text.IndexOf('\n', start) + 1;
            for (TextPointer p = Code.Document.ContentStart; p != null; p = p.GetNextContextPosition(LogicalDirection.Forward))
            {
                if (p.GetPointerContext(LogicalDirection.Forward) != TextPointerContext.Text)
                    continue;
                int n = p.GetTextRunLength(LogicalDirection.Forward);
                if (start < n)
                {
                    TextPointer a = p.GetPositionAtOffset(start);
                    Rect r = a.GetCharacterRect(LogicalDirection.Forward);
                    Code.ScrollToVerticalOffset(Code.VerticalOffset + r.Top - Code.ViewportHeight / 3);
                    Code.Selection.Select(a, a.GetLineStartPosition(1) ?? a);
                    Code.Focus();
                    return;
                }
                start -= n;
            }
        }
    }
}
