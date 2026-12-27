# BLR-CE-MCP

Patch, MCP server and v1.40 map converter for the Blacklight: Retribution Community Editor 1.26.

- Patches your own copy of the editor so it can cook maps.
- Lets an AI assistant drive the editor: open, build, light, save and cook maps.
- Converts cooked maps for the v1.40 game client.
- Includes three test maps.

**THIS MATERIAL IS NOT MADE OR SUPPORTED BY HARDSUIT LABS.** The editor is not included.

## Setup

You need Windows, [Python 3.13](https://www.python.org/downloads/) and the Community Editor from Steam.

1. Download or clone this repo.
2. Copy the `Blacklight Retribution Community Editor` folder from `steamapps\common` into it. Copy it, don't move it.
3. Close the editor and run `install.bat`.
4. Open this folder in Cursor and enable the `blr-ce` MCP server.

For another MCP client, run `py -3.13 mcp\server.py` as a stdio server.

The original exe is kept next to the patched one as `FoxGame-x64-Release.exe.stock`.

## Playing a converted map

Converted maps are written to `converter\dlc-stage\<Map>`. Put that folder in the game's `FoxGame\DLC\PCConsole`, and copy the editor's `Engine\Shaders` folder into the game's `Engine` folder. Use a spare copy of the game.

## License

The code is [MIT](LICENSE). The maps and the editor are covered by the editor's own terms of use, see [NOTICE.txt](NOTICE.txt).
