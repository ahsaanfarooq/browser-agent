"""browser.collect_downloads: list downloads across MULTIPLE dirs (the agent's routed folder AND
Chrome's default /root/Downloads, where manual downloads from the live view land), newest-first,
deduped, skipping .crdownload partials. Offline unit test on temp dirs."""
import sys, os, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case
import browser as browsermod


async def test(page, t):
    a = tempfile.mkdtemp(prefix="ba_dl_a_")   # agent folder
    b = tempfile.mkdtemp(prefix="ba_dl_b_")   # Chrome default (e.g. /root/Downloads)

    def mk(d, name, mtime, data="x"):
        p = os.path.join(d, name); open(p, "w").write(data); os.utime(p, (mtime, mtime)); return p

    mk(a, "old_agent.csv", 1000)
    mk(b, "new_manual.mp4", 3000)          # manual download, newest
    mk(a, "mid.pdf", 2000)
    mk(b, "partial.crdownload", 4000)      # in-progress — must be skipped
    os.makedirs(os.path.join(b, "subdir"))  # dirs ignored

    res = browsermod.collect_downloads([a, b], limit=10)
    names = [os.path.basename(f["path"]) for f in res]

    await case(t, "spans both dirs", "old_agent.csv" in names and "new_manual.mp4" in names, detail=str(names))
    await case(t, "newest first", names[0] == "new_manual.mp4", detail=str(names))
    await case(t, "skips .crdownload partials", "partial.crdownload" not in names, detail=str(names))
    await case(t, "skips subdirectories", "subdir" not in names, detail=str(names))
    await case(t, "entries carry path/bytes/mtime",
               all({"path", "bytes", "mtime"} <= set(f) for f in res))

    # limit caps results (keeping the newest)
    lim = browsermod.collect_downloads([a, b], limit=2)
    await case(t, "limit keeps newest N",
               len(lim) == 2 and os.path.basename(lim[0]["path"]) == "new_manual.mp4", detail=str(lim))

    # a missing dir is tolerated (no crash)
    res2 = browsermod.collect_downloads([a, "/does/not/exist"], limit=10)
    await case(t, "missing dir tolerated", any(x["path"].endswith("mid.pdf") for x in res2))

    for d in (a, b):
        for root, _, fs in os.walk(d, topdown=False):
            for f in fs: os.remove(os.path.join(root, f))
        os.rmdir(os.path.join(d, "subdir")) if os.path.isdir(os.path.join(d, "subdir")) else None
        os.rmdir(d)


if __name__ == "__main__":
    run(test, load_fixture=False)
