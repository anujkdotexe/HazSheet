"""Find listed PDF files inside a folder tree."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any


def _normalize_pdf_name(name: str) -> str:
    """Return the lowercased filename with a .pdf suffix."""
    cleaned = name.strip()
    if not cleaned:
        return ""
    lowered = cleaned.lower()
    if lowered.endswith(".pdf"):
        return lowered
    return f"{lowered}.pdf"


def _validate_folder(folder: Path) -> None:
    """Ensure the target folder exists, is a directory, and is readable."""
    if not folder.exists():
        raise FileNotFoundError(f"Folder does not exist: {folder}")
    if not folder.is_dir():
        raise NotADirectoryError(f"Path is not a folder: {folder}")
    try:
        with os.scandir(folder):
            pass
    except OSError as exc:
        raise PermissionError(f"Folder is not readable: {folder} ({exc})") from exc


def _index_pdfs(folder: Path) -> dict[str, list[str]]:
    """Walk folder and map lowercased PDF filenames to sorted path strings."""
    index: dict[str, list[str]] = {}

    def _on_error(exc: OSError) -> None:
        raise PermissionError(f"Unreadable folder while searching {folder}: {exc}") from exc

    for root, _, files in os.walk(folder, onerror=_on_error):
        root_path = Path(root)
        for filename in files:
            if not filename.lower().endswith(".pdf"):
                continue
            key = filename.lower()
            index.setdefault(key, []).append(str(root_path / filename))

    for paths in index.values():
        paths.sort()
    return index


def match_indexed_files(names: list[str], index: dict[str, list[str]]) -> list[dict[str, Any]]:
    """Match listed file names against a pre-built lowercased-filename index."""
    results: list[dict[str, Any]] = []
    for raw_name in names:
        key = _normalize_pdf_name(raw_name)
        matches = index.get(key, []) if key else []
        if not matches:
            results.append(
                {
                    "name": raw_name,
                    "status": "missing",
                    "path": None,
                    "matches": [],
                }
            )
        elif len(matches) == 1:
            results.append(
                {
                    "name": raw_name,
                    "status": "found",
                    "path": matches[0],
                    "matches": matches,
                }
            )
        else:
            results.append(
                {
                    "name": raw_name,
                    "status": "several",
                    "path": None,
                    "matches": matches,
                }
            )
    return results


def find_files(names: list[str], folder: str | Path) -> dict[str, Any]:
    """Match listed file names against PDFs in folder and its subfolders.

    Returns a JSON-ready dict with results in input order.
    """
    folder_path = Path(folder)
    _validate_folder(folder_path)
    index = _index_pdfs(folder_path)

    return {
        "folder": str(folder_path),
        "results": match_indexed_files(names, index),
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for finding listed PDF files."""
    parser = argparse.ArgumentParser(description="Find listed PDF files in a folder.")
    parser.add_argument("folder", help="Folder path to search recursively.")
    parser.add_argument("names", nargs="+", help="File names to look up (with or without .pdf).")
    args = parser.parse_args(argv)

    try:
        output = find_files(args.names, args.folder)
    except OSError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1

    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
