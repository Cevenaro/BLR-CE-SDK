using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;

namespace BlrSdk
{
    public sealed class NavPoly
    {
        public int Pylon, Index, State;
        public double Height;
        public Point[] Corners;
        public bool Selected, Removed;

        public Point Middle => new Point(Corners.Average(c => c.X), Corners.Average(c => c.Y));
    }

    public sealed class NavPoint
    {
        public string Kind, State, Text;
        public double Height;
        public Point At;
    }

    /// <summary>A map view of a navigation mesh from above. The wheel zooms, the right button moves the view, and the left button
    /// selects floor.</summary>
    public sealed class NavView : FrameworkElement
    {
        private const int Shades = 8;
        // Main floor, other floor with a way back, floor without a way out, floor with only a way out, removed floor.
        private static readonly Color[] States = { Color.FromRgb(58, 122, 128), Color.FromRgb(92, 108, 150), Color.FromRgb(214, 122, 32), Color.FromRgb(112, 84, 128), Color.FromRgb(96, 28, 28) };
        private static readonly Brush[][] Fills = States.Select(c => Enumerable.Range(0, Shades).Select(n => Solid(Shade(c, .62 + .62 * n / (Shades - 1)))).ToArray()).ToArray();
        private static readonly Brush Chosen = Solid(Color.FromArgb(150, 255, 255, 255)), Back = Solid(Color.FromRgb(24, 24, 24)), Label = Solid(Color.FromRgb(220, 220, 220));
        private static readonly Brush Good = Solid(Color.FromRgb(120, 220, 130)), Bad = Solid(Color.FromRgb(240, 70, 60)), Goal = Solid(Color.FromRgb(250, 215, 90)), Joined = Solid(Color.FromRgb(90, 230, 255));

        private List<NavPoly> polys = new List<NavPoly>();
        private List<NavPoint> points = new List<NavPoint>();
        private List<Tuple<string, Point, Point>> links = new List<Tuple<string, Point, Point>>();
        private readonly List<Tuple<Brush, Geometry>> floor = new List<Tuple<Brush, Geometry>>();
        private Geometry chosen;
        private double scale = 1, low, high, limit = double.MaxValue;
        private Vector offset;
        private Point press, last;
        private bool moving, framing;

        /// <summary>New links between two polygons each.</summary>
        public readonly List<Tuple<NavPoly, NavPoly>> Joins = new List<Tuple<NavPoly, NavPoly>>();

        /// <summary>The selection changed.</summary>
        public event Action Changed;

        public NavView()
        {
            ClipToBounds = true;
            Focusable = true;
        }

        public IEnumerable<NavPoly> Selected => polys.Where(p => p.Selected);

        public IEnumerable<NavPoly> Removed => polys.Where(p => p.Removed);

        public double Low => low;

        public double High => high;

        /// <summary>Hides floor above this height, so a lower floor is visible.</summary>
        public double Limit
        {
            set
            {
                limit = value;
                Build();
            }
        }

        public void Show(List<NavPoly> floorOf, List<NavPoint> marks, List<Tuple<string, Point, Point>> moves)
        {
            polys = floorOf.OrderBy(p => p.Height).ToList();
            points = marks;
            links = moves;
            Joins.Clear();
            low = polys.Count == 0 ? 0 : polys[0].Height;
            high = polys.Count == 0 ? 0 : polys[polys.Count - 1].Height;
            limit = double.MaxValue;
            Build();
            Fit();
        }

        public void Select(Func<NavPoly, bool> which)
        {
            foreach (NavPoly p in polys)
                p.Selected = which(p);
            Mark();
        }

        public void Fit()
        {
            if (polys.Count == 0 || ActualWidth < 10 || ActualHeight < 10)
                return;
            var box = new Rect(polys[0].Corners[0], polys[0].Corners[0]);
            foreach (NavPoly p in polys)
                foreach (Point c in p.Corners)
                    box.Union(c);
            scale = Math.Min((ActualWidth - 30) / Math.Max(1, box.Width), (ActualHeight - 30) / Math.Max(1, box.Height));
            offset = new Vector(ActualWidth / 2 - (box.X + box.Width / 2) * scale, ActualHeight / 2 - (box.Y + box.Height / 2) * scale);
            InvalidateVisual();
        }

        protected override void OnRenderSizeChanged(SizeChangedInfo info)
        {
            base.OnRenderSizeChanged(info);
            Fit();
        }

        private static Color Shade(Color c, double f)
        {
            Func<byte, byte> s = v => (byte)Math.Min(255, v * f);
            return Color.FromRgb(s(c.R), s(c.G), s(c.B));
        }

        private static Brush Solid(Color c)
        {
            var b = new SolidColorBrush(c);
            b.Freeze();
            return b;
        }

        private static Geometry Outline(IEnumerable<NavPoly> list)
        {
            var g = new StreamGeometry { FillRule = FillRule.Nonzero };
            using (StreamGeometryContext c = g.Open())
                foreach (NavPoly p in list)
                {
                    c.BeginFigure(p.Corners[0], true, true);
                    c.PolyLineTo(p.Corners.Skip(1).ToArray(), true, false);
                }
            g.Freeze();
            return g;
        }

        public void Build()
        {
            floor.Clear();
            double step = Math.Max(1, high - low);
            // Low floor first, so the higher floor covers it.
            foreach (var g in polys.Where(p => p.Height <= limit).GroupBy(p => Math.Min(Shades - 1, (int)((p.Height - low) / step * Shades))))
                foreach (var s in g.GroupBy(p => p.Removed ? 4 : p.State))
                    floor.Add(Tuple.Create(Fills[s.Key][g.Key], Outline(s)));
            Mark();
        }

        private void Mark()
        {
            chosen = Outline(polys.Where(p => p.Selected && p.Height <= limit));
            InvalidateVisual();
            Changed?.Invoke();
        }

        private Point ToMap(Point p) => new Point((p.X - offset.X) / scale, (p.Y - offset.Y) / scale);

        private Point ToView(Point p) => new Point(p.X * scale + offset.X, p.Y * scale + offset.Y);

        protected override void OnRender(DrawingContext dc)
        {
            dc.DrawRectangle(Back, null, new Rect(RenderSize));
            if (polys.Count == 0)
                return;
            dc.PushTransform(new MatrixTransform(scale, 0, 0, scale, offset.X, offset.Y));
            var edge = new Pen(Back, .8 / scale);
            foreach (var f in floor)
                dc.DrawGeometry(f.Item1, edge, f.Item2);
            dc.DrawGeometry(Chosen, new Pen(Brushes.White, 1.4 / scale), chosen);
            dc.Pop();
            var drop = new Pen(Label, 1) { DashStyle = DashStyles.Dot };
            foreach (var l in links)
                dc.DrawLine(drop, ToView(l.Item2), ToView(l.Item3));
            var joined = new Pen(Joined, 3);
            foreach (var j in Joins)
            {
                Point a = ToView(j.Item1.Middle), b = ToView(j.Item2.Middle);
                dc.DrawLine(joined, a, b);
                dc.DrawEllipse(Joined, null, a, 5, 5);
                dc.DrawEllipse(Joined, null, b, 5, 5);
            }
            foreach (NavPoint p in points.Where(p => p.Height <= limit + 200))
            {
                bool bad = p.State == "off" || p.State == "trap", start = p.Kind.Contains("start");
                double r = start ? 3 : 5;
                dc.DrawEllipse(bad ? Bad : start ? Good : Goal, new Pen(Back, 1), ToView(p.At), bad ? r + 1.5 : r, bad ? r + 1.5 : r);
            }
            if (framing)
                dc.DrawRectangle(null, new Pen(Brushes.White, 1) { DashStyle = DashStyles.Dash }, new Rect(press, last));
        }

        protected override void OnMouseWheel(MouseWheelEventArgs e)
        {
            Point at = e.GetPosition(this), map = ToMap(at);
            scale *= e.Delta > 0 ? 1.25 : .8;
            offset = new Vector(at.X - map.X * scale, at.Y - map.Y * scale);
            InvalidateVisual();
            e.Handled = true;
        }

        protected override void OnMouseDown(MouseButtonEventArgs e)
        {
            Focus();
            press = last = e.GetPosition(this);
            moving = e.ChangedButton != MouseButton.Left;
            CaptureMouse();
            e.Handled = true;
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            Point now = e.GetPosition(this);
            if (IsMouseCaptured && moving)
                offset += now - last;
            else if (IsMouseCaptured && (now - press).Length > 4)
                framing = true;
            else
            {
                NavPoint p = points.FirstOrDefault(q => (ToView(q.At) - now).Length < 7);
                ToolTip = p?.Text;
                return;
            }
            last = now;
            InvalidateVisual();
        }

        protected override void OnMouseUp(MouseButtonEventArgs e)
        {
            if (!IsMouseCaptured)
                return;
            ReleaseMouseCapture();
            if (!moving)
            {
                bool add = !Keyboard.Modifiers.HasFlag(ModifierKeys.Control);
                if (framing)
                {
                    var box = new Rect(ToMap(press), ToMap(e.GetPosition(this)));
                    foreach (NavPoly p in polys.Where(p => p.Height <= limit && p.Corners.All(box.Contains)))
                        p.Selected = add;
                }
                else
                {
                    Point at = ToMap(e.GetPosition(this));
                    NavPoly hit = polys.LastOrDefault(p => p.Height <= limit && Inside(p.Corners, at));
                    if (hit != null)
                        hit.Selected = !hit.Selected;
                }
            }
            moving = framing = false;
            Mark();
        }

        private static bool Inside(Point[] c, Point p)
        {
            bool on = false;
            for (int i = 0, j = c.Length - 1; i < c.Length; j = i++)
                if (c[i].Y > p.Y != c[j].Y > p.Y && p.X < (c[j].X - c[i].X) * (p.Y - c[i].Y) / (c[j].Y - c[i].Y) + c[i].X)
                    on = !on;
            return on;
        }
    }
}
