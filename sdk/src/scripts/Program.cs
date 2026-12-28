// Decompiles the script classes of uncompressed packages.
// BlrScripts <output folder> <package> [<package> ...]
// Writes <output folder>\<package>\<class>.uc and one line for each class to the console: package, class, parent, file.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using UELib;
using UELib.Core;

internal static class Program
{
    private static int Main(string[] args)
    {
        if (args.Length < 2)
        {
            Console.Error.WriteLine("BlrScripts <output folder> <package> [<package> ...]");
            return 2;
        }
        Console.OutputEncoding = new UTF8Encoding(false);
        TextWriter output = Console.Out;
        // The library writes its own messages to the console.
        Console.SetOut(TextWriter.Null);
        string home = AppDomain.CurrentDomain.BaseDirectory;
        var natives = new NativesTablePackage();
        natives.LoadPackage(Path.Combine(home, "NativesTableList_UDK-2012-05"));
        UnrealConfig.SuppressSignature = true;
        int failed = 0;
        foreach (string path in args.Skip(1))
        {
            string name = Path.GetFileNameWithoutExtension(path);
            try
            {
                Decompile(path, name, Path.Combine(args[0], name), natives, output);
            }
            catch (Exception ex)
            {
                failed++;
                output.WriteLine("error\t{0}\t\t{1}", name, Line(ex));
            }
        }
        output.Flush();
        return failed == 0 ? 0 : 1;
    }

    private static void Decompile(string path, string name, string folder, NativesTablePackage natives, TextWriter output)
    {
        UnrealConfig.VariableTypes = new Dictionary<string, Tuple<string, UELib.Types.PropertyType>>();
        UnrealPackage package = UnrealLoader.LoadPackage(path);
        package.NTLPackage = natives;
        package.InitializePackage();
        // Default properties keep no array types, so the library takes them from this table.
        foreach (UArrayProperty array in package.Objects.OfType<UArrayProperty>())
        {
            UProperty inner = array.InnerProperty;
            if (inner == null)
                continue;
            string key = array.Name;
            if (!UnrealConfig.VariableTypes.ContainsKey(key))
                UnrealConfig.VariableTypes.Add(key, Tuple.Create(array.GetPath(), inner.Type));
        }
        Directory.CreateDirectory(folder);
        foreach (UClass cls in package.Objects.OfType<UClass>().Where(c => c.ExportTable != null).OrderBy(c => c.Name.ToString()))
        {
            string file = Path.Combine(folder, cls.Name + ".uc");
            string text, note = "class";
            try
            {
                text = cls.ScriptText != null && cls.ScriptText.ScriptText.Length > 0 ? cls.ScriptText.ScriptText : cls.Decompile();
            }
            catch (Exception ex)
            {
                note = "error";
                text = "// The class does not decompile: " + Line(ex) + "\r\n";
            }
            File.WriteAllText(file, text.Replace("Class<", "class<"), new UTF8Encoding(false));
            output.WriteLine("{0}\t{1}\t{2}\t{3}", note, name, cls.Name, cls.Super == null ? "" : cls.Super.Name.ToString());
        }
    }

    private static string Line(Exception ex)
    {
        return (ex.GetType().Name + ": " + ex.Message).Replace('\r', ' ').Replace('\n', ' ').Replace('\t', ' ');
    }
}
