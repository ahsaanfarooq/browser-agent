"""2C: error-dump rotation — capture_error prunes logs/errors to the newest N pairs so the folder
doesn't grow unbounded (was 41 dumps). Offline unit test on a temp dir."""
import sys, os, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case
import browser as browsermod


async def test(page, t):
    d = tempfile.mkdtemp(prefix="ba_errtest_")
    # create 10 dump pairs with increasing mtime (older -> newer)
    for i in range(10):
        for ext in (".png", ".html"):
            p = os.path.join(d, f"2026010{i}_120000_tag{i}{ext}")
            open(p, "w").write("x")
            os.utime(p, (1000 + i, 1000 + i))   # deterministic ascending mtime

    kept = browsermod.prune_error_dumps(d, keep=3)
    files = sorted(os.listdir(d))
    # keep=3 pairs -> 6 files, and they must be the NEWEST 3 (tag7,tag8,tag9)
    await case(t, "2C prunes to N newest pairs", len([f for f in files if f.endswith('.png')]) == 3,
               detail=str(files))
    await case(t, "2C keeps the newest, drops the oldest",
               all(f"tag{i}" not in " ".join(files) for i in range(7)) and
               all(f"tag{i}" in " ".join(files) for i in (7, 8, 9)),
               detail=str(files))
    await case(t, "2C returns count kept", kept == 3, detail=str(kept))

    # idempotent / no error on an already-small dir
    kept2 = browsermod.prune_error_dumps(d, keep=100)
    await case(t, "2C no-op when under the cap", kept2 == 3)

    for f in os.listdir(d):
        os.remove(os.path.join(d, f))
    os.rmdir(d)


if __name__ == "__main__":
    run(test, load_fixture=False)
