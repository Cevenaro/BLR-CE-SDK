# BLR SDK

The BLR SDK adds modding tools to the Blacklight: Retribution community editor. It works with two versions of the game: 1.40 and 3.02.

- Bake a map for 1.40, 3.02 or both, and play it, from the menu of the editor.
- Open a finished map of a game as a level that you can change.
- Import textures, materials, meshes, effects and sounds from the game packages into the editor.
- Port finished assets from one game to the other, with their shaders.
- Export your own assets as a new package for a game.
- Read, search and compare the UnrealScript code of both games.
- Look at the navigation mesh of a map, and repair it.
- Use all of this from an AI assistant with the MCP server.

The SDK does not change the files of the editor. It never changes the shader cache of a game. It contains no game content: it reads your own copies of the games.

## Install

1. Close the editor.
2. Extract the zip into the folder of the community editor. This is the folder with `Binaries`, `Engine` and `FoxGame`.
3. Start the editor. After some seconds, the menu bar has the entry **BLR SDK**.
4. Open **BLR SDK > Settings** and check the folders of the games.

You need the folder of a game for its bakes. Without the folder, the menu rows for this game are grey.

A bake needs 6 GB of free disk space. 16 GB of memory is the minimum for a large map.

`SDK\BLR SDK.exe` opens the same tools without the editor.

To remove the SDK, delete `Binaries\Win64\DINPUT8.dll` and the folder `SDK`. Your bakes and ports are in the folder `SDK` too, so copy them first.

## Bake a map

1. Save the map in `FoxGame\Content\Maps`.
2. Select **BLR SDK > Bake map for 1.40**, **Bake map for 3.02** or **Bake map for both games**.
3. Read the report on the page **Maps**. It lists each problem, for example a missing shader.
4. Select **Play map in 1.40** or **Play map in 3.02**. The SDK copies the map into the game and starts it.

The result is in `SDK\builds\<map>\<game>`. The zip in this folder is ready for other players.

- 1.40 gets a DLC folder with the map, a preview picture, a map list entry and a hash list for the server.
- 3.02 gets the map files and a playlist file for BLRevive servers.

A bake uses shaders and game data only from the target game. If the target game has no shader for a material, the bake takes the shader from the editor, and then from the other game. All new shaders go into the package of the map.

## Open a game map

1. Select **BLR SDK > Open a game map**.
2. Select the game and the map.
3. Select **Open in the editor**. The SDK copies the missing assets, makes the level and its sublevels, and opens the level.
4. Build the lighting. For bots, select **Build > AI Paths** too.
5. Select **File > Save All Levels (Force)**. The paths are in the sublevel `_pathing`, and **Save Current Level** saves only the main level.

The new level has the name of the map and `_From140` or `_From302`, for example `HeloDeck_From140`. The original map does not change.

The level has the meshes, lights, decals, effects, sounds, volumes, spawns, objectives and map settings of the original. A finished map has no Kismet source, so doors, alarms and other scripted parts do not work until you make them again. The old terrain type and the links to prefabs are also missing. The report on the page lists everything that the SDK left out.

**Make it again** makes a new level from the game. The SDK first copies your level into `SDK\backup`.

## Repair the colours of a 3.02 map

A map from 1.40 can have a pink and green road or a plain white floor in 3.02. The 3.02 game then lacks the shaders of these materials.

1. Open **BLR SDK > Open a game map** and select Blacklight 3.02.
2. Select the map and **Add missing shaders**.

The SDK converts the shaders from the 1.40 game for DirectX 9 and DirectX 11. It writes them into small packages next to the map, for example `Dropzone2_LOC_INT.upk`. The game loads such a package before the map. The map and the shader caches of the game do not change. **Remove** on the page **Settings** deletes the packages.

## Import from a game

1. Open **BLR SDK > Package browser**.
2. Select a game and a package, or search in all packages.
3. Mark the assets. The box at the top of the list marks all of them.
4. Select **Import into the editor**.

The import also copies everything that the assets use. New packages are in `FoxGame\Content\Imported`. A material keeps its id, so a bake uses the original shader of the game.

The games do not keep the graph of a material. An imported material shows its textures and parameters, but not the original nodes. Make a material instance to change its parameters. If you change the graph, the editor compiles a new shader from your graph.

## Port between the games

1. Open **BLR SDK > Asset porter**.
2. Select the source, mark the assets and select the target.
3. Select **Preview** for a report, or **Port** for a new package.

The result is in `SDK\ports\<name>\<game>`.

To export your own assets, select them in the Content Browser of the editor. Then right-click and select **Export to 1.40** or **Export to 3.02**.

## Navigation

Bots walk only on the navigation mesh. For your own map, place a Pylon and select **Build > AI Paths** in the editor.

The page **Navigation** shows the mesh of any map from above. Orange floor has no way to the main floor. You can connect two polygons, remove floor, save a repaired copy and install it. The original file comes back when you remove the files of the SDK on the page **Settings**.

Test a repaired mesh with bots. The mesh does not know about invisible walls.

## MCP server

Add this to the MCP configuration of your AI assistant, with your own path:

```json
{
  "mcpServers": {
    "blr-ce": {
      "command": "C:\\CommunityEditor\\SDK\\backend\\blrsdk.exe",
      "args": ["mcp"]
    }
  }
}
```

The server controls the open editor and has a tool for each function of the SDK.

## Command line

`SDK\backend\blrsdk.exe` runs each command without a window. Start it without parameters for the list.

```
blrsdk.exe bake map=COMP_MyMap targets=["1.40","3.02"]
```

## Known limits

- The editor closes with an error on some PCs. The editor does this without the SDK too. Your saved files are correct.
- The SDK does not port landscape layer info objects to 1.40. This version has no such class.
- A map in 1.40 needs the same files on the server and on each client.

## Build from source

You need Python 3.12 or newer, the .NET SDK 6 or newer, Visual Studio with the C++ tools, and the community editor.

```
python -m pip install -r backend/requirements.txt pyinstaller
python tools/pack.py --editor "C:\CommunityEditor"
```

The zip is in `dist`.

| Folder | Content |
|---|---|
| `src/loader` | `DINPUT8.dll`. It loads the SDK into the editor, and corrects faults of the editor in memory. |
| `src/ui` | `BlrSdk.dll`. The menu, the windows and the connection to the editor. |
| `src/launcher` | `BLR SDK.exe`. The same windows without the editor. |
| `src/scripts` | `BlrScripts.exe`. The decompiler, with UELib. |
| `backend/texport` | Reads and writes packages, textures, meshes, materials and shader caches of both games. |
| `backend/blrsdk` | The service: bakes, imports, ports, checks and installs. |
| `backend/cemcp` | The MCP server. |
