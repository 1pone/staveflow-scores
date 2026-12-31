"""检查 .mxl：能否导入、时值、音高、延音线、演奏顺序、总时长；比较同一首曲子的几个版本。只用标准库，Python 3.11+。

python3 -I tools/check.py 甲.mxl [乙.mxl …]               # 逐个检查；有错误时退出码为 1
python3 -I tools/check.py 甲.mxl --against 乙.mxl [丙.mxl]  # 再逐音比较，列出每处差异
python3 -I tools/check.py 甲.mxl --brief --against 乙.mxl 现代版.mxl  # 只列甲和最后一份不同的地方，先看这个
python3 -I tools/check.py 甲.mxl --against 乙.mxl 丙.mxl --draft  # 把"只有甲不同"的地方起草成修正文件的条目
python3 -I tools/check.py 甲.mxl --twins                  # 列出曲中"几乎一样"的小节之间的差别，找录入错误用
python3 -I tools/check.py 甲.mxl --bars 12 13             # 按时刻列出这些小节的音和它在第几秒
python3 -I tools/check.py 甲.mxl --krn 甲.krn             # 甲是 --raw 转出的：直接数 krn 里的音来对照，查转换有没有丢音、错音

"错误"必须处理；"留意"是可能正常的地方，要看过。位置写成 @拍（小节内从 0 起的四分音符数），RH/LH 是上/下行谱表。
读法照 Staveflow 的 src/import_xml.rs 和 score.rs，所以查到的就是应用里会听到的。
"""
import argparse, difflib, os, re, subprocess, sys, tempfile, zipfile
from collections import Counter, defaultdict
from fractions import Fraction as F
from pathlib import Path
import xml.etree.ElementTree as ET

Q = 10080
BIN = Path(__file__).resolve().parent.parent / 'work' / 'bin'
SHARP = 'C C# D D# E F F# G G# A A# B'.split()
STEP = {'C': 0, 'D': 2, 'E': 4, 'F': 5, 'G': 7, 'A': 9, 'B': 11}


LOOSE = set()  # 由 MIDI 转来的：只比音高和大致位置


class N:
    """一个音符头；t、dur 以 1/10080 个四分音符计，t 从小节开头算。"""
    __slots__ = 't dur midi name staff voice start stop grace order tied arp'.split()


class M:
    def __init__(self):
        self.number, self.implicit, self.len, self.time, self.key = '', False, 0, (4, 4), 0
        self.notes, self.spans, self.tempos, self.pedals, self.clefs, self.dyns = [], [], [], [], [], 0
        self.fwd, self.back, self.endings, self.flags = False, None, set(), set()


def read(path):
    z = Path(path)
    if z.suffix == '.mxl':
        with zipfile.ZipFile(z) as f:
            box = ET.fromstring(f.read('META-INF/container.xml'))
            root = ET.fromstring(f.read(box.find('.//{*}rootfile').get('full-path')))
    else:
        root = ET.fromstring(z.read_bytes())
    for e in root.iter():
        e.tag = e.tag.split('}')[-1]
    bars, base = [], 0
    for pi, part in enumerate(root.findall('part')):
        div, ends, clefs = 1, set(), {}
        key, time = 0, (4, 4)
        for mi, me in enumerate(part.findall('measure')):
            if mi == len(bars):
                bars.append(M())
            m = bars[mi]
            m.number, m.implicit = me.get('number', ''), me.get('implicit') == 'yes'
            cur = top = last = 0
            stop, order = False, 0
            for e in me:
                size = lambda: int(float(e.findtext('duration') or 0)) * Q // div
                if e.tag == 'attributes':
                    div = int(float(e.findtext('divisions') or div))
                    key = int(e.findtext('key/fifths') or key)
                    for c in e.findall('clef'):
                        st = min(2, int(c.get('number', '1')) + base)
                        v = c.findtext('sign') + (c.findtext('line') or '')
                        if cur == 0 and mi and clefs.get(st, v) != v:
                            m.clefs.append(st)
                        clefs[st] = v
                    if e.find('time/beats') is not None:
                        time = (sum(int(x) for x in e.findtext('time/beats').split('+')), int(e.findtext('time/beat-type')))
                elif e.tag == 'backup':
                    cur = max(0, cur - size())
                elif e.tag == 'forward':
                    cur += size()
                    top = max(top, cur)
                elif e.tag == 'barline':
                    r, en = e.find('repeat'), e.find('ending')
                    if r is not None:
                        if r.get('direction') == 'forward':
                            m.fwd = True
                        else:
                            m.back = int(r.get('times') or 2)
                    if en is not None:
                        if en.get('type') == 'start':
                            ends = {int(x) for x in re.findall(r'\d+', en.get('number', '1'))}
                        else:
                            stop = True
                elif e.tag in ('direction', 'sound'):
                    s = e if e.tag == 'sound' else e.find('sound')
                    bpm = None
                    if (mt := e.find('direction-type/metronome')) is not None and mt.findtext('per-minute'):
                        unit = {'whole': 4, 'half': 2, 'quarter': 1, 'eighth': .5, '16th': .25}.get(mt.findtext('beat-unit'), 1)
                        num = re.search(r'[\d.]+', mt.findtext('per-minute'))
                        bpm = num and float(num[0]) * unit * (1.5 if mt.find('beat-unit-dot') is not None else 1)
                    if s is not None:
                        bpm = float(s.get('tempo') or 0) or bpm
                        m.flags |= {k for k in ('dacapo', 'dalsegno', 'fine', 'tocoda', 'segno', 'coda') if s.get(k, 'no') != 'no'}
                    if e.find('direction-type/segno') is not None:
                        m.flags.add('segno')
                    if bpm:
                        m.tempos.append((cur, bpm))
                    m.dyns += e.find('direction-type/dynamics') is not None
                    for p in e.findall('direction-type/pedal'):
                        m.pedals.append((cur, p.get('type')))
                elif e.tag == 'note' and e.find('cue') is None:
                    n = N()
                    n.grace = e.find('grace') is not None
                    n.dur = 0 if n.grace else round(float(e.findtext('duration') or 0) * Q / div)
                    if e.find('chord') is None:
                        last = cur
                        cur += n.dur
                        top = max(top, cur)
                    n.t = last
                    n.staff = min(2, int(e.findtext('staff') or 1) + base)
                    n.voice = pi * 16 + int(e.findtext('voice') or 1)
                    if e.find('chord') is None and not n.grace:
                        m.spans.append((n.voice, n.t, n.t + n.dur))
                    p = e.find('pitch')
                    if p is None:
                        continue
                    alter = round(float(p.findtext('alter') or 0))
                    octave = int(p.findtext('octave'))
                    n.midi = 12 * octave + 12 + STEP[p.findtext('step')] + alter
                    n.name = p.findtext('step') + ('#' * alter if alter > 0 else 'b' * -alter) + str(octave)
                    ties = {x.get('type') for x in e.findall('tie')}
                    n.start, n.stop = 'start' in ties, 'stop' in ties
                    n.arp = e.find('notations/arpeggiate') is not None
                    order += 1
                    n.order, n.tied = order, False
                    m.notes.append(n)
            nominal = Q * 4 * time[0] // time[1]
            m.len = max(m.len, top or nominal)
            if pi == 0:
                m.key, m.time, m.endings = key, time, set(ends)
            if stop:
                ends = set()
        base += max([int(x.text) for x in part.iter('staves')], default=1)
    if root.findtext('identification/encoding/software') == 'mid2mxl':
        LOOSE.add(id(bars))
    title = root.findtext('work/work-title') or root.findtext('movement-title') or ''
    return title, bars


def playback(ms):
    """score.rs 的 playback_order。"""
    def later(i, n):
        for m in ms[i + 1:]:
            if not m.endings:
                return False
            if n in m.endings:
                return True
        return False
    out, i, p, start, inside, jumped = [], 0, 1, 0, False, False
    while i < len(ms) and len(out) < 20000:
        m = ms[i]
        if inside and not m.endings:
            p, start = 1, i
        inside = bool(m.endings)
        if m.fwd and start != i:
            start, p = i, 1
        if inside and (1 in m.endings and later(i, 2) if jumped else p not in m.endings):
            i += 1
            continue
        out.append(i)
        if jumped:
            if 'fine' in m.flags:
                break
            coda = next((j for j in range(i + 1, len(ms)) if 'coda' in ms[j].flags), None) if 'tocoda' in m.flags else None
            i = i + 1 if coda is None else coda
            continue
        if m.back:
            if (p == 1 and 1 in m.endings or p + 1 in m.endings or later(i, p + 1)) if inside else p < m.back:
                p, i, inside = p + 1, start, False
                continue
            p, start = 1, i + 1
        if m.flags & {'dacapo', 'dalsegno'}:
            jumped, inside = True, False
            i = next((j for j, x in enumerate(ms) if 'segno' in x.flags), 0) if 'dalsegno' in m.flags else 0
            continue
        i += 1
    return out


def at(t):
    return f'@{round(t / Q, 3):g}'


def hand(st):
    return 'RH' if st == 1 else 'LH'


def label(ms, i):
    b = ms[i]
    twice = b.implicit and i and ms[i - 1].number == b.number
    return f'第 {b.number} 小节' + ('（后半）' if twice else '')


def check(path, bars, quiet=False):
    errs, notes = [], []
    title, ms = bars
    err = lambda i, s: errs.append((i, s))
    see = lambda i, s: notes.append((i, s))
    # 导入
    count = None
    if (BIN / 'staveflow').exists():
        with tempfile.TemporaryDirectory() as home:
            env = {**os.environ, 'STAVEFLOW_HOME': home}
            r = subprocess.run([BIN / 'staveflow', 'import', path], env=env, capture_output=True, text=True)
            if r.returncode:
                err(0, 'Staveflow 导入失败：' + (r.stderr or r.stdout).strip())
            r = subprocess.run([BIN / 'snapshot', path, Path(home) / 'x', '0'], env={**env, 'W': '400', 'H': '300', 'SECS': '0.1'}, capture_output=True, text=True)
            if got := re.search(r'(\d+) 小节 (\d+) 音', r.stdout):
                count = int(got[1]), int(got[2])
    # 时值
    part = 0
    clash = defaultdict(list)
    for i, m in enumerate(ms):
        nominal = Q * 4 * m.time[0] // m.time[1]
        lanes = defaultdict(list)
        for v, a, b in m.spans:
            lanes[v].append((a, b))
        for v, xs in lanes.items():
            xs.sort()
            for (a, b), (c, d) in zip(xs, xs[1:]):
                if c < b - 8:
                    err(i, f'第 {v} 声部 {at(c)} 的音和前一个音重叠 {(b - c) / Q:g} 拍')
        if m.len > nominal + 8:
            see(i, f'小节长 {m.len / Q:g} 拍，拍号是 {m.time[0]}/{m.time[1]}（自由节奏的长小节？）')
        sound = max((n.t + n.dur for n in m.notes), default=0)
        filled = max((b for _, _, b in m.spans), default=0)
        if m.notes and filled < m.len - 8:
            err(i, f'所有声部只到 {filled / Q:g} 拍，小节长 {m.len / Q:g} 拍')
        # 不足一小节：弱起和曲尾互补、被反复记号断开的两半相加，都算对
        if m.len < nominal - 8:
            whole = part + m.len
            part = 0 if abs(whole - nominal) <= 8 else whole
            if i == 0:  # 弱起；但第一小节也可能被反复记号断成两半
                part = m.len if len(ms) > 1 and abs(m.len + ms[1].len - nominal) <= 8 else 0
            elif part and i + 1 == len(ms) and abs(part + ms[0].len - nominal) <= 8:
                part = 0
            elif part and m.back and i + 1 < len(ms) and ms[i + 1].len >= nominal - 8 and abs(part + ms[max((j for j in range(i + 1) if ms[j].fwd), default=0)].len - nominal) <= 8:
                part = 0  # 房子末尾和反复回去的弱起相补
            elif part and (i + 1 == len(ms) or ms[i + 1].len >= nominal - 8):
                (see if i + 1 == len(ms) else err)(i, f'小节只有 {part / Q:g} 拍，拍号是 {m.time[0]}/{m.time[1]}')
                part = 0
        else:
            part = 0
        # 音高
        for n in m.notes:
            if not 21 <= n.midi <= 108:
                err(i, f'{hand(n.staff)} {at(n.t)} {n.name} 超出 88 键')
            elif n.midi > 103 or n.midi < 24:
                see(i, f'{hand(n.staff)} {at(n.t)} {n.name} 音区极端')
        groups = defaultdict(list)
        for n in m.notes:
            groups[n.staff, n.t, n.grace and n.order].append(n)
        for (st, t, g), ns in sorted(groups.items()):
            lo, hi = min(ns, key=lambda n: n.midi), max(ns, key=lambda n: n.midi)
            if hi.midi - lo.midi > 16 and not any(n.arp for n in ns):
                see(i, f'{hand(st)} {at(t)} 同时按 {lo.name}–{hi.name}，跨 {hi.midi - lo.midi} 个半音')
            twin = [k for k, c in Counter((n.voice, n.midi) for n in ns).items() if c > 1]
            if twin:
                err(i, f'{hand(st)} {at(t)} 同一声部里 {next(n.name for n in ns if n.midi == twin[0][1])} 写了两次')
        # 同一时刻两只手里出现同音名、升降不同的音，或小二度叠在一起
        on = defaultdict(list)
        for n in m.notes:
            if not n.grace:
                on[n.t].append(n)
        for t, ns in sorted(on.items()):
            low = [x for x in m.notes if not x.grace and x.t <= t < x.t + x.dur]
            seen = set()
            for a in ns:
                for b in low:
                    if a.name[0] == b.name[0] and (a.midi - b.midi) % 12 in (1, 11) and (b.name, a.name) not in seen:
                        seen.add((a.name, b.name))
                        clash[hand(a.staff), a.name, hand(b.staff), b.name].append((i, t))
        # 单独一个音离前后都很远
        lanes = defaultdict(list)
        for n in m.notes:
            if not n.grace:
                lanes[n.staff, n.voice].append(n)
        for ns in lanes.values():
            tops = {}
            for n in ns:
                tops[n.t] = max(tops.get(n.t, n), n, key=lambda n: n.midi)
            xs = [tops[t] for t in sorted(tops)]
            for a, b, c in zip(xs, xs[1:], xs[2:]):
                if min(abs(b.midi - a.midi), abs(b.midi - c.midi)) > 24 and abs(a.midi - c.midi) < 12:
                    see(i, f'{hand(b.staff)} {at(b.t)} {b.name} 比前后的 {a.name}、{c.name} 远两个八度以上')
        n12 = Counter()
        for n in sorted(m.notes, key=lambda n: n.order):
            n12[n.voice, n.t] = n12[n.voice, n.t] + 1 if n.grace else 0
            if n12[n.voice, n.t] == 13:
                err(i, f'{hand(n.staff)} {at(n.t)} 一串倚音超过 12 个，多出来的会挤在一起响')
        if i == 0 and any(n.grace and n.t == 0 for n in m.notes):
            see(i, '全曲第一拍前就有倚音，时间不够会挤在一起')
    for (h1, n1, h2, n2), xs in clash.items():
        see(xs[0][0], f'{h1} {n1} 和 {h2} {n2} 同时响（漏了升降号？）：' + ' '.join(f'{ms[i].number}{at(t)}' for i, t in xs))
    # 延音线：在演奏顺序里按（谱表，音高）接
    order = playback(ms)
    opened, heads, sec, bpm, t0 = {}, 0, 0.0, None, 0
    play = 0
    said = set()
    def once(i, s, f):
        if (i, s) not in said:
            said.add((i, s))
            f(i, s)
    length = 0
    for pos, i in enumerate(order):
        m = ms[i]
        jump = pos and order[pos - 1] != i - 1
        heads += len(m.notes)
        for n in sorted(m.notes, key=lambda n: (n.t, not n.grace, n.staff, n.voice, n.midi)):
            if n.grace:
                continue
            T = length + n.t
            k = (n.staff, n.midi)
            if n.stop:
                if k in opened and abs(opened[k][0] - T) < Q // 16:
                    if n.start:
                        opened[k] = (T + n.dur, i, n)
                    else:
                        del opened[k]
                    continue
                other = opened.get((3 - n.staff, n.midi))
                if other and abs(other[0] - T) < Q // 16:
                    once(i, f'{hand(n.staff)} {at(n.t)} {n.name} 的延音线从另一行谱表接过来，应用里会重新弹一次', err)
                    del opened[3 - n.staff, n.midi]
                elif not jump:
                    once(i, f'{hand(n.staff)} {at(n.t)} {n.name} 有延音线的终点，但前面没有接上的音', err)
            if n.start:
                opened[k] = (T + n.dur, i, n)
        for k, (end, j, n) in list(opened.items()):
            if end < length + m.len - Q // 16:
                if not (jump and abs(end - length) < Q // 16):   # 连向第一房子的延音线，跳到别处时不算错
                    once(j, f'{hand(n.staff)} {at(n.t)} {n.name} 的延音线没有接到后面的音', err)
                del opened[k]
        length += m.len
        # 时长
        c = 0
        for t, v in sorted(m.tempos):
            sec += (t - c) / Q * 60 / (bpm or v)
            bpm, c = v, t
        sec += (m.len - c) / Q * 60 / (bpm or 100)
    for end, j, n in opened.values():
        once(j, f'{hand(n.staff)} {at(n.t)} {n.name} 的延音线没有接到后面的音', err)
    if not any(m.tempos for m in ms):
        err(0, '没有速度')
    if not any(m.dyns for m in ms):
        see(0, '全曲没有力度记号')
    if count and count != (len(order), heads):
        err(0, f'Staveflow 读到 {count[0]} 小节 {count[1]} 音，这里算出 {len(order)} 小节 {heads} 音')
    down, last = None, 0
    for i, m in enumerate(ms):
        if m.clefs and not (m.endings or ms[i - 1].back or ms[i - 1].flags & {'dacapo', 'dalsegno'}):
            see(i, '谱号写在小节开头，Staveflow 不画，要写在前一小节末尾')
        for t, k in m.pedals:
            if k == 'start' and down is not None:
                see(i, f'{at(t)} 踏板还没放开又踩下')
            if k in ('start', 'change'):
                down = i
            elif k == 'stop':
                down = None
        if down is not None and i - down == 8:
            see(down, '踏板踩下后 8 个小节没有放开或换')
    if not 20 <= sec <= 1800:
        err(0, f'全曲 {sec:.0f} 秒，不合理')
    # 演奏顺序写成段
    seg, a = [], 0
    for x in range(1, len(order) + 1):
        if x == len(order) or order[x] != order[x - 1] + 1:
            seg.append(f'{ms[order[a]].number}–{ms[order[x - 1]].number}')
            a = x
    pace = ', '.join(dict.fromkeys(f'{v:g}' for m in ms for _, v in m.tempos))
    print(f'{Path(path).name}：{title}')
    print(f'  {len(ms)} 小节 {sum(len(m.notes) for m in ms)} 音；{ms[0].time[0]}/{ms[0].time[1]}，{ms[0].key:+d}；演奏顺序 {" ".join(seg)}；♩= {pace}；全曲 {round(sec) // 60}:{round(sec) % 60:02d}'
          + ('' if count else '；没有 work/bin，未试导入'))
    for name, xs in (('错误', errs), ('留意', [] if quiet else notes)):
        for i, s in sorted(xs, key=lambda x: x[0]):
            print(f'  {name} {label(ms, i)} {s}')
    print(f'  {len(errs)} 处错误，{len(notes)} 处留意')
    return not errs


def joined(ms):
    """按完整小节合并（被反复记号、复纵线断开的两半接起来），返回 [(名称, 长度, 音)]，延音线并成一个长音。"""
    out = []
    for i, m in enumerate(ms):
        nominal = Q * 4 * m.time[0] // m.time[1]
        if out and i > 1 and m.len < nominal and out[-1][3] and out[-1][1] + m.len <= nominal:
            off = out[-1][1]
            out[-1][1] += m.len
            out[-1][3] = out[-1][1] < nominal
        else:
            off = 0
            out.append([m.number, m.len, [], m.len < nominal and i > 0])
        for n in m.notes:
            out[-1][2].append((n.t + off, n))
    res, opened, base = [], {}, 0
    for num, ln, ns, _ in out:
        evs, graces = [], defaultdict(list)
        for t, n in sorted(ns, key=lambda x: (x[0], not x[1].grace, x[1].order)):
            if n.grace:
                graces[n.voice, t].append(n)
                evs.append([t, 0, n.midi, n.name, n.staff, True, len(graces[n.voice, t])])
                continue
            k = n.midi
            if n.stop and k in opened and abs(opened[k][1] - base - t) < Q // 16:
                opened[k][0][1] += n.dur
                opened[k][1] += n.dur
                if not n.start:
                    del opened[k]
                continue
            ev = [t, n.dur, n.midi, n.name, n.staff, False, 0]
            evs.append(ev)
            if n.start:
                opened[k] = [ev, base + t + n.dur]
        res.append((num, ln, evs))
        base += ln
    return res


def align(a, b):
    """小节数不同时按音高内容对齐；返回 b 的下标列表，None 表示没有对应。"""
    if len(a) == len(b):
        return list(range(len(a)))
    bag = lambda x: Counter(e[2] for e in x[2])
    A, B = [bag(x) for x in a], [bag(x) for x in b]
    sim = lambda x, y: (2 * sum((x & y).values()) + 1) / (sum(x.values()) + sum(y.values()) + 1)
    best = [[0.0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) - 1, -1, -1):
        for j in range(len(b) - 1, -1, -1):
            best[i][j] = max(best[i + 1][j], best[i][j + 1], best[i + 1][j + 1] + sim(A[i], B[j]) - 0.2)
    out, i, j = [None] * len(a), 0, 0
    while i < len(a) and j < len(b):
        if best[i][j] == best[i + 1][j + 1] + sim(A[i], B[j]) - 0.2:
            out[i] = j
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1
    return out


def tone(name):
    return 12 * int(name[-1]) + STEP[name[0]] + name.count('#') - name[1:].count('b')


def match(cols, loose=()):
    """把各版本同一小节的音一一配对。cols: 每版的音（None 表示没有这小节）。返回 [每版的音或 None] 的列表。"""
    rows = []
    used = [set() for _ in cols]
    for v, evs in enumerate(cols):
        for k, e in enumerate(evs or []):
            if k in used[v]:
                continue
            row = [None] * len(cols)
            for w in range(v, len(cols)):
                j = k if w == v else min((j for j, x in enumerate(cols[w] or []) if j not in used[w] and x[2] == e[2] and (abs(x[0] - e[0]) <= 0.7 * Q if w in loose or v in loose else x[5] == e[5] and abs(x[0] - e[0]) <= 24)),
                                         key=lambda j: (abs(cols[w][j][0] - e[0]), abs(cols[w][j][4] - e[4])), default=None)
                if j is not None:
                    used[w].add(j)
                    row[w] = cols[w][j]
            rows.append(row)
    # 同一个音错开不到一拍，或者一边写成倚音：算同一个音的不同写法，不算多和少
    first = lambda r: next(x for x in r if x)
    part = [r for r in rows if any(x is None and c is not None for x, c in zip(r, cols))]
    done = [r for r in rows if r not in part]
    part.sort(key=lambda r: (first(r)[0], first(r)[2]))
    i = 0
    while i < len(part):
        best = None
        for j in range(i + 1, len(part)):
            a, b = first(part[i]), first(part[j])
            if a[2] == b[2] and abs(a[0] - b[0]) < Q and not any(x and y for x, y in zip(part[i], part[j])):
                if best is None or abs(a[0] - b[0]) < best[0]:
                    best = abs(a[0] - b[0]), j
        if best:
            part[i] = [x or y for x, y in zip(part[i], part.pop(best[1]))]
        else:
            i += 1
    return done + part


def differences(cols, staves=False, loose=()):
    """返回 [(时刻, 说明)]。行首 ★ 表示别的版本彼此一致、只有第一个版本不同。"""
    out, other = [], defaultdict(list)
    lone = lambda cells: '★' if len({c for w, (c, y) in enumerate(zip(cells, cols)) if w and w not in loose and y is not None}) == 1 and len(cols) > 2 else ''
    shifted, miss, long = [], defaultdict(lambda: [[] for _ in cols]), defaultdict(list)
    extra, lack = [], []
    for row in match(cols, loose):
        have = [x for x, c in zip(row, cols) if c is not None]
        e = next(x for x in row if x)
        if not any(x for w, x in enumerate(row) if w not in loose):
            extra.append((e[0], e[3]))
            continue
        if None not in [x for w, (x, c) in enumerate(zip(row, cols)) if c is not None and w not in loose] and None in have:
            lack.append((e[0], e[3]))
        elif None in have:
            key = next((k for k in miss if abs(k[0] - e[0]) <= 24 and k[1:] == (e[5], e[4])), (e[0], e[5], e[4]))
            for w, x in enumerate(row):
                if x:
                    miss[key][w].append(x[3] + ('' if x[5] else f'({round(x[1] / Q, 3):g})'))
            continue
        row = [None if w in loose else x for w, x in enumerate(row)]
        have = [x for x in row if x]
        if max(x[0] for x in have) - min(x[0] for x in have) > 24 or len({x[5] for x in have}) > 1:
            shifted.append((e[0], e, row))
        elif not e[5] and max(x[1] for x in have) - min(x[1] for x in have) > 24:
            long[e[0], e[4], tuple(x and round(x[1] / Q, 3) for x in row)].append(e[3])
        if len({x[4] for x in have}) > 1:
            other[tuple(x and x[4] for x in row)].append((e[0], e[3]))
    for (t, g, st), cells in miss.items():
        cells = ['（没有这小节）' if y is None else '+'.join(sorted(c)) or '—' for c, y in zip(cells, cols)]
        out.append((t, f'{lone([re.sub(r"[(].*?[)]", "", c) for c in cells])}{at(t)} {hand(st)} {"倚音" if g else "音"}：' + ' / '.join(cells)))
    for (t, st, d), names in long.items():
        out.append((t, f'{lone(d)}{at(t)} {hand(st)} {"+".join(names)} 时值：' + ' / '.join('—' if x is None else f'{x:g}' for x in d)))
    place = lambda x: '—' if x is None else '倚音' if x[5] else at(x[0])
    if len(shifted) > 5:
        a, b = min(x[0] for x in shifted), max(x[0] for x in shifted)
        out.append((a, f'{lone([str([place(x) for x in c]) for c in zip(*[r for _, _, r in shifted])])}{at(a)}–{at(b)} 节奏写法不同：同样的 {len(shifted)} 个音，起点不同，如 {shifted[1][1][3]}：' + ' / '.join(place(x) for x in shifted[1][2])))
    else:
        for t, e, row in shifted:
            out.append((t, f'{lone([place(x) for x in row])}{at(t)} {hand(e[4])} {e[3]} 起点：' + ' / '.join(place(x) for x in row)))
    swap = []
    for t, x in list(lack):  # MIDI 里同一处是差一两个半音的别的音：多半是升降号之争
        y = min((y for y in extra if abs(y[0] - t) <= 0.35 * Q and 0 < abs(tone(y[1]) - tone(x)) <= 2), key=lambda y: (abs(y[0] - t), abs(tone(y[1]) - tone(x))), default=None)
        if y:
            swap.append((t, x, y[1]))
            lack.remove((t, x))
            extra.remove(y)
    for t, x, y in swap:
        out.append((t, f'{at(t)} {x}，MIDI 是 {y}'))
    if lack:
        out.append((9 ** 9, '只有 MIDI 里没有：' + ' '.join(f'{n}{at(t)}' for t, n in sorted(lack)[:12]) + (f' ……共 {len(lack)} 个' if len(lack) > 12 else '')))
    if extra:
        out.append((9 ** 9, '只有 MIDI 里有（多半是展开的颤音）：' + ' '.join(f'{n}{at(t)}' for t, n in sorted(extra)[:12]) + (f' ……共 {len(extra)} 个' if len(extra) > 12 else '')))
    if staves:
        for k, xs in other.items():
            out.append((xs[0][0], '所在谱表 ' + ' / '.join(hand(x) if x else '—' for x in k) + '：' + ' '.join(f'{n}{at(t)}' for t, n in xs)))
    return sorted(out, key=lambda x: x[0])


def compare(paths, loaded, staves=False, draft=False, brief=False):
    print('比较：' + ' / '.join(Path(p).name for p in paths) + '　（每行按这个顺序列；— 表示没有，括号里是时值；★ 只有第一个和别的都不同）')
    vs = [joined(ms) for _, ms in loaded]
    loose = {w for w, (_, ms) in enumerate(loaded) if id(ms) in LOOSE}
    maps = [list(range(len(vs[0])))] + [align(vs[0], v) for v in vs[1:]]
    total = same = 0
    if len({len(v) for v in vs}) > 1:
        print('小节数不同：' + ' / '.join(str(len(v)) for v in vs) + '，已按内容对齐')
    for w, v in enumerate(vs[1:], 1):
        gone = [v[j][0] for j in range(len(v)) if j not in maps[w]]
        if gone:
            print(f'  {Path(paths[w]).name} 里没有对应的小节：{" ".join(gone)}')
    for i, (num, ln, evs) in enumerate(vs[0]):
        cols = [v[m[i]] if m[i] is not None else None for v, m in zip(vs, maps)]
        # 有的 MIDI 把 2/4 记成 4/4（时值翻倍），或者把 12/8 记成 4/4 的三连音，按小节长度折回来再比
        cols = [(c[0], ln, [(e[0] * ln // c[1], e[1] * ln // c[1], *e[2:]) for e in c[2]]) if c and w in loose and c[1] in (2 * ln, ln // 2, ln * 2 // 3, ln * 3 // 2) else c for w, c in enumerate(cols)]
        evs = [c[2] if c else None for c in cols]
        if draft:
            suggest(num, evs, loose)
            continue
        out = []
        if len({c[1] for w, c in enumerate(cols) if c and w not in loose}) > 1:
            out.append('小节长度：' + ' / '.join(f'{c[1] / Q:g}' if c else '—' for c in cols))
        lines = [s for _, s in differences(evs, staves, loose)]
        if len(lines) > 16:  # 华彩或者节奏完全不同：只比音的先后
            for st in (1, 2):
                seq = [[e for e in sorted(c, key=lambda e: (e[0], not e[5], e[6], e[2])) if e[4] == st] if c is not None else None for c in evs]
                lines = lines[:6] if st == 1 else lines
                for w in range(1, len(seq)):
                    if seq[w] is None:
                        continue
                    say = lambda es: '+'.join(e[3] for e in es) or '—'
                    ops = [f'{say(seq[0][a:b])} → {say(seq[w][c:d])}' for tag, a, b, c, d in difflib.SequenceMatcher(None, [e[2] for e in seq[0]], [e[2] for e in seq[w]], False).get_opcodes() if tag != 'equal']
                    lines.append(f'{hand(st)} 只看音的先后，第 1 份 → 第 {w + 1} 份：' + ('；'.join(ops[:12]) + (f' ……共 {len(ops)} 处' if len(ops) > 12 else '') or '相同'))
        if brief:  # 只留第一份和最后一份（现代版）不同的行；MIDI 不算，它独有或缺少的音也不列
            k = max((w for w in range(1, len(cols)) if w not in loose), default=0)
            split = lambda x: re.sub(r'^.*?：', '', x).split(' / ')
            lines = [x for x in lines if not x.startswith('只有 MIDI') and not (k and '，MIDI 是' in x) and not (' / ' in x and k and split(x)[0] == split(x)[k].split('，')[0])]
        out += lines
        total += 1
        same += not out
        if out:
            other = {c[0] for c in cols if c and c[0] != num}
            print(f'第 {num} 小节' + (f'（别的版本编号 {"、".join(sorted(other))}）' if other else ''))
            for s in out:
                print('  ' + s)
    if not draft:
        print(f'{same}/{total} 小节完全一致（音高、时值、倚音' + ('、谱表）' if staves else '；音放在哪行谱表不比，要比加 --staves）'))


def suggest(num, cols, loose=()):
    """给 krn2mxl.py 的修正文件起草：别的版本彼此一致、只有第一个不同的地方。写好后每条都要人看过。"""
    n = len([c for c in cols[1:] if c is not None])
    if not cols[0] or not n:
        return
    drop, add = [], []
    line = lambda st, t, s: print(f'  {{ bar = {num}, hand = "{hand(st)}", at = {round(t / Q, 4):g}, {s} }},')
    evs = {id(e): e for e in cols[0]}
    for row in match(cols, loose):
        rest = [x for w, (x, c) in enumerate(zip(row, cols)) if w and c is not None and not (w in loose and x)]  # MIDI 只作"有没有"的旁证
        a = row[0]
        if not rest:
            continue
        if a is None and None not in rest and max(x[0] for x in rest) - min(x[0] for x in rest) <= 24:
            add.append(rest[0])
        elif a is not None and not any(rest):
            drop.append(a)
        elif a is not None and None not in rest and not a[5] and abs(a[0] - rest[0][0]) <= 24:
            d = {round(x[1] / Q, 2) for x in rest}
            if len(d) == 1 and abs(rest[0][1] - a[1]) > 24:
                again = next((e for e in cols[0] if e[2] == a[2] and abs(e[0] - a[0] - a[1]) <= 24 and not e[5]), None)
                if rest[0][1] > a[1] and again:
                    line(a[4], a[0], f'note = "{a[3]}", tie = true')
                    evs.pop(id(again), None)
                elif not (rest[0][1] < a[1] and any(abs(x[0] - a[0] - rest[0][1]) <= 24 and x[2] == a[2] for x in cols[1] or [])):
                    line(a[4], a[0], f'note = "{a[3]}", dur = {rest[0][1] / Q:g}')
                else:
                    line(a[4], a[0], f'note = "{a[3]}", tie = false')
                    add = [x for x in add if x[2] != a[2]]
    drop = [e for e in drop if id(e) in evs]
    for x in list(drop):
        y = min((y for y in add if y[5] == x[5] and abs(y[0] - x[0]) <= 24 and abs(y[2] - x[2]) <= 12), key=lambda y: (y[3][0] != x[3][0], abs(y[2] - x[2])), default=None)
        if y:
            add.remove(y)
            drop.remove(x)
            line(x[4], x[0], f'note = "{x[3]}", to = "{y[3]}"' + (', grace = true' if x[5] else ''))
    for x in drop:
        line(x[4], x[0], f'note = "{x[3]}", to = ""' + (', grace = true' if x[5] else ''))
    for y in add:
        line(y[4], y[0], f'add = "{y[3]}"' + (', grace = true' if y[5] else f', dur = {round(y[1] / Q, 4):g}'))


def twins(ms):
    """曲中相同段落互相核对：左右手分开，找只差一两个音的小节对。"""
    bars = joined(ms)
    for st in (1, 2):
        rows = []
        for num, ln, evs in bars:
            rows.append((num, {(e[0], e[2]): e[3] for e in evs if e[4] == st and not e[5]}))
        seen = set()
        for i, (num, a) in enumerate(rows):
            if len(a) < 6:
                continue
            exact = [n for j, (n, b) in enumerate(rows) if j != i and b.keys() == a.keys()]
            for j in range(len(rows)):
                n2, b = rows[j]
                miss, extra = a.keys() - b.keys(), b.keys() - a.keys()
                if j == i or not (miss or extra) or max(len(miss), len(extra)) > 2 or len(b) < 6 or len(miss) + len(extra) > 0.3 * len(a):
                    continue
                key = (frozenset(miss), frozenset(extra))
                if key[::-1] in seen or key in seen:
                    continue
                seen.add(key)
                fmt = lambda xs, d: '+'.join(f'{d[k]}{at(k[0])}' for k in sorted(xs)) or '—'
                print(f'  {hand(st)} 第 {num} 小节 {fmt(miss, a)}　对　第 {n2} 小节 {fmt(extra, b)}' + (f'　（第 {num} 小节同 {" ".join(exact)}）' if exact else ''))


def against_krn(path, src):
    """不经过 krn2mxl，直接数 krn 里每个音高有几个，和 --raw 转出的对照。只数音，不管时值。"""
    want, dots, kinds, bar = defaultdict(Counter), [], [], '0'
    for ln, l in enumerate(Path(src).read_text(encoding='utf8').splitlines(), 1):
        t = l.split('\t')
        if not l or l[0] == '!':
            continue
        if l.startswith('**'):
            kinds = [x == '**kern' for x in t]
        elif l[0] == '*':
            new, i = [], 0
            while i < len(t):
                if t[i] == '*v':
                    k = kinds[i]
                    while i + 1 < len(t) and t[i + 1] == '*v' and kinds[i + 1] == k:
                        i += 1
                    new.append(k)
                elif t[i] != '*-':
                    new += [kinds[i]] * (2 if t[i] == '*^' else 1)
                i += 1
            kinds = new
        elif l[0] == '=':
            m = re.match(r'=+(\d+)', l)
            bar = m[1] if m else bar
        else:
            for tok in (y for x, k in zip(t, kinds) if k and x != '.' for y in x.split()):
                if re.search(r'\d[a-gA-Gr][^.]*\.', tok):
                    dots.append(f'{ln} 行（第 {bar} 小节）{tok}')
                m = re.search(r'([a-g]+|[A-G]+)[^#-]*(#+|-+)?', tok)  # 升降号和音名之间可以夹着别的记号，如 4ee^-
                if m and 'r' not in tok:
                    o = 4 + len(m[1]) if m[1].islower() else 5 - len(m[1])
                    alter = (m[2] or '').count('#') - (m[2] or '').count('-')
                    want[bar][12 * o + STEP[m[1][0].upper()] + alter] += 1
    # 直接读 <pitch>：read() 会合并、丢掉应用里不响的音
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read(next(n for n in z.namelist() if n.endswith(('.xml', '.musicxml')) and 'META' not in n)))
    have = defaultdict(Counter)
    for m in root.iter('measure'):
        for e in m.iter('pitch'):
            have[m.get('number')][12 * (int(e.findtext('octave')) + 1) + STEP[e.findtext('step')] + int(float(e.findtext('alter') or 0))] += 1
    a, b = sum(have.values(), Counter()), sum(want.values(), Counter())
    print(f'和 {Path(src).name} 对照音数：{sum(a.values())} / {sum(b.values())}' + ('，每个音高都一样多' if a == b else ''))
    name = lambda c: ' '.join(f'{SHARP[k % 12]}{k // 12 - 1}' + (f'×{v}' if v > 1 else '') for k, v in sorted(c.items())) or '—'
    if a != b:
        print(f'  转换后多出 {name(a - b)}；少了 {name(b - a)}（来源的 !LO:SIC 更正、并进和弦的琶音倚音、来源写坏的记号（如 32c#n）会这样，其余是转换出错）')
        odd = set(a - b) | set(b - a)
        bars = [n for n in want if any(want[n][k] != have[n][k] for k in odd)]
        if set(want) <= set(have) | {'0'}:
            print('  在第', ' '.join(bars), '小节')
    for x in dots:
        print(f'  附点写错了位置，会被读成没有附点：{x}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('files', nargs='+')
    ap.add_argument('--against', nargs='+', default=[])
    ap.add_argument('--twins', action='store_true')
    ap.add_argument('--bars', nargs='+')
    ap.add_argument('--staves', action='store_true', help='比较时也列出音放在哪行谱表的不同')
    ap.add_argument('--draft', action='store_true', help='配合 --against：起草修正文件里的 fix')
    ap.add_argument('--brief', action='store_true', help='配合 --against（现代版放最后，MIDI 不算）：只列第一份和现代版不同的地方')
    ap.add_argument('--krn', help='这份 .mxl 是从哪个 krn 用 --raw 转出的：对照音数')
    ap.add_argument('--quiet', action='store_true', help='不列"留意"')
    a = ap.parse_args()
    ok = True
    loaded = [read(p) for p in a.files]
    for p, d in zip(a.files, loaded):
        if a.bars:
            begin, sec, bpm = {}, 0, 100
            for i in playback(d[1]):
                begin.setdefault(d[1][i].number, sec)
                c = 0
                for t, v in [*sorted(d[1][i].tempos), (d[1][i].len, 0)]:
                    sec, bpm, c = sec + (t - c) / Q * 60 / bpm, v or bpm, t
            for num, ln, evs in joined(d[1]):
                if num in a.bars:
                    print(f'第 {num} 小节（{ln / Q:g} 拍，第 {begin.get(num, 0):.1f} 秒起）')
                    lines = defaultdict(lambda: {1: [], 2: []})
                    for e in evs:
                        lines[e[0]][e[4]].append(('~' if e[5] else '') + e[3] + ('' if e[5] else f'({round(e[1] / Q, 3):g})'))
                    for t in sorted(lines):
                        print(f'  {at(t):8} RH {" ".join(lines[t][1]) or "·":45} LH {" ".join(lines[t][2]) or "·"}')
            continue
        if a.draft:
            continue
        ok &= check(p, d, a.quiet)
        if a.twins:
            print('  曲中相近的小节（左右手分开比，@ 后是位置）：')
            twins(d[1])
    if a.krn:
        against_krn(a.files[0], a.krn)
    if a.against:
        for p, d in zip(a.files, loaded):
            compare([p, *a.against], [d, *[read(x) for x in a.against]], a.staves, a.draft, a.brief)
    sys.exit(not ok)


if __name__ == '__main__':
    main()
