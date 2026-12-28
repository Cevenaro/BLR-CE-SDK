using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Data;
using System.Windows.Input;

namespace BlrSdk
{
    /// <summary>One object in a list.</summary>
    public sealed class ObjectRow : INotifyPropertyChanged
    {
        private bool on;

        internal ObjectTable Table;
        public int Index;
        public string File;
        public bool Asset;
        public string Path { get; set; }
        public string Class { get; set; }
        public int Size { get; set; }
        public string Package => System.IO.Path.GetFileNameWithoutExtension(File);
        public string Key => File + "|" + Index;

        public bool Checked
        {
            get { return on; }
            set { Table.Toggle(this, value); }
        }

        internal void Set(bool value)
        {
            on = value;
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs("Checked"));
        }

        public event PropertyChangedEventHandler PropertyChanged;

        // Screen readers read a row by this text.
        public override string ToString() => Path;

        public static ObjectRow From(object d, string file)
        {
            return new ObjectRow
            {
                Index = d.Number("index"), File = file ?? d.Text("file"), Path = d.Text("path"), Class = d.Text("class"),
                Size = d.Number("size"), Asset = d.Flag("asset") || d.Text("asset") == "1"
            };
        }

        public static object[][] Request(IEnumerable<ObjectRow> rows)
        {
            return rows.Select(o => new object[] { o.File, o.Index }).ToArray();
        }
    }

    /// <summary>A list of objects with a check box for each row. The checks stay when the list shows other rows.</summary>
    public partial class ObjectTable : UserControl
    {
        private readonly Dictionary<string, ObjectRow> basket = new Dictionary<string, ObjectRow>();
        private List<ObjectRow> shown = new List<ObjectRow>();
        private string sorted;
        private ListSortDirection direction;
        private bool refreshing;

        /// <summary>The checked rows changed, or the list shows other rows.</summary>
        public event Action Changed;
        public event Action<ObjectRow> Opened;

        public ObjectTable()
        {
            SdkWindow.UseTheme(this);
            InitializeComponent();
        }

        public void Fill(IEnumerable<ObjectRow> rows)
        {
            shown = rows.ToList();
            foreach (ObjectRow r in shown)
            {
                r.Table = this;
                if (!basket.ContainsKey(r.Key))
                    continue;
                r.Set(true);
                basket[r.Key] = r;
            }
            List.ItemsSource = shown;
            Sort();
            Refresh();
        }

        public void Clear()
        {
            SetChecked(basket.Values.ToList(), false);
        }

        public void SetChecked(IEnumerable<ObjectRow> rows, bool on)
        {
            foreach (ObjectRow r in rows)
            {
                r.Set(on);
                if (on)
                    basket[r.Key] = r;
                else
                    basket.Remove(r.Key);
            }
            Refresh();
        }

        /// <summary>The checked rows. The highlighted rows when no row is checked.</summary>
        public List<ObjectRow> Picked()
        {
            return basket.Count > 0 ? basket.Values.OrderBy(r => r.Path, StringComparer.OrdinalIgnoreCase).ToList()
                : List.SelectedItems.Cast<ObjectRow>().ToList();
        }

        public string Summary
        {
            get
            {
                int hidden = basket.Count - shown.Count(r => r.Checked);
                return shown.Count + (shown.Count == 1 ? " object" : " objects") + (basket.Count == 0 ? "" : ", " + basket.Count + " checked")
                    + (hidden == 0 ? "" : " (" + hidden + " not in this list)");
            }
        }

        /// <summary>The text of a list without rows.</summary>
        public string Hint
        {
            set { EmptyText.Text = value; }
        }

        public bool HasChecks => basket.Count > 0;

        private void Refresh()
        {
            int n = shown.Count(r => r.Checked);
            refreshing = true;
            AllBox.IsChecked = n == 0 ? false : n == shown.Count ? true : (bool?)null;
            refreshing = false;
            AllBox.IsEnabled = shown.Count > 0;
            EmptyText.Visibility = shown.Count > 0 ? Visibility.Collapsed : Visibility.Visible;
            Changed?.Invoke();
        }

        private void OnAll(object sender, RoutedEventArgs e)
        {
            if (!refreshing)
                SetChecked(shown, !shown.All(r => r.Checked));
        }

        // The check of one highlighted row counts for all highlighted rows.
        internal void Toggle(ObjectRow row, bool on)
        {
            var rows = List.SelectedItems.Contains(row) ? List.SelectedItems.Cast<ObjectRow>().ToList() : new List<ObjectRow> { row };
            SetChecked(rows, on);
        }

        private void OnKey(object sender, KeyEventArgs e)
        {
            var row = List.SelectedItem as ObjectRow;
            if (e.Key != Key.Space || row == null)
                return;
            Toggle(row, !row.Checked);
            e.Handled = true;
        }

        private void OnSelect(object sender, SelectionChangedEventArgs e)
        {
            var row = List.SelectedItem as ObjectRow;
            if (row != null)
                Opened?.Invoke(row);
        }

        private void OnHeader(object sender, RoutedEventArgs e)
        {
            var column = (e.OriginalSource as GridViewColumnHeader)?.Column;
            var binding = column?.DisplayMemberBinding as Binding;
            if (binding == null)
                return;
            direction = sorted == binding.Path.Path && direction == ListSortDirection.Ascending
                ? ListSortDirection.Descending : ListSortDirection.Ascending;
            sorted = binding.Path.Path;
            Sort();
        }

        private void Sort()
        {
            if (sorted == null)
                return;
            ICollectionView view = CollectionViewSource.GetDefaultView(List.ItemsSource);
            view.SortDescriptions.Clear();
            view.SortDescriptions.Add(new SortDescription(sorted, direction));
        }
    }
}
