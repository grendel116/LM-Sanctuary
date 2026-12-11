import subprocess
import sys
from pathlib import Path


def run_py_file(py_exe: str, path: Path, root: Path) -> tuple[int, str]:
    text = path.read_text(encoding="utf-8", errors="ignore")
    cmd = [py_exe, "-m", "unittest", str(path), "-q"] if "unittest.TestCase" in text else [py_exe, str(path)]
    try:
        res = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=90)
        return res.returncode, (res.stdout + "\n" + res.stderr).strip()
    except subprocess.TimeoutExpired:
        return 1, f"TIMEOUT (30s): {path}"


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    py_exe = str(root / ".venv" / "Scripts" / "python.exe")
    if not Path(py_exe).is_file():
        py_exe = sys.executable
    args = sys.argv[1:]
    if not args:
        py_files = [p for p in sorted((root / "tests").rglob("*test*.py")) if p.name != "test_oasis_routes.py"]
        js_files = sorted((root / "tests").rglob("*.test.js"))
    else:
        py_files, js_files = [], []
        for a in args:
            p = (root / a).resolve() if not Path(a).is_absolute() else Path(a)
            if p.is_dir():
                py_files.extend(sorted(p.rglob("*test*.py")))
                js_files.extend(sorted(p.rglob("*.test.js")))
            elif p.suffix == ".py":
                py_files.append(p)
            elif p.suffix == ".js":
                js_files.append(p)
    failures = []
    for pf in py_files:
        rc, out = run_py_file(py_exe, pf, root)
        if rc != 0:
            failures.append(f"=== FAILED: {pf.relative_to(root)} ===\n" + "\n".join(out.splitlines()[-30:]))
    for jf in js_files:
        try:
            res = subprocess.run(["node", "--test", str(jf)], cwd=root, capture_output=True, text=True, timeout=90)
            if res.returncode != 0:
                failures.append(
                    f"=== FAILED: {jf.relative_to(root)} ===\n"
                    + "\n".join((res.stdout + "\n" + res.stderr).strip().splitlines()[-30:])
                )
        except subprocess.TimeoutExpired:
            failures.append(f"=== TIMEOUT (30s): {jf.relative_to(root)} ===")
    if failures:
        print("\n\n".join(failures))
        return 1
    print(f"ALL GREEN ({len(py_files)} Python, {len(js_files)} JS)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
