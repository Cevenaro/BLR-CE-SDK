# BLR-CE-MCP

Patch, modding tools and MCP server for the Blacklight: Retribution Community Editor 1.26.

- Patches your own copy of the editor so it can cook maps.
- Adds the BLR SDK by [Sokiee](https://github.com/sokie): bake maps for the 1.40 and 3.02 games, open game maps as levels, and import, port and export assets.
- Lets an AI assistant drive the editor and the SDK.
- Includes three test maps.

**THIS MATERIAL IS NOT MADE OR SUPPORTED BY HARDSUIT LABS.** The editor and the games are not included.

## Setup

You need Windows, [Python 3.13](https://www.python.org/downloads/) and the Community Editor from Steam.

1. Download or clone this repo.
2. Copy the `Blacklight Retribution Community Editor` folder from `steamapps\common` into it. Copy it, don't move it.
3. Close the editor and run `install.bat`. It downloads the SDK (42 MB) from this repo's releases.
4. Start the editor. After a few seconds the menu bar shows **BLR SDK**. Check the game folders in **BLR SDK > Settings**.
5. Open this folder in Cursor and enable the `blr-ce` MCP server.

For another MCP client, run `py -3.13 mcp\server.py` as a stdio server.

The original exe is kept next to the patched one as `FoxGame-x64-Release.exe.stock`.

## Playing a map

Save the map, then select **BLR SDK > Bake map** and **Play map**. This copies the map into the game folder set in the settings, so use a spare copy of the game. **Remove** in the settings takes the files out again.

The [SDK guide](sdk/README.md) covers the rest, including how to build the SDK from source.

## License

The code is [MIT](LICENSE), except the `sdk` folder, which belongs to Sokiee and has no license yet. The maps and the editor are covered by the editor's own terms of use, see [NOTICE.txt](NOTICE.txt).
