"""Starts the service: blrsdk.exe [--home folder] <command> [json], or `mcp` for the MCP server."""
import multiprocessing
import sys

from blrsdk.service import main

if __name__ == '__main__':
    multiprocessing.freeze_support()
    sys.exit(main())
