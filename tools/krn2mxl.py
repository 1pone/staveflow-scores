"""把 Humdrum 钢琴谱（.krn，主要是肖邦研究所 NIFC 的初版录入）转成 Staveflow 能读的 .mxl。只用标准库，Python 3.11+。

python3 -I tools/krn2mxl.py 输入.krn                     # 按 tools/fixes/<输入名>.toml 写 scores/ 下的 .mxl 和 .toml；见 tools/README.md
python3 -I tools/krn2mxl.py 输入.krn 输出.mxl --raw      # 不用修正文件，用来和别的版本比较
python3 -I tools/krn2mxl.py 输入.krn --bar 43 [44 …]     # 列出这些小节的原文、行号和拍位，写修正时用

有问题的地方打印成"第 N 小节（krn 第 L 行）…"，结束时退出码为 1；修好或确认无害（写进 allow）才算转完。
"""
import argparse, re, sys, tomllib, zipfile
from fractions import Fraction as F
from pathlib import Path
from xml.sax.saxutils import escape

DIV = 10080  # 每个四分音符的 divisions，和 Staveflow 内部一致；11 连音等除不尽的取整到最近一格，误差不累积
TYPES = {0: 'breve', 1: 'whole', 2: 'half', 4: 'quarter', 8: 'eighth', 16: '16th', 32: '32nd', 64: '64th', 128: '128th', 256: '256th'}
DYN = re.compile(r'(?<![a-z])(pppp|ppp|pp|p|mp|mf|ffff|fff|ff|f|sfz|sf|fz|fp|rf|rfz)(?![a-z])')
ORNAMENTS = {'T': 'trill-mark', 't': 'trill-mark', 'S': 'turn', '$': 'inverted-turn', 'M': 'inverted-mordent', 'm': 'inverted-mordent', 'W': 'mordent', 'w': 'mordent'}
ARTICULATIONS = {"'": 'staccato', '^': 'accent', '~': 'tenuto', '`': 'staccatissimo'}


class Sub:
    """一个 spine（分裂后的一条）。"""
    def __init__(self, kind, staff=0, voice=1, nt=F(0)):
        self.kind, self.staff, self.voice, self.nt = kind, staff, voice, nt
        self.beam = 0        # 正在进行的符杠层数
        self.vis = {}        # 下一个音的显示时值（!LO:N:vis=）
        self.scaled = 0      # *rscale 的倍数（*cue 里至少为 1）：显示时值看符杠层数，没有符杠时乘这个倍数


class Note:
    __slots__ = 'start dur pitches rest full hidden grace slash type dots tm beam stem marks staff voice line order cross'.split()

    def __init__(self):
        self.cross = False


class Bar:
    def __init__(self, start, line):
        self.start, self.line, self.end = start, line, None
        self.notes, self.marks = [], []  # marks: (时刻, 种类, 值, 谱表)
        self.key = self.time = None
        self.clefs = {}
        self.fwd = self.back = False
        self.endings, self.stop_ending = None, False
        self.style, self.label = None, None
        self.number, self.implicit = '', False
        self.sound = set()


def recip(tok):
    m = re.search(r'(\d+)(?:%(\d+))?(\.*)', tok)
    if not m:
        return None
    n, k, dots = int(m[1]), int(m[2] or 1), len(m[3])
    base = F(4 * k, n) if n else F(8 * k)
    return base * (2 - F(1, 2 ** dots)), base, dots


def undot(dur):
    """能写成一个附点音符的时值 → 去掉附点；别的原样。"""
    base = dur * F(2, 3)
    return base if base in (2, 4) or base.numerator == 1 and base.denominator & (base.denominator - 1) == 0 else dur


def shape(base):
    """时值（不含附点）→ (几分音符, 连音的 实际:正常)。"""
    whole = F(4) / base
    n = 1
    while n * 2 <= whole:
        n *= 2
    if whole < 1:
        return 0, F(8) / base
    return n, F(4, n) / base


def pitch(tok):
    runs = list(re.finditer(r'([a-gA-G])\1*', tok))
    if len(runs) != 1:  # “16bc-”这样混着两个音名的是录入打错
        return None
    m = runs[0]
    s = m[0]
    octave = 3 + len(s) if s[0].islower() else 4 - len(s)
    # “n#”是先还原再升（重升改回单升），实际就是升；“#n”看不出是哪个，当录入错误报出来
    acc, wrong = re.match(r'n?(#+|-+|)(n?)', ''.join(re.findall('[#n-]', tok[m.end():]))).groups()  # “D<-”“4ee^-”“8dL#”：升降号和音名之间可以夹着别的记号
    if acc and wrong:
        return None
    return s[0].upper(), (len(acc) if '#' in acc else -len(acc)), octave


def pitch_name(s):
    m = re.fullmatch(r'([A-G])(#*|b*)(\d)', s)
    if not m:
        sys.exit(f'音名写成 C4、F#5、Bb3 这样，不是“{s}”')
    return m[1], (len(m[2]) if '#' in m[2] else -len(m[2])), int(m[3])


def show(q):
    return q[0] + ('#' * q[1] if q[1] > 0 else 'b' * -q[1]) + str(q[2])


class Krn:
    def __init__(self, path, fix, use_fixes=True):
        self.text = Path(path).read_text('utf-8').splitlines()
        self.problems, self.info = [], []
        self.where = {}
        self.fix = fix
        self.changes = []  # (小节, 说明)，写进成品旁边的 .toml
        self.sic()
        todo = fix.get('fix', []) if use_fixes else []
        for x in todo:
            if not x.get('why'):
                sys.exit(f'修正缺少 why：{x}')
            if x['why'].startswith('@'):  # 反复用到的依据写在 [why] 里
                x['why'] = fix['why'][x['why'][1:]]
        self.apply([x for x in todo if 'line' in x])
        self.parse()
        self.number()
        self.rolled()
        for first, last, why in fix.get('cross', []) if use_fixes else []:
            self.cross(first, last, fix['why'][why[1:]] if why.startswith('@') else why)
        for x in todo:
            if 'line' in x:
                a = x['line'][0] if isinstance(x['line'], list) else x['line']
                self.changes.append((self.bar_of(a), x.get('note') or f'原文“{x["find"]}”改为“{x["replace"]}”'.replace('\n', '（换行）'), x['why']))
            else:
                self.edit(x)
        self.structure()

    def bad(self, line, msg):
        self.problems.append((line, msg))

    def bar_of(self, ln):
        return next((b.number for b in reversed(self.bars) if b.line < ln), self.bars[0].number)

    def sic(self):
        """来源里的 !LO:SIC:s=… 是录入者对印刷错误的更正：正文照初版印的录，s= 是应有的写法。照它改。"""
        self.sics = []
        for i, l in enumerate(self.text):
            if not l.startswith('!') or l.startswith('!!') or 'LO:SIC' not in l:
                continue
            for col, t in enumerate(l.split('\t')):
                m = re.match(r'!LO:SIC:(?:.*:)?s=([^:]*)', t)
                if not m:
                    continue
                n = re.search(r':n=(\d+)', t)
                j = next(j for j in range(i + 1, len(self.text)) if self.text[j][:1] not in '!*' and self.text[j].split('\t')[col] != '.')
                c = self.text[j].split('\t')
                old, new = c[col], m[1]
                parts = old.split(' ')
                several = re.findall(r':n=(\d+):s=([^:]*)', t)
                name = lambda p: re.sub('[^A-Ga-g]', '', p)
                same = [i for i, p in enumerate(parts) if name(p) == name(new)]
                if len(several) > 1:  # 一行里更正了几个音
                    for i, v in several:
                        parts[int(i) - 1] = v
                    new = ' '.join(p for p in parts if p)
                elif n:
                    parts[int(n[1]) - 1:int(n[1])] = [new] if new else []
                    new = ' '.join(parts)
                elif len(parts) > 1 and ' ' not in new and len(same) == 1:  # 没写第几个，只给了和弦里的一个音：别的音不动
                    parts[same[0]] = new
                    new = ' '.join(parts)
                c[col] = new
                self.text[j] = '\t'.join(c)
                self.sics.append((j + 1, old, new))

    def edit(self, x):
        """按小节、手、拍位和音名改音（写法见 tools/README.md）。"""
        st = {'RH': 1, 'LH': 2}[x['hand']]
        bars = [b for b in self.bars if b.number == str(x['bar'])]
        if not bars:
            sys.exit(f'没有这个小节：{x}')
        t = bars[0].start + F(x['at']).limit_denominator(5000)
        close = lambda a, b: abs(a - b) < F(1, 100)
        bar = next((b for b in reversed(bars) if b.start <= t + F(1, 100)), bars[0])
        if (x.get('grace') or 'spread' in x) and 'add' not in x and close(t, bar.start) and not any(n.grace and close(n.start, t) for n in bar.notes) and len(bars) > 1:
            bar = bars[0]
        here = [n for n in bar.notes if n.staff == st and close(n.start, t) and n.grace == bool(x.get('grace') or 'spread' in x)]
        say = lambda what: self.changes.append((str(x['bar']), f'{"右手" if st == 1 else "左手"} @{float(x["at"]):g} {what}', x['why']))
        every = sorted((n for b in self.bars for n in b.notes if not n.grace), key=lambda n: n.start)

        def follow(n, k, same=lambda p, q: p == q):
            """延音线接着的下一个音。"""
            q, end = n.pitches[k][0], n.start + n.pitches[k][3]
            c = [(m, i) for m in every if close(m.start, end) for i, p in enumerate(m.pitches) if same(p[0], q)]
            return min(c, key=lambda c: (c[0].staff != n.staff, c[0].voice != n.voice), default=None)
        if 'spread' in x:  # 这里的一串倚音改成正常的音，平均占前面 spread 拍（到 before 拍之前为止），同声部的长音让出这段时间；keep=true 时长音不动，倚音另立声部
            run = sorted((n for n in here if n.grace), key=lambda n: n.order)
            if not run:
                sys.exit(f'这里没有倚音：{x}')
            span = F(x['spread']).limit_denominator(5000)
            m = 2 ** (len(run).bit_length() - 1)
            t -= F(x.get('before', 0)).limit_denominator(5000)
            free = max(n.voice for n in bar.notes if n.staff == st) + 1
            for n in bar.notes:
                if not x.get('keep') and n.staff == st and not n.grace and n.voice == run[0].voice and n.start < t and n.start + n.dur > t - span:
                    n.dur = t - span - n.start
                    if n.dur <= 0:
                        sys.exit(f'前面的音不够长：{x}')
                    base = undot(n.dur)
                    n.dots, (n.type, n.tm) = int(base != n.dur), shape(base)
                    n.pitches = [(p[0], p[1], None, n.dur) for p in n.pitches]
            for i, n in enumerate(run):
                n.voice = free if x.get('keep') else n.voice
                n.start, n.dur, n.grace, n.slash, n.order, n.dots = t - span + span * i / len(run), span / len(run), False, False, 0, 0
                n.type, n.tm = shape(span / m)[0], F(len(run), m)
                n.beam = 'begin' if not i else 'end' if i == len(run) - 1 else 'continue'
                n.pitches = [(p[0], p[1], None, n.dur) for p in n.pitches]
            return say(f'{"起" if x.get("before", 0) < 0 else "前"}的 {len(run)} 个小音符写成匀速的 {round(float(span), 2):g} 拍')
        if 'add' in x:
            q = pitch_name(x['add'])
            if x.get('grace'):
                n = Note()
                n.start, n.line, n.staff, n.voice, n.grace, n.slash = t, bar.line, st, here[0].voice if here else 1, True, len(here) == 0
                n.dur, n.dots, n.type, n.tm = F(1, 2), 0, 8 if not here else here[0].type, F(1)
                n.rest = n.hidden = n.full = False
                n.pitches, n.marks, n.stem, n.beam = [(q, None, None, n.dur)], [], None, None
                n.order = (max(m.order for m in here) if here and not x.get('first') else 0) + .5
                bar.notes.append(n)
                return say(f'加倚音 {x["add"]}')
            dur = F(x['dur']).limit_denominator(5000)
            same = [n for n in here if close(n.dur, dur) and not n.hidden]
            mid = lambda n: sum(octave * 7 + 'CDEFGAB'.index(s) for (s, _, octave), *_ in n.pitches) / len(n.pitches) if n.pitches else 0
            n = min(same, key=lambda n: abs(mid(n) - q[2] * 7 - 'CDEFGAB'.index(q[0])), default=None)
            if n and not n.rest:
                n.pitches.append((q, None, None, n.dur))
                n.pitches.sort(key=lambda p: p[0][2] * 7 + 'CDEFGAB'.index(p[0][0]))
            elif n:
                n.rest, n.pitches = False, [(q, None, None, n.dur)]
            else:
                n = Note()
                base = undot(dur)
                n.start, n.line, n.staff, n.grace, n.slash, n.dur = t, bar.line, st, False, False, dur
                n.voice = max([m.voice for m in bar.notes if m.staff == st], default=0) + 1
                n.dots = int(base != dur)
                n.type, n.tm = shape(base)
                n.rest = n.hidden = n.full = False
                n.pitches, n.marks, n.stem, n.beam, n.order = [(q, None, None, dur)], [], None, None, 0
                bar.notes.append(n)
            return say(f'补上 {x["add"]}（{float(dur):g} 拍）')
        q = pitch_name(x['note'])
        hit = [(n, k) for n in here for k, p in enumerate(n.pitches) if p[0] == q]
        if x.get('dur') is not None or x.get('longest'):
            hit.sort(key=lambda h: -h[0].dur)
        if not hit:
            have = ' '.join(show(p[0]) for n in here for p in n.pitches)
            sys.exit(f'第 {x["bar"]} 小节 {x["hand"]} @{x["at"]} 没有 {x["note"]}（有 {have or "空"}）：{x}')
        n, k = hit[int(x.get('nth', 1)) - 1]
        q, tie, vis, own = n.pitches[k]
        if 'to' in x:
            if not x['to']:
                nxt = follow(n, k) if tie in ('[', '_') else None
                del n.pitches[k]
                if not n.pitches:
                    n.rest = True
                    n.hidden = bool(x.get('hide'))
                    if n.grace:
                        bar.notes.remove(n)
                if nxt and nxt[0].pitches[nxt[1]][1] in (']', '_'):
                    m, i = nxt
                    p = m.pitches[i]
                    m.pitches[i] = (p[0], {'_': '['}.get(p[1]), *p[2:])
                return say(f'去掉{"倚音 " if n.grace else " "}{x["note"]}')
            new = pitch_name(x['to'])
            while True:
                nxt = follow(n, k) if tie in ('[', '_') and not n.grace else None
                n.pitches[k] = (new, *n.pitches[k][1:])
                if not nxt or nxt[0].pitches[nxt[1]][1] not in (']', '_'):
                    break
                (n, k), tie = nxt, nxt[0].pitches[nxt[1]][1]
            return say(f'{"倚音 " if n.grace else ""}{x["note"]} 改为 {x["to"]}')
        if 'dur' in x:
            dur = F(x['dur']).limit_denominator(5000)
            base = undot(dur)
            if len(n.pitches) == 1:
                n.dur, n.dots = dur, int(base != dur)
                n.type, n.tm = shape(base)
                n.pitches[k] = (q, tie, None, dur)
            else:
                n.pitches[k] = (q, tie, (shape(base)[0], int(base != dur)), dur)
            return say(f'{x["note"]} 时值改为 {float(dur):g} 拍')
        if 'tie' in x:
            nxt = follow(n, k)
            if not nxt and not x['tie'] and tie in ('[', '_'):
                n.pitches[k] = (q, {'_': ']'}.get(tie), vis, own)
                return say(f'{x["note"]} 去掉没有接上的延音线')
            if not nxt:  # 换了写法的同一个音，如 Ab4→G#4
                nxt = follow(n, k, lambda p, q: midi(p) == midi(q))
            if not nxt:
                sys.exit(f'后面没有可以连的同音：{x}')
            m, i = nxt
            p = m.pitches[i]
            on = x['tie']
            n.pitches[k] = (q, ({None: '[', ']': '_'}.get(tie, tie) if on else {'[': None, '_': ']'}.get(tie, tie)), vis, own)
            m.pitches[i] = (p[0], ({None: ']', '[': '_'}.get(p[1], p[1]) if on else {']': None, '_': '['}.get(p[1], p[1])), *p[2:])
            return say(f'{x["note"]} {"连到下一个同音" if on else "不连到下一个同音"}')
        if 'staff' in x:
            other = {'RH': 1, 'LH': 2}[x['staff']]
            m = Note()
            for a in Note.__slots__:
                setattr(m, a, getattr(n, a))
            m.pitches, m.staff, m.beam, m.stem = [n.pitches.pop(k)], other, None if n.pitches else n.beam, None  # 整个音移走时符杠跟着走
            taken = [o for o in bar.notes if o.staff == other]
            free = [o.voice for o in bar.notes if o.staff == other and o.order == -1  # 之前移过来的音所在的声部，时间不重叠就接着用
                    and not any(p.voice == o.voice and p.start < m.start + m.dur and m.start < p.start + p.dur for p in taken)]
            m.voice = free[0] if free else max([o.voice for o in taken], default=0) + 1
            m.order = m.order if m.grace else -1
            join = next((o for o in bar.notes if o.staff == other and close(o.start, t) and o.dur == m.dur and o.pitches and not o.grace), None)
            if join:
                join.pitches = sorted(join.pitches + m.pitches, key=lambda p: p[0][2] * 7 + 'CDEFGAB'.index(p[0][0]))
            else:
                bar.notes.append(m)
            if not n.pitches:
                n.rest = n.hidden = True
            return say(f'{x["note"]} 移到{"上" if other == 1 else "下"}行谱表')
        sys.exit(f'看不懂的修正：{x}')

    def rolled(self):
        """一串倚音个个都用延音线连进紧接着的和弦：这是写开的琶音，照抄会弹两遍，改成琶音记号。"""
        for b in self.bars:
            groups = {}
            for n in b.notes:
                if n.grace:
                    groups.setdefault((n.staff, n.start), []).append(n)
            for (st, t), run in groups.items():
                main = [n for n in b.notes if n.staff == st and n.start == t and not n.grace]
                ends = {p[0]: (n, k) for n in main for k, p in enumerate(n.pitches) if p[1] in (']', '_')}
                qs = [p for n in run for p in n.pitches]
                if len(qs) < 2 or any(p[1] not in ('[', '_') or p[0] not in ends for p in qs):
                    continue
                for p in qs:
                    n, k = ends[p[0]]
                    n.pitches[k] = (p[0], {'_': '['}.get(n.pitches[k][1]), *n.pitches[k][2:])
                    n.marks.append(':')
                for n in run:
                    b.notes.remove(n)
                self.info.append((run[0].line, f'{len(qs)} 个连进和弦的倚音改成琶音记号'))

    def cross(self, first, last, why):
        """cross = [[起, 止, why]]：这些小节里原文标明印在另一行谱表的音，真的移过去（默认留在原来那行）。"""
        for bar in self.bars:
            if not first <= int(bar.number) <= last:
                continue
            groups, open_ = [], {}
            for n in sorted((n for n in bar.notes if not n.grace), key=lambda n: n.start):
                key = n.staff, n.voice
                if n.beam == 'begin':
                    open_[key] = [n]
                elif key in open_ and n.beam:
                    open_[key].append(n)
                    if n.beam == 'end':
                        groups.append(open_.pop(key))
            moved = [n for n in sorted(bar.notes, key=lambda n: n.start) if n.cross and not n.rest and not n.grace]
            for n in moved:
                other = 3 - n.staff
                rest = Note()
                for a in Note.__slots__:
                    setattr(rest, a, getattr(n, a))
                rest.pitches, rest.marks, rest.rest, rest.hidden, rest.beam, rest.stem, rest.cross = [], [], True, True, None, None, False
                taken = [o for o in bar.notes if o.staff == other]
                free = [o.voice for o in taken if o.order == -1
                        and not any(p.voice == o.voice and p.start < n.start + n.dur and n.start < p.start + p.dur for p in taken)]
                n.voice = free[0] if free else max([o.voice for o in taken], default=0) + 1
                n.staff, n.order, n.stem = other, -1, None
                bar.notes.append(rest)
            for g in groups:  # 一组符杠分到了两行，各自重新连
                if not any(n in moved for n in g):
                    continue
                for part in ([n for n in g if n in moved], [n for n in g if n not in moved]):
                    for i, n in enumerate(part):
                        n.beam = None if len(part) < 2 else 'begin' if not i else 'end' if i == len(part) - 1 else 'continue'
        self.changes.append((str(first), f'第 {first}–{last} 小节原文标明印在另一行谱表的音移过去', why))

    def apply(self, fixes):
        """按行号改原文；find 必须在那一行出现，免得来源更新后改错地方。"""
        for x in fixes:
            a, b = x['line'] if isinstance(x['line'], list) else (x['line'], x['line'])
            hits = 0
            for i in range(a - 1, b):
                old = self.text[i]
                if x.get('regex'):
                    if old[:1] in '!*=':
                        continue
                    new, k = re.subn(x['find'], x['replace'], old)
                else:
                    k = old.count(x['find'])
                    new = old.replace(x['find'], x['replace'])
                hits += k
                self.text[i] = new if new or not k else None
            if not hits or (not x.get('regex') and a == b and hits != 1):
                sys.exit(f'krn 第 {x["line"]} 行里“{x["find"]}”出现 {hits} 次，修正无法套用')
        # replace 里的换行是插入新行（补段落标记之类）；放在最后拆，前面各条的行号不受影响
        self.text = [p for t in self.text for p in (t.split('\n') if t else [t])]

    def parse(self):
        self.bars, subs = [], []
        bar = None
        self.meta = {}
        pending = []       # 等下一个数据行才知道时刻的记号
        nulls = []         # 空行上的力度
        last = F(0)
        endings = None
        self.expansion = []
        nominal = None
        order = 0
        stops = set()

        def now():
            ts = [s.nt for s in subs if s.kind == '**kern' and s.nt is not None]
            return min(ts) if ts else last

        def flush(t):
            for kind, v, staff in pending:
                bar.marks.append((t, kind, v, staff))
            pending.clear()
            for v in nulls:
                bar.marks.append(((last + t) / 2, 'dyn', v, 0))
            nulls.clear()

        def voice_for(staff):
            used = {s.voice for s in subs if s.kind == '**kern' and s.staff == staff}
            return next(v for v in range(1, 99) if v not in used)

        for ln, raw in enumerate(self.text, 1):
            if not raw:
                continue
            if raw.startswith('!!'):
                m = re.match(r'!!!([^:]+):\s*(.*)', raw)
                if m:
                    self.meta.setdefault(m[1], []).append(m[2])
                continue
            c = raw.split('\t')
            if raw.startswith('**'):
                subs = [Sub(k) for k in c]
                kerns = [s for s in subs if s.kind == '**kern']
                if len(kerns) != 2:
                    sys.exit(f'{len(kerns)} 行谱表，只支持两行的钢琴谱')
                kerns[0].staff, kerns[1].staff = 2, 1  # Humdrum 从最低的谱表写起
                bar = Bar(F(0), ln)
                self.bars.append(bar)
                continue
            if len(c) != len(subs):
                sys.exit(f'krn 第 {ln} 行有 {len(c)} 列，应为 {len(subs)} 列')
            if raw.startswith('!'):
                for s, t in zip(subs, c):
                    if s.kind == '**kern' and t.startswith('!LO:N'):
                        v = re.search(r'vis=([\d%/]+\.*)', t)
                        if v:
                            k = re.search(r':n=(\d+)', t)
                            s.vis[int(k[1]) if k else 0] = v[1]
                continue
            if raw.startswith('*'):
                if any(t in ('*^', '*v', '*x', '*+', '*-') for t in c):
                    out, i = [], 0
                    while i < len(c):
                        s, t = subs[i], c[i]
                        if t == '*^':
                            n = Sub(s.kind, s.staff, 0, s.nt)
                            n.scaled = s.scaled
                            out += [s, n]
                        elif t == '*v':
                            j = i
                            while j + 1 < len(c) and c[j + 1] == '*v' and subs[j + 1].kind == s.kind and subs[j + 1].staff == s.staff:
                                j += 1
                            group = subs[i:j + 1]
                            if len(group) == 1:
                                self.bad(ln, '落单的 *v')
                            ts = [g.nt for g in group if g.nt is not None]
                            if len(set(ts)) > 1:
                                self.bad(ln, f'合并的声部长短不一，差 {float(max(ts) - min(ts)):g} 拍')
                            s.nt = max(ts) if ts else None
                            s.beam = max(g.beam for g in group)
                            out.append(s)
                            i = j
                        elif t == '*x':
                            out += [subs[i + 1], s]
                            i += 1
                        elif t == '*+':
                            sys.exit(f'krn 第 {ln} 行：不支持 *+')
                        elif t != '*-':
                            out.append(s)
                        i += 1
                    if out:
                        subs = out
                    for s in subs:
                        if s.voice == 0:
                            s.voice = voice_for(s.staff)
                    continue
                for s, t in zip(subs, c):
                    if t == '*':
                        continue
                    if t.startswith('*>['):
                        self.expansion = self.expansion or t[3:-1].split(',')
                        continue
                    if t.startswith('*>'):
                        if s is subs[0]:
                            pending.append(('label', t[2:], 0))
                        continue
                    if s.kind != '**kern':
                        continue
                    if m := re.fullmatch(r'\*clef([GFC])(v?)(\d)', t):
                        pending.append(('clef', (m[1], int(m[3])), s.staff))
                    elif m := re.fullmatch(r'\*k\[(.*)\]', t):
                        pending.append(('key', m[1].count('#') - m[1].count('-'), s.staff))
                    elif m := re.fullmatch(r'\*M(\d+)/(\d+)', t):
                        pending.append(('time', (int(m[1]), int(m[2])), s.staff))
                        nominal = F(4 * int(m[1]), int(m[2]))
                    elif m := re.fullmatch(r'\*MM([\d.]+)', t):
                        if s.staff == 2:
                            pending.append(('tempo', float(m[1]), 1))
                    elif t in ('*ped', '*Xped'):
                        pending.append(('ped', t == '*ped', 2))
                    elif t in ('*8va', '*X8va', '*8ba', '*X8ba'):
                        pending.append(('8va', {'*8va': 'down', '*8ba': 'up'}.get(t, 'stop'), s.staff))
                    elif t in ('*staff1', '*staff2'):
                        s.staff = int(t[-1])
                    elif t.startswith('*rscale:'):
                        s.scaled = F(t[8:]) if t != '*rscale:1' else 0
                    elif t in ('*cue', '*Xcue'):
                        s.scaled = t == '*cue' and (s.scaled or 1)
                    elif re.match(r'\*(above|below)', t):
                        self.bad(ln, f'谱表里的 {t}：可能是跨谱表的音，转换器没有处理')
                    elif re.match(r'\*X?coll8', t):
                        pending.append(('coll', t, s.staff))
                    elif not re.match(r'\*(X?tuplet|kcancel|met|staff|part|I|X?tremolo|[a-gA-G][#-]?:|\d.(left|right)|2.(left|right)|X?rep|X?ped|S)', t):
                        self.info.append((ln, f'忽略 {t}'))
                continue
            if raw.startswith('='):
                t = c[0]
                kerns = [s for s in subs if s.kind == '**kern']
                ts = [s.nt for s in kerns if s.nt is not None]
                end = max(ts) if ts else last
                got = end - bar.start
                empty = got == 0
                if not empty and '-' in t and '==' not in t and not re.search(r'[:|]', t) and (nominal and got < nominal or not re.search(r'\d', t)):
                    continue  # 换行处隐藏的小节线，不是真正的小节；没有编号的多在自由节奏的长小节里
                for s in kerns:
                    if s.nt is not None and s.nt != end and not empty:
                        self.bad(ln, f'第 {s.staff} 行谱表第 {s.voice} 声部到小节末少 {float(end - s.nt):g} 拍')
                    s.nt = end
                    if s.beam:
                        s.beam = 0
                fwd, back = '|:' in t or '!:' in t, ':|' in t or ':!' in t
                hold = [p for p in pending if p[0] in ('clef', 'key', 'time', 'tempo', 'label') or (p[0] == 'ped' and p[1]) or (p[0] == '8va' and p[1] != 'stop')]
                pending[:] = [p for p in pending if p not in hold]
                if not empty:
                    flush(end)
                last = end
                pending[:] = hold + pending
                if empty:
                    bar.fwd |= fwd
                    if back and len(self.bars) > 1:
                        self.bars[-2].back = True
                    continue
                bar.end, bar.back = end, back
                if '==' in t or '||' in t or '|!' in t:
                    bar.style = 'final' if '==' in t or '|!' in t else 'double'
                bar = Bar(end, ln)
                bar.fwd = fwd
                self.bars.append(bar)
                # 声部号从 1 重新排
                for st in (1, 2):
                    for i, s in enumerate((s for s in kerns if s.staff == st), 1):
                        s.voice = i
                continue

            # 数据行
            kern = [(s, t) for s, t in zip(subs, c) if s.kind == '**kern' and t != '.']
            t0 = now()
            dyns = [m for s, t in zip(subs, c) if s.kind == '**dynam' and t != '.' for m in DYN.findall(t)]
            if not kern:
                nulls += dyns
                continue
            flush(t0)
            for d in dyns:
                bar.marks.append((t0, 'dyn', d, 0))
            timed = False
            for s, tok in kern:
                order += 1
                n = self.note(s, tok, t0, ln, subs)
                n.order = order
                if not n.grace:
                    timed = True
                    if s.nt is not None and s.nt != t0:
                        self.bad(ln, f'“{tok}”提前了 {float(s.nt - t0):g} 拍，上一个音还没结束')
                    s.nt = t0 + n.dur
                bar.notes.append(n)
            if timed:
                last = t0
                for s in subs:
                    if s.kind == '**kern' and s.nt is not None and s.nt <= t0:
                        self.bad(ln, f'第 {s.staff} 行谱表第 {s.voice} 声部在这里缺一个音或休止')
                        s.nt = None
        if bar.end is None:
            if bar.notes:
                self.bad(len(self.text), '结尾没有小节线')
                bar.end = max(s.nt for s in subs if s.nt is not None)
            else:
                self.bars.pop()
                self.bars[-1].marks += [(self.bars[-1].end, k, v, st) for k, v, st in pending if k in ('ped', '8va')]
        self.nominal = nominal

    def note(self, s, tok, t0, ln, subs):
        n = Note()
        parts = tok.split(' ')
        n.start, n.line, n.staff, n.voice = t0, ln, s.staff, s.voice
        marked = [bool(re.search(r'[a-gA-G][#n-]*[Xy]*' + '<>'[s.staff - 1], p)) for p in parts]  # 原文 RDF：> 印在上行谱表，< 印在下行
        n.cross = all(marked)  # 整个和弦都印在另一行谱表
        n.grace = 'q' in tok
        n.slash = n.grace and 'qq' not in tok
        n.rest = 'r' in parts[0] or 'yy' in parts[0] and not re.search('[a-gA-G]', parts[0])  # “2yy”是隐藏的休止
        n.hidden = 'yy' in parts[0]
        r = recip(parts[0])
        if r is None:
            if not n.grace:
                self.bad(ln, f'“{tok}”没有时值')
            r = (F(1, 2), F(1, 2), 0)
        n.dur, base, n.dots = r
        for p in parts[1:]:
            q = recip(p)
            if q and q[0] != n.dur and not n.grace:
                self.bad(ln, f'和弦“{tok}”里各音时值不同（按各自的时值输出）')
        opens, closes = parts[0].count('L') or tok.count('L'), parts[0].count('J') or tok.count('J')
        partial = max((len(x) for x in re.findall(r'[kK]+', tok)), default=0)
        was = s.beam
        if not n.grace:
            s.beam = max(0, was + opens - closes)
            depth = max(was, s.beam) + partial
            n.beam = ('begin' if not was and s.beam else 'end' if was and not s.beam else 'continue' if was else None)
        else:  # 倚音自成一组符杠
            g = s.vis.pop('gb', 0)
            now = max(0, g + opens - closes)
            depth = 0
            n.beam = ('begin' if not g and now else 'end' if g and not now else 'continue' if g else None)
            if now:
                s.vis['gb'] = now
        n.type, n.tm = shape(base)
        if s.scaled and not n.grace:
            n.type = 2 ** (depth + 2) if depth else shape(base * s.scaled)[0]
            n.tm = F(4, n.type) / base
        n.pitches = []
        vis = {k: v for k, v in s.vis.items() if k != 'gb'}
        if not n.grace or vis:
            for k in vis:
                del s.vis[k]
        for i, p in enumerate(parts, 1):
            if n.rest:
                break
            q = pitch(p)
            if q is None:
                self.bad(ln, f'看不懂的音“{p}”')
                continue
            if 'yy' in p:
                self.info.append((ln, f'隐藏的音“{p}”不输出'))
                continue
            ty = None
            v = vis.get(i) or vis.get(0)
            if v and '/' not in v:
                _, b, d = recip(v)
                ty = (shape(b)[0], d)
            m = re.search(r'[\[\]_]', p)
            tie = '_' if '[' in p and re.search(r'[\]_]', p) else m[0] if m else None  # “[2.g]”“[2.g_”：前后都连，等于 _
            own = recip(p)
            if own and own[0] != n.dur and not n.grace:
                ty = ty or (shape(own[1])[0], own[2])
            n.pitches.append((q, tie, ty, own[0] if own and not n.grace else n.dur))
        if not n.rest and not n.pitches:
            n.rest = n.hidden = True
        elif not n.rest:
            n.hidden = False
        n.stem = 'up' if '/' in tok else 'down' if '\\' in tok else None
        n.marks = [ch for ch in tok if ch in ORNAMENTS or ch in ARTICULATIONS or ch in ';:']
        n.full = False
        return n

    def number(self):
        """小节编号：弱起为 0，之后连续数；被复纵线、反复记号断开的后半小节沿用前半的号码。"""
        time, k, part = None, 0, F(0)
        for i, b in enumerate(self.bars):
            for t, kind, v, st in b.marks:
                if kind == 'time' and t == b.start:
                    time = F(4 * v[0], v[1])
            length = b.end - b.start
            if i == 0 and time and length < time:
                b.number, b.implicit = '0', True
                self.pickup = length
                continue
            if part and time and part + length <= time:
                b.number, b.implicit = str(k), True
                part = (part + length) % time
                continue
            if part and time:
                self.pickless(self.bars[i - 1], time)
            k += 1
            b.number = str(k)
            if time and length != time:
                part = length if length < time else F(0)
                if length > time:
                    self.bad(b.line, f'小节长 {float(length):g} 拍，应为 {float(time):g} 拍')
            else:
                part = F(0)
        if part and time and part + getattr(self, 'pickup', F(0)) != time:
            self.info.append((self.bars[-1].line, f'最后一小节长 {float(part):g} 拍'))

    def pickless(self, b, time):
        self.bad(b.line, f'小节只有 {float(b.end - b.start):g} 拍，应为 {float(time):g} 拍')

    def structure(self):
        """段落标记（*>A、*>B1……）→ 房子；和 *>[…] 给出的演奏顺序核对，必要时补 D.C.、D.S.、Fine。"""
        labels = [(i, v) for i, b in enumerate(self.bars) for t, k, v, _ in b.marks if k == 'label']
        self.order = None
        if not labels:
            return
        names = {v for _, v in labels}
        spans = {}
        for j, (i, v) in enumerate(labels):
            spans[v] = (i, labels[j + 1][0] if j + 1 < len(labels) else len(self.bars))
        for v, (a, b) in spans.items():
            m = re.fullmatch(r'(.*[A-Z])(\d)', v)
            if m and b > a and (m[1] + '1' in names and m[1] + '2' in names):
                self.bars[a].endings, self.bars[b - 1].stop_ending = m[2], True
        if not self.expansion:
            return
        head = list(range(0, labels[0][0]))
        want = head + [i for v in self.expansion if v in spans for i in range(*spans[v])]
        missing = [v for v in self.expansion if v not in spans]
        if missing:
            self.bad(1, f'演奏顺序里的段落没有标记：{missing}')
        self.order = want
        if play_order(self.bars) == want:
            return
        # 从后往前找最后一次往回跳：跳转处写 D.C./D.S.，曲终处写 Fine
        for i in range(len(want) - 1, 0, -1):
            if want[i] <= want[i - 1] and not self.bars[want[i - 1]].back:
                src, dst, end = want[i - 1], want[i], want[-1]
                self.bars[src].sound.add('dalsegno' if dst else 'dacapo')
                if dst:
                    self.bars[dst].sound.add('segno')
                if end != len(self.bars) - 1:
                    self.bars[end].sound.add('fine')
                break
        got = play_order(self.bars)
        if got != want:
            tail = [w for w in want]
            self.bad(1, f'演奏顺序和来源的 *>[{",".join(self.expansion)}] 不同：来源 {ranges(self.bars, tail)}；成品 {ranges(self.bars, got)}')


def ranges(bars, order):
    out, a = [], 0
    for i in range(1, len(order) + 1):
        if i == len(order) or order[i] != order[i - 1] + 1:
            out.append(f'{bars[order[a]].number}–{bars[order[i - 1]].number}')
            a = i
    return ' '.join(out)


def play_order(bars):
    """Staveflow score.rs 的 playback_order。"""
    ends = {}
    cur = None
    for i, b in enumerate(bars):
        cur = b.endings or cur
        ends[i] = {int(x) for x in re.findall(r'\d', cur)} if cur else set()
        if b.stop_ending:
            cur = None
    def later(i, n):
        for j in range(i + 1, len(bars)):
            if not ends[j]:
                return False
            if n in ends[j]:
                return True
        return False
    out, i, p, start, inside, jumped = [], 0, 1, 0, False, False
    while i < len(bars) and len(out) < 20000:
        b = bars[i]
        if inside and not ends[i]:
            p, start = 1, i
        inside = bool(ends[i])
        if b.fwd and start != i:
            start, p = i, 1
        if inside and (1 in ends[i] and later(i, 2) if jumped else p not in ends[i]):
            i += 1
            continue
        out.append(i)
        if jumped:
            if 'fine' in b.sound:
                break
            i += 1
            continue
        if b.back:
            if (p == 1 and 1 in ends[i] or p + 1 in ends[i] or later(i, p + 1)) if inside else p < 2:
                p, i, inside = p + 1, start, False
                continue
            p, start = 1, i + 1
        if b.sound & {'dacapo', 'dalsegno'}:
            jumped, inside = True, False
            i = next((j for j, x in enumerate(bars) if 'segno' in x.sound), 0) if 'dalsegno' in b.sound else 0
            continue
        i += 1
    return out


def tempo_marks(k, fix):
    """速度：修正文件的 [tempo] 优先，否则用来源的 *MM。键是"小节"或"小节+拍"（从 0 起的四分音符数）。"""
    table = fix.get('tempo')
    if table:
        for b in k.bars:
            b.marks = [m for m in b.marks if m[1] != 'tempo']
        for key, v in table.items():
            num, _, beat = key.partition('+')
            b = next((b for b in k.bars if b.number == num), None)
            if b is None:
                sys.exit(f'[tempo] 里没有第 {num} 小节')
            b.marks.append((b.start + F(beat or 0), 'tempo', float(v), 1))
    elif not any(m[1] == 'tempo' for b in k.bars for m in b.marks):
        k.bad(1, '来源没有速度，要在修正文件的 [tempo] 里写')


def xml(k, fix, name):
    o = ['<?xml version="1.0" encoding="UTF-8"?>\n<score-partwise version="4.0">']
    meta = lambda key: (k.meta.get(key) or [''])[0]
    title = fix.get('title') or meta('rism-title') or meta('OTL')
    credit = fix.get('rights', 'Encoding (c) The Fryderyk Chopin Institute, chopinscores.org, CC BY 4.0. Modified for Staveflow.')
    o.append(f'<work><work-title>{escape(title)}</work-title></work><identification><creator type="composer">{escape(fix.get("composer", "Frédéric Chopin"))}</creator>'
             f'<rights>{escape(credit)}</rights><source>https://github.com/pl-wnifc/humdrum-chopin-first-editions ({escape(name)})</source></identification>')
    o.append('<part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list><part id="P1">')
    pedal = False
    time = None
    # 换在小节开头的谱号按惯例写在前一小节末尾，写在开头 Staveflow 不画。后面不一定接着下一小节时（反复、房子、D.C.）不能这样写
    early = {i + 1 for i, (a, b) in enumerate(zip(k.bars, k.bars[1:])) if not (a.back or a.sound & {'dacapo', 'dalsegno'} or b.endings)}
    for bi, b in enumerate(k.bars):
        tick = lambda t: round((t - b.start) * DIV)
        end = tick(b.end)
        head, later = {}, []
        if bi + 1 in early:
            follow = k.bars[bi + 1]
            later += [(end, i, kind, v, st) for i, (t, kind, v, st) in enumerate(follow.marks) if kind == 'clef' and t == follow.start]
        for i, (t, kind, v, st) in enumerate(b.marks):
            if kind in ('key', 'time') and tick(t) > 0:
                if kind == 'key' and bi + 1 < len(k.bars):  # 调号只能从小节开头生效；临时记号由音高决定，不受影响
                    if st == 1:
                        k.info.append((b.line, '小节中途换调号，推到下一小节'))
                    k.bars[bi + 1].marks.insert(0, (k.bars[bi + 1].start, kind, v, st))
                continue
            if tick(t) == 0 and kind == 'clef' and bi in early:
                continue
            if tick(t) == 0 and kind in ('clef', 'key', 'time'):
                head[kind, st] = v
            elif kind != 'label':
                later.append((tick(t), i, kind, v, st))
        # 声部只有一个时不指定符干方向
        voices = {st: sorted({n.voice for n in b.notes if n.staff == st and not n.hidden}) for st in (1, 2)}
        o.append(f'<measure number="{b.number}"' + (' implicit="yes"' if b.implicit else '') + '>')
        o.append('<attributes>' + (f'<divisions>{DIV}</divisions>' if bi == 0 else ''))
        key = head.get(('key', 1), head.get(('key', 2)))
        if key is not None:
            o.append(f'<key><fifths>{key}</fifths></key>')
        ts = head.get(('time', 1), head.get(('time', 2)))
        if ts is not None and ts != time:
            time = ts
            o.append(f'<time><beats>{ts[0]}</beats><beat-type>{ts[1]}</beat-type></time>')
        if bi == 0:
            o.append('<staves>2</staves>')
        clef = lambda st, v: f'<clef number="{st}"><sign>{v[0]}</sign><line>{v[1]}</line></clef>'
        o += [clef(st, head['clef', st]) for st in (1, 2) if ('clef', st) in head]
        o.append('</attributes>')
        if o[-2] == '<attributes>':
            del o[-2:]
        if b.fwd or b.endings:
            o.append('<barline location="left">' + (f'<ending number="{b.endings}" type="start"/>' if b.endings else '')
                     + ('<repeat direction="forward"/>' if b.fwd else '') + '</barline>')
        if 'segno' in b.sound:
            o.append('<direction placement="above"><direction-type><segno/></direction-type><sound segno="segno"/></direction>')
        # 力度、踏板、八度记号、中途的谱号：排成单独一层，放在音符前面
        pos = 0
        direction = lambda x, st, tail='': f'<direction><direction-type>{x}</direction-type><staff>{st}</staff>{tail}</direction>'
        for t, _, kind, v, st in sorted(later, key=lambda x: x[:2]):
            if t > pos:
                o.append(f'<forward><duration>{t - pos}</duration></forward>')
                pos = t
            if kind == 'dyn':
                tag = f'<{v}/>' if v not in ('rfz',) else '<rfz/>'
                o.append(direction(f'<dynamics>{tag}</dynamics>', 1))
            elif kind == 'ped':
                if v:
                    o.append(direction(f'<pedal type="{"change" if pedal else "start"}"/>', 2))
                elif pedal:
                    o.append(direction('<pedal type="stop"/>', 2))
                pedal = v
            elif kind == '8va':
                o.append(direction(f'<octave-shift type="{v}" size="8"/>', st))
            elif kind == 'tempo':
                o.append(direction(f'<metronome><beat-unit>quarter</beat-unit><per-minute>{v:g}</per-minute></metronome>', 1, f'<sound tempo="{v:g}"/>'))
            elif kind == 'clef':
                o.append(f'<attributes>{clef(st, v)}</attributes>')
        if pos:
            o.append(f'<backup><duration>{pos}</duration></backup>')
        pos = 0
        for st in (1, 2):
            for vi in sorted({n.voice for n in b.notes if n.staff == st}):
                ns = sorted((n for n in b.notes if n.staff == st and n.voice == vi), key=lambda n: (n.start, not n.grace, n.order))
                if all(n.hidden for n in ns):
                    continue
                if pos:
                    o.append(f'<backup><duration>{pos}</duration></backup>')
                    pos = 0
                xv = vi if st == 1 else vi + 4
                vs = voices[st]
                for n in ns:
                    if n.hidden:
                        continue
                    a, z = tick(n.start), tick(n.start + n.dur) if not n.grace else tick(n.start)
                    if a != pos:
                        o.append(f'<{"forward" if a > pos else "backup"}><duration>{abs(a - pos)}</duration></{"forward" if a > pos else "backup"}>')
                        pos = a
                    stem = n.stem
                    if not stem and len(vs) > 1 and not n.grace and any(
                            m.voice != vi and m.staff == st and not m.rest and m.start < n.start + n.dur and n.start < m.start + m.dur for m in b.notes):
                        stem = 'up' if vi == vs[0] else 'down' if vi == vs[-1] else None
                    o += note_xml(n, st, xv, z - a, stem, end)
                    pos = z
        if pos != end:
            o.append(f'<{"forward" if end > pos else "backup"}><duration>{abs(end - pos)}</duration></{"forward" if end > pos else "backup"}>')
        s = b.sound & {'dacapo', 'dalsegno', 'fine'}
        for x in sorted(s):
            words = {'dacapo': 'D.C. al Fine', 'dalsegno': 'D.S. al Fine', 'fine': 'Fine'}[x]
            val = {'dacapo': 'yes', 'dalsegno': 'segno', 'fine': 'yes'}[x]
            o.append(f'<direction placement="below"><direction-type><words>{words}</words></direction-type><sound {x}="{val}"/></direction>')
        if b.back or b.stop_ending or b.style:
            style = 'light-heavy' if b.back or b.style == 'final' else 'light-light' if b.style else None
            ending = ''
            if b.stop_ending:
                num = next(x.endings for x in reversed(k.bars[:bi + 1]) if x.endings)
                ending = f'<ending number="{num}" type="stop"/>'
            o.append('<barline location="right">' + (f'<bar-style>{style}</bar-style>' if style else '') + ending
                     + ('<repeat direction="backward"/>' if b.back else '') + '</barline>')
        o.append('</measure>')
    o.append('</part></score-partwise>')
    return '\n'.join(o)


def midi(q):
    return 12 * q[2] + dict(C=0, D=2, E=4, F=5, G=7, A=9, B=11)[q[0]] + q[1]


def height(q):
    return q[2], 'CDEFGAB'.index(q[0]), q[1]


def note_xml(n, st, voice, dur, stem, end):
    out = []
    pre = '<grace' + (' slash="yes"' if n.slash else '') + '/>' if n.grace else ''
    length = '' if n.grace else f'<duration>{dur}</duration>'
    if n.rest:
        full = n.start is not None and dur == end and n.type == 1
        return [f'<note><rest{" measure=" + chr(34) + "yes" + chr(34) if full else ""}/>{length}<voice>{voice}</voice><type>{TYPES[n.type]}</type>'
                + '<dot/>' * n.dots + time_mod(n) + f'<staff>{st}</staff></note>']
    low = min((p[0] for p in n.pitches), key=height)  # Staveflow 看最低音上的符杠
    for i, ((step, alter, octave), tie, vis, own) in enumerate(sorted(n.pitches, key=lambda p: (p[3] != n.dur, *height(p[0])))):  # 第一个音决定后面的位置，时值要是整个和弦的
        length = '' if n.grace else f'<duration>{dur if own == n.dur else round(own * DIV)}</duration>'
        ty, dots = vis or (n.type, n.dots)
        ties = {'[': ['start'], ']': ['stop'], '_': ['stop', 'start']}.get(tie, [])
        nota = ''.join(f'<tied type="{x}"/>' for x in ties)
        if i == 0:
            orn = ''.join(f'<{ORNAMENTS[m]}/>' for m in dict.fromkeys(n.marks) if m in ORNAMENTS)
            art = ''.join(f'<{ARTICULATIONS[m]}/>' for m in dict.fromkeys(n.marks) if m in ARTICULATIONS)
            nota += (f'<ornaments>{orn}</ornaments>' if orn else '') + (f'<articulations>{art}</articulations>' if art else '')
            nota += '<fermata/>' if ';' in n.marks else ''
        nota += '<arpeggiate/>' if ':' in n.marks else ''
        out.append('<note>' + pre + ('<chord/>' if i else '')
                   + f'<pitch><step>{step}</step>' + (f'<alter>{alter}</alter>' if alter else '') + f'<octave>{octave}</octave></pitch>'
                   + length + ''.join(f'<tie type="{x}"/>' for x in ties) + f'<voice>{voice}</voice><type>{TYPES.get(ty, "256th")}</type>' + '<dot/>' * dots
                   + ('' if n.grace or vis else time_mod(n)) + (f'<stem>{stem}</stem>' if stem else '') + f'<staff>{st}</staff>'
                   + (f'<beam number="1">{n.beam}</beam>' if n.beam and (step, alter, octave) == low else '')
                   + (f'<notations>{nota}</notations>' if nota else '') + '</note>')
    return out


def time_mod(n):
    if n.grace or n.tm == 1:
        return ''
    a, b = n.tm.numerator, n.tm.denominator
    if b == 1:
        a, b = a * 2, b * 2
    return f'<time-modification><actual-notes>{a}</actual-notes><normal-notes>{b}</normal-notes></time-modification>'


def tuplets(k):
    """连音数字按整组写：22 个音占 12 个音的时间写 22:12，不约成 11:6。三连音保持 3。"""
    for b in k.bars:
        lanes = {}
        for n in b.notes:
            if not n.grace:
                lanes.setdefault((n.staff, n.voice), []).append(n)
        for ns in lanes.values():
            group = []
            for n in ns:
                if n.beam in (None, 'begin'):
                    group = []
                group.append(n)
                if n.beam == 'end' and len({(x.dur, x.tm) for x in group}) == 1:
                    a = n.tm.numerator
                    if n.tm == 1 or a == 3:
                        continue
                    # 除不成整组的（48 个小音符约成 15:8）放大到 100 以上，Staveflow 就不印这个没有意义的数字
                    size = len(group) if len(group) % a == 0 else a * (100 // a + 1)
                    for x in group:
                        x.tm = Mod(size, n.tm.denominator * size // a)


class Mod:
    """不约分的比。"""
    def __init__(self, a, b):
        self.numerator, self.denominator = a, b


def meta_toml(k, fix, name):
    """成品旁边的 .toml，全部由修正文件和来源生成，不手改。"""
    q = lambda v: '"' + v.replace('\\', '\\\\').replace('"', '\\"') + '"'
    many = lambda xs: '[]' if not xs else '[\n' + ''.join(f'    {q(x)},\n' for x in xs) + ']'
    changes = []
    for ln, old, new in k.sics:
        a, b = ([show(q) for q in map(pitch, t.split(' ')) if q] for t in (old, new))
        gone, come = [x for x in a if x not in b], [x for x in b if x not in a]
        n = next((n for bar in k.bars for n in bar.notes if n.line == ln), None)
        at = '' if n is None else f'@{float(n.start - next(x for x in reversed(k.bars) if x.line < ln).start):g} '
        changes.append((k.bar_of(ln), at + (f'{"+".join(gone)} 改为 {"+".join(come)}' if gone and come else f'去掉 {"+".join(gone)}' if gone else f'补上 {"+".join(come)}' if come else f'“{old}”改为“{new}”'),
                        '来源注明初版此处印错，照录入者的更正'))
    both = sorted(changes + k.changes, key=lambda c: int(re.match(r'\d+', c[0])[0]))
    lines = []
    for bar, what, why in both:  # 同一小节、同一依据的并成一条
        if lines and lines[-1][0] == bar and lines[-1][2] == why:
            lines[-1][1].append(what)
        else:
            lines.append([bar, [what], why])
    text = []
    for b, w, why in lines:
        w = [x.removeprefix(f'第 {b} 小节') for x in w]  # note 里自己写了小节号的，不重复写
        text.append(('' if re.match(r'第 [\d、–-]+ 小节', w[0]) else f'第 {b} 小节') + f'{"；".join(w)}：{why}')
    text += fix.get('changes', [])
    return f'''title = {q(fix["title"])}
title_zh = {q(fix["title_zh"])}
aliases = [{", ".join(q(x) for x in fix.get("aliases", []))}]
level = {fix["level"]}
license = "CC BY 4.0"
credit = "The Fryderyk Chopin Institute, chopinscores.org"
source = "https://github.com/pl-wnifc/humdrum-chopin-first-editions/blob/main/kern/{name}.krn"
edition = {q(fix["edition"])}
status = {q(fix["status"])}
# @ 后面是从小节开头数的四分音符数，从 0 起
checks = {many(fix.get("checks", []))}
changes = {many(text)}
issues = {many(fix.get("issues", []))}
'''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('src')
    ap.add_argument('dst', nargs='?')
    ap.add_argument('--raw', action='store_true')
    ap.add_argument('--fix', help='修正文件，默认 tools/fixes/<输入名>.toml')
    ap.add_argument('--bar', nargs='+', help='只列出这些小节的原文')
    ap.add_argument('-v', action='store_true', help='连无害的提示也打印')
    a = ap.parse_args()
    name = Path(a.src).stem
    path = Path(a.fix) if a.fix else Path(__file__).resolve().parent / 'fixes' / f'{name}.toml'
    fix = tomllib.loads(path.read_text('utf-8')) if path.exists() else {}
    k = Krn(a.src, fix, not a.raw)
    lines = [b.line for b in k.bars] + [len(k.text) + 1]
    def number(ln):
        i = max((i for i, b in enumerate(k.bars) if b.line < ln or i == 0), default=0)
        return k.bars[i].number
    if a.bar:
        for i, b in enumerate(k.bars):
            if b.number in a.bar:
                at = {n.line: n.start - b.start for n in b.notes}
                print(f'—— 第 {b.number} 小节（@ 后面是从小节开头数的四分音符数）')
                for ln in range(b.line, lines[i + 1]):
                    if k.text[ln - 1]:
                        print(f'{ln:5} {"@" + format(float(at[ln]), "g") if ln in at else "":8} {k.text[ln - 1]}')
        return
    if not a.raw or not any(m[1] == 'tempo' for b in k.bars for m in b.marks):
        tempo_marks(k, fix)
    dst = a.dst or ('' if a.raw or 'out' not in fix else Path(__file__).resolve().parent.parent / 'scores' / 'chopin' / (fix['out'] + '.mxl'))
    if dst:
        tuplets(k)
        text = xml(k, fix if not a.raw else {}, name)
        if not a.dst:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.with_suffix('.toml').write_text(meta_toml(k, fix, name), 'utf-8')
        with zipfile.ZipFile(dst, 'w', zipfile.ZIP_DEFLATED) as z:
            for fn, body in (('META-INF/container.xml', '<?xml version="1.0"?><container><rootfiles><rootfile full-path="score.xml"/></rootfiles></container>'), ('score.xml', text)):
                z.writestr(zipfile.ZipInfo(fn, (2020, 1, 1, 0, 0, 0)), body, zipfile.ZIP_DEFLATED)
    allow = fix.get('allow', {})
    left = 0
    for ln, msg in sorted(k.problems):
        why = allow.get(str(ln))
        left += why is None
        if why is None or a.v:
            print(f'第 {number(ln)} 小节（krn 第 {ln} 行）：{msg}' + (f'　已确认：{why}' if why else ''))
    if a.v:
        for ln, old, new in k.sics:
            print(f'提示：第 {number(ln)} 小节（krn 第 {ln} 行）：来源注明印错，“{old}”改为“{new}”')
        for x in [v for key, vs in k.meta.items() if key.startswith('SIC') for v in vs]:
            print(f'提示：来源的总注 SIC：{x}')
        for ln, msg in sorted(set(k.info)):
            print(f'提示：第 {number(ln)} 小节（krn 第 {ln} 行）：{msg}')
    full = sum(not b.implicit for b in k.bars)
    print(f'{name}：{full} 小节，{sum(len(n.pitches) for b in k.bars for n in b.notes)} 个音符头，{left} 个问题')
    sys.exit(left > 0)


if __name__ == '__main__':
    main()
