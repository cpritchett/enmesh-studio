"""Start the local web interface."""

import argparse
from pathlib import Path

from .web import APP_NAME, serve


def main() -> None:
    parser = argparse.ArgumentParser(description=f"Run {APP_NAME} on this computer")
    parser.add_argument("--profiles", type=Path, required=True, help="JSON file with local slicer profiles")
    parser.add_argument("--data-dir", type=Path, required=True, help="Directory for private jobs")
    parser.add_argument("--freecad", required=True, help="Path to FreeCADCmd")
    parser.add_argument("--orca", required=True, help="Path to the OrcaSlicer executable")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    serve(args.profiles, args.data_dir, args.freecad, args.orca, args.port)


if __name__ == "__main__":
    main()
