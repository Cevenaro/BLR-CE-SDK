using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Media.Media3D;

namespace BlrSdk
{
    /// <summary>The preview, the facts and the properties of one object.</summary>
    public partial class ObjectView : UserControl
    {
        private SdkWindow window;
        private string source, file;
        private int index, request;
        private bool filling;
        private Point grab;
        private double yaw = 35, pitch = 20, distance = 1, radius = 1;

        public ObjectView()
        {
            SdkWindow.UseTheme(this);
            InitializeComponent();
            ChannelBox.ItemsSource = new[] { "rgb", "alpha", "rgba" };
        }

        public void Attach(SdkWindow owner)
        {
            window = owner;
        }

        public void Clear()
        {
            request++;
            NameBox.Text = InfoText.Text = "";
            Tree.ItemsSource = null;
            TextureBar.Visibility = Visibility.Collapsed;
            ShowStage(null, "Select an object");
        }

        private void ShowStage(ImageSource picture, string text)
        {
            Picture.Source = picture;
            View.Children.Clear();
            EmptyText.Text = text;
        }

        public async Task Show(string source, string file, int index)
        {
            int mine = ++request;
            this.source = source;
            this.file = file;
            this.index = index;
            object d = await window.Ask("object", Args.Of("source", source, "file", file, "path", index));
            if (d == null || mine != request)
                return;
            NameBox.Text = d.Text("path");
            InfoText.Text = d.Text("class") + (d.Get("info").Items().Any() ? "\n" + string.Join("\n", d.Items("info")) : "");
            Tree.ItemsSource = d.Items("props").Select(Node).ToList();
            string kind = d.Text("kind");
            TextureBar.Visibility = kind == "texture" ? Visibility.Visible : Visibility.Collapsed;
            if (kind == "texture")
            {
                filling = true;
                var mips = new List<string> { "Best for the window" };
                mips.AddRange(d.Items("mips").Select((m, i) => string.Format("{0}: {1} x {2}, {3}", i, m.Text("width"), m.Text("height"), m.Text("where"))));
                MipBox.ItemsSource = mips;
                MipBox.SelectedIndex = 0;
                if (ChannelBox.SelectedIndex < 0)
                    ChannelBox.SelectedIndex = 0;
                filling = false;
                await ShowTexture(mine);
            }
            else if (kind == "mesh")
            {
                await ShowMesh(mine);
            }
            else
            {
                ShowStage(null, "This class has no preview");
            }
        }

        private static TreeViewItem Node(object row)
        {
            bool group = row.Get("items") != null;
            var node = new TreeViewItem
            {
                Header = row.Text("name") + (group ? "   (" + row.Text("type") + ")" : " = " + row.Text("value")),
                ToolTip = row.Text("type")
            };
            if (group)
            {
                // The rows inside appear when the user opens the group.
                node.Items.Add("");
                RoutedEventHandler open = null;
                open = (s, e) =>
                {
                    node.Expanded -= open;
                    node.Items.Clear();
                    foreach (object x in row.Items("items"))
                        node.Items.Add(Node(x));
                };
                node.Expanded += open;
            }
            return node;
        }

        private async void OnTextureOption(object sender, SelectionChangedEventArgs e)
        {
            if (!filling && window != null && TextureBar.IsVisible)
                await ShowTexture(++request);
        }

        private async Task ShowTexture(int mine)
        {
            var args = Args.Of("source", source, "file", file, "path", index, "size", 1024, "channel", (string)ChannelBox.SelectedItem);
            if (MipBox.SelectedIndex > 0)
                args["mip"] = MipBox.SelectedIndex - 1;
            object r;
            try
            {
                r = await Backend.Shared.Call("picture", args);
            }
            catch (BackendException ex)
            {
                if (mine == request)
                    ShowStage(null, ex.Message);
                return;
            }
            if (mine != request)
                return;
            var image = new BitmapImage();
            using (var s = new MemoryStream(File.ReadAllBytes(r.Text("picture"))))
            {
                image.BeginInit();
                image.CacheOption = BitmapCacheOption.OnLoad;
                image.StreamSource = s;
                image.EndInit();
            }
            image.Freeze();
            ShowStage(image, "");
        }

        private async Task ShowMesh(int mine)
        {
            object r;
            try
            {
                r = await Backend.Shared.Call("geometry", Args.Of("source", source, "file", file, "path", index));
            }
            catch (BackendException ex)
            {
                if (mine == request)
                    ShowStage(null, ex.Message);
                return;
            }
            if (mine != request)
                return;
            ShowStage(null, "");
            var points = new Point3DCollection();
            var normals = new Vector3DCollection();
            var faces = new Int32Collection();
            using (var f = new BinaryReader(new MemoryStream(File.ReadAllBytes(r.Text("file")))))
            {
                int n = f.ReadInt32(), t = f.ReadInt32();
                for (int i = 0; i < n; i++)
                    points.Add(new Point3D(f.ReadSingle(), -f.ReadSingle(), f.ReadSingle()));
                for (int i = 0; i < n; i++)
                    normals.Add(new Vector3D(f.ReadSingle(), -f.ReadSingle(), f.ReadSingle()));
                f.BaseStream.Seek(n * 8L, SeekOrigin.Current);
                for (int i = 0; i < t * 3; i++)
                    faces.Add(f.ReadInt32());
            }
            var mesh = new MeshGeometry3D { Positions = points, Normals = normals, TriangleIndices = faces };
            mesh.Freeze();
            Rect3D box = mesh.Bounds;
            var grey = new DiffuseMaterial(new SolidColorBrush(Color.FromRgb(190, 190, 190)));
            var group = new Model3DGroup();
            group.Children.Add(new GeometryModel3D(mesh, grey) { BackMaterial = grey });
            group.Transform = new TranslateTransform3D(-(box.X + box.SizeX / 2), -(box.Y + box.SizeY / 2), -(box.Z + box.SizeZ / 2));
            var scene = new Model3DGroup();
            scene.Children.Add(new AmbientLight(Color.FromRgb(70, 70, 70)));
            scene.Children.Add(new DirectionalLight(Color.FromRgb(190, 190, 190), new Vector3D(-1, 0.7, -1.4)));
            scene.Children.Add(group);
            View.Children.Add(new ModelVisual3D { Content = scene });
            radius = Math.Max(1, new Vector3D(box.SizeX, box.SizeY, box.SizeZ).Length / 2);
            // The angle of the camera is the horizontal one.
            distance = radius * 2.6 * Math.Max(1, Stage.ActualWidth / Math.Max(1, Stage.ActualHeight));
            yaw = 35;
            pitch = 20;
            Aim();
        }

        private void Aim()
        {
            double a = yaw * Math.PI / 180, b = pitch * Math.PI / 180;
            var eye = new Vector3D(Math.Cos(b) * Math.Cos(a), Math.Cos(b) * Math.Sin(a), Math.Sin(b)) * distance;
            View.Camera = new PerspectiveCamera((Point3D)eye, -eye, new Vector3D(0, 0, 1), 45)
            {
                NearPlaneDistance = Math.Max(0.1, distance / 200),
                FarPlaneDistance = distance + radius * 4
            };
        }

        private void OnGrab(object sender, MouseButtonEventArgs e)
        {
            if (View.Children.Count == 0)
                return;
            grab = e.GetPosition(Stage);
            Stage.CaptureMouse();
        }

        private void OnTurn(object sender, MouseEventArgs e)
        {
            if (!Stage.IsMouseCaptured)
                return;
            Point p = e.GetPosition(Stage);
            yaw -= (p.X - grab.X) * 0.5;
            pitch = Math.Max(-89, Math.Min(89, pitch + (p.Y - grab.Y) * 0.5));
            grab = p;
            Aim();
        }

        private void OnRelease(object sender, MouseButtonEventArgs e)
        {
            Stage.ReleaseMouseCapture();
        }

        private void OnZoom(object sender, MouseWheelEventArgs e)
        {
            if (View.Children.Count == 0)
                return;
            distance *= e.Delta > 0 ? 0.88 : 1.14;
            Aim();
        }
    }
}
