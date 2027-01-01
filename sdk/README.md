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
4. Open **BLR SDK > Settings** and check the folders of the games. Select the folder with `Binaries` and `FoxGame`. In some copies of 1.40 this is the folder `Live`.

To update the SDK:

1. Close the editor and the AI assistants that use the MCP server of the SDK. They keep files open, and Windows then skips these files.
2. Delete the folder `SDK\backend`. If Windows cannot delete it, a program still uses it.
3. Extract the new zip over the old files. Your settings, bakes and ports stay.

You need the folder of a game for its bakes. Without the folder, the menu rows for this game are grey.

A bake needs 6 GB of free disk space. 16 GB of memory is the minimum for a large map.

`SDK\BLR SDK.exe` opens the same tools without the editor.

The zip also has four packages in `FoxGame\Content\Packages`. Assets of the Steam release use them, but the release does not have them.

To remove the SDK, delete `Binaries\Win64\DINPUT8.dll` and the folder `SDK`. Your bakes and ports are in the folder `SDK` too, so copy them first.

## Bake a map

1. Save the map in `FoxGame\Content\Maps`.
2. Select **BLR SDK > Bake map for 1.40**, **Bake map for 3.02** or **Bake map for both games**.
3. Read the report on the page **Maps**. It lists each problem, for example a missing shader.
4. Select **Play map in 1.40** or **Play map in 3.02**. The SDK copies the map into the game and starts it. The game opens the lobby of the map first. Press **BEGIN GAME** there.

One bake contains all game modes of the map. Each mode needs its sublevel, for example `MyMap_CTF` with the flags:

| Sublevel | Modes |
| --- | --- |
| `_Spawns` | TDM, DM, KC, LTS (in 1.40 also CTDM and LMS) |
| `_LMS` | LMS in 3.02 |
| `_CTF` | CTF |
| `_Domination` | CP |
| `_TKOTH` | TKOTH |
| `_SND` | SND |
| `_Netwar` | EOTS, only in 1.40 |
| `_PL` | PL, only in 1.40 |

`_Audio` and `_Pathing` load in every mode. **Play mode** on the Maps page sets only the mode that **Play** starts.

In 3.02, **Play** starts a local BLRevive server and joins it. The server ends when you close the game. This needs BLRevive with its module `server-utils` in the game folder. The SDK does not contain BLRevive: install it with [BLREdit](https://github.com/HALOMAXX/BLREdit/releases). Your BLRevive settings do not change. The SDK writes its own settings file for the server and deletes it as soon as the server runs.

A 3.02 server skips these map names in a playlist: Alley, COMP_HeavyMetal, COMP_Nuken, COMP_Piledriver, COMP_Vortex, Dropzone, Dropzone2, Nuken, OffShore and Slumlord. Save such a map under another name.

Below these buttons is **Your baked map**, with one row for each game:

- **Add to my game** copies the bake into the game folder. A map that changed after the bake is baked again first. The game must be closed.
- **Remove** takes the map out of the game folder. The bake stays in the SDK folder.
- **Show the zip** marks the zip for other players. They extract it into their game folder, the folder with `Binaries` and `FoxGame`. The server needs the same files.

A bake for 3.02 goes only into 3.02, and a bake for 1.40 only into 1.40. A button is gray when the game folder is not set or the map has no bake for that game. The text of the button says why.

The result of a bake is in `SDK\builds\<map>\<game>`.

- 1.40 gets a DLC folder with the map, a preview picture, a map list entry and a hash list for the server.
- 3.02 gets the map files and a playlist file for BLRevive servers.

A bake uses shaders and game data only from the target game. If the target game has no shader for a material, the bake takes the shader from the editor, and then from the other game. All new shaders go into the package of the map.

### Mod zip for 1.40

**Mod zip for 1.40** on the Maps page packs the last 1.40 bake as one file for the community site. Players and servers use the same file.

1. Bake the map for 1.40.
2. Fill in the name, the id, the author and the version. The author is your player name in the game. The SDK stores them for the next time.
3. Select **Make the mod zip**. The SDK writes `SDK\builds\<map>\mod\<id>-<version>.zip` and checks it.

Keep the same id in every version of the map, and give each new version a higher number.

| In the zip | Content |
| --- | --- |
| `mod.json` | The id, name, version and author, the maps with their modes, and the size and SHA-256 of each file |
| `files/` | The packages and textures of the map, and a `FoxMapInfo.ini` with only the map |

The zip has no script package and no settings files, because a map mod cannot change the game. It works only with a launcher and a server that support map mods. For a copy by hand, use **Show the zip**.

A mod zip cannot contain sound banks. If a map has its own bank, the SDK names the bank that is missing.

The same check runs from the command line: `blrsdk.exe check_mod_zip file=<zip>`. It does not test the kinds of the objects in the packages. The launcher tests these before a map goes on the list of approved mods, so it can still refuse a map.

### Publish to the community site

**Publish to the community site** on the Maps page makes the mod zip and sends it for review.

1. Select **Sign in with the browser** the first time, and allow the BLR SDK on the site.
2. Select a new mod, or one of your mods for a new version. The SDK finds the mod with the same id.
3. For a new mod, write a short description and a description. For a new version, write what changed.
4. Select **Publish**. After the upload, the page of the mod opens in your browser. Add screenshots there.

A moderator approves or rejects the mod. The list of your mods in this window shows the result. **Cancel** during the upload stops it and deletes the unfinished file on the site.

The sign-in is in `SDK\site-login.bin`, encrypted for your Windows user. **Sign out** deletes it. Only this window can publish: the service and the AI assistant tools have no command for it.

To use a test copy of the site, set the environment variable `BLRSDK_SITE` to its address, for example `http://127.0.0.1:5230`.

## Open a game map

1. Select **BLR SDK > Open a game map**.
2. Select the game and the map.
3. Select **Open in the editor**. The SDK copies the missing assets, makes the level and its sublevels, and opens the level.
4. Build the lighting. For bots, select **Build > AI Paths** too.
5. Select **File > Save All Levels (Force)**. The paths are in the sublevel `_pathing`, and **Save Current Level** saves only the main level.

The new level has the name of the map and `_From140` or `_From302`, for example `HeloDeck_From140`. The original map does not change.

The level has the meshes, terrain, plants, lights, decals, effects, sounds, volumes, spawns, objectives and map settings of the original. It also has the Kismet with all nodes, links and Matinee tracks, so doors, alarms and sounds work. A finished map does not store the positions of the Kismet nodes. The SDK places the nodes again and leaves out the comment boxes. The links to prefabs are missing. Painted plants become normal meshes in the group `Plants`. The report on the page lists everything that the SDK left out.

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

### Sounds

1.40 lacks many sounds of 3.02, for example those of Rig and Crashsite. A bake or a port for 1.40 does these steps:

- It builds a new sound bank with the missing sounds. The bank is a `.bnk` file in `FoxGame\CookedPCConsole`. Each player needs it, but the server does not.
- It lowers these sounds by 8 dB, because 1.40 plays the same sound louder.
- It sorts the sound volumes of the map. 1.40 uses the first volume around the player, so a room must be in the list before the area around it.

The SDK does not build sound banks for 3.02. A few weapon loops cannot be converted. The report lists them.

To export your own assets, select them in the Content Browser of the editor. Then right-click and select **Export to 1.40** or **Export to 3.02**.

## Navigation

Bots walk only on the navigation mesh. For your own map, place a Pylon and select **Build > AI Paths** in the editor.

The page **Navigation** shows the mesh of any map from above. Orange floor has no way to the main floor. You can connect two polygons, remove floor, save a repaired copy and install it. The original file comes back when you remove the files of the SDK on the page **Settings**.

Test a repaired mesh with bots. The mesh does not know about invisible walls.

## Check installed mods

A player often has a problem because two mods disagree or because a file is not complete.

1. Open **BLR SDK > Check installed mods**. The list shows every package in the game folder that is not part of the released game.
2. Select one or more mods and select **Check**.
3. Read the report. It lists textures without data, materials without a DirectX 9 or DirectX 11 shader, and objects that no file of the game has.

**Conflict** means that two mods contain a package with the same name but another identity number (GUID). A server can then refuse the player. Bake or port one of the two mods again under another name.

**Remove** deletes a mod that the SDK installed. The SDK does not remove other mods.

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

- Blacklight 1.40 cannot show a landscape. The bake for 1.40 leaves the landscape out and lists it as a problem. Use a Terrain for a map that must work in both games.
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
| `src/loader` | `DINPUT8.dll`. It loads the SDK into the editor, corrects faults of the editor in memory, and starts the cooker without the editor window. |
| `src/ui` | `BlrSdk.dll`. The menu, the windows and the connection to the editor. |
| `src/launcher` | `BLR SDK.exe`. The same windows without the editor. |
| `src/scripts` | `BlrScripts.exe`. The decompiler, with UELib. |
| `backend/texport` | Reads and writes packages, textures, meshes, materials and shader caches of both games. |
| `backend/blrsdk` | The service: bakes, imports, ports, checks and installs. |
| `backend/cemcp` | The MCP server. |

After a change to the level text, compare it with the maps of both games:

```
python tools\check_levels.py --home "<editor folder>\SDK"
```

## License

The BLR SDK has the MIT license, see `LICENSE`. `SDK\LICENSES.txt` in the editor folder lists the licenses of its libraries.
