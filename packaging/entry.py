"""
Entry point for the bundled build.

One executable serves both front ends: with `--cli` as the first argument it
becomes the command-line tool and hands the rest of argv straight to it,
otherwise it opens the GUI. Keeping it to a single binary means the AppImage
stays a single file, which is the whole point of the format.
"""

import sys


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":
        # Drop the switch so argparse sees a normal command line.
        sys.argv = [sys.argv[0]] + sys.argv[2:]
        import poipiku
        return poipiku._main()
    import gui
    return gui.main()


if __name__ == "__main__":
    sys.exit(main())
