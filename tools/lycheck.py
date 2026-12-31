#!/usr/bin/env python3
"""把 .mxl 在 Staveflow 里展开后实际发声的音，和一份 MIDI 或另一份 .mxl 逐个比较。

python3 -I tools/lycheck.py 甲.mxl 乙.mid|乙.mxl [--all] [--brief]
python3 -I tools/lycheck.py --diff 甲.mxl 乙.mxl      # 只比谱面上写的音（不展开反复），看修正改了什么

甲按三种方式各比一次，取对上最多的：展开反复 / 展开反复但不做 D.C.、D.S. / 按书写顺序，各自允许整体平移一个固定时间。
起点差 0.03 拍以内、音高相同算对上；倚音只比音高和先后（MIDI 里倚音怎么抢时间各家不同）。
"""
import bisect, collections, difflib, os, re, subprocess, sys, tempfile, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLAY = Path(os.environ.get("LYPLAY", ROOT / "work/bin/lyplay"))
NAMES = "C C# D Eb E F F# G G# A Bb B".split()
name = lambda m: f"{NAMES[m % 12]}{m // 12 - 1}"
EPS = 0.03


def dump(path):
    out = subprocess.run([PLAY, path], capture_output=True, text=True)
    if out.returncode:
        raise ValueError(out.stderr.strip())
    d = collections.defaultdict(list)
    for l in out.stdout.splitlines():
        k, *v = l.split("\t")
        d[k].append(v)
    q = float(d["score"][0][1])
    d["bars"] = [(int(a) / q, int(b) / q, n) for a, b, n, *_ in d["measure"]]
    # 发声的音按起点和音高合并（两手同音算一个）；倚音单列
    grace = collections.Counter((max(0, int(n[0]) - int(n[7]) * q / 8), int(n[2]), n[5]) for n in d["note"] if n[7] != "0")
    main, gr = {}, []
    for a, b, m, h, v in d["play"]:
        a, b, m = int(a), int(b), int(m)
        k = (max(a, 0) if a > 0 else a, m, h)
        if grace[k] > 0 and b - a == q / 8:
            grace[k] -= 1
            gr.append((a / q, m))
            continue
        main[(a, m)] = max(main.get((a, m), 0), b)
    d["main"] = sorted((a / q, m, b / q) for (a, m), b in main.items())
    d["grace"] = sorted(gr)
    return d


JUMP = rb"(dacapo|dalsegno|fine|tocoda|segno|coda)=\"[^\"]*\""
FORM = rb"<repeat [^>]*/>|<ending [^>]*(/>|>[^<]*</ending>)|" + JUMP


def strip(path, tmp, pattern):
    """去掉反复、房子和跳转（或只去掉跳转）的副本。"""
    out = Path(tmp) / "x.mxl"
    with zipfile.ZipFile(path) as z, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as o:
        for n in z.namelist():
            t = z.read(n)
            if not n.startswith("META-INF"):
                t = re.sub(pattern, b"", t)
            o.writestr(n, t)
    return out


def midi(path):
    """→ [(起点拍, 音高, 止点拍)]，同时同音合并。"""
    b = Path(path).read_bytes()
    if b[:4] != b"MThd":
        raise ValueError("不是 MIDI")
    div = int.from_bytes(b[12:14], "big")
    p, notes, tempo = 14, {}, []
    while p + 8 <= len(b):
        size = int.from_bytes(b[p + 4:p + 8], "big")
        t, i, end, run, open_ = 0, p + 8, p + 8 + size, 0, collections.defaultdict(list)
        if b[p:p + 4] == b"MTrk":
            def var():
                nonlocal i
                v = 0
                while True:
                    c = b[i]
                    i += 1
                    v = v << 7 | c & 127
                    if c < 128:
                        return v
            while i < end:
                t += var()
                if b[i] >= 128:
                    run = b[i]
                    i += 1
                if run == 0xFF:
                    k = b[i]
                    i += 1
                    n = var()
                    if k == 0x51:
                        tempo.append((t / div, 60e6 / int.from_bytes(b[i:i + n], "big")))
                    i += n
                elif run in (0xF0, 0xF7):
                    i += var()
                elif run >> 4 in (0xC, 0xD):
                    i += 1
                else:
                    a, v = b[i], b[i + 1]
                    i += 2
                    k = (run & 15, a)
                    if run >> 4 == 9 and v:
                        open_[k].append(t)
                    elif run >> 4 in (8, 9) and open_[k]:
                        s = open_[k].pop(0)
                        notes[(s, a)] = max(notes.get((s, a), 0), t)
        p = end
    return sorted((s / div, m, e / div) for (s, m), e in notes.items()), sorted(tempo)


def match(xs, ys, shift=0.0):
    """xs、ys：[(起点, 音高, 止点)]。返回 (配对, 只有 x, 只有 y)。"""
    by = collections.defaultdict(list)
    for j, y in enumerate(ys):
        by[y[1]].append((y[0] + shift, j))
    used, pairs, only = set(), [], []
    for x in xs:
        l = by[x[1]]
        k = bisect.bisect_left(l, (x[0] - EPS, -1))
        while k < len(l) and l[k][1] in used:
            k += 1
        if k < len(l) and l[k][0] <= x[0] + EPS:
            used.add(l[k][1])
            pairs.append((x, ys[l[k][1]]))
        else:
            only.append(x)
    return pairs, only, [y for j, y in enumerate(ys) if j not in used]


def compare(a, b_notes, b_grace=None):
    """a 是 dump 的结果。返回最好的平移下的比较结果。"""
    best = None
    first = a["main"][0][0] if a["main"] else 0
    shifts = {0.0}
    for y in b_notes[:12]:
        shifts.add(round(first - y[0], 4))
    for s in sorted(shifts, key=abs):
        r = match(a["main"], b_notes, s)
        if best is None or len(r[0]) > len(best[1][0]):
            best = (s, r)
        if len(r[0]) == len(a["main"]):
            break
    s, (pairs, only_a, only_b) = best
    moved = lambda ys, d: [(y[0] + d, y[1], y[2] + d) for y in ys]
    only_b = moved(only_b, s)
    pairs = [(x, y[2] - y[0]) for x, y in pairs]
    # 从某处起整体错开（MIDI 里很长的倚音、倒退的时间会把后面推迟）：用剩下的音再对
    drift = []
    for _ in range(12):
        votes = collections.Counter()
        for x in only_a[:400]:
            for y in only_b:
                if y[1] == x[1] and 0.03 < abs(y[0] - x[0]) < 8:
                    votes[round((y[0] - x[0]) * 50)] += 1
        if not votes:
            break
        k, _n = votes.most_common(1)[0]
        near = [y[0] - x[0] for x in only_a[:400] for y in only_b if y[1] == x[1] and abs((y[0] - x[0]) * 50 - k) <= 1]
        d = sorted(near)[len(near) // 2]
        p2, a2, b2 = match(only_a, only_b, -d)
        if len(p2) < 12 or len(p2) < 0.05 * len(only_a):
            break
        drift.append((p2[0][0][0], d, len(p2)))
        pairs += [(x, y[2] - y[0]) for x, y in p2]
        only_a, only_b = a2, b2
    offs = [0.0] + [d for _, d, _ in drift]
    grace = list(a["grace"])
    if b_grace is not None:  # 乙也分得出倚音
        g2, g_a = list(b_grace), []
        for g in grace:
            j = next((j for j, y in enumerate(g2) if y[1] == g[1] and any(abs(y[0] + s - o - g[0]) < 0.5 for o in offs)), None)
            if j is None:
                g_a.append(g)
            else:
                del g2[j]
        g_b = [(t + s, m) for t, m in g2]
    else:
        g_a, g_b = [], []
        for g in grace:  # MIDI：在主音前后一段时间里找同音高、还没配上的音
            j = next((j for j, y in enumerate(only_b) if y[1] == g[1] and any(-2.0 < y[0] - o - g[0] < 1.6 for o in offs)), None)
            if j is None:
                g_a.append(g)
            else:
                del only_b[j]
    # 还剩下的，如果音高的先后次序一样，只是位置不同（华彩写成真实时值、琶音等）
    sm = difflib.SequenceMatcher(None, [x[1] for x in only_a], [y[1] for y in only_b], autojunk=False)
    seq = [(only_a[i + k], only_b[j + k]) for i, j, n in sm.get_matching_blocks() if n >= 3 for k in range(n)
           if abs(only_a[i + k][0] - only_b[j + k][0]) < 16]
    sa, sb = {p[0] for p in seq}, {p[1] for p in seq}
    only_a, only_b = [x for x in only_a if x not in sa], [y for y in only_b if y not in sb]
    starts = collections.defaultdict(list)
    for t, m, _ in a["main"] + moved(b_notes, s):
        starts[m].append(t)
    gt = sorted(t for t, _ in a["grace"])
    durs, again, cut = [], 0, 0
    for x, db in pairs:
        da = x[2] - x[0]
        if abs(da - db) <= 0.04:
            continue
        # 同一个键被另一个声部重新弹下：两边在哪里截断不同，听起来一样
        if any(x[0] + EPS < t < x[0] + max(da, db) - EPS for t in starts[x[1]]):
            again += 1
        elif db < da and any(x[2] - 2 <= t <= x[2] + EPS for t in gt):
            cut += 1  # 后面有倚音，MIDI 里提前放开
        else:
            durs.append((x, db))
    return dict(n=len(a["main"]), m=len(b_notes), hit=len(pairs), only_a=only_a, only_b=only_b, durs=durs, again=again, cut=cut,
                drift=drift, seq=seq, shift=s, grace=len(grace), g_hit=len(grace) - len(g_a), g_a=g_a, g_b=g_b)


def variants(path):
    with tempfile.TemporaryDirectory() as tmp:
        yield "展开反复", dump(path)
        yield "展开反复、不跳转", dump(strip(path, tmp, JUMP))
        yield "按书写顺序", dump(strip(path, tmp, FORM))


def check(path, other):
    """→ (方式, 甲的数据, 结果)，取对上最多的一种。"""
    best = None
    other = Path(other)
    for how, a in variants(path):
        if other.suffix.lower() == ".mxl":
            for how2, b in variants(other):
                if how2 != how:
                    continue
                r = compare(a, b["main"], b["grace"])
                k = r["hit"] / max(1, r["n"], r["m"])
                if best is None or k > best[0]:
                    best = (k, how, a, r)
        else:
            r = compare(a, midi(other)[0])
            k = r["hit"] / max(1, r["n"], r["m"])
            if best is None or k > best[0]:
                best = (k, how, a, r)
    return best[1:]


def where(a, t):
    b = a["bars"]
    i = max(0, bisect.bisect_right([x[0] for x in b], t + EPS) - 1)
    return f"{b[i][2]} 小节 @{t - b[i][0]:.3g}"


def clean(r):
    return not (r["only_a"] or r["only_b"] or r["durs"] or r["seq"] or r["g_a"] or r["g_b"])


def show(how, a, r, limit=40):
    print(f"{how}：甲 {r['n']} 音，乙 {r['m']} 音，起点和音高都对上 {r['hit']}"
          + (f"（整体平移 {r['shift']:g} 拍）" if r["shift"] else "")
          + f"；倚音 {r['g_hit']}/{r['grace']}；时值不同 {len(r['durs'])}（不算 {r['again']} 个同一个键被重新弹下、{r['cut']} 个被后面的倚音截短的）")
    for t, d, n in r["drift"]:
        print(f"  从 {where(a, t)} 起有 {n} 个音乙一律{'晚' if d > 0 else '早'} {abs(d):.3g} 拍，已对上")
    if r["seq"]:
        print(f"  {len(r['seq'])} 个音次序相同、位置不同：{where(a, r['seq'][0][0][0])} 到 {where(a, r['seq'][-1][0][0])}")
    if clean(r):
        print("  一致")
    lines = [(t, f"只有甲有 {name(m)}（{e - t:.3g} 拍）") for t, m, e in r["only_a"]] \
        + [(t, f"只有乙有 {name(m)}（{e - t:.3g} 拍）") for t, m, e in r["only_b"]] \
        + [(x[0], f"时值 {name(x[1])}：甲 {x[2] - x[0]:.3g}，乙 {d:.3g}") for x, d in r["durs"]] \
        + [(t, f"倚音只有甲有 {name(m)}") for t, m in r["g_a"]] + [(t, f"倚音只有乙有 {name(m)}") for t, m in r["g_b"]]
    lines.sort()
    for t, l in lines[:limit]:
        print(f"  {where(a, t)}  {l}")
    if len(lines) > limit:
        print(f"  ……还有 {len(lines) - limit} 条，--all 看全部")


def main():
    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    if len(args) != 2:
        sys.exit(__doc__)
    limit = 10 ** 9 if "--all" in sys.argv else 0 if "--brief" in sys.argv else 40
    if "--diff" in sys.argv:
        a, b = ([d for _, d in variants(x)][-1] for x in args)
        r = compare(a, b["main"], b["grace"])
        show("按书写顺序", a, r, limit)
    else:
        how, a, r = check(*args)
        show(how, a, r, limit)
    sys.exit(not clean(r))


if __name__ == "__main__":
    main()
