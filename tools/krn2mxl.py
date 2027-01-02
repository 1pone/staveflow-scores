"""把 Humdrum 钢琴谱（.krn，主要是肖邦研究所 NIFC 的初版录入）转成 Staveflow 能读的 .mxl。只用标准库，Python 3.11+。

python3 -I tools/krn2mxl.py 输入.krn                     # 按 tools/fixes/<输入名>.toml 写 scores/ 下的 .mxl 和 .toml；见 tools/README.md
python3 -I tools/krn2mxl.py 输入.krn 输出.mxl --raw      # 不用修正文件，用来和别的版本比较
python3 -I tools/krn2mxl.py 输入.krn --bar 43 [44 …]     # 列出这些小节的原文、行号和拍位，写修正时用

有问题的地方打印成"第 N 小节（krn 第 L 行）…"，结束时退出码为 1；修好或确认无害（写进 allow）才算转完。
没能照搬的记号（挂在被修正删掉的音上、来源里没配上对的连线等）另外列成"记号没转"，不算问题。
"""
import argparse, re, sys, tomllib, zipfile
from collections import Counter
from fractions import Fraction as F
from pathlib import Path
from xml.sax.saxutils import escape

DIV = 10080  # 每个四分音符的 divisions，和 Staveflow 内部一致；11 连音等除不尽的取整到最近一格，误差不累积
TYPES = {0: 'breve', 1: 'whole', 2: 'half', 4: 'quarter', 8: 'eighth', 16: '16th', 32: '32nd', 64: '64th', 128: '128th', 256: '256th'}
DYN = re.compile(r'(?<![a-z])(pppp|ppp|pp|p|mp|mf|ffff|fff|ff|f|sfz|sf|fz|fp|rf|rfz)(?![a-z])')
# Humdrum：T/M/S 的辅助音在上方，W 在下方；大写全音，小写半音。kern 的 mordent（M）就是没有竖线的短颤，MusicXML 叫 inverted-mordent
ORNAMENTS = {'T': 'trill-mark', 't': 'trill-mark', 'S': 'turn', '$': 'inverted-turn', 'M': 'inverted-mordent', 'm': 'inverted-mordent', 'W': 'mordent', 'w': 'mordent'}
# 说强弱的文字；后面的是 cresc. 和 dim. 的各种写法，印成一个个音节的先拼回去
LOUDNESS = re.compile(r'(?i)cres|dim|smorz|moren|calan|perden|mancan|voce|\b[ms]\. ?v\.|rinf|dilu|estin|forte|fortis|pian(?:o|is)|^sotto\.?$')
KINDS = {'crescendo': re.compile(r'(?i)(?<!de)cre'), 'diminuendo': re.compile(r'(?i)decr|dim')}
SYLLABLES = {'crescendo', 'decrescendo', 'diminuendo', 'diminnuendo', 'smorzando', 'calando', 'perdendosi', 'mancando', 'ritenuto', 'rallentando', 'rallentendo', 'accelerando', 'forza'}
JOINERS = re.compile(r'(?i)(sempre|pi[uù]|poco|a|e|ed|molto|poco a poco)\.?')  # 单独写成一条的半句话，后面接着强弱才收
LETTERS = re.compile(r'(?<!\w)(p{1,4}|m[pf]|f{1,4}|sfz?|fz|rfz?)(?!\w)\.?')
# 速度标题和段落名，来源不是斜体的写粗体，没写方向的放在上方；第二行这些词也常当表情用，只有大写开头、印在上方的正体才算标题
HEADING = re.compile(r'(?i)((a|in) )?tempo\b|(presto|vivace|allegr|moderato|adagio|largo|lento|andant)|((molto|poco) )?(pi[uù]|meno) (mosso|lento|animato|vivo|presto)\b|doppio movimento|(trio|coda|tutti|solo|polonaise)\.?$')
MOODS = re.compile(r'(Agitato|Con anima|Risoluto|Semplice|Sostenuto|Tranquillo)\.?$')
METRONOME = re.compile(r'\(?\s*(?:M\.\s*){0,2}\(?\s*\[[^\]]+\]\s*=?\s*\d+\.?\s*\)?')  # “M.M. [quarter] = 132.”：已经写成 <metronome>
UNSAID = [(re.compile(p), why) for p, why in (
    (r'(?i)(loco[.:]?|con)$', 'loco、con 8va：已经写成八度记号'),
    (r'(?i)(fine?\b|(dal?|al) (segno|capo|fine)|d\. ?c\b|\[segno\])', '反复和结束的指示（Fine、D.C.、记号），已经写成反复结构'),
    (r'\d+\.?$', '单独的数字（休止小节数、八度的 8、连音数字、指法）'),
    (r'\d[ao]\.?$', '房子的编号'),
    (r'(?i)v\. ?s\.$', 'V. S.（翻页）'),
    (r'(p|sf|fz)$', '单独的力度字母'),
    (r'(?i)(no\.? ?\d|[xvi]+\.$|p i a n o)', '曲号、乐器名'),
    (r'(\d\.?[a-gA-G]+[-#<>]*|arpeggio do .*)$', '录入者的说明'),
    (r'(scen|do\.)$', '不成句的碎片'))]
ARTICULATIONS = {"'": 'staccato', '^': 'accent', '~': 'tenuto', '`': 'staccatissimo'}


class Sub:
    """一个 spine（分裂后的一条）。"""
    def __init__(self, kind, staff=0, voice=1, nt=F(0)):
        self.kind, self.staff, self.voice, self.nt = kind, staff, voice, nt
        self.beam = 0        # 正在进行的符杠层数
        self.vis = {}        # 下一个音的显示时值（!LO:N:vis=）
        self.track = 0       # 来源里的第几列（分裂后不变）
        self.trills = []     # 上一个音的颤音，后面可能有 TTT 接着
        self.hint = None     # 力度列、指法列：下一个记号的 !LO:HP 参数
        self.place = None, 0  # 力度列、指法列的 *above、*below:2 之类：(方向, 往下挪几行谱表)；a=2、b=2 都是指下面那行谱表的上方、下方
        self.scaled = 0      # *rscale 的倍数（*cue 里至少为 1）：显示时值看符杠层数，没有符杠时乘这个倍数


class Note:
    __slots__ = 'start dur pitches rest full hidden grace slash type dots tm beam stem marks staff voice line order cross home arpeggio'.split()

    def __init__(self):
        self.cross, self.home, self.arpeggio = False, None, None  # home：录在哪行谱表，移到另一行也不变


class Slur:
    def __init__(self, a, b, place, line):
        self.a, self.b, self.place, self.line = a, b, place, line


class Sign:
    """挂在某个音上的装饰音或指法。装饰音：kind 是 kern 的字母，end 是波浪线盖到的最后一个音；指法：kind 是数字。"""
    def __init__(self, note, q, kind, line, end=None, place=None, swap=False):
        self.note, self.q, self.kind, self.line, self.end, self.place, self.swap = note, q, kind, line, end, place, swap
        self.was = q  # 来源里的音，修正以后不变


class Wedge:
    def __init__(self, t, kind, staff, place, line):
        self.t, self.kind, self.staff, self.place, self.line, self.end = t, kind, staff, place, line, None


class Word:
    """文字。end：来源写了虚线画到哪里时才有；bold：速度标题、段落名，别的是斜体。"""
    bold = False

    def __init__(self, t, staff, place, text, line, end=None):
        self.t, self.staff, self.place, self.text, self.line, self.end = t, staff, place, text, line, end if end and end > t else None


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
        self.lost = []  # (行, 种类, 说明)：没转的记号
        self.unsaid = []  # (行, 文字, 原因)：没收的文字
        self.slurs, self.ornaments, self.fingers, self.wedges, self.words = [], [], [], [], []
        self.gone = {}  # 修正整个删掉的音
        self.sic()
        todo = fix.get('fix', []) if use_fixes else []
        for x in todo:
            if not x.get('why'):
                sys.exit(f'修正缺少 why：{x}')
            if x['why'].startswith('@'):  # 反复用到的依据写在 [why] 里
                x['why'] = fix['why'][x['why'][1:]]
        self.apply([x for x in todo if 'line' in x])
        self.parse()
        self.link_slurs()
        self.link_wedges()
        self.link_words()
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
        self.settle()
        self.structure()

    def drop(self, line, kind, msg):
        self.lost.append((line, kind, msg))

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
                c[col] = keep_marks(old, new)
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
            if old := self.gone.pop((bar.number, st, q), None):  # 先删再补同一个音，是挪位置：记号跟着走
                self.resign(old, q, n, q)
                self.resign(old, None, n, None)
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
                    self.gone[bar.number, st, q] = n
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
                self.resign(n, n.pitches[k][0], n, new)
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
            self.resign(n, q, join or m, q)
            if not n.pitches:
                self.resign(n, None, join or m, None)
                if join:
                    join.marks += [c for c in m.marks if c not in join.marks]
                n.rest = n.hidden = True
                n.marks = []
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
                for g in run:
                    for p in g.pitches:
                        self.resign(g, p[0], ends[p[0]][0], p[0])
                    self.resign(g, None, ends[g.pitches[0][0]][0], None)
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
        self.rows = []   # 每个数据行、小节线：[时刻, 行号]，只有记号没有音的行时刻先空着
        self.hairs = []  # 力度列里的 < > [ ]：(rows 里第几行, 谱表, 分裂后的第几条, 原文, !LO:HP 参数, 位置, 左边的音, 这列分成了几条)
        self.texts = []  # !LO:TX 和 !LO:DY 的文字：(rows 里第几行, 谱表, 原文, 行号)
        waiting = []     # 还没等到数据行的文字
        self.lanes = {}  # 每列谱表的音：[(第几个声部, 音, 原文)]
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
                    if m[1] == 'OMD':  # 速度标题，多在曲首，曲中换速度时也有
                        waiting.append((1, '!LO:TX:a:omd:t=' + m[2].replace(':', '&colon;'), ln))
                continue
            c = raw.split('\t')
            if raw.startswith('**'):
                subs = [Sub(k) for k in c]
                for i, s in enumerate(subs):
                    s.track = i
                kerns = [s for s in subs if s.kind == '**kern']
                if len(kerns) != 2:
                    sys.exit(f'{len(kerns)} 行谱表，只支持两行的钢琴谱')
                kerns[0].staff, kerns[1].staff = 2, 1  # Humdrum 从最低的谱表写起
                for i, s in enumerate(subs):  # 力度、指法列属于左边最近的谱表
                    if s.kind != '**kern':
                        s.staff = next((x.staff for x in reversed(subs[:i]) if x.kind == '**kern'), 2)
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
                    elif s.kind == '**dynam' and t.startswith('!LO:HP'):
                        s.hint = t
                    if re.match(r'!LO:(TX|DY):.*?\bt=', t):
                        waiting.append((s.staff, t, ln))
                continue
            if raw.startswith('*'):
                if any(t in ('*^', '*v', '*x', '*+', '*-') for t in c):
                    out, i = [], 0
                    while i < len(c):
                        s, t = subs[i], c[i]
                        if t == '*^':
                            n = Sub(s.kind, s.staff, 0, s.nt)
                            n.scaled, n.track, n.place, n.trills, n.hint = s.scaled, s.track, s.place, s.trills, s.hint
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
                        if m := re.fullmatch(r'\*(above|below)(?::(\d))?', t):  # *below 是回到平常的位置，不算写明方向
                            s.place = (m[1] if t != '*below' or s.kind == '**fing' else None), int(m[2] or 1) - 1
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
                self.rows.append([end, 0])
                self.texts += [(len(self.rows) - 1, *x) for x in waiting]
                waiting.clear()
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
            self.rows.append([t0 if kern else None, ln])
            self.texts += [(len(self.rows) - 1, *x) for x in waiting]
            waiting.clear()
            sub = Counter()
            for i, (s, t) in enumerate(zip(subs, c)):
                wide = sum(x.track == s.track for x in subs)
                if s.kind in ('**dynam', '**fing') and re.search(r'[<>\[\]]', t):
                    left = next((x for x, v in zip(reversed(subs[:i]), reversed(c[:i])) if x.kind == '**kern'), None)
                    hint = s.hint or next((x.hint for x in subs if x.kind == '**dynam' and x.hint and s.kind == '**fing'), None)
                    self.hairs.append((len(self.rows) - 1, s.staff, sub[s.track], t, hint or '', s.place if s.kind == '**dynam' else (None, 0), left, wide))
                elif s.kind == '**dynam' and re.search('[a-z]', t):
                    self.hairs.append((len(self.rows) - 1, s.staff, sub[s.track], t, '', s.place, None, wide))
                if t != '.' and s.hint:
                    for x in subs:
                        x.hint = None if x.track == s.track else x.hint
                sub[s.track] += 1
            if not kern:
                nulls += dyns
                self.fingering(subs, c, [], bar, last, ln)
                continue
            flush(t0)
            for d in dyns:
                bar.marks.append((t0, 'dyn', d, 0))
            timed = False
            fresh = []
            layer = Counter()
            for s, t in zip(subs, c):
                if s.kind == '**kern':
                    s.layer = layer[s.track]
                    layer[s.track] += 1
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
                self.lanes.setdefault(s.track, []).append((s.layer, n, tok))
                self.ornament(s, n, tok, ln)
                fresh.append(n)
            self.fingering(subs, c, fresh, bar, t0, ln)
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
        n.start, n.line, n.staff, n.voice, n.home = t0, ln, s.staff, s.voice, s.staff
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
        n.marks = re.findall(r"['^~`]|;<?|::?", tok)
        n.full = False
        return n

    def ornament(self, s, n, tok, ln):
        """颤音、波音、回音。TT 带波浪线，TTT 是前一个颤音的波浪线接着盖住这个音（verovio 的约定，来源用它校看）。"""
        if n.rest:
            return
        before, here = s.trills, []
        for p in tok.split(' '):
            for m in re.finditer(r'[Tt]+|[MmWw]+|[sS$]+', p):
                q = pitch(p)
                if 'yy' in p or q is None:
                    self.drop(ln, '装饰音', f'“{p}”是隐藏的音')
                elif len(m[0]) > 2 and m[0][0] in 'Tt' and (old := next((o for o in before if o.q == q), before[0] if before else None)):
                    if not n.grace:  # 写在收尾小音符上的 TTT 只是说波浪线画到这里
                        old.end = n
                    old.end = old.end or old.note
                    here.append(old)
                else:
                    o = Sign(n, q, 'S' if m[0].strip('s') in ('', 'S') and m[0][0] in 'sS' else m[0][-1], ln)
                    self.ornaments.append(o)
                    if o.kind in 'Tt':
                        here.append(o)
                        if len(m[0]) > 1:
                            o.end = n
        if not n.grace or here:
            s.trills = here

    def fingering(self, subs, c, fresh, bar, t0, ln):
        """指法列只说是哪一刻、哪行谱表的，落到哪个音按手的自然位置定：右手从高到低、左手从低到高依次是小指到拇指；
        数字比音少时，拇指归最里面的音，别的从外侧往里分。“45”连着写是同一个音换指。"""
        for st in (1, 2):
            cols = [(s, re.sub(r'[\s\xa0.]+', ' ', t).strip()) for s, t in zip(subs, c) if s.staff == st and s.kind in ('**fing', '**dynam') and re.search('[0-9]', t)]
            if not cols:
                continue
            digits = [d for _, t in cols for d in t.split(' ')]
            places = {s.place[0] for s, _ in cols}
            place = places.pop() if len(places) == 1 else None
            ns = [n for n in fresh if n.staff == st and n.pitches]
            ns = [n for n in ns if not n.grace and any(p[1] not in (']', '_') for p in n.pitches)] or ns
            if not ns:  # 这一刻没有新的音：是还按着的音的第二组指法（颤音）
                old = [n for n in bar.notes if n.staff == st and n.pitches and not n.grace and n.start <= t0 < n.start + n.dur]
                ns = [n for n in old if n.line == max(x.line for x in old)]
            if not ns or not all(re.fullmatch('[1-5]+', d) for d in digits):
                self.drop(ln, '指法', f'“{" ".join(digits)}”' + ('看不懂' if ns else '没有对应的音'))
                continue
            if len(digits) <= len(ns[0].pitches):
                ns = ns[:1]
            tones = sorted(((p[0], n) for n in ns for p in n.pitches), key=lambda x: height(x[0]), reverse=st == 1)  # 从小指一侧到拇指一侧
            put = lambda i, d, swap=False: self.fingers.append(Sign(tones[i][1], tones[i][0], d, ln, place=place, swap=swap))
            if len(tones) == 1:
                for d in (Counter(digits) - Counter(set(digits))).elements():
                    self.drop(ln, '指法', f'一个音上写了两遍“{d}”，只留一个')
                for d in dict.fromkeys(digits):
                    for j, x in enumerate(d):
                        put(0, x, j > 0)
                continue
            digits.sort(reverse=True)
            thumbs = digits.count('1')
            for i, d in enumerate(digits):
                if i >= len(tones):
                    self.drop(ln, '指法', f'“{d}”多出来，比音多')
                    continue
                for j, x in enumerate(d):
                    put(i if i < len(digits) - thumbs else i - len(digits), x, j > 0)

    def link_slurs(self):
        """( ) 配对。规则同 Humdrum 官方的 analyzeKernSlurs：先收后起，同一声部、同一级 & 里后起的先收，本声部没有就找同谱表别的声部；N( N) 是跨谱表的，按时间配。"""
        starts, ends = [], []
        for track, lane in self.lanes.items():
            open_ = {}
            for layer, n, tok in lane:
                for m in re.finditer(r'(&*)(N?)\)(N(?!\)))?', tok):
                    if m[2] or m[3] and not any(open_.get((len(m[1]), i)) for i in range(16)):
                        ends.append((n.line, n))
                        continue
                    have = next((open_[len(m[1]), i] for i in [layer, *range(16)] if open_.get((len(m[1]), i))), None)
                    if have:
                        a, place = have.pop()
                        self.slurs.append(Slur(a, n, place, a.line))
                    elif twin := next((x for x in self.slurs if x.b.line == n.line and x.b.rest and not n.rest and x.b.home == n.home), None):
                        twin.b = n  # 同一刻的休止上也写了收尾，以真正的音为准
                    else:
                        self.drop(n.line, '连线', f'“{tok}”的收尾没有起点')
                for m in re.finditer(r'(&*)(N?)\(([<>]?)', tok):
                    it = n, {'>': 'above', '<': 'below', '': None}[m[3]]
                    if m[2]:
                        starts.append((n.line, *it))
                    else:
                        open_.setdefault((len(m[1]), layer), []).append(it)
            for have in open_.values():
                for a, _ in have:
                    self.drop(a.line, '连线', '起点没有收尾')
        starts.sort(key=lambda x: x[0])
        for ln, n in sorted(ends, key=lambda e: e[0]):  # 先起的先收
            have = [x for x in starts if x[0] < ln]
            if have:
                x = have[0]
                starts.remove(x)
                self.slurs.append(Slur(x[1], n, x[2], x[0]))
            else:
                self.drop(ln, '连线', '跨谱表的收尾没有起点')
        for ln, *_ in starts:
            self.drop(ln, '连线', '跨谱表的起点没有收尾')

    def link_wedges(self):
        """< 到 [ 是渐强，> 到 ] 是渐弱，[[ ]] 收在这一行的末尾。没有收尾的、或 !LO:HP 带 t= 的，原谱印的是文字 cresc. / dim.，不是开叉记号。"""
        i = 0
        while i < len(self.rows):  # 只有记号的行，时刻在前后两行之间平分
            j = i
            while j < len(self.rows) and self.rows[j][0] is None:
                j += 1
            if j > i:
                a = self.rows[i - 1][0] if i else F(0)
                b = self.rows[j][0] if j < len(self.rows) else a
                for k in range(i, j):
                    self.rows[k][0] = a + (b - a) * (k - i + 1) / (j - i + 1)
            i = j + 1
        words = {'<': 'cresc.', '>': 'decresc.'}  # 来源没写就是 verovio 的缺省写法，录入者照它校看
        words |= {m[1]: m[2] or m[3] for v in self.meta.get('RDF**dynam', []) if (m := re.match(r'([<>])\s*=\s*(?:"\s*([^"]+?)\s*"|([^\s,]+))', v))}
        after = lambda r: next((t for t, _ in self.rows[r:] if t > self.rows[r][0]), self.rows[r][0])
        open_ = {}

        def close(key, end, text=False):
            w = open_.pop(key)
            w.end = end
            if text or w.text:  # 印的是什么字：!LO:HP 的 t=，没有就看文件末尾的 !!!RDF**dynam
                plain = words['<' if w.kind == 'crescendo' else '>']
                said = re.search(r':t=([^:]*)', w.hint)
                said = said[1].replace('%s', plain) if said else plain
                self.words.append(Word(w.t, w.staff, w.place, tidy(said), w.line, None if text else end))
                self.words[-1].hair = w.kind, w.row
            elif w.end <= w.t:
                self.drop(w.line, '渐强渐弱', '起止在同一刻')
            else:
                self.wedges.append(w)
        for r, staff, layer, tok, hint, (place, down), left, wide in self.hairs:
            t, ln = self.rows[r]
            marks = re.findall(r'\[\[?|\]\]?|[<>]', tok)
            for k, w in open_.items():
                w.gone = w.gone or k[0] == staff and k[1] >= wide  # 那条分开的列已经合并掉了
            for i, m in enumerate(marks):
                self_end = i and marks[i - 1] in '<>'  # “<[”：只有这一个音那么长
                key = staff, layer
                if m in '<>':
                    if key in open_:
                        close(key, t, True)
                    a = re.search(r':([ab])(?:=(\d))?(?=:|$)', hint)
                    if a:
                        place, down = {'a': 'above', 'b': 'below'}[a[1]], int(a[2] or 1) - 1
                    w = open_[key] = Wedge(t, 'crescendo' if m == '<' else 'diminuendo', min(2, max(1, staff + down)), place, ln)
                    w.hint, w.row = hint, r
                    word = re.search(':t=(cre|dec|dim)?', hint.lower())
                    w.text, w.passed, w.gone = bool(word) and word[1] not in (('dec', 'dim') if m == '<' else ('cre',)), False, False
                    continue
                kind = 'crescendo' if m[0] == '[' else 'diminuendo'
                if key not in open_ or open_[key].kind != kind or open_[key].gone and open_[key].passed:
                    key = next((k for k, w in open_.items() if k[0] == staff and w.kind == kind and w.line < ln and not w.passed), None)
                if key is None:
                    self.drop(ln, '渐强渐弱', f'“{m}”没有起点')
                elif self_end:
                    n = next((n for _, n, _ in self.lanes.get(left.track, []) if n.line == ln and not n.grace), None)
                    close(key, t + n.dur if n else after(r))
                else:
                    close(key, after(r) if len(m) > 1 else t)
            for k, w in open_.items():  # 分开的几条力度列合并后，收尾只认中间没有别的力度、没有另一个同类起点的
                if k[0] == staff and w.line < ln and (re.search('[a-z]', tok) or {'crescendo': '<', 'diminuendo': '>'}[w.kind] in marks):
                    w.passed = True
        for key in list(open_):
            close(key, self.rows[-1][0], True)

    def link_words(self):
        """!LO:TX 里的文字，先挑出说强弱的，其余的交给 link_texts。录入者在力度列的 cresc. 旁边写的“dynamics with extention lines”是说明，字已经收了，不重复收；
        来源有时把 cresc. 连同虚线录成开叉记号，只在说明里、或用一样长的文字写明是字，这时照文字写，去掉开叉。"""
        hairs = [(*w.hair, w) for w in self.words]
        events = [(r, 'dyn', tok) for r, _, _, tok, *_ in self.hairs if DYN.search(tok)] + [(r, 'word', w) for _, r, w in hairs]
        others = []
        for r, staff, raw, ln in self.texts:
            opts = dict((x.split('=', 1) + [''])[:2] for x in raw.split(':')[2:])
            text = tidy(opts.get('t', ''))
            if text == 'P' or not text:
                continue
            if 'omd' in opts:
                others.append((r, Word(self.rows[r][0], staff, 'above', text, ln), opts))
                continue
            if '%s' in text:  # “sempre %s e Legato.”：中间的力度字母在力度列里
                text = text.replace('%s', next(DYN.search(tok)[0] for at, _, _, tok, *_ in self.hairs if at == r and DYN.search(tok)))
                others.append((r, Word(self.rows[r][0], staff, None, text, ln), opts))
                continue
            note = bool(re.search(r':problem:dynamics? ', raw))
            t, end = self.rows[r][0], None
            if (d := re.search(r'dur=:?([\dwhqes]+)', raw)) and opts.get('ext') != 'none':
                end = t + sum(int(n or 1) * {'w': F(4), 'h': F(2), 'q': F(1), 'e': F(1, 2), 's': F(1, 4)}[u] for n, u in re.findall(r'(\d*)([whqes])', d[1]))
            w = Word(t, staff, 'above' if 'a' in opts else 'below' if 'b' in opts else None, text, ln, end)
            kind = next((k for k, x in KINDS.items() if x.search(text)), None)
            if note and any(k == kind and abs(at - r) <= 2 for k, at, _ in hairs):
                continue
            same = [x for x in self.wedges if x.row == r and (note or x.kind == kind and w.end and abs(x.end - w.end) <= 1)]
            if same and kind:
                x = min(same, key=lambda x: x.kind != kind)
                self.wedges.remove(x)
                w.end, w.staff, w.place, w.note = x.end, x.staff, x.place or w.place, note
            if any(y.t == t and y.text.strip('.').lower() == text.strip('.').lower() and y.staff == w.staff for _, k, y in events if k != 'dyn'):
                if LOUDNESS.search(text):
                    self.drop(ln, '力度文字', f'“{text}”在同一处写了两遍，只留一个')
                else:
                    self.unsaid.append((ln, text, '同一处写了两遍，只留一个'))
                continue
            events.append((r, 'text', w))
            w.opts = opts
        events.sort(key=lambda e: (e[0], 0 if e[1] == 'text' and JOINERS.fullmatch(e[2].text) else 1 if e[1] != 'text' else 2))
        bar = lambda r: sum(b.start <= self.rows[r][0] for b in self.bars)
        passing = re.compile(r'(?i)(loco|ten|\d|m\. ?[gd]|[fs]?fz|sf|p|f)\b')
        loud = {}
        for i in reversed(range(len(events))):  # “sempre”“poco”“a”“poco”单独成条的，看后面接的是不是强弱
            r, kind, w = events[i]
            if kind != 'text':
                loud[i] = kind
                continue
            if LOUDNESS.search(w.text) or LETTERS.search(w.text) and JOINERS.match(w.text) and not LETTERS.fullmatch(w.text):
                loud[i] = 'word'
            elif JOINERS.fullmatch(w.text):
                n = next((n for n in range(i + 1, len(events)) if events[n][1] != 'text' or not passing.match(events[n][2].text)), None)
                if n and n in loud and bar(events[n][0]) - bar(r) <= 2 and (loud[n] != 'dyn' or not re.match('(?i)(ed?|a)$', w.text)):
                    loud[i] = loud[n]
        self.words += [e[2] for i, e in enumerate(events) if e[1] == 'text' and i in loud]
        self.link_texts(others + [(r, w, w.opts) for i, (r, kind, w) in enumerate(events) if kind == 'text' and i not in loud])

    def link_texts(self, found):
        """速度标题和表情、技法文字，found：(rows 里第几行, Word, !LO:TX 的参数)。"""
        self.says = []
        found.sort(key=lambda x: (x[0], x[1].line))
        heads = {}
        while found:
            r, w, opts = found.pop(0)
            for n in range(min(5, len(found)), 0, -1):  # 一个词的几个音节分成几条写的（ri – te – nu – to）
                word = tidy(' '.join([w.text] + [f[1].text for f in found[:n]]))
                if word.strip('.').lower() in SYLLABLES and ' ' not in w.text and all(f[1].staff == w.staff for f in found[:n]):
                    w.text = word
                    self.unsaid += [(f[1].line, f[1].text, '并进前面的音节，合成一个词') for f in found[:n]]
                    del found[:n]
                    break
            omd = 'omd' in opts
            whole = w.text
            w.text = ' '.join(re.sub(r'(?i)^loco\. (?=\w)', '', METRONOME.sub(' ', whole)).replace('|', '').split())
            why = next((why for p, why in UNSAID if p.match(w.text)), None)
            if not w.text:
                why = '节拍器数值，已经写成 <metronome>'
            elif omd and re.match('(?i)polonaise', w.text):
                why = '曲名'
            elif omd and LOUDNESS.search(w.text):
                why = '印在标题位置的力度文字'
            elif any(x.t == w.t and x.staff == w.staff and x.text.strip('.').lower() == w.text.strip('.').lower() for x in self.says):
                why = '同一处写了两遍，只留一个'
            if why:
                self.unsaid.append((w.line, whole, why))
                continue
            if omd and r in heads:  # 标题分成几行写的，合成一句：“Vivace.”“Brillante. [quarter] = 116”
                heads[r].text += ' ' + w.text
                self.unsaid.append((w.line, whole, '和上一行标题合成一句'))
                continue
            italic = bool({'i', 'Bi', 'iB'} & set(opts))
            title = omd or HEADING.match(w.text) or 'a' in opts and not italic and MOODS.match(w.text)
            w.bold = bool(title) and not italic
            w.place = w.place or ('above' if title else None)
            self.says.append(w)
            if omd:
                heads[r] = w

    def resign(self, n, q, m, new):
        """音 n 上的记号搬到 m：给了音名的只搬那个音的装饰音、指法，没给的搬连线和波浪线的终点。"""
        for x in self.ornaments + self.fingers:
            if q and x.note is n and x.q == q:
                x.note, x.q = m, new
            if not q and x.end is n:
                x.end = m
        for x in self.slurs if not q else []:
            x.a, x.b = m if x.a is n else x.a, m if x.b is n else x.b

    def settle(self):
        """修正都做完以后：丢掉挂在不存在的音上的记号，落在休止上的连线挪到里面最近的音，给同时存在的记号编号。"""
        place = {}
        for i, b in enumerate(self.bars):
            for n in b.notes:
                if n.pitches and not n.rest:
                    place[id(n)] = i, n.staff, n.voice, n.start, not n.grace, n.order  # 在文件里的先后
        when = lambda n: (n.start, not n.grace, n.order if n.grace else 0)
        lane = {id(n): (track, i) for track, ns in self.lanes.items() for i, (_, n, _) in enumerate(ns)}
        rests = {id(n) for ns in self.lanes.values() for _, n, tok in ns if 'r' in tok or not re.search('[a-gA-G]', tok) or 'yy' in tok}

        def sounding(n, step, other):
            if id(n) in place or id(n) not in rests:
                return n
            track, i = lane[id(n)]
            ns = [(l, m) for l, m, _ in self.lanes[track][i::step] if (m.line - other.line) * step < 0 and id(m) in place]
            return next((m for l, m in ns if l == self.lanes[track][i][0]), ns[0][1] if ns else n)
        for n in (n for ns in self.lanes.values() for _, n, _ in ns if id(n) not in place):
            for m in dict.fromkeys(n.marks):
                if m[0] != ';' or n.hidden:
                    self.drop(n.line, {';': '延长号', ':': '琶音'}.get(m[0]) or ARTICULATIONS[m[0]], '写在休止上或被修正去掉的音上')
        keep = []
        for x in self.slurs:
            a, b = sounding(x.a, 1, x.b), sounding(x.b, -1, x.a)
            if id(a) not in place or id(b) not in place:
                self.drop(x.line, '连线', '端点的音不在成品里')
            elif when(a) >= when(b):
                self.drop(x.line, '连线', '竖的弧线，两端同时响' if a.start == b.start and a is not b else '两端是同一个音')
            else:
                if a is not x.a or b is not x.b:
                    self.info.append((x.line, '连线的一端在休止上，挪到里面最近的音'))
                x.a, x.b = a, b
                keep.append(x)
        self.slurs = keep
        number([(x, when(x.a), when(x.b), *sorted((place[id(x.a)], place[id(x.b)]))) for x in self.slurs])
        for name in ('ornaments', 'fingers'):
            keep = []
            for x in getattr(self, name):
                if id(x.note) not in place or all(p[0] != x.q for p in x.note.pitches):
                    self.drop(x.line, '装饰音' if name == 'ornaments' else '指法', f'挂在被修正去掉的 {show(x.q)} 上')
                else:
                    if x.end and id(x.end) not in place:
                        x.end = x.note
                    keep.append(x)
            setattr(self, name, keep)
        number([(x, when(x.note), when(x.end), *sorted((place[id(x.note)], place[id(x.end)]))) for x in self.ornaments if x.end])
        number([(x, x.t, x.end, x.t, x.end) for x in self.wedges])
        used = number([(x, x.t, x.end, x.t, x.end) for x in self.words if x.end])
        number([(x, x.t, x.end, x.t, x.end) for x in self.says if x.end], used)
        self.words += self.says
        self.accidentals()
        for b in self.bars:  # 琶音编号：同一行谱表（或 :: 两行谱表）同一行原文的是一条，同一刻的各条号码不同
            groups = {}
            for n in sorted(b.notes, key=lambda n: (n.staff, n.order)):
                n.arpeggio = None
                if id(n) in place and any(m[0] == ':' for m in n.marks):
                    at = groups.setdefault(n.start, {})
                    n.arpeggio = at.setdefault((n.line, 0 if '::' in n.marks else n.home), len(at) + 1)

    def accidentals(self):
        """来源用大小写写明了辅助音是全音还是半音；和调号推出来的、或这一小节前面出现过的不一样时，写出升降号。"""
        on = {}
        for o in self.ornaments:
            on.setdefault(id(o.note), []).append(o)
            o.accidental = None
        fifths = 0
        for b in self.bars:
            for t, kind, v, _ in b.marks:
                if kind == 'key' and t == b.start:
                    fifths = v
            seen = {}
            for n in sorted((n for n in b.notes if n.pitches), key=lambda n: (n.start, not n.grace, n.order)):
                for q, *_ in n.pitches:
                    seen[n.staff, q[0], q[2]] = q[1]
                for o in on.get(id(n), []):
                    if o.kind in 'S$' or (o.was[0], o.was[2]) != (o.q[0], o.q[2]):  # 修正把音挪了位置，来源的辅助音就不作数了
                        continue
                    up = 1 if o.kind in 'TtMm' else -1
                    i = o.q[2] * 7 + 'CDEFGAB'.index(o.q[0]) + up
                    step, octave = 'CDEFGAB'[i % 7], i // 7
                    alter = midi(o.was) + up * (2 if o.kind.isupper() else 1) - midi((step, 0, octave))  # 修正只改升降号时，辅助音仍是来源那个
                    signature = (step in 'FCGDAEB'[:max(fifths, 0)]) - (step in 'BEADGCF'[:max(-fifths, 0)])
                    if alter != signature or seen.get((n.staff, step, octave), alter) != alter:
                        o.accidental = {0: 'natural', 1: 'sharp', -1: 'flat', 2: 'double-sharp', -2: 'flat-flat'}.get(alter), 'above' if up > 0 else 'below'
                        o.why = alter, signature, seen.get((n.staff, step, octave))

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


def tidy(text):
    """去掉排版用的横线、反斜线，把 cres-cen-do 一类拆开的音节拼回一个词，其余照原文。"""
    parts = re.sub(r'[\\_=\s]+|-+', ' ', re.sub('&colon;?', ':', text)).split()
    out = []
    while parts:
        n = next((n for n in range(min(6, len(parts)), 1, -1) if ''.join(x.strip('.') for x in parts[:n]).lower() in SYLLABLES), 1)
        out.append(''.join(x.strip('.') for x in parts[:n - 1]) + parts[n - 1])
        del parts[:n]
    return re.sub(r' (?=[:.])', '', ' '.join(out)).replace('minnuendo', 'minuendo')  # e 小调圆舞曲来源的笔误


def number(items, used=()):
    """(记号, 起, 止, 文件里的起, 止)：时间上或文件里的先后上重叠的，号码不同。used：已经编了号的，返回值可以接着用。"""
    used = list(used)
    for x, a, b, c, d in sorted(items, key=lambda i: i[1:3]):
        taken = {n for n, a2, b2, c2, d2 in used if a <= b2 and a2 <= b or c <= d2 and c2 <= d}
        x.number = next(n for n in range(1, 99) if n not in taken)
        used.append((x.number, a, b, c, d))
    return used


def keep_marks(old, new):
    """!LO:SIC 的更正有时只写音，没抄上面的连线、奏法、装饰音：补回来。"""
    if not re.search('[a-gA-G]', new):
        return new
    first, _, rest = new.partition(' ')
    if not re.search('[()]', new):
        first = ''.join(re.findall(r'N?&*\([<>]?', old)) + first + ''.join(re.findall(r'&*N?\)', old))
    first += ''.join(m for m in re.findall(r"[\'^`~;:][<>]?", old) if m[0] not in new)
    return first + (' ' + rest if rest else '')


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
    on = {}  # 音 → {音名或 None（整个和弦）: [连线 装饰音 指法 的 XML]}
    def put(n, q, kind, text):
        on.setdefault(id(n), {}).setdefault(q, {'slur': '', 'ornaments': '', 'technical': ''})[kind] += text
    side = lambda p: f' placement="{p}"' if p else ''
    for x in sorted(k.slurs, key=lambda x: x.b.start):  # 同一个音上先写收尾再写起点
        put(x.b, None, 'slur', f'<slur type="stop" number="{x.number}"/>')
    for x in k.slurs:
        put(x.a, None, 'slur', f'<slur type="start" number="{x.number}"{side(x.place)}/>')
    for x in k.ornaments:
        put(x.note, x.q, 'ornaments', f'<{ORNAMENTS[x.kind]}/>' + (f'<accidental-mark{side(x.accidental[1])}>{x.accidental[0]}</accidental-mark>' if x.accidental else ''))
        if x.end:
            put(x.note, x.q, 'ornaments', f'<wavy-line type="start" number="{x.number}"/>')
            put(x.end, x.q if any(p[0] == x.q for p in x.end.pitches) else x.end.pitches[0][0], 'ornaments', f'<wavy-line type="stop" number="{x.number}"/>')
    for x in k.fingers:
        put(x.note, x.q, 'technical', f'<fingering{" substitution=" + chr(34) + "yes" + chr(34) if x.swap else ""}{side(x.place)}>{x.kind}</fingering>')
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
        later += [(tick(x.t), -1, 'wedge', (x, x.kind), x.staff) for x in k.wedges if b.start <= x.t < b.end]
        later += [(tick(x.end), -2, 'wedge', (x, 'stop'), x.staff) for x in k.wedges if b.start < x.end <= b.end]
        later += [(tick(x.t), -1, 'words', x, x.staff) for x in k.words if b.start <= x.t < b.end]
        later += [(tick(x.end), -2, 'dashes', x, x.staff) for x in k.words if x.end and b.start < x.end <= b.end]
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
            elif kind == 'wedge':
                x, what = v
                o.append(direction(f'<wedge type="{what}" number="{x.number}"/>', st).replace('<direction>', f'<direction{side(x.place)}>'))
            elif kind == 'words':  # “sempre pp”拆成文字和力度字母；同一刻的力度列里已经有的字母不重复写
                here = {d for at, what, d, _ in b.marks if what == 'dyn' and at == v.t}
                style = 'font-weight="bold"' if v.bold else 'font-style="italic"'
                kinds = []
                for i, x in enumerate(LETTERS.split(v.text)):
                    if i % 2 and x not in here:
                        kinds.append(f'<dynamics><{x}/></dynamics>')
                    elif not i % 2 and x.strip():
                        kinds.append(f'<words {style}>{escape(x.strip())}</words>')
                if v.end:
                    kinds.append(f'<dashes type="start" number="{v.number}"/>')
                o.append(direction('</direction-type><direction-type>'.join(kinds), st).replace('<direction>', f'<direction{side(v.place)}>'))
            elif kind == 'dashes':
                o.append(direction(f'<dashes type="stop" number="{v.number}"/>', st))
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
                    o += note_xml(n, st, xv, z - a, stem, end, on.get(id(n), {}))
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


def note_xml(n, st, voice, dur, stem, end, signs):
    out = []
    pre = '<grace' + (' slash="yes"' if n.slash else '') + '/>' if n.grace else ''
    length = '' if n.grace else f'<duration>{dur}</duration>'
    fermata = ''.join('<fermata/>' if m == ';' else '<fermata type="inverted"/>' for m in dict.fromkeys(n.marks) if m[0] == ';')
    if n.rest:
        full = n.start is not None and dur == end and n.type == 1
        return [f'<note><rest{" measure=" + chr(34) + "yes" + chr(34) if full else ""}/>{length}<voice>{voice}</voice><type>{TYPES[n.type]}</type>'
                + '<dot/>' * n.dots + time_mod(n) + f'<staff>{st}</staff>' + (f'<notations>{fermata}</notations>' if fermata else '') + '</note>']
    low = min((p[0] for p in n.pitches), key=height)  # Staveflow 看最低音上的符杠
    for i, ((step, alter, octave), tie, vis, own) in enumerate(sorted(n.pitches, key=lambda p: (p[3] != n.dur, *height(p[0])))):  # 第一个音决定后面的位置，时值要是整个和弦的
        length = '' if n.grace else f'<duration>{dur if own == n.dur else round(own * DIV)}</duration>'
        ty, dots = vis or (n.type, n.dots)
        ties = {'[': ['start'], ']': ['stop'], '_': ['stop', 'start']}.get(tie, [])
        nota = ''.join(f'<tied type="{x}"/>' for x in ties)
        mine = signs.get((step, alter, octave), {})
        if i == 0:
            nota += signs[None]['slur'] if None in signs else ''
        for tag in ('ornaments', 'technical'):
            nota += f'<{tag}>{mine[tag]}</{tag}>' if mine.get(tag) else ''
        if i == 0:
            art = ''.join(f'<{ARTICULATIONS[m]}/>' for m in dict.fromkeys(n.marks) if m in ARTICULATIONS)
            nota += (f'<articulations>{art}</articulations>' if art else '') + fermata
        nota += f'<arpeggiate number="{n.arpeggio}"/>' if n.arpeggio else ''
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
    for (kind, msg), num in Counter((kind, msg) for _, kind, msg in k.lost).items():
        where = '、'.join(str(number(ln)) for ln, *x in k.lost if x == [kind, msg])
        print(f'记号没转：{kind}（第 {where} 小节）：{msg}')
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
        for ln, text, why in k.unsaid:
            print(f'提示：第 {number(ln)} 小节（krn 第 {ln} 行）：文字“{text}”没收：{why}')
        for ln, msg in sorted(set(k.info)):
            print(f'提示：第 {number(ln)} 小节（krn 第 {ln} 行）：{msg}')
    full = sum(not b.implicit for b in k.bars)
    print(f'{name}：{full} 小节，{sum(len(n.pitches) for b in k.bars for n in b.notes)} 个音符头，{left} 个问题')
    sys.exit(left > 0)


if __name__ == '__main__':
    main()
