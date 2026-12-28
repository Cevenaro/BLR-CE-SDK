using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;

namespace BlrSdk
{
    /// <summary>Functions of the editor program that its .NET interface does not have. The addresses are good for one build only.</summary>
    internal static class EditorProgram
    {
        private const long Base = 0x140000000, PackageFiles = 0x145249AA0, AddPackageFile = 0x1401851D0, Engine = 0x14540ECA0, Log = 0x1451A0018,
            World = 0x145381D48, SaveMapFile = 0x1416D31D0, LoadMapFile = 0x1416D9750, SelectNoneAt = 0x141B212C0, SaveDirtyAt = 0x1416D9D40,
            Warnings = 0x14521B3E8, ImportProperties = 0x141BFF480, AddLevelToWorld = 0x1416C5A10, FindStreamingClasses = 0x1416C53F0,
            StreamingClasses = 0x145401878, StreamingClassCount = 0x145401880, Names = 0x1453545C0;
        private const int NamePart = 0x48, NameText = 0x14;
        private const string UnknownBuild = "This build of the editor is unknown, so the SDK cannot make levels in it.";
        private const int Built = 0x5728dbd1, ExecPart = 0x60, LevelPart = 0x90, ActorsPart = 0x60, ClassPart = 0x50;

        [UnmanagedFunctionPointer(CallingConvention.Winapi, CharSet = CharSet.Unicode)]
        private delegate int AddPackage(IntPtr files, string path, int replace, int warn);

        [UnmanagedFunctionPointer(CallingConvention.Winapi, CharSet = CharSet.Unicode)]
        private delegate int Exec(IntPtr part, string command, IntPtr log);

        [UnmanagedFunctionPointer(CallingConvention.Winapi, CharSet = CharSet.Unicode)]
        private delegate IntPtr Import(IntPtr data, string text, IntPtr type, IntPtr root, IntPtr outer, IntPtr warnings, int depth, int line,
            IntPtr graph);

        [UnmanagedFunctionPointer(CallingConvention.Winapi)]
        private delegate int SaveDirty(int ask, int levels, int packages, int later);

        [UnmanagedFunctionPointer(CallingConvention.Winapi)]
        private delegate void Deselect(IntPtr engine, int notify, int surfaces, int ask);

        [UnmanagedFunctionPointer(CallingConvention.Winapi)]
        private delegate int SaveMap(IntPtr world, IntPtr file, int recent);

        [UnmanagedFunctionPointer(CallingConvention.Winapi)]
        private delegate void LoadMap(IntPtr file, int template);

        [UnmanagedFunctionPointer(CallingConvention.Winapi)]
        private delegate void Prepare();

        [UnmanagedFunctionPointer(CallingConvention.Winapi, CharSet = CharSet.Unicode)]
        private delegate IntPtr AddLevel(string name, IntPtr type);

        /// <summary>The editor lists its package files only when it starts. This adds a new file to that list.</summary>
        public static bool Register(string path)
        {
            if (!IsKnownBuild())
                return false;
            IntPtr files = Marshal.ReadIntPtr(new IntPtr(PackageFiles));
            if (files == IntPtr.Zero)
                return false;
            IntPtr add = Marshal.ReadIntPtr(Marshal.ReadIntPtr(files), IntPtr.Size);
            if (add.ToInt64() != AddPackageFile)
                return false;
            string content = Path.GetFullPath(Path.Combine(Paths.Editor, "FoxGame"));
            string full = Path.GetFullPath(path);
            if (full.StartsWith(content, StringComparison.OrdinalIgnoreCase))
                full = @"..\..\FoxGame" + full.Substring(content.Length);
            Marshal.GetDelegateForFunctionPointer<AddPackage>(add)(files, full, 0, 0);
            return true;
        }

        /// <summary>Runs a console command of the editor. False when no part of the editor knows it.</summary>
        public static bool Command(string text)
        {
            if (!IsKnownBuild())
                throw new InvalidOperationException(UnknownBuild);
            IntPtr exec = IntPtr.Add(Marshal.ReadIntPtr(new IntPtr(Engine)), ExecPart);
            IntPtr run = Marshal.ReadIntPtr(Marshal.ReadIntPtr(exec));
            return Marshal.GetDelegateForFunctionPointer<Exec>(run)(exec, text, Marshal.ReadIntPtr(new IntPtr(Log))) != 0;
        }

        /// <summary>Clears the selection without the question that the editor asks for more than 500 actors.</summary>
        public static void SelectNone()
        {
            if (!IsKnownBuild())
                throw new InvalidOperationException(UnknownBuild);
            Marshal.GetDelegateForFunctionPointer<Deselect>(new IntPtr(SelectNoneAt))(
                Marshal.ReadIntPtr(new IntPtr(Engine)), 1, 1, 0);
        }

        /// <summary>Gives the WorldInfo of the open level the properties of a text. The import of a level ignores them.</summary>
        public static void SetWorldInfo(string text)
        {
            if (!IsKnownBuild())
                throw new InvalidOperationException(UnknownBuild);
            IntPtr level = Marshal.ReadIntPtr(Marshal.ReadIntPtr(new IntPtr(World)), LevelPart);
            IntPtr info = Marshal.ReadIntPtr(Marshal.ReadIntPtr(level, ActorsPart));
            Marshal.GetDelegateForFunctionPointer<Import>(new IntPtr(ImportProperties))(info, text, Marshal.ReadIntPtr(info, ClassPart), info, info,
                Marshal.ReadIntPtr(new IntPtr(Warnings)), 0, -1, IntPtr.Zero);
        }

        /// <summary>Asks to save the changed levels, as File > Open does. False when the user cancels.</summary>
        public static bool SaveChanges()
        {
            if (!IsKnownBuild())
                throw new InvalidOperationException(UnknownBuild);
            return Marshal.GetDelegateForFunctionPointer<SaveDirty>(new IntPtr(SaveDirtyAt))(1, 1, 0, 0) != 0;
        }

        /// <summary>Saves the open level into a file, as File > Save As does after its dialog.</summary>
        public static bool SaveLevel(string file)
        {
            return WithText(file, name => Marshal.GetDelegateForFunctionPointer<SaveMap>(new IntPtr(SaveMapFile))(
                Marshal.ReadIntPtr(new IntPtr(World)), name, 0)) != 0;
        }

        /// <summary>Opens a level, as File > Open does after its dialog.</summary>
        public static void OpenLevel(string file)
        {
            WithText(file, name =>
            {
                Marshal.GetDelegateForFunctionPointer<LoadMap>(new IntPtr(LoadMapFile))(name, 0);
                return 1;
            });
        }

        /// <summary>Adds a saved level to the open level, as Level > Import Level does. The game loads it together with the open level.</summary>
        public static void AddSublevel(string name)
        {
            if (!IsKnownBuild())
                throw new InvalidOperationException(UnknownBuild);
            Marshal.GetDelegateForFunctionPointer<Prepare>(new IntPtr(FindStreamingClasses))();
            IntPtr classes = Marshal.ReadIntPtr(new IntPtr(StreamingClasses)), names = Marshal.ReadIntPtr(new IntPtr(Names));
            for (int i = 0; i < Marshal.ReadInt32(new IntPtr(StreamingClassCount)); i++)
            {
                IntPtr type = Marshal.ReadIntPtr(classes, i * 8), entry = Marshal.ReadIntPtr(names, Marshal.ReadInt32(type, NamePart) * 8);
                if (Marshal.PtrToStringAnsi(entry + NameText) != "LevelStreamingAlwaysLoaded")
                    continue;
                if (Marshal.GetDelegateForFunctionPointer<AddLevel>(new IntPtr(AddLevelToWorld))(name, type) != IntPtr.Zero)
                    return;
                break;
            }
            throw new InvalidOperationException("The editor did not add the level " + name + ".");
        }

        // The engine takes its string type: a pointer to the text, the used length and the reserved length.
        private static int WithText(string text, Func<IntPtr, int> run)
        {
            if (!IsKnownBuild())
                throw new InvalidOperationException(UnknownBuild);
            IntPtr chars = Marshal.StringToHGlobalUni(text), name = Marshal.AllocHGlobal(16);
            try
            {
                Marshal.WriteIntPtr(name, chars);
                Marshal.WriteInt32(name, 8, text.Length + 1);
                Marshal.WriteInt32(name, 12, text.Length + 1);
                return run(name);
            }
            finally
            {
                Marshal.FreeHGlobal(name);
                Marshal.FreeHGlobal(chars);
            }
        }

        private static bool IsKnownBuild()
        {
            IntPtr start = Process.GetCurrentProcess().MainModule.BaseAddress;
            return start.ToInt64() == Base && Marshal.ReadInt32(start, Marshal.ReadInt32(start, 0x3C) + 8) == Built;
        }
    }
}
