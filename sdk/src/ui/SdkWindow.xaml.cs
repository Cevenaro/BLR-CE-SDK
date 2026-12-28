using System;
using System.Collections.Generic;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Threading;

namespace BlrSdk
{
    /// <summary>The window of the SDK. In the editor it runs on a thread of its own, so it answers while the editor works.</summary>
    public partial class SdkWindow : Window
    {
        private static readonly object Gate = new object();
        private static SdkWindow current;
        private static Dispatcher thread;

        private readonly Dictionary<string, UIElement> pages = new Dictionary<string, UIElement>();
        private Backend job;

        public PackagesPage Packages { get; }
        public PorterPage Porter { get; }
        public ScriptsPage Scripts { get; }
        public MapsPage Maps { get; }
        public NavPage Navigation { get; }
        public ModsPage Mods { get; }
        public SettingsPage SettingsPage { get; }

        public SdkWindow()
        {
            InitializeComponent();
            AddPage("Packages", Packages = new PackagesPage(this));
            AddPage("Porter", Porter = new PorterPage(this));
            AddPage("Scripts", Scripts = new ScriptsPage(this));
            AddPage("Maps", Maps = new MapsPage(this));
            AddPage("Navigation", Navigation = new NavPage(this));
            AddPage("Mods", Mods = new ModsPage(this));
            AddPage("Settings", SettingsPage = new SettingsPage(this));
            Closed += (s, e) => { job?.Dispose(); };
            string editor = System.IO.Path.Combine(Paths.Editor, @"Binaries\Win64\FoxGame-x64-Release.exe");
            if (System.IO.File.Exists(editor))
                using (var icon = System.Drawing.Icon.ExtractAssociatedIcon(editor))
                    Icon = System.Windows.Interop.Imaging.CreateBitmapSourceFromHIcon(icon.Handle, Int32Rect.Empty, System.Windows.Media.Imaging.BitmapSizeOptions.FromEmptyOptions());
        }

        // A page looks for its colours while it loads, before it is in the window.
        internal static void UseTheme(FrameworkElement page)
        {
            page.Resources.MergedDictionaries.Add(new ResourceDictionary { Source = new Uri("/BlrSdk;component/Theme.xaml", UriKind.Relative) });
        }

        private void AddPage(string name, UIElement page)
        {
            pages[name] = page;
            var tab = new ToggleButton { Content = name, Tag = name, Style = (Style)FindResource("Tab") };
            tab.Click += (s, e) => Show(name);
            Tabs.Children.Add(tab);
        }

        public void Show(string name)
        {
            foreach (ToggleButton t in Tabs.Children)
                t.IsChecked = (string)t.Tag == name;
            if (Page.Content != pages[name])
            {
                Page.Content = pages[name];
                (pages[name] as IPage)?.Shown();
            }
        }

        /// <summary>Runs the window as a program of its own, without the editor.</summary>
        public static void RunAlone(string page)
        {
            var app = new Application();
            app.DispatcherUnhandledException += (s, e) => { Report(e.Exception); e.Handled = true; };
            app.Startup += (s, e) =>
            {
                var window = new SdkWindow();
                window.Closed += (x, y) => Backend.CloseShared();
                window.Show();
                window.Show(page);
            };
            app.Run();
        }

        /// <summary>Opens the window from the editor, with a page and an action on that page.</summary>
        public static void Open(string page, Action<SdkWindow> then = null)
        {
            lock (Gate)
            {
                if (thread == null)
                {
                    var ready = new ManualResetEvent(false);
                    var t = new Thread(() =>
                    {
                        thread = Dispatcher.CurrentDispatcher;
                        SynchronizationContext.SetSynchronizationContext(new DispatcherSynchronizationContext(thread));
                        thread.UnhandledException += (s, e) => { Report(e.Exception); e.Handled = true; };
                        ready.Set();
                        Dispatcher.Run();
                    });
                    t.SetApartmentState(ApartmentState.STA);
                    t.IsBackground = true;
                    t.Start();
                    ready.WaitOne();
                }
            }
            thread.BeginInvoke(new Action(() =>
            {
                if (current == null)
                {
                    current = new SdkWindow();
                    current.Closed += (s, e) => { current = null; Backend.CloseShared(); };
                    current.Show();
                }
                if (current.WindowState == WindowState.Minimized)
                    current.WindowState = WindowState.Normal;
                current.Activate();
                current.Show(page);
                then?.Invoke(current);
            }));
        }

        public static void CloseAll()
        {
            thread?.Invoke(new Action(() => current?.Close()));
        }

        internal static void Report(Exception ex)
        {
            Paths.Log(ex.ToString());
            MessageBox.Show(ex.Message, "BLR SDK", MessageBoxButton.OK, MessageBoxImage.Warning);
        }

        // The log and the jobs

        public void Log(string text)
        {
            if (!Dispatcher.CheckAccess())
            {
                Dispatcher.BeginInvoke(new Action(() => Log(text)));
                return;
            }
            if (LogBox.Text.Length > 400000)
                LogBox.Text = LogBox.Text.Substring(200000);
            StatusText.Text = text;
            // A line of progress shows only at the bottom.
            if (text.StartsWith("Reading package "))
                return;
            LogBox.AppendText(text + "\n");
            LogBox.ScrollToEnd();
        }

        public bool IsBusy => job != null;

        /// <summary>A short request. An error goes to the log, and the result is null.</summary>
        public async Task<object> Ask(string method, object parameters = null)
        {
            try
            {
                return await Backend.Shared.Call(method, parameters, Log);
            }
            catch (BackendException ex)
            {
                Log(ex.Message);
                return null;
            }
            finally
            {
                if (StatusText.Text.StartsWith("Reading package "))
                    StatusText.Text = "";
            }
        }

        /// <summary>A long request with a process of its own, which "Stop" ends.</summary>
        public async Task<object> Run(string title, string method, object parameters)
        {
            if (job != null)
            {
                Log("Wait for the current job, or stop it.");
                return null;
            }
            var own = job = new Backend();
            Busy.IsIndeterminate = true;
            Busy.Visibility = StopButton.Visibility = Visibility.Visible;
            Log(title);
            try
            {
                object result = await own.Call(method, parameters, Log);
                StatusText.Text = title + ": finished";
                return result;
            }
            catch (BackendException ex)
            {
                Log("ERROR: " + ex.Message);
                return null;
            }
            finally
            {
                own.Finish();
                job = null;
                Busy.IsIndeterminate = false;
                Busy.Visibility = StopButton.Visibility = Visibility.Collapsed;
            }
        }

        private async void OnStop(object sender, RoutedEventArgs e)
        {
            job?.Dispose();
            await Task.Delay(1000);
            await Ask("clean_up");
        }
    }

    public interface IPage
    {
        /// <summary>The user opened the page.</summary>
        void Shown();
    }

    internal static class Args
    {
        public static Dictionary<string, object> Of(params object[] pairs)
        {
            var d = new Dictionary<string, object>();
            for (int i = 0; i < pairs.Length; i += 2)
                d[(string)pairs[i]] = pairs[i + 1];
            return d;
        }
    }
}
