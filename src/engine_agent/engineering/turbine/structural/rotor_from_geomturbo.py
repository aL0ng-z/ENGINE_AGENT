"""Extract one blade row from a multi-row geomTurbo file."""

from __future__ import annotations

import argparse
import re
from pathlib import Path


ROW_BEGIN = re.compile(r"^\s*NI_BEGIN\s+nirow\b", re.IGNORECASE)
ROW_END = re.compile(r"^\s*NI_END\s+nirow\b", re.IGNORECASE)
NAME = re.compile(r"^\s*NAME\s+(.+?)\s*$", re.IGNORECASE)


def find_rows(lines: list[str]) -> list[tuple[str, int, int]]:
    rows: list[tuple[str, int, int]] = []
    start: int | None = None
    for index, line in enumerate(lines):
        if ROW_BEGIN.match(line):
            start = index
        elif ROW_END.match(line) and start is not None:
            name = next(
                NAME.match(item).group(1).strip()
                for item in lines[start + 1 : index]
                if NAME.match(item)
            )
            rows.append((name, start, index + 1))
            start = None
    return rows


def extract_row(source: Path, target: Path, row_name: str = "rotor") -> Path:
    lines = source.read_text(encoding="utf-8-sig").splitlines(keepends=True)
    rows = find_rows(lines)
    matches = [row for row in rows if row[0].casefold() == row_name.casefold()]
    if len(matches) != 1:
        available = ", ".join(row[0] for row in rows)
        raise ValueError(f"Expected one row {row_name!r}; available rows: {available}")

    selected = matches[0]
    output = list(lines)
    for row in reversed(rows):
        if row != selected:
            del output[row[1] : row[2]]
    target.write_text("".join(output), encoding="utf-8")
    return target


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--row", default="rotor")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    print(extract_row(args.input.resolve(), args.output.resolve(), args.row))
