"""Zip the built plugin for Decky's "Install Plugin from ZIP"."""
import pathlib
import zipfile

root = pathlib.Path(__file__).parent
target = root / "release" / "unabridged-remote.zip"
target.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
    for name in ("dist/index.js", "main.py", "plugin.json", "package.json", "README.md", "LICENSE"):
        archive.write(root / name, f"Unabridged Remote/{name}")
print(target)
