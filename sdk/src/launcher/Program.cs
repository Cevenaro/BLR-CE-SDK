using System;
using System.IO;
using System.Reflection;
using System.Runtime.CompilerServices;

namespace BlrSdk
{
    /// <summary>Opens the SDK window without the editor.</summary>
    internal static class Program
    {
        [STAThread]
        private static void Main(string[] args)
        {
            AppDomain.CurrentDomain.AssemblyResolve += (s, e) =>
            {
                string file = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "bin", new AssemblyName(e.Name).Name + ".dll");
                return File.Exists(file) ? Assembly.LoadFrom(file) : null;
            };
            Run(args.Length > 0 ? args[0] : "Maps");
        }

        // The DLL is loaded when this function is compiled, after the handler above is in place.
        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Run(string page)
        {
            SdkWindow.RunAlone(page);
        }
    }
}
