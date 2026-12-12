"""Offline cluster backup. Never replace an existing directory or connect to a restore target."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tarfile

SOURCES = ("storage", "knowledge", "secrets", "runtime_a", "runtime_b")
ARCHIVES = {f"{field}.tar.gz" for field in SOURCES} | {"mongo.archive.gz"}


def checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def backup(args: argparse.Namespace) -> None:
    if not args.writers_stopped:
        raise ValueError("Freeze all writers, drain queues, then specify --writers-stopped")
    target = args.directory.resolve()
    sources = {key: getattr(args, key).resolve(strict=True) for key in SOURCES}
    if not args.mongo_config.is_file():
        raise ValueError("Supply a restricted mongodump config containing the database URI")
    for source in sources.values():
        if not source.is_dir() or target == source or source in target.parents:
            raise ValueError("Input must be a directory outside the backup destination")
    target.mkdir(mode=0o700, parents=True)
    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
    subprocess.run([
        "mongodump", f"--config={args.mongo_config}", f"--db={args.database}",
        "--gzip", f"--archive={target / 'mongo.archive.gz'}",
    ], check=True)
    for key, source in sources.items():
        with tarfile.open(target / f"{key}.tar.gz", "w:gz") as archive:
            archive.add(source, arcname=key)
    manifest = {
        "schema": 1, "database": args.database, "frozen_at": stamp,
        "vector_restore": "rebuild from knowledge sources before authorizing queries",
        "sha256": {name: checksum(target / name) for name in sorted(ARCHIVES)},
    }
    # A partial dump never has a valid completion marker.
    temporary = target / "manifest.tmp"
    temporary.write_text(json.dumps(manifest, indent=2) + "\n")
    temporary.replace(target / "manifest.json")


def verify(directory: Path) -> dict:
    metadata = json.loads((directory / "manifest.json").read_text())
    if metadata["schema"] != 1 or set(metadata["sha256"]) != ARCHIVES:
        raise ValueError("Incomplete snapshot")
    for name, digest in metadata["sha256"].items():
        path = directory / name
        if path.is_symlink() or not path.stat().st_size or checksum(path) != digest:
            raise ValueError(f"Invalid archive: {name}")
    return metadata


def stage(directory: Path, destination: Path) -> None:
    """Only extract into a fresh isolated area. Database import is a separate operator step."""
    verify(directory)
    destination.mkdir(mode=0o700, parents=True)
    for key in SOURCES:
        with tarfile.open(directory / f"{key}.tar.gz", "r:gz") as archive:
            archive.extractall(destination, filter="data")
    print("Staged files only. Import mongo.archive.gz into a NEW isolated database and rebuild indexes.")


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("backup")
    create.add_argument("directory", type=Path)
    create.add_argument("--writers-stopped", action="store_true")
    create.add_argument("--database", default="gragentic")
    create.add_argument("--mongo-config", type=Path, required=True)
    for name in SOURCES:
        create.add_argument("--" + name.replace("_", "-"), required=True, type=Path)
    commands.add_parser("verify").add_argument("directory", type=Path)
    restore = commands.add_parser("stage")
    restore.add_argument("directory", type=Path)
    restore.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.command == "backup":
        backup(args)
    elif args.command == "verify":
        print(json.dumps(verify(args.directory), indent=2))
    else:
        stage(args.directory, args.destination)


if __name__ == "__main__":
    main()
