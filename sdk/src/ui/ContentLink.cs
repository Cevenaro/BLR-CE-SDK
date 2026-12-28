using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;
using ContentBrowser;

namespace BlrSdk
{
    /// <summary>Loads packages in the editor and shows them in the Content Browser.</summary>
    internal static class ContentLink
    {
        private static Dispatcher editor;

        /// <summary>False in the program without the editor.</summary>
        public static bool IsInEditor => editor != null;

        public static void Attach()
        {
            editor = Dispatcher.CurrentDispatcher;
        }

        /// <summary>Loads the packages, with the new files among them, selects them in the package tree and highlights the assets, each as "Class Package.Path".
        /// `done` gets a text for the log.</summary>
        public static void Show(string[] packages, string[] files, string[] assets, Action<string> done)
        {
            editor.BeginInvoke(new Action(() =>
            {
                try
                {
                    foreach (string f in files)
                        EditorProgram.Register(f);
                    done(Show(packages, assets));
                }
                catch (Exception ex)
                {
                    Paths.Log(ex.ToString());
                    done("The Content Browser does not show the packages. " + ex.Message);
                }
            }));
        }

        /// <summary>Opens the asset "Class Package.Path" in its editor window.</summary>
        public static void Open(string asset, Action<string> done)
        {
            editor.BeginInvoke(new Action(() =>
            {
                try
                {
                    MainControl browser = Browser();
                    Func<AssetItem> item = () => browser.AssetView.FindAssetItem(asset);
                    Select(browser, new[] { PackageOf(Load(asset)) }, new string[0], () =>
                    {
                        // The Content Browser fills its list some frames after the selection of the package.
                        After(50, () => item() != null, found =>
                        {
                            if (found)
                            {
                                browser.AssetView.SetSelection(item());
                                browser.Backend.LoadAndActivateSelectedAssets();
                            }
                            done(found ? "opened" : "The Content Browser does not list " + asset + ".");
                        });
                    });
                }
                catch (Exception ex)
                {
                    done(ex.Message);
                }
            }));
        }

        /// <summary>Loads the package of the asset "Class Package.Path" and returns the asset.</summary>
        public static string Load(string asset)
        {
            if (!asset.Contains(" ") || !Browser().Backend.FullyLoadPackage(PackageOf(asset)))
                throw new InvalidOperationException("The editor cannot load " + asset + ".");
            return asset;
        }

        /// <summary>Offers to save the changed packages of the selected assets, then calls `then`.</summary>
        public static void SaveFirst(AssetView view, string[] assets, Action then)
        {
            MainControl browser = Browser();
            Func<string[]> changed = () => assets.Select(PackageOf).Distinct(StringComparer.OrdinalIgnoreCase)
                .Where(p => (browser.MySourcesPanel.Model.FindPackage(p) as Package)?.IsModified == true).ToArray();
            string[] now = changed();
            if (now.Length == 0)
            {
                then();
                return;
            }
            if (MessageBox.Show("An export reads the saved packages. Save " + string.Join(", ", now) + " now?", "BLR SDK", MessageBoxButton.OKCancel) != MessageBoxResult.OK)
                return;
            // The Content Browser connects the command only while its menu is open.
            var save = new CommandBinding(PackageCommands.SaveAsset, (s, e) => browser.Backend.ExecuteAssetCommand(s, e));
            view.CommandBindings.Add(save);
            PackageCommands.SaveAsset.Execute(null, view);
            view.CommandBindings.Remove(save);
            // The Content Browser clears its mark of a changed package some frames after the save.
            After(30, () => changed().Length == 0, saved =>
            {
                if (saved)
                    then();
                else
                    MessageBox.Show("The editor did not save " + string.Join(", ", changed()) + ".", "BLR SDK");
            });
        }

        private static string PackageOf(string asset)
        {
            return asset.Substring(asset.IndexOf(' ') + 1).Split('.')[0];
        }

        public static MainControl Browser()
        {
            MainControl browser = Find();
            if (browser == null)
                throw new InvalidOperationException("The Content Browser is not open.");
            return browser;
        }

        /// <summary>Runs `work` on the thread of the editor windows.</summary>
        public static object Do(Func<object> work)
        {
            return editor.Invoke(work);
        }

        /// <summary>Waits for the text that `work` gives.</summary>
        public static string Wait(Action<Action<string>> work)
        {
            string text = null;
            using (var ready = new ManualResetEventSlim())
            {
                work(t =>
                {
                    text = t;
                    ready.Set();
                });
                ready.Wait();
            }
            return text;
        }

        private static string Show(string[] packages, string[] assets)
        {
            MainControl browser = Find();
            if (browser == null)
                return "Open the Content Browser to see the packages " + string.Join(", ", packages) + ".";
            string[] failed = packages.Where(p => !browser.Backend.FullyLoadPackage(p)).ToArray();
            Select(browser, packages, assets);
            return failed.Length > 0 ? "The editor cannot load " + string.Join(", ", failed) + "."
                : "The Content Browser shows " + string.Join(", ", packages) + ".";
        }

        // The editor adds new packages to the tree some frames after UpdateSourcesList.
        private static void Select(MainControl browser, string[] packages, string[] assets, Action done = null)
        {
            browser.Backend.UpdateSourcesList(false);
            Func<List<ObjectContainerNode>> nodes = () => packages.Select(p => browser.MySourcesPanel.Model.FindPackage(p)).Where(n => n != null).ToList();
            After(50, () => nodes().Count == packages.Length, all =>
            {
                if (nodes().Count > 0)
                {
                    browser.MySourcesPanel.SetSelectedPackages(nodes());
                    // The Content Browser selects these when its list is complete.
                    browser.AssetView.StartDeferredAssetSelection(assets.ToList());
                }
                done?.Invoke();
            });
        }

        // Calls `then` when `ready` is true, or after `tries` steps of 100 ms.
        private static void After(int tries, Func<bool> ready, Action<bool> then)
        {
            var timer = new DispatcherTimer(DispatcherPriority.Background, editor) { Interval = TimeSpan.FromMilliseconds(100) };
            timer.Tick += (s, e) =>
            {
                bool on = ready();
                if (!on && --tries > 0)
                    return;
                timer.Stop();
                then(on);
            };
            timer.Start();
        }

        private static MainControl Find()
        {
            foreach (PresentationSource s in PresentationSource.CurrentSources)
            {
                MainControl found = Find(s.RootVisual);
                if (found != null)
                    return found;
            }
            return null;
        }

        private static MainControl Find(DependencyObject o)
        {
            if (o == null || o is MainControl)
                return (MainControl)o;
            for (int i = 0; i < VisualTreeHelper.GetChildrenCount(o); i++)
            {
                MainControl found = Find(VisualTreeHelper.GetChild(o, i));
                if (found != null)
                    return found;
            }
            return null;
        }
    }
}
