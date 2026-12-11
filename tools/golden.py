"""Golden-output check: build the pages into a temporary folder and compare them with a stored reference.

    python tools/golden.py ref      [--save S] [--serial]   build and store the reference (out/.golden/<save>/)
    python tools/golden.py check    [--save S] [--serial]   build and compare with the reference; exit 1 on any difference
    python tools/golden.py compare A B                      compare two existing out/<save>/ folders

The build runs score.py in a child process with FM_OUT_DIR pointing at the temporary folder, so out/ is never touched. The world
history (out/<save>/history/: minutes to rebuild from nothing) is copied in first, so a check takes about as long as a normal rebuild;
the history's own stamp keys on its code, so a change to it still rebuilds it. The build cache (.cache/) is not copied: every check
is a full build. Masked before comparing: the build id (a timestamp in every page). Skipped: status.js, .cache/, history/.stamp and
history/cache.json.gz (bookkeeping, not output). Stdlib only; runs on Windows, macOS and Linux.
"""
import argparse
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import score  # noqa: E402  (for out_root() and the active save only)

SKIP_NAMES = {"status.js", ".stamp", "cache.json.gz"}
MASKS = [(re.compile(rb'var B="\d+"'), b'var B="<build>"')]


def norm(data):
    for rx, rep in MASKS:
        data = rx.sub(rep, data)
    return data


def files(base):
    return {p.relative_to(base).as_posix(): p for p in base.rglob("*")
            if p.is_file() and ".cache" not in p.relative_to(base).parts and p.name not in SKIP_NAMES}


def context(a, b):
    """A short look at where two byte strings first differ."""
    i = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    cut = lambda s: s[max(0, i - 120): i + 120].decode("utf-8", "replace")
    return f"  at byte {i} (sizes {len(a)} / {len(b)})\n  ref: ...{cut(a)}...\n  new: ...{cut(b)}..."


def compare(ref, new, show=5):
    """Prints the differences; returns how many files differ (missing or extra count too)."""
    fa, fb = files(ref), files(new)
    bad = sorted(set(fa) ^ set(fb))
    for name in bad:
        print(f"only in {'reference' if name in fa else 'new build'}: {name}")
    diff = []
    for name in sorted(set(fa) & set(fb)):
        a, b = norm(fa[name].read_bytes()), norm(fb[name].read_bytes())
        if a != b:
            diff.append(name)
            if len(diff) <= show:
                print(f"differs: {name}\n{context(a, b)}")
    if len(diff) > show:
        print(f"... and {len(diff) - show} more: {', '.join(diff[show:])}")
    print(f"{len(fa)} reference files, {len(fb)} new: {len(bad) + len(diff)} differ")
    return len(bad) + len(diff)


def _unlock(func, path, exc):
    """rmtree error handler: clear the read-only attribute and retry the failed operation once."""
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
    func(path)


def remove_tree(path, tries=5):
    """Deletes a folder tree (never following symlinks / junctions), clearing read-only attributes and retrying
    (OneDrive and read-only folders on Windows leave partial trees behind with rmtree(ignore_errors=True))."""
    path = Path(path)
    for attempt in range(tries):
        if not os.path.lexists(path):
            return
        try:
            if path.is_symlink():
                path.unlink()
            elif sys.version_info >= (3, 12):
                shutil.rmtree(path, onexc=lambda f, p, e: _unlock(f, p, e))
            else:
                shutil.rmtree(path, onerror=lambda f, p, e: _unlock(f, p, e))
        except OSError:
            pass
        if not os.path.lexists(path):
            return
        time.sleep(0.5 * (attempt + 1))
    raise SystemExit(f"could not delete {path} after {tries} tries (a program or OneDrive may hold it open)")


def build(save, serial):
    """Builds `save` into a fresh temporary folder; returns (temporary root, its <save> folder)."""
    tmp = Path(tempfile.mkdtemp(prefix="fm-golden-"))
    hist = score.out_root() / save / "history"
    if hist.is_dir():
        shutil.copytree(hist, tmp / save / "history")
    env = {**os.environ, "FM_OUT_DIR": str(tmp), "PYTHONUTF8": "1"}
    if serial:
        env["FM_SCORE_SERIAL"] = "1"
    t0 = time.time()
    r = subprocess.run([sys.executable, str(ROOT / "score.py"), "--save", save], env=env, capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        print(r.stdout[-3000:], r.stderr[-3000:], sep="\n")
        remove_tree(tmp)
        raise SystemExit(f"build failed (exit {r.returncode})")
    print(f"built {save} in {time.time() - t0:.0f}s{' (serial)' if serial else ''}")
    return tmp, tmp / save


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # a Windows console's cp1252 can't print every character a diff shows
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["ref", "check", "compare"])
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--save")
    ap.add_argument("--serial", action="store_true", help="build with FM_SCORE_SERIAL=1 (one process)")
    args = ap.parse_args()
    if args.cmd == "compare":
        if len(args.paths) != 2:
            raise SystemExit("compare needs two folders")
        sys.exit(1 if compare(Path(args.paths[0]), Path(args.paths[1])) else 0)
    save = args.save or score.load_config()["active_save"]
    ref = score.out_root() / ".golden" / save
    if args.cmd == "check" and not ref.is_dir():
        raise SystemExit(f"no reference at {ref}: run `python tools/golden.py ref` on the code you trust first")
    tmp, out = build(save, args.serial)
    try:
        if args.cmd == "ref":
            new = ref.with_name(ref.name + ".new")
            remove_tree(new)
            ref.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(out, new, ignore=shutil.ignore_patterns(".cache"))
            remove_tree(ref)
            os.replace(new, ref)
            print(f"reference stored: {ref}")
            return
        sys.exit(1 if compare(ref, out) else 0)
    finally:
        remove_tree(tmp)


if __name__ == "__main__":
    main()
