"""Verify an album ZIP against the JSON report downloaded from the page."""

import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile


def verify(report_path, archive_path):
    report = json.loads(report_path.read_text(encoding="utf-8"))
    rows = [row for row in report["rows"] if "error" not in row]
    names = {row["name"] for row in rows}
    if len(rows) != report["success"] or len(names) != len(rows) or not names:
        raise ValueError("Unexpected file count in report")
    with ZipFile(archive_path) as archive:
        if len(archive.infolist()) != len(names) or set(archive.namelist()) != names:
            raise ValueError("ZIP contents do not match the report")
        for row in rows:
            name = row["name"]
            if archive.getinfo(name).file_size != row["bytes"]:
                raise ValueError(f"Size mismatch for {name}")
            digest = hashlib.sha256()
            with archive.open(name) as image:
                for chunk in iter(lambda: image.read(65536), b""):
                    digest.update(chunk)
            if digest.hexdigest() != row["sha256"]:
                raise ValueError(f"SHA-256 mismatch for {name}")
    print(f"Verified {len(rows)} ZIP entries against the report (CRC, size, SHA-256).")
    if report["failed"] or len(rows) != report["requested"]:
        raise ValueError("Partial download. Check the failed items in the report.")
    if len(rows) != report.get("albumCount", report["requested"]):
        raise ValueError(
            "Partial album. The extracted links cover only part of the photo list."
        )
    if any(row.get("identical") is False for row in rows):
        raise ValueError("One or more files differ from the supplied reference hashes.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="result.json from the browser")
    parser.add_argument("archive", type=Path, help="ZIP from the same run")
    args = parser.parse_args()
    try:
        verify(args.report, args.archive)
    except ValueError as exc:
        parser.error(str(exc))
