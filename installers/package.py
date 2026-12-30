"""Gere os anexos de GitHub Releases com python installers/package.py."""

from hashlib import sha256
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
OUTPUT = SOURCE.parent / "dist" / "installers"


def main():
    OUTPUT.mkdir(exist_ok=True, parents=True)
    unix = (SOURCE / "instalar-unix.sh").read_bytes()
    if b"\r" in unix:
        raise ValueError("Use LF no instalador Unix.")
    windows = (SOURCE / "instalar-windows.cmd").read_text(encoding="ascii")
    manifest = []
    for name, data in (
        ("instalar-windows.cmd", windows.replace("\n", "\r\n").encode("ascii")),
        ("instalar-macos.command", unix),
        ("instalar-linux.sh", unix),
    ):
        path = OUTPUT / name
        path.write_bytes(data)
        manifest.append(f"{sha256(data).hexdigest()}  {name}\n")
    (OUTPUT / "SHA256SUMS-installers").write_bytes("".join(manifest).encode("ascii"))


if __name__ == "__main__":
    main()
