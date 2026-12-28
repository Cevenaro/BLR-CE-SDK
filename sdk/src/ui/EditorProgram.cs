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
            StreamingClasses = 0x145401878, StreamingClassCount = 0x145401880, Names = 0x1453545C0, LandscapeMoved = 0x14122B100,
            MakeCollision = 0x14121C0A0, LockData = 0x14010B640, UnlockData = 0x1400D25E0, CollideLayers = 0x141214770;
        private const int NamePart = 0x48, NameText = 0x14;
        private const string UnknownBuild = "This build of the editor is unknown, so the SDK cannot make levels in it.";
        private const int Built = 0x5728dbd1, ExecPart = 0x60, LevelPart = 0x90, ActorsPart = 0x60, ClassPart = 0x50,
            LandscapeParts = 0x268, HeightMap = 0x2B0, MipsPart = 0x12C;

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

        [UnmanagedFunctionPointer(CallingConvention.Winapi)]
        private delegate void Moved(IntPtr actor, int finished);

        [UnmanagedFunctionPointer(CallingConvention.Winapi)]
        private delegate IntPtr Lock(IntPtr data, int mode);

        [UnmanagedFunctionPointer(CallingConvention.Winapi)]
        private delegate void Unlock(IntPtr data);

        [UnmanagedFunctionPointer(CallingConvention.Winapi)]
        private delegate void Layers(IntPtr part);

        [UnmanagedFunctionPointer(CallingConvention.Winapi)]
        private delegate void Collide(IntPtr part, IntPtr heights, int left, int top, int right, int bottom, int bounds, int again);

        [UnmanagedFunctionPointer(CallingConvention.Winapi, CharSet = CharSet.Unicode)]
        private delegate IntPtr AddLevel(string name, IntPtr type);

        /// <summary>The editor lists its package files only when it starts. This adds a new file to that list.</summary>
        public static bool Register(string path)
        {
            if (!IsKnownBuild())
                return false;
            IntPtr files = Marshal.ReadIntPtr(At(PackageFiles));
            if (files == IntPtr.Zero)
                return false;
            IntPtr add = Marshal.ReadIntPtr(Marshal.ReadIntPtr(files), IntPtr.Size);
            if (add != At(AddPackageFile))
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
            IntPtr exec = IntPtr.Add(Marshal.ReadIntPtr(At(Engine)), ExecPart);
            IntPtr run = Marshal.ReadIntPtr(Marshal.ReadIntPtr(exec));
            return Marshal.GetDelegateForFunctionPointer<Exec>(run)(exec, text, Marshal.ReadIntPtr(At(Log))) != 0;
        }

        /// <summary>Clears the selection without the question that the editor asks for more than 500 actors.</summary>
        public static void SelectNone()
        {
            if (!IsKnownBuild())
                throw new InvalidOperationException(UnknownBuild);
            Marshal.GetDelegateForFunctionPointer<Deselect>(At(SelectNoneAt))(
                Marshal.ReadIntPtr(At(Engine)), 1, 1, 0);
        }

        /// <summary>Gives the WorldInfo of the open level the properties of a text. The import of a level ignores them.</summary>
        public static void SetWorldInfo(string text)
        {
            if (!IsKnownBuild())
                throw new InvalidOperationException(UnknownBuild);
            IntPtr level = Marshal.ReadIntPtr(Marshal.ReadIntPtr(At(World)), LevelPart);
            IntPtr info = Marshal.ReadIntPtr(Marshal.ReadIntPtr(level, ActorsPart));
            Marshal.GetDelegateForFunctionPointer<Import>(At(ImportProperties))(info, text, Marshal.ReadIntPtr(info, ClassPart), info, info,
                Marshal.ReadIntPtr(At(Warnings)), 0, -1, IntPtr.Zero);
        }

        /// <summary>Makes the collision and the materials of the landscapes of the open level. The import of a level does neither, and
        /// the editor stops when it saves or opens a level with such a landscape.</summary>
        public static void FinishLandscapes()
        {
            if (!IsKnownBuild())
                throw new InvalidOperationException(UnknownBuild);
            IntPtr level = Marshal.ReadIntPtr(Marshal.ReadIntPtr(At(World)), LevelPart), actors = Marshal.ReadIntPtr(level, ActorsPart);
            for (int i = 0; i < Marshal.ReadInt32(level, ActorsPart + 8); i++)
            {
                IntPtr actor = Marshal.ReadIntPtr(actors, i * 8);
                if (actor == IntPtr.Zero || NameOf(Marshal.ReadIntPtr(actor, ClassPart)) != "Landscape")
                    continue;
                IntPtr parts = Marshal.ReadIntPtr(actor, LandscapeParts);
                int count = Marshal.ReadInt32(actor, LandscapeParts + 8);
                for (int k = 0; k < count; k++)
                    CollideWith(Marshal.ReadIntPtr(parts, k * 8));
                Marshal.GetDelegateForFunctionPointer<Moved>(At(LandscapeMoved))(actor, 1);
                for (int k = 0; k < count; k++)     // the holes
                    Marshal.GetDelegateForFunctionPointer<Layers>(At(CollideLayers))(Marshal.ReadIntPtr(parts, k * 8));
            }
        }

        // The property window does the same after a change of CollisionMipLevel.
        private static void CollideWith(IntPtr part)
        {
            IntPtr mips = Marshal.ReadIntPtr(Marshal.ReadIntPtr(part, HeightMap), MipsPart), heights = Marshal.ReadIntPtr(mips);
            IntPtr data = Marshal.GetDelegateForFunctionPointer<Lock>(At(LockData))(heights, 1);
            Marshal.GetDelegateForFunctionPointer<Collide>(At(MakeCollision))(part, data, 0, 0, int.MaxValue, int.MaxValue, 1, 1);
            Marshal.GetDelegateForFunctionPointer<Unlock>(At(UnlockData))(heights);
        }

        private static string NameOf(IntPtr thing)
        {
            IntPtr names = Marshal.ReadIntPtr(At(Names));
            return Marshal.PtrToStringAnsi(Marshal.ReadIntPtr(names, Marshal.ReadInt32(thing, NamePart) * 8) + NameText);
        }

        /// <summary>Asks to save the changed levels, as File > Open does. False when the user cancels.</summary>
        public static bool SaveChanges()
        {
            if (!IsKnownBuild())
                throw new InvalidOperationException(UnknownBuild);
            return Marshal.GetDelegateForFunctionPointer<SaveDirty>(At(SaveDirtyAt))(1, 1, 0, 0) != 0;
        }

        /// <summary>Saves the open level into a file, as File > Save As does after its dialog.</summary>
        public static bool SaveLevel(string file)
        {
            return WithText(file, name => Marshal.GetDelegateForFunctionPointer<SaveMap>(At(SaveMapFile))(
                Marshal.ReadIntPtr(At(World)), name, 0)) != 0;
        }

        /// <summary>Opens a level, as File > Open does after its dialog. With `template` the level has no file, as after File > New. The
        /// command MAP LOAD does not release a level that an open Kismet window shows, and then the editor stops.</summary>
        public static void OpenLevel(string file, bool template = false)
        {
            WithText(file, name =>
            {
                Marshal.GetDelegateForFunctionPointer<LoadMap>(At(LoadMapFile))(name, template ? 1 : 0);
                return 1;
            });
        }

        /// <summary>Adds a saved level to the open level, as Level > Import Level does. The game loads it together with the open level.</summary>
        public static void AddSublevel(string name)
        {
            if (!IsKnownBuild())
                throw new InvalidOperationException(UnknownBuild);
            Marshal.GetDelegateForFunctionPointer<Prepare>(At(FindStreamingClasses))();
            IntPtr classes = Marshal.ReadIntPtr(At(StreamingClasses));
            for (int i = 0; i < Marshal.ReadInt32(At(StreamingClassCount)); i++)
            {
                IntPtr type = Marshal.ReadIntPtr(classes, i * 8);
                if (NameOf(type) != "LevelStreamingAlwaysLoaded")
                    continue;
                if (Marshal.GetDelegateForFunctionPointer<AddLevel>(At(AddLevelToWorld))(name, type) != IntPtr.Zero)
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

        private static readonly IntPtr Start = Process.GetCurrentProcess().MainModule.BaseAddress;

        /// <summary>The constants are for the load address `Base`. Windows can load the program at another one.</summary>
        private static IntPtr At(long address)
        {
            return new IntPtr(Start.ToInt64() + address - Base);
        }

        private static bool IsKnownBuild()
        {
            return Marshal.ReadInt32(Start, Marshal.ReadInt32(Start, 0x3C) + 8) == Built;
        }
    }
}
