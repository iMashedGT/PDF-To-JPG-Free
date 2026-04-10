"""
setup_poppler.py - Download and extract Poppler for Windows
============================================================
Run this once before building the .exe:

    python setup_poppler.py

It downloads the official Poppler Windows release from GitHub,
extracts it, and places the binaries in  poppler/Library/bin/
so that app.py and PyInstaller can find them.
"""

import io
import os
import sys
import shutil
import zipfile
import urllib.request

# ---------------------------------------------------------------------------
# The Poppler release to download.
# Update the version / URL when a newer release is available.
# Source: https://github.com/oschwartz10612/poppler-windows/releases
# ---------------------------------------------------------------------------
POPPLER_VERSION = "24.08.0-0"
POPPLER_URL = (
    f"https://github.com/oschwartz10612/poppler-windows/releases/download/"
    f"v{POPPLER_VERSION}/Release-{POPPLER_VERSION}.zip"
)

# Where we want the binaries to end up (relative to this script)
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TARGET_DIR = os.path.join(SCRIPT_DIR, "poppler", "Library", "bin")


def main() -> None:
    if os.path.isfile(os.path.join(TARGET_DIR, "pdftoppm.exe")):
        print(f"Poppler already present at {TARGET_DIR}")
        print("Delete the poppler/ folder and re-run if you want to refresh it.")
        return

    print(f"Downloading Poppler {POPPLER_VERSION} ...")
    print(f"  URL: {POPPLER_URL}")

    try:
        resp = urllib.request.urlopen(POPPLER_URL)
        data = resp.read()
    except Exception as exc:
        print(f"\nFailed to download: {exc}")
        print(
            "\nIf automatic download does not work, download manually from:"
            "\n  https://github.com/oschwartz10612/poppler-windows/releases"
            "\nExtract and place the contents so that"
            f"\n  {TARGET_DIR}\\pdftoppm.exe  exists."
        )
        sys.exit(1)

    print(f"Downloaded {len(data) / 1_048_576:.1f} MB.  Extracting ...")

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        # The zip contains a top-level folder like  poppler-24.08.0/
        # We need to find it dynamically.
        top_dirs = {name.split("/")[0] for name in zf.namelist() if "/" in name}
        if len(top_dirs) != 1:
            print(f"Unexpected zip structure, top-level dirs: {top_dirs}")
            sys.exit(1)

        zip_root = top_dirs.pop()  # e.g. "poppler-24.08.0"
        bin_prefix = f"{zip_root}/Library/bin/"

        os.makedirs(TARGET_DIR, exist_ok=True)

        count = 0
        for entry in zf.namelist():
            if entry.startswith(bin_prefix) and not entry.endswith("/"):
                filename = os.path.basename(entry)
                dest = os.path.join(TARGET_DIR, filename)
                with zf.open(entry) as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                count += 1

    if count == 0:
        print("ERROR: No binaries found inside the zip under Library/bin/.")
        sys.exit(1)

    print(f"Extracted {count} files to {TARGET_DIR}")
    print("Poppler setup complete.")


if __name__ == "__main__":
    main()
