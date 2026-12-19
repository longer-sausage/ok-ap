"""Package the optional Windows child-session plugin from the source checkout."""

import argparse
import hashlib
import json
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile, ZipInfo

PLUGIN_DIR = Path(__file__).resolve().parents[2] / "plugins" / "cloud_child"
PAYLOAD = ("manifest.json", "compat.json", "backend.py", "device.py", "lease.py", "panel.py")


def build_archive(source: Path) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_STORED) as archive:
        for name in PAYLOAD:
            # Set the same metadata on Windows and Linux. Ship normalized UTF-8 text.
            member = ZipInfo(f"cloud_child/{name}", date_time=(1980, 1, 1, 0, 0, 0))
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            archive.writestr(member, (source / name).read_text(encoding="utf-8").encode("utf-8"))
    return output.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path, help="Directory for the finished plugin ZIP")
    args = parser.parse_args()
    version = json.loads((PLUGIN_DIR / "manifest.json").read_text(encoding="utf-8"))["version"]
    payload = build_archive(PLUGIN_DIR)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    target = args.output_dir / f"OKAP-CloudChild-Plugin-{version}.zip"
    target.write_bytes(payload)
    print(f"{hashlib.sha256(payload).hexdigest().upper()}  {target.name}")


if __name__ == "__main__":
    main()
