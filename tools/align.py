"""把钢琴演奏录音的 MIDI 和一份 .mxl 按顺序对齐，找两边不一样的音。演奏只作旁证。

    python3 -I tools/align.py 谱.mxl 演奏.mid [演奏2.mid …]              每小节列"没弹 / 多弹"
    python3 -I tools/align.py 谱.mxl 演奏.mid … --show 起小节 止小节      按谱上每个位置列出实际弹到的音

--bars a b     只列这些小节
--min k        至少 k 份演奏都这样才列（默认过半）
--no-repeats   先去掉反复记号和房子记号，按书写顺序对齐（演奏者不弹反复时用）
--times        和 --show 一起用，带上每个音的秒数
需要 numpy。
"""
import argparse, os, re, struct, sys, tempfile, zipfile
from collections import defaultdict
import numpy as np

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
import check  # noqa: E402

NAMES = 'C C# D Eb E F F# G Ab A Bb B'.split()


def name(p):
    return f'{NAMES[p % 12]}{p // 12 - 1}'


def midi(path):
    d = open(path, 'rb').read()
    _, count, ppq = struct.unpack('>HHH', d[8:14])
    i, events = 14, []
    for _ in range(count):
        size = struct.unpack('>I', d[i + 4:i + 8])[0]
        e, i = d[i + 8:i + 8 + size], i + 8 + size
        k = t = st = 0

        def num(k):
            v = 0
            while True:
                v, k = v << 7 | e[k] & 127, k + 1
                if e[k - 1] < 128:
                    return v, k
        while k < len(e):
            dt, k = num(k)
            t += dt
            if e[k] >= 128:
                st, k = e[k], k + 1
            if st == 255:
                kind = e[k]
                n, k = num(k + 1)
                if kind == 0x51:
                    events.append((t, 0, int.from_bytes(e[k:k + 3], 'big')))
                k += n
            elif st in (240, 247):
                n, k = num(k)
                k += n
            elif st >> 4 in (12, 13):
                k += 1
            else:
                if st >> 4 == 9 and e[k + 1]:
                    events.append((t, 1, e[k]))
                k += 2
    events.sort()
    sec, last, us, out = 0.0, 0, 500000, []
    for t, kind, v in events:
        sec += (t - last) * us / ppq / 1e6
        last = t
        if kind:
            out.append((sec, v))
        else:
            us = v
    return out


def without_repeats(path, out):
    with zipfile.ZipFile(path) as z, zipfile.ZipFile(out, 'w') as o:
        for n in z.namelist():
            d = z.read(n)
            if n.endswith(('.xml', '.musicxml')):
                d = re.sub(rb'<(repeat|ending)\b[^>]*?(/>|>[^<]*</\1>)', b'', d)
            o.writestr(n, d)


def score(path, repeats=True):
    if repeats:
        _, ms = check.read(path)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            plain = os.path.join(tmp, 'plain.mxl')
            without_repeats(path, plain)
            _, ms = check.read(plain)
    groups, base = [], 0
    for i in check.playback(ms):
        m = ms[i]
        at = defaultdict(list)
        for n in m.notes:
            if not n.stop:
                at[n.t].append(n)
        for t in sorted(at):
            # 两个声部同时写的同一个音，键只按一次
            groups.append((i, t, list({n.midi: n for n in at[t]}.values())))
        base += m.len
    return ms, groups


def align(groups, perf):
    N, M = len(groups), len(perf)
    has = np.zeros((128, N), bool)
    for i, (_, _, ns) in enumerate(groups):
        for n in ns:
            has[n.midi, i] = True
    size = np.array([len(g[2]) for g in groups], np.float32)
    near = has.copy()
    for k in (1, 2):
        near[:, k:] |= has[:, :-k]
        near[:, :-k] |= has[:, k:]
    cost = np.where(has, 0.0, np.where(near, 0.5, 1.0)).astype(np.float32)
    SKIP = 8
    back = np.zeros((M, N), np.int8)
    prev = np.full(N, np.inf, np.float32)
    prev[:4] = cost[perf[0][1], :4]
    cum = np.concatenate([[0], np.cumsum(size)])
    for j in range(1, M):
        p = perf[j][1]
        best = prev.copy()
        step = np.zeros(N, np.int8)
        for k in range(1, SKIP + 1):
            c = np.full(N, np.inf, np.float32)
            # 跳过的组按其音数罚分
            c[k:] = prev[:-k] + 0.8 * (cum[k:N] - cum[1:N - k + 1])
            better = c < best
            best[better], step[better] = c[better], k
        # 停在同一组上：同一组里的音不该比组里的音多很多
        prev = best + cost[p]
        back[j] = step
    i = N - 1 if not np.isfinite(prev).any() else int(np.argmin(prev + 0.8 * (cum[N] - cum[1:])))
    who = [0] * M
    for j in range(M - 1, -1, -1):
        who[j] = i
        i -= int(back[j, i])
    return who


def compare(ms, groups, perf, window):
    who = align(groups, perf)
    hit = defaultdict(list)
    for (t, p), i in zip(perf, who):
        if any(n.midi == p for n in groups[i][2]):
            hit[i].append(t)
    xs = sorted(hit)
    T = np.interp(range(len(groups)), xs, [float(np.median(hit[i])) for i in xs])
    T = np.maximum.accumulate(T)
    pool = defaultdict(list)
    for j, (t, p) in enumerate(perf):
        pool[p].append([t, j, False])
    want = sorted(((abs(e[0] - T[i]), i, k, n, e) for i, g in enumerate(groups) for k, n in enumerate(g[2])
                   for e in pool[n.midi] if abs(e[0] - T[i]) < window), key=lambda x: x[0])
    done, used = set(), set()
    for _, i, k, n, e in want:
        if (i, k) not in done and e[1] not in used:
            done.add((i, k))
            used.add(e[1])
    missing = {(g[0], g[1], n.midi, n.staff, bool(n.grace)) for i, g in enumerate(groups) for k, n in enumerate(g[2]) if (i, k) not in done}
    extra = defaultdict(int)
    for j, (t, p) in enumerate(perf):
        if j not in used:
            i = max(0, int(np.searchsorted(T, t + 0.05, side='right')) - 1)
            extra[groups[i][0], p, groups[i][1]] += 1
    rate = len(done) / sum(len(g[2]) for g in groups)
    return missing, extra, rate


def show(ms, groups, path, first, last, times):
    perf = midi(path)
    out = defaultdict(list)
    for (t, p), i in zip(perf, align(groups, perf)):
        out[i].append(f'{name(p)}:{t:.2f}' if times else name(p))
    print('#', os.path.basename(path))
    for i, (bar, t, ns) in enumerate(groups):
        if first <= int(ms[bar].number) <= last:
            print(f'{ms[bar].number}@{t / check.Q:g} 谱 {"/".join(name(n.midi) for n in ns)} | 弹 {" ".join(out[i])}')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('score')
    ap.add_argument('midi', nargs='+')
    ap.add_argument('--bars', nargs=2, type=int)
    ap.add_argument('--show', nargs=2, type=int)
    ap.add_argument('--min', type=int)
    ap.add_argument('--no-repeats', action='store_true')
    ap.add_argument('--times', action='store_true')
    args = ap.parse_args()
    ms, groups = score(args.score, repeats=not args.no_repeats)
    if args.show:
        for path in args.midi:
            show(ms, groups, path, *args.show, args.times)
        return
    need = args.min or max(1, len(args.midi) // 2 + 1)
    miss, extra = defaultdict(int), defaultdict(int)
    ex_at = defaultdict(set)
    for path in args.midi:
        m, e, rate = compare(ms, groups, midi(path), 0.35)
        print(f'# {os.path.basename(path)[:60]}：对上 {rate:.1%}')
        for k in m:
            miss[k] += 1
        seen = set()
        for (b, p, t), c in e.items():
            seen.add((b, p))
            ex_at[b, p].add(round(t / check.Q, 2))
        for k in seen:
            extra[k] += 1
    bars = defaultdict(lambda: ([], []))
    for (b, t, p, st, g), c in sorted(miss.items()):
        if c >= need:
            bars[b][0].append(f'{"RH" if st == 1 else "LH"}@{t / check.Q:g} {name(p)}{"(倚)" if g else ""}×{c}')
    for (b, p), c in sorted(extra.items()):
        if c >= need:
            bars[b][1].append(f'{name(p)}×{c}@{",".join(f"{x:g}" for x in sorted(ex_at[b, p])[:4])}')
    for b in sorted(bars):
        n = int(ms[b].number)
        if args.bars and not args.bars[0] <= n <= args.bars[1]:
            continue
        a, c = bars[b]
        print(f'{ms[b].number}: ' + ('没弹 ' + ' '.join(a) if a else '') + ('  |  多弹 ' + ' '.join(c) if c else ''))


if __name__ == "__main__":
    main()
