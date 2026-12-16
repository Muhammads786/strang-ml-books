"""Re-run the book notebooks and compare every output with the saved one.

The saved outputs are the outputs printed in the books, so a difference means the
book and the code no longer agree.

Usage:
    python tools/check_notebooks.py [folder ...]   # default: every book folder

For each notebook the script:
  1. executes it top to bottom in a fresh kernel (an error fails the check);
  2. compares each cell's printed text with the saved text, line by line.

Numbers are compared with a small tolerance, because the last digits of
round-off-level results (around 1e-12) depend on the machine's maths library.
Lines that report timings are skipped. Everything else must match exactly.

Exit code 0 means every notebook ran and matched; 1 means at least one failed.
A Markdown summary is written to $GITHUB_STEP_SUMMARY when that is set.
"""

import math
import os
import re
import sys
import time
from pathlib import Path

import nbformat
from nbclient import NotebookClient

ROOT = Path(__file__).resolve().parent.parent
BOOKS = ["linear-algebra", "calculus", "matrix-methods-3a", "matrix-methods-3b"]
TIMEOUT = 1800  # seconds per cell
NUM = re.compile(r"[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?")
TIMING = re.compile(
    r"\b(ms|µs|us|ns|sec|secs|seconds?|timing|timings|elapsed|wall)\b"
    r"|\d\s?s\b",  # "3.32 s"
    re.I,
)
HUGE = 1e14  # e.g. condition numbers of singular matrices: pure round-off
REL_TOL = 1e-6  # numbers agree to six significant figures ...
ABS_TOL = 1e-9  # ... or both are within 1e-9 of each other (round-off level)


def cell_text(cell):
    """All printed text of a code cell, as one string."""
    parts = []
    for out in cell.get("outputs", []):
        if out.get("output_type") == "stream":
            parts.append(out.get("text", ""))
        elif "data" in out and "text/plain" in out["data"]:
            parts.append(out["data"]["text/plain"])
        elif out.get("output_type") == "error":
            parts.append(f"{out.get('ename')}: {out.get('evalue')}")
    return "".join(parts)


def SKELETON(line):
    """The line with every number replaced by # and spacing ignored."""
    return re.sub(r"\s+", "", NUM.sub("#", line))


def load_known():
    """Cells known to print machine-dependent values, waiting for a book fix.

    Each line of tools/known_machine_dependent.txt is
    "folder/chNN.ipynb | start of the cell title | reason". A difference in one of
    these cells is reported as a warning instead of a failure.
    """
    known = {}
    path = ROOT / "tools" / "known_machine_dependent.txt"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.startswith("#"):
                nb, title, *_ = [part.strip() for part in line.split("|")]
                known.setdefault(nb, []).append(title)
    return known


def numbers_close(a, b):
    try:
        x, y = float(a), float(b)
    except ValueError:
        return a == b
    if math.isnan(x) and math.isnan(y):
        return True
    if abs(x) >= HUGE and abs(y) >= HUGE:
        return True
    return math.isclose(x, y, rel_tol=REL_TOL, abs_tol=ABS_TOL)


def lines_match(old, new):
    """True if two output lines agree, allowing round-off in numbers."""
    if old == new:
        return True
    if SKELETON(old) != SKELETON(new):
        return False
    return all(numbers_close(a, b) for a, b in zip(NUM.findall(old), NUM.findall(new)))


def compare(saved, fresh):
    """Return a list of (line number, saved line, new line) that differ."""
    a = [ln.rstrip() for ln in saved.rstrip().splitlines()]
    b = [ln.rstrip() for ln in fresh.rstrip().splitlines()]
    diffs = []
    for i in range(max(len(a), len(b))):
        old = a[i] if i < len(a) else "<missing>"
        new = b[i] if i < len(b) else "<missing>"
        if TIMING.search(old) and TIMING.search(new):
            continue
        if not lines_match(old, new):
            diffs.append((i + 1, old, new))
    return diffs


def cell_title(nb, index):
    """The markdown heading just above a code cell (its lab-cell title)."""
    for j in range(index - 1, -1, -1):
        if nb.cells[j].cell_type == "markdown":
            first = nb.cells[j].source.strip().splitlines()
            return first[0].lstrip("# ").strip() if first else ""
    return ""


def check(path):
    saved = nbformat.read(path, as_version=4)
    fresh = nbformat.read(path, as_version=4)
    start = time.time()
    error = None
    try:
        NotebookClient(
            fresh,
            timeout=TIMEOUT,
            kernel_name="python3",
            resources={"metadata": {"path": str(path.parent)}},
        ).execute()
    except Exception as exc:  # the failing cell keeps its traceback output
        error = f"{type(exc).__name__}: {str(exc).strip().splitlines()[-1][:300]}"
    mismatches = []
    for i, (c_old, c_new) in enumerate(zip(saved.cells, fresh.cells)):
        if c_old.cell_type != "code":
            continue
        diffs = compare(cell_text(c_old), cell_text(c_new))
        if diffs:
            mismatches.append((cell_title(saved, i), diffs))
    return error, mismatches, time.time() - start


def main(folders):
    rows, failed = [], 0
    known = load_known()
    for folder in folders:
        for path in sorted((ROOT / folder).glob("ch*.ipynb")):
            name = f"{folder}/{path.name}"
            error, all_mismatches, secs = check(path)
            listed = known.get(name, [])
            warned = [
                m for m in all_mismatches if any(m[0].startswith(t) for t in listed)
            ]
            mismatches = [m for m in all_mismatches if m not in warned]
            for title, diffs in warned:
                print(f"WARN     {name} [{title}] known machine-dependent output")
            ok = error is None and not mismatches
            failed += not ok
            status = "PASS" if ok else ("ERROR" if error else "MISMATCH")
            print(f"{status:8} {name}  ({secs:.0f} s)", flush=True)
            if error:
                print(f"         {error}")
            for title, diffs in mismatches:
                for line, old, new in diffs[:5]:
                    print(f"         [{title}] line {line}")
                    print(f"           book: {old}")
                    print(f"           now : {new}")
            rows.append((name, status, secs, error, mismatches))
    total = len(rows)
    print(f"\n{total - failed} of {total} notebooks ran and matched the book.")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(f"### {', '.join(folders)}: {total - failed} of {total} match\n\n")
            f.write("| Notebook | Result | Seconds | Detail |\n|---|---|---|---|\n")
            for name, status, secs, error, mismatches in rows:
                detail = error or "; ".join(
                    f"{t} (line {d[0][0]})" for t, d in mismatches[:3]
                )
                detail = detail.replace("|", "\\|")
                f.write(f"| {name} | {status} | {secs:.0f} | {detail} |\n")
            f.write("\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or BOOKS))
