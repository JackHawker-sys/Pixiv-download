"""Entry point: GUI by default, command line with --cli or when artist IDs are given."""

import sys

from .cli import run_cli


def main():
    args = sys.argv[1:]
    if "--cli" in args or args:
        run_cli([a for a in args if a != "--cli"])
        return
    try:
        import customtkinter  # noqa: F401
    except ImportError:
        print("customtkinter is not installed -> running in command-line mode.\n"
              "(To get the GUI: pip install customtkinter)\n")
        run_cli([])
        return
    from .gui import run_gui
    run_gui()


if __name__ == "__main__":
    main()
