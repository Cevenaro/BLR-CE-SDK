using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

namespace BlrSdk
{
    /// <summary>Makes levels in the editor from the texts that the service writes for a map of a game. The order: Make, then the service
    /// adds the Kismet to the saved files, then Open.</summary>
    internal static class LevelMaker
    {
        // Each game mode loads these sublevels. The others belong to one mode only.
        private static readonly string[] Always = { "_pathing", "_spawns", "_audio" };

        /// <summary>`levels`: the main level first, each with name, text, world and file. `template`: an empty level. `files`: the new
        /// packages. Runs on the thread of the editor windows.</summary>
        public static string Make(object[] levels, string template, IEnumerable<string> files)
        {
            if (levels.Length == 0)
                throw new InvalidOperationException("The map has no levels.");
            foreach (string f in files)
                EditorProgram.Register(f);
            foreach (object level in levels)
            {
                string file = level.Text("file");
                EditorProgram.OpenLevel(template, true);
                EditorProgram.Command("MAP IMPORTADD FILE=\"" + level.Text("text") + "\"");
                EditorProgram.SetWorldInfo(level.Text("world"));
                EditorProgram.FinishLandscapes();
                // The import leaves all actors selected, and the editor would ask about so many.
                EditorProgram.SelectNone();
                EditorProgram.Command("MAP REBUILD ALLVISIBLE");
                if (!EditorProgram.SaveLevel(file) || !File.Exists(file))
                    throw new InvalidOperationException("The editor did not save the level " + level.Text("name") + ".");
                EditorProgram.Register(file);
            }
            return "The editor saved " + levels.Length + " levels.";
        }

        /// <summary>Opens the main level with the sublevels of each game mode. Runs on the thread of the editor windows.</summary>
        public static string Open(object[] levels)
        {
            string main = levels[0].Text("file");
            EditorProgram.OpenLevel(main);
            string[] parts = levels.Skip(1).Select(l => l.Text("name"))
                .Where(n => Always.Any(end => n.EndsWith(end, StringComparison.OrdinalIgnoreCase))).ToArray();
            foreach (string name in parts)
                EditorProgram.AddSublevel(name);
            if (parts.Length > 0 && !EditorProgram.SaveLevel(main))
                throw new InvalidOperationException("The editor did not save the level " + levels[0].Text("name") + ".");
            return "The editor has the level " + levels[0].Text("name") + " open.";
        }
    }
}
