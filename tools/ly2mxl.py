#!/usr/bin/env python3
"""LilyPond 源文件 → Staveflow 能读的 .mxl。用法、修正文件格式和坑见 ly-README.md。

python3 -I tools/ly2mxl.py tools/ly-fixes/beethoven/no-14-op-27-no-2-mvt-1.toml   # 按配置转一首，写到 out
python3 -I tools/ly2mxl.py -o 目录 ftp/BeethovenLv/O27/.../moonlight1-a4.ly       # 试转，文件里每个 \\score 一份

语法全部交给真正的 lilypond 展开（ly-export.ily），这里只把导出的数据排成 MusicXML。
"""
import bisect, collections, contextlib, ctypes, os, re, shutil, signal, subprocess, sys, tempfile, time, tomllib, zipfile
from fractions import Fraction as F
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

ROOT = Path(__file__).resolve().parent.parent
LIB = Path(os.environ.get("SCORE_LIBRARY_WORK", ROOT.parent / "score-library-work"))
MUTOPIA = LIB / "src/mutopia"
LILY = LIB / "lilypond/lilypond-2.26.0"
EXPORT = Path(__file__).resolve().parent / "ly-export.ily"
TPQ = 10080
STEPS = "CDEFGAB"
TYPES = {-3: "maxima", -2: "long", -1: "breve", 0: "whole", 1: "half", 2: "quarter", 3: "eighth", 4: "16th", 5: "32nd", 6: "64th", 7: "128th", 8: "256th"}
DYN = {"ppppp", "pppp", "ppp", "pp", "p", "mp", "mf", "f", "ff", "fff", "ffff", "fffff", "fp", "sf", "sfp", "sfpp", "sfz", "sffz", "rf", "rfz", "fz"}
# 乐谱是外来代码：出现这些 Scheme 名字就停下来让人看（沙箱是第二道）
DANGER = re.compile(r"\((?:system\*?|primitive-\w+|open-\w+|open|call-with-output-file|with-output-to-file|delete-file|rename-file|getenv|setenv|putenv|"
                    r"execlp?|execle|spawn|ly:system|ly:spawn|load|load-from-path|eval-string|dynamic-link|dynamic-func|connect|socket|chdir|mkdir|rmdir|copy-file|symlink|kill)[\s)]"
                    r"|use-modules[^)]*\((?:ice-9 (?:popen|ftw|rdelim)|web|system)")

# 奏法和装饰音的名字 → (<notations> 里的哪一类, MusicXML)。巴洛克的长颤写法没有一一对应的名字，取最接近的：
# 没有竖线的归 inverted-mordent，有竖线的归 mordent，long 是波纹多，approach / departure 是起头、收尾的小钩在哪边
SCRIPTS = {
    "staccato": ("articulations", "<staccato/>"), "staccatissimo": ("articulations", "<staccatissimo/>"), "accent": ("articulations", "<accent/>"),
    "marcato": ("articulations", "<strong-accent/>"), "tenuto": ("articulations", "<tenuto/>"), "portato": ("articulations", "<detached-legato/>"),
    "trill": ("ornaments", "<trill-mark/>"), "turn": ("ornaments", "<turn/>"), "reverseturn": ("ornaments", "<inverted-turn/>"),
    "prall": ("ornaments", "<inverted-mordent/>"), "mordent": ("ornaments", "<mordent/>"),
    "prallprall": ("ornaments", '<inverted-mordent long="yes"/>'), "lineprall": ("ornaments", '<inverted-mordent long="yes"/>'),
    "upprall": ("ornaments", '<inverted-mordent long="yes" approach="below"/>'), "downprall": ("ornaments", '<inverted-mordent long="yes" approach="above"/>'),
    "prallup": ("ornaments", '<inverted-mordent long="yes" departure="above"/>'), "pralldown": ("ornaments", '<inverted-mordent long="yes" departure="below"/>'),
    "prallmordent": ("ornaments", '<mordent long="yes"/>'),
    "upmordent": ("ornaments", '<mordent long="yes" approach="below"/>'), "downmordent": ("ornaments", '<mordent long="yes" approach="above"/>'),
    "fermata": ("fermata", "<fermata/>"),
}
# 写成 \musicglyph 的字形名，和个别来源自己定义的奏法（rach-prelude23 的 tenutoalt 就是换了位置的 tenuto）
SCRIPT_ALIAS = {"ufermata": "fermata", "dfermata": "fermata", "sforzato": "accent", "tenutoalt": "tenuto"}


# 力度文字：只收说强弱的，一句话里同时说速度的整句收
LOUD = re.compile(r"cresc|\bcres\b|decresc|descresc|\bdim(\b|in)|\bdi - mi - nu|\bsmorz|morendo|calando|perdendo|mancando|diluendo|estinto|(sotto|mezza) voce"
                  r"|rinf|rinforz|reinforz|(pi[uùú]|meno|sempre|poco|mezzo) (piano|forte|pianissimo|fortissimo)\b|con (tutta )?forza", re.I)
# 拆开写的一句话里单独的词："cresc." 后面另写的 "poco a poco"，"f" 前面的 "più"。旁边有力度文字或力度记号才收
LOUD_PART = re.compile(r"(pi[uùú]|poco|a|a poco|molto|assai|sempre|cen|scen|do)", re.I)
# 其余文字：速度标题和段落名按粗体写在谱表上方（来源印斜体的照斜体），渐变速度、表情、技法按斜体
HEADING = re.compile(r"\W*((un |assai |pas |plus |meno |pi[uùú] |molto |poco |poi a poi |sempre )*"
                     r"(largo|larghetto|lento|lent|grave|adagio|andant[ei]\w*|moderato|allegr\w+|vivace|vivo|vif|presto|prestissimo|maestoso|mosso|lentement|rapide|vite|spiritoso)\b"
                     r"|(a|au|in)? ?tempo\b|trio\b|coda\b|menuett?o?\b|finale\b|rondo\b|var\. ?|th?ema\b|intro\b|scherzino\b|valse\b|l.istesso tempo|(mit|nicht) |not fast|very slow|slow march|poco tranquillo)", re.I)
GRADUAL = re.compile(r"\W*((un|poco|a|molto|più|en|un peu|très|plus|e|dim\.?|dolce|calando) )*(rit\b|riten|ritar|rall|accel|string|slarg|allarg|c[ée]dez|serrez|retenu|retenant|animant)", re.I)
# 开头的速度写在 \header 的 meter、piece 里的；piece 也常是曲名，只认整条都是速度的
OPENING = re.compile(r"(rondo - )?(largo|lento|adagio|andant\w+|moderato|allegr\w+|vivace|presto|tempo di \w+|not fast|intro)( (sostenuto|cantabile|agitato|grazioso|ma non troppo))*\.?", re.I)
PLAIN = re.compile(r"(ben |sempre |molto )?(marc|dolce|legato|cantab|espr|stacc|leggi)", re.I)  # 表情：来源用粗体也不算标题
SLOWING = ("ritardando", "rallentando", "accelerando")  # 拆成音节写在几个小节里的
LETTERS = re.compile(r"(?:p{1,5}|f{1,5}|mp|mf|[sr]?f{1,4}z?|sfp{1,2}|fp|fsf|ffsf)")


class Fail(Exception):
    pass


# ---------------------------------------------------------------- 内存和时间的上限

LIMIT_GB = float(os.environ.get("LY2MXL_GB", 2))
LIMIT_S = float(os.environ.get("LY2MXL_SECONDS", 180))


def footprint(pid, lib):
    """pid 和它所有子进程占的内存（字节，被压缩和换出的也算；ps 的 RSS 不算这些）。"""
    buf = (ctypes.c_uint64 * 64)()
    size = buf[9] if lib.proc_pid_rusage(pid, 0, buf) == 0 else 0
    kids = (ctypes.c_int * 256)()
    n = lib.proc_listchildpids(pid, kids, ctypes.sizeof(kids))
    kids = [k for k in kids[:max(0, n)] if k and k != os.getpid()]
    below = [footprint(k, lib) for k in kids]
    return size + sum(b[0] for b in below), kids + [k for b in below for k in b[1]]


@contextlib.contextmanager
def guarded(tmp):
    """转一首的时候旁边有个小进程看着，超过上限就把转换和 lilypond 一起结束掉（macOS 上 RLIMIT_AS 不起作用）。"""
    lib = ctypes.CDLL("/usr/lib/libproc.dylib")
    sys.stdout.flush()
    sys.stderr.flush()
    me = os.getpid()
    dog = os.fork()
    if dog:
        try:
            yield
        finally:
            os.kill(dog, signal.SIGKILL)
            os.waitpid(dog, 0)
        return
    try:
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, signal.SIG_IGN)
        kids, end, why = [], time.monotonic() + LIMIT_S, ""
        while os.getppid() == me and not why:
            size, kids = footprint(me, lib)
            if size > LIMIT_GB * 2**30:
                why = f"内存超过 {LIMIT_GB:g} GB"
            elif time.monotonic() > end:
                why = f"超过 {LIMIT_S:g} 秒"
            else:
                time.sleep(0.1)
        if why:
            os.write(2, f"ly2mxl：{why}，强行结束（退出码 137）\n".encode())
            with contextlib.suppress(OSError):
                os.kill(me, signal.SIGKILL)
        for k in kids:  # 转换进程自己被别人结束时也走到这里
            with contextlib.suppress(OSError):
                os.kill(k, signal.SIGKILL)
        shutil.rmtree(tmp, ignore_errors=True)
    finally:
        os._exit(0)


# ---------------------------------------------------------------- 运行 lilypond

def gather(src, base, dst):
    """把源文件所在目录和它 \\include 的文件按原来的相对位置抄到 dst，返回抄过去的主文件。"""
    todo, seen = [src], set()
    todo += [p for p in src.parent.iterdir() if p.suffix in (".ly", ".ily", ".lyi", ".ly~include") and p != src]
    while todo:
        p = todo.pop()
        if p in seen or not p.is_file() or not p.resolve().is_relative_to(base):
            continue
        seen.add(p)
        out = dst / p.resolve().relative_to(base)
        out.parent.mkdir(parents=True, exist_ok=True)
        data = p.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("latin-1")
        out.write_text(text.replace("\r\n", "\n").replace("\r", "\n"), "utf-8")
        for name in re.findall(r'\\include\s+"([^"]+)"', text):
            todo.append(p.parent / name)
    return dst / src.resolve().relative_to(base)


def related(main):
    """主文件和它直接、间接 \\include 的文件。"""
    todo, seen = [main], []
    while todo:
        p = todo.pop()
        if p in seen or not p.is_file():
            continue
        seen.append(p)
        todo += [(p.parent / n).resolve() for n in re.findall(r'^[^%\n]*\\include\s+"([^"]+)"', p.read_text("utf-8"), re.M)]
    return seen


def export(src, tmp, edits=(), version=None, timeout=120):
    """转换语法、改源文件、在沙箱里运行 lilypond。返回 ([tsv 路径], 日志)。"""
    src, tmp = Path(src).resolve(), Path(tmp).resolve()
    base = MUTOPIA.resolve() / "ftp" if src.is_relative_to(MUTOPIA.resolve()) else src.parent
    (tmp / "src").mkdir(parents=True)
    (tmp / "home").mkdir()
    main = gather(src, base, tmp / "src")
    files = related(main)
    log = []
    for p in files:
        t = p.read_text("utf-8")
        if m := DANGER.search(t):
            raise Fail(f"{p.name} 里有可疑的 Scheme：{m[0]!r}，看过再说")
        own = re.search(r'^[^%\n]*\\version\s*"([\d.]+)"', t, re.M)
        v = own[1] if own else version or next((m[1] for q in files if (m := re.search(r'\\version\s*"([\d.]+)"', q.read_text("utf-8")))), None)
        if not v:
            raise Fail(f"{p.name} 没有 \\version，用 version 指定")
        if (u := re.sub(r"\(ly:make-moment\s+(\d+)\s+(\d+)\s+0\s+0\s*\)", r"(ly:make-moment \1 \2)", t)) != t:
            p.write_text(u, "utf-8")  # 倚音部分写成 0/0，新版会除零
        r = subprocess.run([LILY / "bin/convert-ly", "-e", "-f", v, p], capture_output=True, text=True, cwd=tmp, timeout=60)
        log += [f"convert-ly {p.name}: {l}" for l in r.stderr.splitlines() if "error" in l.lower()]
    # convert-ly 会漏的写法
    for p in files:
        t = p.read_text("utf-8")
        t = re.sub(r"\\(sustain|sostenuto)Down\b", r"\\\1On", t)
        t = re.sub(r"\\(sustain|sostenuto)Up\b", r"\\\1Off", t)
        p.write_text(t, "utf-8")
    for e in edits:
        hit = [p for p in files if e["old"] in p.read_text("utf-8")]
        if len(hit) != 1 or hit[0].read_text("utf-8").count(e["old"]) != 1:
            raise Fail(f"修正的原文没有正好出现一次（要改多处或用正则时改用 tools/ly-fixes/patch.py）：{e['old']!r}（出现 {sum(p.read_text('utf-8').count(e['old']) for p in files)} 次）")
        hit[0].write_text(hit[0].read_text("utf-8").replace(e["old"], e["new"]), "utf-8")
    (tmp / "out").mkdir()
    q = lambda p: '"' + str(p).replace('"', '\\"') + '"'
    profile = f"""(version 1)(allow default)(deny network*)
(deny process-exec*)(allow process-exec* (subpath {q(LILY.resolve())}))
(deny file-write*)(allow file-write* (subpath {q(tmp)}) (literal "/dev/null"))
(deny file-read-data (subpath "/Users"))(allow file-read-data (subpath {q(tmp)}) (subpath {q(LILY.resolve())}) (literal {q(EXPORT)}))"""
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp / "home"), "XDG_CACHE_HOME": str(tmp / "home"), "TMPDIR": str(tmp),
           "LYX_PREFIX": str(tmp / "out/s"), "LC_ALL": "en_US.UTF-8"}
    try:
        r = subprocess.run(["sandbox-exec", "-p", profile, str((LILY / "bin/lilypond").resolve()), f"-dinclude-settings={EXPORT}", "-dno-point-and-click",
                            "-o", str(tmp / "out/x"), main.name], cwd=main.parent, env=env, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Fail("lilypond 超时")
    out = r.stderr.decode("utf-8", "replace") + r.stdout.decode("utf-8", "replace")
    (tmp / "lilypond.log").write_text(out, "utf-8")
    log += [re.sub(r"^/\S*/", "", l) for l in out.splitlines() if re.search(r"error|unterminated|barcheck|bar check|Unbound", l, re.I)
            and not re.search(r"fatal error: failed files|typing error|Extents|programming error: Going back", l)]
    tsv = sorted((tmp / "out").glob("s-*.tsv"), key=lambda p: int(p.stem[2:]))
    if not tsv:
        raise Fail("lilypond 没有导出任何乐谱：" + " / ".join(log[-3:] or out.splitlines()[-3:]))
    return tsv, log


# ---------------------------------------------------------------- 读导出的数据

# 记号的记录里哪几列是时刻（后一列是倚音部分）
MARK_TIMES = {"finger": (0,), "suggest": (0,), "trillpitch": (0,), "script": (0,), "textmark": (0,), "headtext": (0,), "arpeggio": (0,),
              "slur": (1, 5, 8), "trillspan": (0, 4, 7), "hairpin": (0, 4, 7), "textspan": (0, 4, 7), "word": (0,)}
Note = collections.namedtuple("Note", "id t g dur log dots scale oct step alter staff voice ott hidden pos")


class Score:
    def __init__(self, path):
        self.rec = collections.defaultdict(list)
        for l in Path(path).read_text("utf-8").splitlines():
            k, *v = l.split("\t")
            self.rec[k].append(v)
        if not self.rec["end"]:
            raise Fail("lilypond 中途出错，没有导出完")
        self.warn = []
        self.ctx = {int(a): (b, c) for a, b, c in self.rec["context"]}
        self.header = {k: v for k, v in self.rec["header"]}
        self.has_layout, self.has_midi = (x == "1" for x in self.rec["score"][0])
        self.notes = [Note(int(n), F(t), F(g), F(d), int(lg), int(dots), F(sc), int(o) + 4, int(st), int(2 * F(al)),
                           int(s), int(v), int(F(ott)), h == "1", pos)
                      for n, t, g, d, lg, dots, sc, o, st, al, s, v, ott, h, pos in self.rec["note"]]
        self.end = max([F(self.rec["end"][0][0])] + [n.t + n.dur for n in self.notes if n.g == 0])

    def cadenza(self, limit, scale):
        """一长串倚音（华彩）写成占真实时间的音：Staveflow 只会把倚音往前挤，超过 12 个就叠在一起。后面的内容整体后移。"""
        runs = collections.defaultdict(list)
        for n in self.notes:
            if n.g:
                runs[(n.t, n.voice)].append(n)
        long = {}
        for (t, _), r in runs.items():
            if len({n.g for n in r}) > limit:
                long[t] = min([n.g for n in r] + [long.get(t, F(0))])
        for t in sorted(long, reverse=True):
            g0, size = long[t], -long[t] * scale
            new = []
            for n in self.notes:
                if n.t == t and n.g:
                    n = n._replace(t=t + (n.g - g0) * scale, g=F(0), dur=n.dur * scale)
                elif n.t >= t:
                    n = n._replace(t=n.t + size)
                elif n.g == 0 and n.t + n.dur > t:
                    n = n._replace(dur=n.dur + size)
                new.append(n)
            self.notes = new
            for k in ("step", "bar", "key", "clef", "repeat", "volta", "pedal", "dynamic", "text", "jump", "rest", "mmrest", "end"):
                for r in self.rec[k]:
                    for i in (0, 1) if k == "volta" else (0,):
                        if r[i] and F(r[i]) >= t:
                            r[i] = str(F(r[i]) + size)
            for k, pairs in MARK_TIMES.items():
                for r in self.rec[k]:
                    for i in pairs:
                        if r[i] and F(r[i]) >= t:
                            inside = F(r[i]) == t and F(r[i + 1])
                            r[i] = str(t + (F(r[i + 1]) - g0) * scale if inside else F(r[i]) + size)
                            if inside:
                                r[i + 1] = "0"
            self.end += size
            self.warn.append(f"一串 {len({n.id for n in new if t <= n.t < t + size})} 个倚音写成占 {float(size * 4):g} 拍的音，后面顺延")

    def staves(self, want=None):
        """谱表上下文 → 1 / 2。同名的算同一行。"""
        used = []
        for n in self.notes:
            if n.staff not in used:
                used.append(n.staff)
        if -1 in used:
            raise Fail("有音不在普通谱表里")
        name = lambda c: self.ctx[c][1] or f"#{c}"
        names = []
        for c in sorted(used):
            if name(c) not in names:
                names.append(name(c))
        if want:
            if missing := [n for n in names if n not in want]:
                raise Fail(f"staves 没有列出谱表 {missing}，全部谱表：{names}")
            return {c: want[name(c)] for c in used}
        if len(names) > 2:  # 中途加出来的谱表按名字归
            side = {n: 1 if re.match(r"up|rh|right|treble|haut|sup|top", n, re.I) else 2 if re.match(r"down|dn|lo|lh|left|bass|bas|bot|inf", n, re.I) else 0 for n in names}
            if sorted(set(side.values())) == [1, 2]:
                self.warn.append(f"{len(names)} 行谱表按名字并成两行：{side}")
                return {c: side[name(c)] for c in used}
        if len(names) != 2:
            raise Fail(f"有音的谱表是 {len(names)} 行：{names}")
        m = {c: names.index(name(c)) + 1 for c in used}
        mean = [0, 0]
        for k in (1, 2):
            x = [n.oct * 7 + n.step for n in self.notes if m[n.staff] == k]
            mean[k - 1] = sum(x) / len(x)
        if mean[0] < mean[1]:
            self.warn.append("第一行谱表的平均音高比第二行低，看看上下有没有弄反")
        return m


def measures(sc):
    """小节的起点、编号和拍号。按 lilypond 的小节位置算，另外在小节中途的反复记号处切开。"""
    steps = [(F(t), int(b), F(p), F(l), tm == "1", ts, F(w) * 4 if w else None) for t, b, p, l, tm, ts, w in sc.rec["step"]]
    starts, prev = {F(0): None}, None
    for s in steps:
        t, bar, pos, length, timing, ts, _ = s
        if prev:
            t0, bar0, pos0, len0, *_ = prev
            if timing and (bar != bar0 or pos0 < 0 <= pos):
                a = t - pos if pos >= 0 and t - pos > t0 else t
                x, k = a, bar - bar0
                while k > 1 and x - len0 > t0:  # 中间有整小节没有任何事件
                    x, k = x - len0, k - 1
                    starts[x] = bar0 + k - (pos0 < 0)
                starts[a] = bar
        prev = s
    num = {}
    first = steps[0]
    starts[F(0)] = 0 if first[2] < 0 else first[1]
    cuts, rep = set(), collections.defaultdict(dict)
    for t, g in ((F(t), g) for t, g in sc.rec["bar"]):
        if ":" in g:
            base = g.split("-")[0]  # ".|:-|"：连字符后面是换行时的画法
            left, right = base.startswith(":"), base.endswith(":")
            if left:
                rep[t]["end"] = rep[t].get("end", 2)
            if right:
                rep[t]["start"] = True
            cuts.add(t)
    for r in sc.rec["repeat"]:
        t = F(r[0])
        if r[1] == "start":
            rep[t]["start"] = True
        else:
            rep[t]["end"] = max(rep[t].get("end", 2), int(r[2] or 0))
        cuts.add(t)
    for v in sc.rec["volta"]:
        cuts.add(F(v[0]))
    if any(not s[4] for s in steps):  # 自由节拍里按小节线切
        off = [(s[0], n[0]) for s, n in zip(steps, steps[1:] + [(sc.end,)]) if not s[4]]
        cuts |= {F(t) for t, g in sc.rec["bar"] if g and any(a < F(t) <= b for a, b in off)}
    for t in sorted(cuts):
        if 0 < t < sc.end and t not in starts:
            starts[t] = "cut"
    ts = sorted(t for t in starts if t < sc.end)
    while len(ts) > 1 and starts[ts[-1]] == "cut" and all(n.t < ts[-1] and n.t + n.dur <= ts[-1] for n in sc.notes) and all(F(r[0]) < ts[-1] for r in sc.rec["rest"]):
        sc.end = ts.pop()  # 最后的反复线后面只剩空白
    names, last, suffix = [], 0, 0
    for t in ts:
        if starts[t] == "cut":
            suffix += 1
            names.append(f"{last}{chr(97 + suffix)}")
        else:
            last, suffix = starts[t], 0
            names.append(str(last))
    keys = [s[0] for s in steps]
    sigs = [steps[max(0, bisect.bisect_right(keys, t) - 1)][5] for t in ts]
    # 拍号变化发生在小节开头那一步，bisect_right 已经包含它
    for i, x in enumerate(sigs):
        if not re.fullmatch(r"\d+/\d+", x):
            m = re.findall(r"\d+", x)
            if len(m) >= 2:
                sigs[i] = f"{sum(map(int, m[:-1]))}/{m[-1]}"
            else:
                raise Fail(f"看不懂的拍号 {x}")
    tempos, cur = [], None
    for s in steps:
        if s[6] is not None and s[6] != cur:
            cur = s[6]
            tempos.append((s[0], cur))
    return ts, names, sigs, rep, tempos


def phrase(markup):
    """导出的 \\命令{…} → [("w", 文字) 或 ("d", 力度字母)]，按先后。去掉排版指令和图形。"""
    out, stack = [], []
    for m in re.finditer(r"\\([\w-]+)\{|(\})|([^\\{}]+)", markup):
        if m[1]:
            stack.append(m[1])
            continue
        if m[2]:
            stack and stack.pop()
            continue
        if {"hspace", "vspace", "musicglyph", "postscript", "path", "filled-box", "note-by-number", "note"} & set(stack):
            continue
        x = m[3]
        if stack and re.match(r"-?[\d.]", x) and stack[-1] in ("fontsize", "abs-fontsize", "magnify", "halign", "raise", "lower", "pad-markup", "general-align", "with-color", "scale", "rotate"):
            x = re.sub(r"^ *-?[\d.]+" if stack[-1] in ("raise", "lower") else r"^[-\d.| ]+", "", x)
        last = next((k for k in reversed(stack) if k in ("dynamic", "normal-text", "concat")), "")
        for w in re.split(r"[\s|]+", x):
            if w:
                out.append(("d" if last == "dynamic" or re.fullmatch(r"[mprs]?[pf]{1,4}z?", w) and LETTERS.fullmatch(w) else "w", w))
    join = []
    for k, w in out:  # 连着的词合成一段
        if join and join[-1][0] == k == "w":
            join[-1] = (k, join[-1][1] + ("" if w == "." else " ") + w)
        else:
            join.append((k, w))
    return [("d", "rf")] if join == [("w", "r"), ("d", "f")] else join


def plain_words(markup):
    """说速度、表情的文字：去掉节拍器数字。→ (文字, 拆成音节写的去掉横线连起来，不是音节时是空的)"""
    x = " ".join(w for _, w in phrase(markup))
    x = re.sub(r"\s*\(\s*=\s*[\d–-]+\s*\)$|\s*=\s*[\d–-]+$|^\(?\s*M\. ?M\..*", "", x).strip()
    bare = re.sub(r"\s*-[\s-]*", "", x)
    return x, bare.lower() if "--" in x and any(bare.lower() in w for w in SLOWING) else ""


def look(markup, font):
    """来源里的字体 → (粗, 斜)。font：整个记号的 font-series,font-shape；文字里面写的优先，按第一段文字算。"""
    series, shape = (font.split(",") + [""])[:2]
    bold, slant, stack = series == "bold", shape == "italic", []
    for m in re.finditer(r"\\([\w-]+)\{|(\})|([^\\{}]+)", markup):
        if m[1]:
            stack.append(m[1])
        elif m[2]:
            stack and stack.pop()
        elif re.search(r"[^\W\d]", m[3]) and "musicglyph" not in stack:
            for k in stack:
                bold = {"bold": True, "normal-weight": False, "medium": False, "normal-text": False}.get(k, bold)
                slant = {"italic": True, "upright": False, "normal-text": False}.get(k, slant)
            break
    return bold, slant


class Marks:
    """连线、指法、装饰音、奏法、琶音、渐强渐弱 → 挂到看得见的音上。

    note[音] 是 <notations> 里的各类内容，rest[(时刻, 谱表)] 是休止符上的延长号，wedge 是 (起, 止, 谱表, 类型, 号)。
    连线、波浪线、渐强渐弱的 number 先写成 @类:序号@，整份写完后由 number_spans 按时间和文件里的先后分配。"""

    def __init__(self, sc, by, dur, staff_of, sid, lost, pos):
        """by：写出来的音；lost：没写出来的音 → 顶替它的音或 None；sid：谱表上下文 → 1 / 2。"""
        self.sc, self.by, self.dur, self.staff_of, self.sid, self.lost, self.pos = sc, by, dur, staff_of, sid, lost, pos
        self.note, self.rest, self.wedge, self.spans = collections.defaultdict(lambda: collections.defaultdict(list)), {}, [], 0
        self.count, self.dropped, self.moved = collections.defaultdict(collections.Counter), collections.defaultdict(list), []
        self.voice, self.staff = collections.defaultdict(list), collections.defaultdict(list)
        self.pitch = lambda i: by[i].oct * 7 + by[i].step
        for n in sorted(by.values(), key=lambda n: (n.oct * 7 + n.step, n.id)):
            self.voice[(n.voice, n.t, n.g)].append(n.id)
            self.staff[(staff_of[n.id], n.t, n.g)].append(n.id)
        self.rests = {(F(r[0]), int(r[7])) for r in sc.rec["rest"] if not F(r[1])} | {(F(r[0]), int(r[2])) for r in sc.rec["mmrest"]}
        self.ornament = {}  # (时刻, 倚音, 声部或谱表) → (音, 装饰音)，旁边的升降号挂给它
        self.trills()
        self.scripts()
        self.fingers()
        self.slurs()
        self.arpeggios()
        self.hairpins()
        self.words, self.then = [], {}  # then：虚线终点上的力度字母
        self.letters = []  # 只有力度字母的 \markup：(时刻, 力度)
        self.says = []  # 其余文字：(时刻, 谱表, 文字, 样式, 方向, 终点或 None, 号)
        self.sayings()

    def drop(self, kind, t, why, origin=""):
        self.count[kind][why] += 1
        self.dropped[why].append(f"{kind}（{self.pos(t)}" + (f"，源文件 {origin}）" if origin else "）"))

    def put(self, i, group, xml, kind):
        """同一个音上一模一样的记号只写一次。"""
        if xml in self.note[i][group] and group != "technical":
            self.count[kind]["重复"] += 1
        else:
            self.note[i][group].append(xml)
            self.count[kind]["写出"] += 1

    def find(self, kind, t, g, staff, voice, side=0, heads=(), held=False):
        """一个记号属于哪些音：先看同一声部，再看同一行谱表同一时刻。held：找不到时找正响着的音。"""
        if self.sc.ctx.get(voice, ("",))[0] == "CueVoice":
            return []
        near = [j for i in heads for j in [i if i in self.by else self.lost.get(i)] if j] or self.voice.get((voice, t, g), [])
        if near:
            return near
        st = self.sid.get(staff)
        here = [i for s in ([st] if st else [1, 2]) for i in self.staff.get((s, t, g), [])][: None if st else 1 << 30]
        gone = [n for n in self.sc.gone if n.voice == voice and (n.t, n.g) == (t, g)]
        if same := [i for i in here for n in gone if (self.by[i].oct, self.by[i].step) == (n.oct, n.step)]:
            here = same
        elif not here and held:
            here = [n.id for n in self.by.values() if not n.g and (not st or self.staff_of[n.id] == st) and n.t < t < n.t + self.dur[n.id]]
        if here:
            lead = (min if side < 0 else max)(here, key=self.pitch)
            here = [i for i in here if self.by[i].voice == self.by[lead].voice]
            self.moved.append(f"{kind}（{self.pos(t)}）")
        return here

    def first(self, ids):
        """和弦里写在最前面的那个 <note>。"""
        return min(ids, key=lambda i: (-self.dur[i], self.pitch(i), i))

    def fingers(self):
        loose = collections.defaultdict(list)
        rows = [r + [0] for r in self.sc.rec["finger"]]  # textmark 最后一列是字体
        finger = lambda s: "\\finger{" in s or re.fullmatch(r"(\\line\{)?[1-5] ?[-–] ?[1-5]\}?", s)
        rows += [r[:10] + [r[9], -1] for r in self.sc.rec["textmark"] if finger(r[9])]  # \markup \finger "4-3"，^"4 - 3"
        rows += [[t, g, s, v, head, way, way, "0", "", x, x, 0] for t, g, s, v, head, way, x in self.sc.rec["headtext"] if finger(x)]
        line = lambda r: tuple(map(int, r[8].split(":"))) if r[8] else (0, 0)
        for r in sorted(rows, key=line):
            t, g, staff, voice, head, side, own, hidden, origin, text, markup, low = r
            t, g, head, own = F(t), F(g), int(head), int(own)
            if hidden == "1":
                self.drop("指法", t, "来源里不显示")
                continue
            rows_of = self.digits(markup or text)
            if not rows_of:
                self.drop("指法", t, f"看不懂的指法 {text!r}", origin)
                continue
            own = own or (-1 if not head and side == "-1" and not low else 0)
            if head:
                i = head if head in self.by else self.lost.get(head)
                if i:
                    for digits, swap in rows_of:
                        self.finger(i, digits, own, swap)
                else:
                    self.drop("指法", t, "所属的音没有写出来", origin)
            else:
                for digits, swap in rows_of if (own or low) < 0 else rows_of[::-1]:
                    loose[(t, g, int(staff), int(voice))].append((own, digits, origin, own or low, swap))
        for (t, g, staff, voice), fs in loose.items():
            turn = self.ornament.get((str(t), str(g), str(voice)))  # 写在音与音之间的回音，指法跟着它
            ids = self.find("指法", t, g, staff, voice, fs[0][3]) or ([turn[0]] if turn else [])
            if not ids:
                for _, _, origin, *_ in fs:
                    self.drop("指法", t, "那里没有音", origin)
                continue
            # 写在和弦外面的几个数字由近到远叠起来：上方的从最高音往下分，下方的从最低音往上分
            ids = sorted(ids, key=self.pitch)
            for group, notes in ([f for f in fs if f[3] >= 0][::-1], ids[::-1]), ([f for f in fs if f[3] < 0][::-1], ids):
                out = [(notes[min(k, len(notes) - 1)], f) for k, f in enumerate(group)]
                for i, (own, digits, _, _, swap) in out[::-1]:
                    self.finger(i, digits, own, swap)

    @staticmethod
    def digits(s):
        """→ [(数字, 是不是换指)]，从上到下一行一项，看不懂时是 []。
        5-4、5~4、两个数字之间留空隙的是换指；4323 是装饰音里依次用的手指；\\column 里的各行是和弦里从高到低几个音的。"""
        if (k := s.find("\\finger{")) >= 0:  # 只看 \finger{…} 里面
            depth = 0
            for m in re.finditer(r"[{}]", s[k:]):
                depth += 1 if m[0] == "{" else -1
                if not depth:
                    s = s[k + 8:k + m.start()]
                    break
        out = []
        for x in s.split("|") if "column{" in s else [s]:
            x = re.sub(r"\\hspace\{[^{}]*\}|\\char\{\d+\}|[‿⁀~–—_]", "-", x)
            x = re.sub(r"\\(?:raise|lower|rotate|fontsize|scale|halign|vspace)\{-?[\d.]+", " ", x)
            x = re.sub(r"\\[a-z-]+\{|[{}|]", " ", x).strip(" -")
            if not re.fullmatch(r"[1-5]+([\s-]+[1-5]+)*", x):
                return []
            out.append(([int(c) for c in x if c.isdigit()], bool(re.search(r"\d[\s-]+\d", x))))
        return out

    def finger(self, i, digits, own, swap):
        place = f' placement="{"above" if own > 0 else "below"}"' if own else ""
        for k, d in enumerate(digits):
            self.put(i, "technical", f"<fingering{place}{' substitution=' + chr(34) + 'yes' + chr(34) if k and swap else ''}>{d}</fingering>", "换指" if k and swap else "指法")

    def scripts(self):
        signs = collections.defaultdict(list)  # 写成文字的装饰音和它上下的升降号
        rows = []
        for r in self.sc.rec["textmark"]:
            s = re.sub(r"\\finger\{[^{}]*\}", "", r[9])
            x = re.findall(r"scripts\.[a-z]+|accidentals\.(?:sharp|flat|natural)\b|\\(?:sharp|flat|natural)\b", s)
            if not x or re.sub(r"\\musicglyph\{[a-z.]+\}|\\[a-z-]+\{|[{}|\s.\d-]", "", s):
                continue  # 没有这类字形，或者还有别的文字
            seen = False
            for k in (re.split(r"[.\\]", y)[-1] for y in x):
                if k in ("sharp", "flat", "natural"):
                    # 和装饰音写在同一个 \markup 里时，先写的在上面；单写的看它自己在音的哪一边
                    signs[(r[0], r[1], r[3])].append((k, r, (-1 if seen else 1) if len(x) > 1 else int(float(r[5]))))
                else:
                    seen = True
                    rows.append(r[:9] + [k])
        for r in self.sc.rec["script"] + rows:
            t, g, staff, voice, head, side, own, hidden, origin, kind = r
            if kind in ("segno", "coda", "varcoda"):
                continue
            t, g, side = F(t), F(g), -1 if kind == "dfermata" else 1 if kind == "ufermata" else int(float(side))
            kind = SCRIPT_ALIAS.get(kind, kind)
            if hidden == "1":
                self.drop(kind, t, "来源里不显示")
                continue
            if kind not in SCRIPTS:
                self.drop(kind, t, "没有对应的写法", origin)
                continue
            group, xml = SCRIPTS[kind]
            if kind == "fermata" and side < 0:
                xml = '<fermata type="inverted"/>'
            ids = self.find(kind, t, g, int(staff), int(voice), side, [int(head)] if head != "0" else (), held=kind == "turn") if (
                kind != "fermata" or (t, int(voice)) not in self.rests) else []
            if not ids and kind == "fermata":
                st = self.sid.get(int(staff))
                if at := [(t0, s) for s in ([st] if st else [1, 2]) if (t0 := self.rest_at(t, s)) is not None]:
                    self.rest[at[0]] = xml
                    self.count[kind]["写出"] += 1
                    continue
                ids = self.find(kind, t, g, int(staff), int(voice), side, held=True)
            if not ids:
                self.drop(kind, t, "那里没有音", origin)
                continue
            i = self.first(ids)
            if kind == "turn" and (self.by[i].t, self.by[i].g) != (t, g):
                xml = "<delayed-turn/>"
            self.put(i, group, xml, kind)
            if group == "ornaments":
                self.ornament[(r[0], r[1], r[3])] = (i, xml)
                self.ornament.setdefault((r[0], r[1], self.sid.get(int(staff))), (i, xml))
        for (t, g, voice), ss in signs.items():
            for k, r, side in ss:
                to = self.ornament.get((t, g, voice)) or self.ornament.get((t, g, self.sid.get(int(r[2]))))
                if not to:
                    self.drop("升降号", F(t), "旁边没有装饰音", r[8])
                    continue
                place = f' placement="{"above" if side > 0 else "below"}"' if side else ""
                at = self.note[to[0]]["ornaments"]
                at.insert(at.index(to[1]) + 1, f"<accidental-mark{place}>{k}</accidental-mark>")
                self.count["装饰音的升降号"]["写出"] += 1
        for r in self.sc.rec["suggest"]:
            self.drop("音符上方的升降号", F(r[0]), "没有对应的写法", r[8])

    def rest_at(self, t, staff):
        """这行谱表上从 t 开始的休止符；没有时，画在休止符中间的延长号（休止符拆成两半写）算它的。→ 休止符的时刻"""
        at = [F(r[0]) for r in self.sc.rec["rest"] if not F(r[1]) and self.sid.get(int(r[6])) == staff
              and F(r[0]) <= t < F(r[0]) + F(1, 2 ** int(r[3])) * (2 - F(1, 2 ** int(r[4])))]
        at += [F(r[0]) for r in self.sc.rec["mmrest"] if F(r[0]) == t and self.sid.get(int(r[1])) == staff]
        return max(at, default=None)

    def ends(self, kind, r, k):
        """跨度记号一端的音。r[k:k+3] 是时刻、倚音、音头。"""
        t, g, heads = r[k:k + 3]
        heads = [int(i) for i in heads.split(",") if i]
        if t == "":
            return None
        return self.find(kind, F(t), F(g), *self.at, heads) or None

    def slurs(self):
        seen = {}
        rows = sorted(self.sc.rec["slur"], key=lambda r: (F(r[1]), F(r[2]), r[0] != "Slur"))
        for r in rows:
            kind, t, g, staff, voice, lt, lg, lh, rt, rg, rh, side, hidden, origin = r
            t, side = F(t), float(side)
            if hidden == "1":
                self.drop("连线", t, "来源里不显示")
                continue
            self.at = (int(staff), int(voice), side)
            a, b = self.ends("连线", r, 5), self.ends("连线", r, 8)
            if not a or not b:
                near = [n for n in self.by.values() if n.voice == int(voice) and rt != "" and lt != "" and (F(lt), F(lg)) <= (n.t, n.g) <= (F(rt), F(rg))]
                if near and lt != "" and rt != "":  # 一端写在休止符或空白上：连到这个声部在弧线下面的第一个、最后一个音
                    when = lambda n: (n.t, n.g)
                    a = a or [n.id for n in near if when(n) == min(map(when, near))]
                    b = b or [n.id for n in near if when(n) == max(map(when, near))]
                if not a or not b:
                    self.drop("连线", t, "一端没有音", origin)
                    continue
                self.count["连线"]["（一端在休止符上，改到相邻的音）"] += 1
            a, b = self.first(a), self.first(b)
            if (self.by[a].t, self.by[a].g) >= (self.by[b].t, self.by[b].g):
                self.drop("连线", t, "两端是同一个音" if a == b else "两端时间不对", origin)
                continue
            if (a, b) in seen:
                self.count["连线"]["重复"] += 1
                continue
            seen[(a, b)] = 1
            place = f' placement="{"above" if side > 0 else "below"}"' if side else ""
            self.span("S", a, b, "slur", "slur", place)
            self.count["连线"]["写出"] += 1

    def span(self, k, a, b, group, tag, place=""):
        self.spans += 1
        self.note[b][group].insert(0, f'<{tag} type="stop" number="@{k}:{self.spans}@"/>')
        self.note[a][group].append(f'<{tag} type="start" number="@{k}:{self.spans}@"{place}/>')

    def arpeggios(self):
        at = collections.defaultdict(list)
        for r in self.sc.rec["arpeggio"]:
            t, g, staff, voice, ctx, heads, way, gone, clear, shape, origin = r
            ids = {int(i) for i in heads.split(",") if i}
            at[(F(t), F(g))].append([ids, float(way), gone == "1", clear == "1", shape, ctx, origin])
        for (t, g), rows in sorted(at.items()):
            big = [r for r in rows if r[5] != "Voice" and not r[2] and not r[3]]
            used, k = set(), 0
            for r in sorted(rows, key=lambda r: r[5] == "Voice"):
                ids, way, gone, clear, shape, ctx, origin = r
                if ctx == "Voice" and any(ids <= b[0] for b in big):
                    self.count["琶音"]["并进跨声部、跨谱表的一条"] += 1
                    continue
                if gone or clear or shape:
                    self.drop("琶音", t, "来源里不显示" if gone or clear else "方括号或弧线，不是琶音", origin)
                    continue
                own = [m[1] for m in rows if m[5] == "Voice" and m[0] <= ids]
                way = way or (own[0] if ctx != "Voice" and own and len(set(own)) == 1 else 0)
                out = {j for i in ids for j in [i if i in self.by else self.lost.get(i)] if j} - used
                if not out:
                    self.drop("琶音", t, "那里没有音", origin)
                    continue
                used |= out
                k += 1
                way = f' direction="{"up" if way > 0 else "down"}"' if way else ""
                for i in out:
                    self.note[i]["arpeggiate"].append(f'<arpeggiate number="{k}"{way}/>')
                self.count["琶音"]["写出"] += 1
                self.count["琶音"]["（其中跨两行谱表）"] += len({self.staff_of[i] for i in out}) > 1

    def trills(self):
        for r in self.sc.rec["trillspan"]:
            t, g, staff, voice, lt, lg, lh, rt, rg, rh, side, hidden, origin = r
            t, rt = F(t), F(rt) if rt else self.sc.end
            if hidden == "1":
                self.drop("波浪线", t, "来源里不显示")
                continue
            self.at = (int(staff), int(voice), float(side))
            if not (a := self.ends("波浪线", r, 4)):
                self.drop("波浪线", t, "那里没有音", origin)
                continue
            a = self.first(a)
            x = self.by[a]
            # 波浪线画到结束的那个音前面为止，所以终点是它之前的最后一个音；后倚音不算
            run = [n for n in self.by.values() if n.voice == x.voice and (x.t, x.g) <= (n.t, n.g) < (rt, F(rg or 0)) and (x.g or not n.g)]
            last = max((n.t, n.g) for n in run) if run else (x.t, x.g)
            b = self.first([n.id for n in run if (n.t, n.g) == last]) if run else a
            if "<trill-mark/>" not in self.note[a]["ornaments"]:
                self.note[a]["ornaments"].append("<trill-mark/>")
            self.spans += 1
            self.note[a]["ornaments"].append(f'<wavy-line type="start" number="@T:{self.spans}@"/>')
            self.note[b]["ornaments"].append(f'<wavy-line type="stop" number="@T:{self.spans}@"/>')
            self.count["波浪线"]["写出"] += 1
            self.ornament[(r[0], r[1], voice)] = (a, "<trill-mark/>")
            for q in self.sc.rec["trillpitch"]:
                if (q[0], q[1], q[3], q[7]) == (r[0], r[1], voice, "0"):
                    k = {"1/2": "sharp", "-1/2": "flat", "0": "natural", "1": "double-sharp", "-1": "flat-flat"}.get(q[9])
                    at = self.note[a]["ornaments"]
                    if k:
                        at.insert(at.index("<trill-mark/>") + 1, f"<accidental-mark>{k}</accidental-mark>")
                        self.count["装饰音的升降号"]["写出"] += 1

    def hairpins(self):
        seen = set()
        for r in self.sc.rec["hairpin"]:
            t, g, staff, voice, lt, lg, lh, rt, rg, rh, way, hidden, origin = r
            t, b = F(t), F(rt) if rt else self.sc.end
            if hidden == "1":
                self.drop("渐强渐弱", t, "来源里不显示")
                continue
            if b <= t:
                self.drop("渐强渐弱", t, "起止在同一时刻", origin)
                continue
            x = (t, min(b, self.sc.end), self.sid.get(int(staff), 1), "crescendo" if float(way) > 0 else "diminuendo")
            if x in seen:
                self.count["渐强渐弱"]["重复"] += 1
                continue
            seen.add(x)
            self.spans += 1
            self.wedge.append(x + (self.spans,))
            self.count["渐强渐弱"]["写出"] += 1

    def sayings(self):
        """力度文字 → words[(时刻, 谱表, 各段, 方向, 终点或 None, 号)]；其余文字 → says。"""
        rows, other = [], collections.Counter()
        for r in self.sc.rec["textmark"] + self.sc.rec["word"]:
            t, g, staff, voice, head, side, own, hidden, origin, *x, font = r
            if x[0] != "DynamicText":  # 力度记号里带文字的由 build 拆开
                rows.append((F(t), self.sid.get(int(staff), 1), phrase(x[-1]), int(side), None, hidden == "1", origin, x[0] if len(x) > 1 else "TextScript", x[-1], font))
        for r in self.sc.rec["textspan"]:
            t, g, staff, voice, lt, lg, lh, rt, rg, rh, side, hidden, origin, name, line, style, x, after, font = r
            end = min(F(rt), self.sc.end) if rt else None
            way = int(line) if name == "DynamicTextSpanner" else int(side)
            ps, after = phrase(x), phrase(after)  # 虚线后面的文字："cal – – – ando" 连成一个词，"cresc. – – – f" 的 f 和终点写在一起
            if ps and after and after[0][0] == "w":
                ps = ps[:-1] + [(ps[-1][0], ps[-1][1] + after[0][1])]
            elif ps and after and end is not None:
                self.then[end, self.sid.get(int(staff), 1)] = after
            rows.append((F(t), self.sid.get(int(staff), 1), ps, way, end, hidden == "1", origin, None, x, font))
        text = lambda ps: " ".join(w for _, w in ps)
        loud = lambda ps: any(k == "w" for k, _ in ps) and (any(k == "d" for k, _ in ps) or bool(LOUD.search(text(ps))))
        keep = [loud(r[2]) for r in rows]
        now = {F(r[0]) for r in self.sc.rec["dynamic"]}
        grow = {F(r[0]) for r in self.sc.rec["hairpin"]}
        more = True
        while more:
            more = False
            for i, r in enumerate(rows):
                if not keep[i] and r[7] in (None, "TextScript") and LOUD_PART.fullmatch(text(r[2])) and (
                        r[0] in grow or any(0 < t - r[0] <= F(1, 4) for t in now)
                        or any(k and q[1] == r[1] and abs((q[0] if q[4] is None or r[0] < q[0] else max(q[0], min(q[4], r[0]))) - r[0]) <= 1 for k, q in zip(keep, rows))):
                    keep[i] = more = True
        seen, rest = set(), []
        for k, (t, st, ps, way, end, hidden, origin, kind, x, font) in sorted(zip(keep, rows), key=lambda x: (x[1][0], x[1][1], x[1][4] is None)):
            if not ps:
                continue
            if not k:
                if any(a == "w" for a, _ in ps):
                    rest.append((t, st, x, font, way, end, hidden, origin, kind))
                elif not re.fullmatch(r"[\d\s().–-]*", text(ps)):
                    self.count["文字"]["只有力度字母"] += 1
                    if not hidden and len(ps) == 1:
                        self.letters.append((t, ps[0][1]))
            elif hidden:
                self.drop("力度文字", t, "来源里不显示")
            elif sum(a == "d" for a, _ in ps) > 1:
                self.drop("力度文字", t, f"一条里有几个力度：{text(ps)!r}", origin)
            elif (t, st, text(ps)) in seen:
                self.count["力度文字"]["重复"] += 1
            else:
                seen.add((t, st, text(ps)))
                self.spans += 1
                end = end if end is not None and end > t else None
                self.words.append((t, st, ps, way, end, self.spans))
                self.count["力度文字"]["写出"] += 1
                if end is not None:
                    self.count["力度文字"]["（其中有终点）"] += 1

        self.others(rest)

    def others(self, rows):
        """速度、表情、技法、段落名 → says。同一时刻同样的速度文字两行谱表只写一次，表情每行谱表一次。"""
        seen, parts = set(), {}
        for t, st, x, font, way, end, hidden, origin, kind in rows:
            s, bare = plain_words(x)
            if bare in SLOWING:
                s, bare = bare, ""
            if len(re.findall(r"[^\W\d_]", s)) < 2:
                if "note" in x or re.search(r"[^\W\d_]", s):
                    self.count["文字"]["只有节拍器数字" if "note" in x else "排练号"] += not hidden
                continue
            if any(re.fullmatch(rx, s, re.I) for _, rx in JUMPS) or re.match(r"de capo|fine\W*$", s, re.I):
                self.count["文字"]["D.C.、Fine 一类，另写"] += 1
                continue
            if hidden or s.lower() == "loco":
                self.drop("文字", t, "来源里不显示" if hidden else "八度记号的结束，已经用记号写了", origin)
                continue
            if bare and st in parts:  # ri -- tar --、dan --、do：凑成一个词，写在第一个音节那里，虚线到最后一个音节
                i, sofar, n = parts[st]
                if sofar := next((y for y in (sofar + bare, sofar[:-1] + bare) if any(w.startswith(y) for w in SLOWING)), ""):
                    parts[st] = (i, sofar, n + 1)
                    if sofar in SLOWING:
                        self.says[i] = self.says[i][:2] + (sofar, *self.says[i][3:5], t, self.says[i][6])
                        self.count["文字"]["音节接到前一条"] += n
                        del parts[st]
                    continue
            above = kind in ("MetronomeMark", "RehearsalMark", "TextMark", "SectionLabel")
            bold, slant = look(x, font)
            gradual = bool(GRADUAL.match(s))
            title = not gradual and not PLAIN.match(s) and (above or bold or bool(HEADING.match(s)))
            if title and (bold or not slant):
                style, way = 'font-style="italic" font-weight="bold"' if slant else 'font-weight="bold"', 1
            else:
                style = 'font-style="italic"'
            if above:
                st, way = 1, 1
            key = (t, None if title or gradual else st, re.sub(r"\W+", " ", s.lower()).strip())
            if key in seen:
                self.count["文字"]["重复"] += 1
                continue
            seen.add(key)
            self.spans += 1
            if bare:
                parts[st] = (len(self.says), bare, 1)
            self.says.append((t, st, s, style, way, end if end is not None and end > t else None, self.spans))
        head = self.sc.header
        if not any(t == 0 and "bold" in style and not re.match(r"(menuet|finale|rondo|trio)", s, re.I) for t, _, s, style, *_ in self.says):
            for k in ("meter", "tempo", "piece"):
                s = " ".join(head.get(k, "").split())
                if s and (k != "piece" or OPENING.fullmatch(s)):
                    self.spans += 1
                    self.says.insert(0, (F(0), 1, s, 'font-weight="bold"', 1, None, self.spans))
                    self.count["文字"]["（其中标题里的速度）"] += 1
                    break
        for *_, style, _, end, _ in self.says:
            self.count["文字"]["写出"] += 1
            self.count["文字"]["（其中粗体）"] += "bold" in style
            self.count["文字"]["（其中有终点）"] += end is not None

    def when(self):
        """序号 → 起止时刻，编号用。"""
        out = {k: ((a, F(0)), (b, F(0))) for a, b, _, _, k in self.wedge} | {k: ((a, F(0)), (b, F(0))) for a, _, _, _, b, k in self.words if b is not None}
        out |= {k: ((a, F(0)), (b, F(0))) for a, _, _, _, _, b, k in self.says if b is not None}
        ends = collections.defaultdict(list)
        for i, groups in self.note.items():
            for k in {int(k) for xs in groups.values() for x in xs for k in re.findall(r"@[ST]:(\d+)@", x)}:
                ends[k].append((self.by[i].t, self.by[i].g))
        return out | {k: (min(v), max(v)) for k, v in ends.items()}

    def report(self):
        """→ 打印用的几行：每类数量，丢掉的逐个列出。"""
        out = ["记号：" + "；".join(f"{k} " + "，".join(f"{w} {n}" for w, n in c.items() if n) for k, c in sorted(self.count.items()))] if self.count else []
        out += [f"记号丢掉 {len(v)} 个，{k}：" + "、".join(v) for k, v in self.dropped.items() if k != "来源里不显示"]
        if self.moved:
            out.append(f"{len(self.moved)} 处记号写在没有音的声部里，挂到同一行谱表同一时刻的音上：" + "、".join(self.moved[:12]) + ("……" if len(self.moved) > 12 else ""))
        return out

    def xml(self, i, tie_stop, tie_start, whole=True):
        out = '<tied type="stop"/>' * tie_stop + '<tied type="start"/>' * tie_start
        if whole and i in self.note:
            for group, xs in sorted(self.note[i].items(), key=lambda g: ["slur", "ornaments", "technical", "articulations", "fermata", "arpeggiate"].index(g[0])):
                if xs:
                    out += "".join(xs) if group in ("slur", "fermata", "arpeggiate") else f"<{group}>{''.join(xs)}</{group}>"
        return f"<notations>{out}</notations>" if out else ""


def number_spans(xml, when):
    """给连线、波浪线、渐强渐弱编号：同一个号在时间上不重叠，在文件里的先后上也不交错。when[序号] = (起, 止)。"""
    spot = collections.defaultdict(list)
    for m in re.finditer(r"@([STWD]):(\d+)@", xml):
        spot[(m[1], int(m[2]))].append(m.start())
    used, num = collections.defaultdict(list), {}
    for k, at in sorted(spot.items(), key=lambda s: (when[s[0][1]], s[1])):
        if len(at) != 2:
            raise Fail(f"记号 {k} 在文件里出现 {len(at)} 次")
        (a, b), (c, d) = when[k[1]], sorted(at)
        n = 1
        while any(a <= b2 and a2 <= b or c <= d2 and c2 <= d for a2, b2, c2, d2 in used[(k[0], n)]):
            n += 1
        used[(k[0], n)].append((a, b, c, d))
        num[k] = n
    return re.sub(r"@([STWD]):(\d+)@", lambda m: str(num[(m[1], int(m[2]))]), xml), max(num.values(), default=0)


JUMPS = [("fine", r"\s*[(\[]?\s*fine\s*[.)\]]*\s*"), ("dacapo", r".*(\bD\.?\s*C\.?(?![a-z])|\bda\s*capo\b).*"),
         ("dalsegno", r".*(\bD\.?\s*S\.?(?![a-z])|\bdal\s*segno\b).*"), ("tocoda", r".*\bto\s+coda\b.*"), ("segno", r"\s*segno\s*")]


def build(sc, cfg):
    """→ (MusicXML 文本, 摘要)。cfg 见 ly-README.md 里的配置字段。"""
    warn = sc.warn
    if c := cfg.get("cadenza", True):
        c = c if isinstance(c, dict) else {}
        sc.cadenza(c.get("limit", 8), F(str(c.get("scale", 1))))
    ties = sorted((int(a), int(b)) for a, b in sc.rec["tie"])
    drop = [] if cfg.get("hidden") == "keep" else [n for n in sc.notes if n.hidden or sc.ctx[n.voice][0] == "CueVoice"]
    visible = [n for n in sc.notes if n not in drop] if drop else sc.notes
    # 隐藏的音头在延音线上：同一位置有看得见的同一个音，线其实是画给那个音的；没有就把时值并给前面看得见的音
    held, gone = {}, {n.id: n for n in drop}
    spot = {(n.staff, n.t, n.g, n.oct, n.step, n.alter): n.id for n in visible}
    alias = {n.id: v for n in drop if (v := spot.get((n.staff, n.t, n.g, n.oct, n.step, n.alter))) and any(n.id in x for x in ties)}
    ties = sorted({(alias.get(a, a), alias.get(b, b)) for a, b in ties})
    for a, b in ties:
        a0 = held.get(a, (a,))[0]
        if b in gone and a0 not in gone:
            held[b] = (a0, gone[b].t + gone[b].dur)
    ties = [(held.get(a, (a,))[0], b) for a, b in ties if b not in gone]
    drop = [n for n in drop if n.id not in held and n.id not in alias]
    written = sc.notes
    sc.notes = visible
    if not visible:
        raise Fail("没有音")
    staff = sc.staves(cfg.get("staves"))
    sid = {}
    for c, s in staff.items():
        sid[c] = s
        for c2, v in sc.ctx.items():
            if v[0] == sc.ctx[c][0] and v[1] and v[1] == sc.ctx[c][1]:
                sid[c2] = s
    ts, names, sigs, rep, tempos = measures(sc)
    ends = ts[1:] + [sc.end]
    at_measure = lambda t: max(0, bisect.bisect_right(ts, t) - 1)

    def place(e):
        """配置里的位置：measure 是谱上的小节号（切开的后半是 8b），at 是从小节开头数的四分音符数。"""
        m = str(e["measure"])
        if m not in names:
            raise Fail(f"没有小节 {m}")
        return ts[names.index(m)] + F(str(e.get("at", 0))) / 4

    pos = lambda t: f"{names[at_measure(t)]} 小节 @{float((t - ts[at_measure(t)]) * 4):g}"
    if alias:
        warn.append(f"{len(alias)} 个隐藏的音头只是用来画延音线的，线改接到同一位置看得见的音")
    if held:
        warn.append(f"{len(held)} 个隐藏的音头是前面的音的延续，时值并给了前面的音")
    if drop:
        warn.append(f"去掉 {len(drop)} 个隐藏的音：" + "、".join(f"{STEPS[n.step]}{n.oct}（{pos(n.t)}，源文件 {n.pos}）" for n in drop[:12]) + ("……" if len(drop) > 12 else ""))
    if sc.rec["lost"]:
        warn.append(f"{len(sc.rec['lost'])} 个音头没有音高")

    # ---- 延音线 ----
    by = {n.id: n for n in visible}
    dur = {n.id: n.dur for n in visible}
    for a, end in held.values():
        if a in dur:
            dur[a] = max(dur[a], end - by[a].t)
    staff_of = {n.id: staff[n.staff] for n in visible}
    t_start, t_stop = set(), set()
    nxt, prv = {}, {}
    for a, b in sorted(ties, key=lambda p: by[p[0]].t if p[0] in by else 0):
        if a not in by or b not in by:
            continue
        x, y = by[a], by[b]
        if (x.oct, x.step, x.alter) != (y.oct, y.step, y.alter):
            warn.append(f"延音线两端音高不同（{pos(x.t)}），没有连")
            continue
        if x.t + dur[a] != y.t:
            if x.g or x.t + dur[a] > y.t:
                warn.append(f"延音线两端不相接（{pos(x.t)}），没有连")
                continue
            dur[a] = y.t - x.t  # 琶音写开后各音都连到后面的和弦：把前面的音按住
            warn.append(f"延音线跨过空隙，{STEPS[x.step]}{x.oct} 延长到后一个音（{pos(x.t)}）")
        if staff_of[a] != staff_of[b]:
            warn.append(f"延音线跨谱表，后一个 {STEPS[y.step]}{y.oct} 改放到前一个音的谱表（{pos(y.t)}）")
            staff_of[b] = staff_of[a]
        t_start.add(a)
        t_stop.add(b)
        nxt[a], prv[b] = b, a

    # 两个声部同时按着同一个键、都用延音线往下连：Staveflow 只接得上一个，另一个会多弹一次。去掉被盖住的那个后续音
    pitch = lambda n: (staff_of[n.id], n.oct * 12 + [0, 2, 4, 5, 7, 9, 11][n.step] + n.alter)
    key_of = collections.defaultdict(list)
    for n in visible:
        if not n.g:
            key_of[pitch(n)].append(n.id)
    end = lambda i: by[i].t + dur[i]

    # \repeatTie、\laissezVibrer：延音线跨过反复。把真正先后相接的两个音连起来
    first = None
    before_volta = {}  # 第 2 个以后的房子的起点 → 第 1 房子的起点，也就是反复的正文到哪里为止
    for a, x in sorted((F(a), x) for a, _, x in sc.rec["volta"]):
        m = re.search(r"\d+", x)
        if m and int(m[0]) == 1:
            first = a
        elif m and first is not None:
            before_volta[a] = first

    def comes_from(t):
        """演奏时 t 的前面可以是哪些时刻。"""
        if t in before_volta:
            return [before_volta[t]]
        if t and "start" not in rep.get(t, ()):
            return [t]
        stop = min([u for u in rep if u > t and "start" in rep[u]], default=sc.end)
        return [t] + [u for u in rep if t < u <= stop and "end" in rep[u]]

    semi = {k: {alias.get(int(i), int(i)) for g, i in sc.rec["semitie"] if g == k} for k in ("RepeatTie", "LaissezVibrerTie")}
    into = lambda b: [a for a in key_of[pitch(by[b])] if a != b and end(a) in comes_from(by[b].t)]
    for b in sorted(semi["RepeatTie"] & set(by)):
        if by[b].g or b in t_stop:
            continue
        if found := into(b):
            t_start |= set(found)
            t_stop.add(b)
        else:
            warn.append(f"\\repeatTie 前面没有相接的同音，没有连：{STEPS[by[b].step]}{by[b].oct}（{pos(by[b].t)}）")
    ring = {a for a in semi["LaissezVibrerTie"] & set(by) if not by[a].g} - t_start
    if ring:
        for b in t_stop:
            t_start |= ring & set(into(b))
    for t, t0 in sorted(before_volta.items()):
        for n in visible:
            if n.t == t and not n.g and n.id not in t_stop and t_start & set(into(n.id)):
                warn.append(f"{STEPS[n.step]}{n.oct}（{pos(t)}）在后一个房子开头，反复前的同音有延音线连进第 1 房子；源文件没写 \\repeatTie，这里会重弹，要核对")

    def chain(i):
        c = [i]
        while nxt.get(c[-1]) in by:
            c.append(nxt[c[-1]])
        return c

    rank = lambda i: (end(chain(i)[-1]), end(i), -i)
    gone2 = []
    for k in sorted(prv, key=lambda i: (by[i].t, -end(i), i)):
        t = by[k].t
        over = [o for o in key_of[pitch(by[k])] if o in by and o != k
                and (by[o].t < t < end(o) and end(chain(o)[-1]) >= end(k) or by[o].t == t and o in prv and rank(o) > rank(k))]
        if not over:
            continue
        c = chain(max(over, key=rank))
        if (a := prv.pop(k)) in nxt:
            del nxt[a]
            t_start.discard(a)
        if (b := nxt.pop(k, None)) is not None:
            prv[b] = None
            if e := next((e for e in c if end(e) == by[b].t and e not in nxt), None):
                nxt[e], prv[b] = b, e
                t_start.add(e)
        gone2.append(f"{STEPS[by[k].step]}{by[k].oct}（{pos(t)}，源文件 {by[k].pos}）")
        del by[k]
        t_start.discard(k)
        t_stop.discard(k)
    if gone2:
        warn.append(f"去掉 {len(gone2)} 个和另一声部重复的延音线后续音，否则应用里会多弹一次：" + "、".join(gone2[:12]) + ("……" if len(gone2) > 12 else ""))
        visible = [n for n in visible if n.id in by]
        sc.notes = visible

    sc.gone = [n for n in written if n.id not in by]
    signs = Marks(sc, by, dur, staff_of, sid, alias, pos)

    # Staveflow 把同时同音的几个声部合成一次发声，只看声部号最小的那个有没有延音线：让带延音线的长音排在前面
    same = collections.defaultdict(list)
    for n in visible:
        if not n.g:
            same[(n.t, staff_of[n.id], n.oct * 12 + [0, 2, 4, 5, 7, 9, 11][n.step] + n.alter)].append(n.id)
    before = collections.defaultdict(list)  # 小节 → [(先, 后)]，声部
    leads = collections.defaultdict(list)   # 同上，音
    for (t, *_), g in same.items():
        if len(g) > 1 and t_start & set(g):
            far = max(dur[i] for i in g)
            for i in set(g) - t_start:
                # 短的那个连着后面、长的不连：长的多响一截，应用就接不上延音线，会多弹一次。音符的样子不变，只把时值减到一样
                if dur[i] == far > (d := max(dur[j] for j in set(g) & t_start)):
                    dur[i] = d
                    warn.append(f"{STEPS[by[i].step]}{by[i].oct} 和另一声部用延音线连下去的同一个音重叠，时值减短（{pos(t)}）")
            far = max(dur[i] for i in g)
            if lead := next((i for i in g if i in t_start and dur[i] == far), None):
                stop = next((i for i in g if i in t_stop), None) if lead not in t_stop else None  # 先接上前面的，再弹新的
                b4 = before[at_measure(t)]
                for a, i in ([(stop, lead)] if stop else []) + [(lead, i) for i in sorted(set(g) - {lead, stop})]:
                    reach = {by[a].voice}
                    while more := {x for x, y in b4 if y in reach} - reach:
                        reach |= more
                    if by[i].voice not in reach:
                        b4.append((by[a].voice, by[i].voice))
                        leads[at_measure(t)].append((a, i))
                    elif a == lead:  # 排不开，只好给短的也标上
                        t_start.add(i)

    stems = {}
    for d, ids in sc.rec["stem"]:
        for i in ids.split(","):
            stems[int(i)] = "up" if float(d) > 0 else "down"
    beam = {}
    for (g,) in sc.rec["beam"]:
        g = [[int(i) for i in s.split(",") if int(i) in by] for s in g.split(" ") if s]
        g = [s for s in g if s]
        for k, s in enumerate(g):
            if len(g) > 1:
                for i in s:
                    beam[i] = "begin" if k == 0 else "end" if k == len(g) - 1 else "continue"
    trem = {int(i): int(k) for k, ids in sc.rec["tremolo"] if ids for i in ids.split(",") if k.isdigit()}

    # ---- 展开成要写的音：跨小节的切开，震音写开 ----
    out = collections.defaultdict(list)  # 小节 → [(t, g, dur, note, 时值外形, 延音起, 延音止, 符杠)]
    for n in visible:
        d, a, b = dur[n.id], n.id in t_start, n.id in t_stop
        if n.g:
            out[at_measure(n.t)].append((n.t, n.g, F(0), n, True, False, False, beam.get(n.id)))
            continue
        k = trem.get(n.id)
        if k and d * k / n.scale > 1 and (d * k / n.scale).denominator == 1:
            c = int(d * k / n.scale)
            for i in range(c):
                p = n.t + d / c * i
                out[at_measure(p)].append((p, F(0), d / c, n, None, a and i == c - 1, b and i == 0,
                                           "begin" if i == 0 else "end" if i == c - 1 else "continue"))
            continue
        t, first = n.t, True
        while d > 0:
            m = at_measure(t)
            part = min(d, ends[m] - t)
            if part <= 0:
                raise Fail(f"音超出了乐曲结尾（{pos(n.t)}）")
            whole = first and part == d
            out[m].append((t, F(0), part, n, whole or part == n.dur, a if part == d else True, b if first else True, beam.get(n.id) if whole else None))
            if not whole and first and n.dur > ends[m] - t:
                warn.append(f"{STEPS[n.step]}{n.oct} 比小节长，切成用延音线相连的几个音（{pos(n.t)}）")
            t, d, first = t + part, d - part, False
    if trem:
        warn.append(f"{len(trem)} 个音有震音记号，已写开")

    # ---- 各种记号，按时间 ----
    marks = collections.defaultdict(list)  # 小节 → [(t, 次序, xml)]
    direction = lambda body, st=1, sound="": f"<direction><direction-type>{body}</direction-type><staff>{st}</staff>{sound}</direction>"

    def mark(t, rank, xml):
        m = len(ts) - 1 if t >= sc.end else at_measure(t)
        marks[m].append((min(t, sc.end), rank, xml))

    def piece(p):
        if p[0] == "w":
            return f'<words font-style="italic">{escape(p[1])}</words>'
        return f"<dynamics><{p[1]}/></dynamics>" if p[1] in DYN else f"<dynamics><other-dynamics>{escape(p[1])}</other-dynamics></dynamics>"

    spelled = {}
    for r in sc.rec["word"]:
        if r[9] == "DynamicText" and len(ps := phrase(r[10])) > 1:
            spelled[" ".join(w for _, w in ps)] = ps
    dyn = {}
    for t, x in sc.rec["dynamic"]:
        dyn[(F(t), x)] = 1
    for t, kind, x in sc.rec["text"]:
        if kind == "TextScript" and x.strip() in DYN:
            dyn[(F(t), x.strip())] = 1
    for t, x in signs.letters:  # sffff 这类少见的、写在休止小节上的、分成几段排的（r 加 f）
        if not any(e["value"] == x and abs(place(e) - t) < 1 for e in cfg.get("dynamic", [])):
            dyn[(t, x)] = 1
    for e in cfg.get("dynamic", []):
        dyn[(place(e), e["value"])] = 1
    for t, x in sorted(dyn):
        x = x.strip()
        if ps := spelled.get(" ".join(x.split())):  # 力度记号里夹着文字的拆开写
            mark(t, 2, direction("</direction-type><direction-type>".join(map(piece, ps))))
        else:
            mark(t, 2, direction(piece(("d", x))))
    for t, st, ps, way, end, k in signs.words:
        # 同一时刻已经写了的力度不重复；配置里照这句文字补过的（差不到一小节）也不重复
        ps = [p for p in ps if p[0] == "w" or (t, p[1]) not in dyn and not any(e["value"] == p[1] and abs(place(e) - t) < 1 for e in cfg.get("dynamic", []))]
        dyn |= {(t, x): 1 for kind, x in ps if kind == "d"}
        body = "</direction-type><direction-type>".join(map(piece, ps))
        if end is not None:
            body += f'</direction-type><direction-type><dashes type="start" number="@D:{k}@"/>'
            m = len(ts) - 1 if end >= sc.end else at_measure(end)
            m -= end == ts[m] and m > 0
            stop = f'<dashes type="stop" number="@D:{k}@"/>'
            if f := [p for p in signs.then.get((end, st), []) if (end, p[1]) not in dyn]:
                dyn[end, f[0][1]] = 1
                mark(end, 1.5, direction("</direction-type><direction-type>".join([stop] + list(map(piece, f))), st))
            else:
                marks[m].append((end, 1.5, direction(stop, st)))
        x = direction(body, st)
        mark(t, 2, x.replace("<direction>", f'<direction placement="{"above" if way > 0 else "below"}">', 1) if way else x)
    for t, st, x, style, way, end, k in signs.says:
        body = f"<words {style}>{escape(x)}</words>"
        if end is not None:
            body += f'</direction-type><direction-type><dashes type="start" number="@D:{k}@"/>'
            m = len(ts) - 1 if end >= sc.end else at_measure(end)
            m -= end == ts[m] and m > 0
            marks[m].append((end, 1.5, direction(f'<dashes type="stop" number="@D:{k}@"/>', st)))
        x = direction(body, st)
        mark(t, 0.5 if "bold" in style else 2, x.replace("<direction>", f'<direction placement="{"above" if way > 0 else "below"}">', 1) if way else x)
    if not any(t == 0 for t, _ in dyn):
        warn.append("开头没有力度")
    ped = collections.defaultdict(set)
    for t, d in sc.rec["pedal"]:
        ped[F(t)].add(int(d))
    down = False
    for t in sorted(ped):
        kind = "change" if len(ped[t]) == 2 and down else "start" if -1 in ped[t] else "stop"
        if (kind == "start") == down and kind != "change":
            warn.append(f"踏板{'重复踩下' if down else '没踩就放'}（{pos(t)}）")
        down = kind != "stop"
        mark(t, 3, direction(f'<pedal type="{kind}" line="no"/>', 2))
    for a, b, st, kind, k in signs.wedge:
        mark(a, 2, direction(f'<wedge type="{kind}" number="@W:{k}@"/>', st))
        m = len(ts) - 1 if b >= sc.end else at_measure(b)
        m -= b == ts[m] and m > 0  # 到小节线为止的写在前一小节末尾
        marks[m].append((b, 1.5, direction(f'<wedge type="stop" number="@W:{k}@"/>', st)))
    if cfg.get("tempo"):
        tempos = [(place(e), F(str(e["quarter"]))) for e in cfg["tempo"]]
    for t, q in tempos:
        q = round(float(q), 3)
        mark(t, 1, direction(f"<metronome><beat-unit>quarter</beat-unit><per-minute>{q:g}</per-minute></metronome>", 1, f'<sound tempo="{q:g}"/>'))
    keys = {}
    for t, f, c in sc.rec["key"]:
        t, f = F(t), F(f)
        if f.denominator != 1 or abs(f) != int(c):
            warn.append(f"特殊调号（{pos(t)}）")
        if keys.get(t, int(f)) != int(f):
            warn.append(f"两行谱表调号不同（{pos(t)}）")
        keys.setdefault(t, int(f))
    for t in keys:
        if t not in ts:
            warn.append(f"调号在小节中途变化（{pos(t)}），推到下一小节")
    clefs = {}
    now = {1: ("G", 2), 2: ("F", 4)}
    for t, s, g, p in sorted(sc.rec["clef"], key=lambda r: F(r[0])):
        s = sid.get(int(s))
        if not s:
            continue
        m = re.match(r"clefs\.([GFC])", g)
        if not m:
            warn.append(f"不认识的谱号 {g}（{pos(F(t))}）")
            continue
        c = (m[1], int(F(p) / 2 + 3))
        if now[s] != c or F(t) == 0:
            now[s] = c
            clefs[(F(t), s)] = c
    for (t, s), (sign, line) in clefs.items():
        if t not in ts and t < sc.end:
            mark(t, 0, f'<attributes><clef number="{s}"><sign>{sign}</sign><line>{line}</line></clef></attributes>')
    # 八度记号：每个音自己带着当时的移位，按谱表归成区间
    ott = {1: {}, 2: {}}
    for n in visible:
        d = ott[staff_of[n.id]]
        if d.setdefault(n.t, n.ott) != n.ott:
            warn.append(f"同一时刻有两种八度记号（{pos(n.t)}）")
    for s, d in ott.items():
        cur = 0
        for t in sorted(d):
            if d[t] != cur:
                if cur:
                    mark(t, 0, direction('<octave-shift type="stop"/>', s))
                if d[t]:
                    k = abs(d[t]) // 7
                    if k > 2:
                        warn.append(f"三个八度的移位（{pos(t)}）")
                    mark(t, 0, direction(f'<octave-shift type="{"down" if d[t] < 0 else "up"}" size="{8 if k == 1 else 15}"/>', s))
                cur = d[t]
        if cur:
            mark(sc.end, 0, direction('<octave-shift type="stop"/>', s))

    # ---- 反复、房子、跳转 ----
    left, right, sound = collections.defaultdict(str), collections.defaultdict(str), collections.defaultdict(list)
    vs = sorted({(F(a), F(b) if b else sc.end, x) for a, b, x in sc.rec["volta"]})
    for k, (a, b, x) in enumerate(vs):
        nums = re.findall(r"\d+", x)
        if re.search(r"\d\s*[-–]\s*\d", x) and len(nums) == 2:
            nums = [str(i) for i in range(int(nums[0]), int(nums[1]) + 1)]
        if not nums:
            warn.append(f"房子的编号看不懂：{x!r}（{pos(a)}）")
            continue
        nxt = vs[k + 1][0] if k + 1 < len(vs) else sc.end
        back = [t for t in rep if "end" in rep[t] and b < t == nxt  # 括线画短了，房子其实到反复记号为止
                and not any("start" in rep[u] and b <= u < t for u in rep)]  # 后面另起一段反复的不算
        b = max([b] + back)
        i, j = at_measure(a), min(bisect.bisect_left(ts, b), len(ts)) - 1
        left[i] += f'<ending number="{",".join(nums)}" type="start"/>'
        right[j] += f'<ending number="{",".join(nums)}" type="stop"/>'
    for t in sorted(rep):
        if "start" in rep[t] and t < sc.end:
            left[at_measure(t)] += '<repeat direction="forward"/>'
        if "end" in rep[t] and t > 0:
            j = bisect.bisect_left(ts, t) - 1
            k = rep[t]["end"]
            right[j] += '<repeat direction="backward"' + (f' times="{k}"' if k > 2 and not vs else "") + "/>"
    jumps = [(F(t), k, f"事件 {k}") for t, k in sc.rec["jump"]]
    for t, kind, x in sc.rec["text"]:
        if kind == "Script":
            jumps.append((F(t), {"varcoda": "coda"}.get(x, x), f"记号 {x}"))
            continue
        for k, rx in JUMPS:
            if re.fullmatch(rx, x, re.I):
                jumps.append((F(t), k, f"文字 {x!r}"))
                break
    if "jump" in cfg:
        jumps = [(place(e), e["kind"], "配置") for e in cfg["jump"]]
    done = set()
    special = {F(t) for t, g in sc.rec["bar"] if g not in ("|", "", "'", ",", "!", ";", "-span|")} | set(rep) | {sc.end}  # 段落线
    for t, k, why in jumps:
        # 结束类的写在小节线上时属于前一小节
        i = at_measure(t) if t < sc.end else len(ts) - 1
        if k in ("fine", "dacapo", "dalsegno", "tocoda") and t in ts and i > 0 and why != "配置":
            # 写在一小节的第一个音上：这小节末尾才是段落线的，算这一小节的；否则算前一小节末尾的
            if t in special or ends[i] not in special:
                if ends[i] in special:
                    why += f"，也可能属于 {names[i]} 小节，要核对"
                i -= 1
        if (i, k) in done:
            continue
        done.add((i, k))
        sound[i].append(k)
        warn.append(f"跳转 {k}：{names[i]} 小节（{why}）")

    # ---- 声部编号：每小节重新排，同一个 Voice 在一小节里只有一个号 ----
    xml = []
    title = cfg.get("title") or sc.header.get("title") or sc.header.get("piece") or ""
    composer = cfg.get("composer") or sc.header.get("composer") or ""
    xml.append('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" "http://www.musicxml.org/dtds/partwise.dtd">\n'
               f'<score-partwise version="4.0"><work><work-title>{escape(title)}</work-title></work><identification><creator type="composer">{escape(composer)}</creator>'
               + (f"<rights>{escape(cfg['rights'])}</rights>" if cfg.get("rights") else "")
               + "<encoding><software>staveflow-scores ly2mxl.py</software></encoding>"
               + (f"<source>{escape(cfg['from'])}</source>" if cfg.get("from") else "")
               + '</identification><part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list><part id="P1">')
    tick = lambda t: round(t * 4 * TPQ)
    rests = collections.defaultdict(list)
    seen_rest = set()
    for t, g, d, lg, dots, scale, s, v, _ in sc.rec["rest"]:
        t, d, s = F(t), F(d), sid.get(int(s))
        if s and not F(g) and t < sc.end and (t, d, s) not in seen_rest:
            seen_rest.add((t, d, s))
            rests[at_measure(t)].append((t, d, int(lg), int(dots), F(scale), s, int(v)))
    for t, s, v, _ in sc.rec["mmrest"]:
        t, s = F(t), sid.get(int(s))
        if s and t < sc.end and (t, "R", s) not in seen_rest:
            seen_rest.add((t, "R", s))
            m = at_measure(t)
            if not any(staff_of[x[3].id] == s for x in out[m]):
                rests[m].append((t, ends[m] - t, None, 0, F(1), s, int(v)))
    key, sig, count = None, None, 0
    noted = set()
    klist = sorted(keys)
    def plain(m):
        return m + 1 < len(ts) and not right[m] and not sound[m] and "<ending" not in left[m + 1]

    for m, (a, b) in enumerate(zip(ts, ends)):
        xml.append(f'\n<measure number="{names[m]}"' + (' implicit="yes"' if names[m] == "0" or not names[m].isdigit() else "") + ">")
        at = ""
        if m == 0:
            at += f"<divisions>{TPQ}</divisions>"
        i = bisect.bisect_right(klist, a)
        k = keys[klist[i - 1]] if i else 0
        if k != key:
            key = k
            at += f"<key><fifths>{k}</fifths></key>"
        if sigs[m] != sig:
            sig = sigs[m]
            x, y = sig.split("/")
            at += f"<time><beats>{x}</beats><beat-type>{y}</beat-type></time>"
        if m == 0:
            at += "<staves>2</staves>"
        for s in (1, 2):
            c = clefs.get((a, s)) or (("G", 2) if s == 1 else ("F", 4) if m == 0 else None if m else None)
            if c and ((a, s) in clefs or m == 0) and not (m and plain(m - 1)):
                at += f'<clef number="{s}"><sign>{c[0]}</sign><line>{c[1]}</line></clef>'
        if at:
            xml.append(f"<attributes>{at}</attributes>")
        # 有些读谱程序只认开头的左小节线，所以写在属性后面、音符前面
        if left[m]:
            xml.append(f'<barline location="left">{left[m]}</barline>')
        cur = high = tick(a)

        def goto(t):
            nonlocal cur, high
            if t != cur:
                xml.append(f"<{'forward' if t > cur else 'backup'}><duration>{abs(t - cur)}</duration></{'forward' if t > cur else 'backup'}>")
                cur = t
                high = max(high, cur)

        for k in sound[m]:
            if k in ("segno", "coda"):
                xml.append(f"<direction><direction-type><{k}/></direction-type><sound {k}=\"{k}\"/></direction>")
        for t, _, x in sorted(marks[m], key=lambda r: r[:2]):
            goto(tick(t))
            xml.append(x)
        goto(tick(a))
        # 源文件的一个声部里时值重叠的音分到几个声部去写
        ends_at, lane, of = collections.defaultdict(list), {}, {}
        items = [(x[0], 1, -x[2], x[3].voice, x) for x in out[m] if not x[1]] + [(r[0], 0, -r[1], r[6], r) for r in rests[m]]
        for t, isnote, d, v, x in sorted(items, key=lambda i: i[:4]):
            row = ends_at[v]
            k = next((k for k, (t0, t1) in enumerate(row) if t1 <= t or (isnote and (t0, t1) == (t, t - d))), len(row))
            row[k:k + 1] = [(t, t - d)]
            lane[id(x)] = (v, k)
            if isnote:
                of[x[3].id] = (v, k)
        for x in out[m]:
            lane.setdefault(id(x), (x[3].voice, 0))  # 倚音
        voices = collections.defaultdict(collections.Counter)
        for x in out[m]:
            voices[lane[id(x)]][staff_of[x[3].id]] += 1
        for r in rests[m]:
            voices[lane[id(r)]][r[5]] += 1
        home = sorted((c.most_common(1)[0][0], v) for v, c in voices.items())
        moved = True
        while moved:
            moved = False
            for i, j in leads[m]:
                i, j = (next(k for k, h in enumerate(home) if h[1] == of[n]) for n in (i, j))
                if i > j:
                    home.insert(j, home.pop(i))
                    moved = True
        number, nxt = {}, 1
        for s, v in home:
            if s == 2 and nxt < 5:
                nxt = 5
            number[v] = nxt
            nxt += 1
        if nxt > 16:
            number = {v: min(i + 1, 15) for i, (s, v) in enumerate(home)}
            warn.append(f"{names[m]} 小节声部多于 15 个")
        for s, v in home:
            items = [(x[0], x[1], 0, x) for x in out[m] if lane[id(x)] == v] + [(r[0], F(0), 1, r) for r in rests[m] if lane[id(r)] == v]
            items.sort(key=lambda i: (i[0], i[1] or F(0), i[2], -i[3][2] if not i[2] else 0, i[3][3].oct * 7 + i[3][3].step if not i[2] else 0))
            last = None
            for t, g, isrest, x in items:
                if isrest:
                    _, d, lg, dots, scale, st, _ = x
                    goto(tick(t))
                    n = tick(t + d) - tick(t)
                    shape = "" if lg is None else f"<type>{TYPES[lg]}</type>" + "<dot/>" * dots
                    xml.append(f'<note><rest{" measure=" + quoteattr("yes") if lg is None else ""}/><duration>{n}</duration><voice>{number[v]}</voice>{shape}<staff>{st}</staff>{"<notations>" + f + "</notations>" if (f := signs.rest.pop((t, st), "")) else ""}</note>')
                    cur += n
                    high = max(high, cur)
                    last = None
                    continue
                _, _, d, n, own, ta, tb, bm = x
                n_ticks = tick(t + d) - tick(t)
                chord = last == (t, g, n_ticks)
                if not chord:
                    goto(tick(t))
                e = "<note>"
                if g:
                    e += "<grace/>"
                if chord:
                    e += "<chord/>"
                e += f"<pitch><step>{STEPS[n.step]}</step>" + (f"<alter>{n.alter}</alter>" if n.alter else "") + f"<octave>{n.oct}</octave></pitch>"
                if not g:
                    e += f"<duration>{n_ticks}</duration>"
                    e += '<tie type="stop"/>' * tb + '<tie type="start"/>' * ta
                e += f"<voice>{number[v]}</voice>"
                tup = ""
                if own:
                    e += f"<type>{TYPES[n.log]}</type>" + "<dot/>" * n.dots
                    s2 = n.scale
                    if not g and s2 != 1 and (s2.denominator & (s2.denominator - 1) or (s2.numerator > 1 and s2.denominator > 1 and n.log > 2)):
                        tup = f"<time-modification><actual-notes>{s2.denominator}</actual-notes><normal-notes>{s2.numerator}</normal-notes></time-modification>"
                else:
                    e += shape_of(d / n.scale if own is None else d)
                e += tup
                if n.id in stems and n.log > 0:
                    e += f"<stem>{stems[n.id]}</stem>"
                e += f"<staff>{staff_of[n.id]}</staff>"
                if bm and (n.log > 2 or own is None):
                    e += f'<beam number="1">{bm}</beam>'
                e += signs.xml(n.id, tb, ta, n.id not in noted)  # 切成几段的音，记号写在第一段
                noted.add(n.id)
                xml.append(e + "</note>")
                count += 1
                if not chord and not g:
                    cur += n_ticks
                    high = max(high, cur)
                last = (t, g, n_ticks)
        goto(max(tick(b), high))
        if plain(m):  # 小节开头换谱号，按惯例写在前一小节末尾；写在开头 Staveflow 不画。接不到下一小节的地方不能这样写
            for s in (1, 2):
                if c := clefs.get((b, s)):
                    xml.append(f'<attributes><clef number="{s}"><sign>{c[0]}</sign><line>{c[1]}</line></clef></attributes>')
        for k in sound[m]:
            if k not in ("segno", "coda"):
                word = {"fine": "Fine", "dacapo": "D.C.", "dalsegno": "D.S.", "tocoda": "To Coda"}[k]
                xml.append(f'<direction><direction-type><words>{word}</words></direction-type><sound {k}="{ {"fine": "yes", "dacapo": "yes", "dalsegno": "segno", "tocoda": "coda"}[k]}"/></direction>')
        if right[m]:
            xml.append(f'<barline location="right">{right[m]}</barline>')
        if high > tick(b):
            warn.append(f"{names[m]} 小节内容比小节长")
        xml.append("</measure>")
    xml.append("</part></score-partwise>\n")
    if not tempos:
        warn.append("没有速度")
    for t, _ in signs.rest:
        signs.drop("fermata", t, "那里的休止符没有写出来")
    xml, most = number_spans("".join(xml), signs.when())
    if most > 16:
        warn.append(f"同时存在的连线多到 {most} 条，MusicXML 的编号只到 16")
    warn += signs.report()
    return xml, {"title": title, "measures": len(ts), "notes": count, "warn": warn, "tempo": [(pos(t), float(q)) for t, q in tempos]}


def shape_of(d):
    for lg in range(0, 9):
        v = F(1, 2 ** lg)
        if d >= v:
            return f"<type>{TYPES[lg]}</type>" + ("<dot/>" if d >= v * F(3, 2) else "")
    return "<type>256th</type>"


def write_mxl(path, xml):
    path.parent.mkdir(parents=True, exist_ok=True)
    box = '<?xml version="1.0" encoding="UTF-8"?>\n<container><rootfiles><rootfile full-path="score.xml" media-type="application/vnd.recordare.musicxml+xml"/></rootfiles></container>\n'
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, data in (("META-INF/container.xml", box), ("score.xml", xml)):
            z.writestr(zipfile.ZipInfo(name, (2000, 1, 1, 0, 0, 0)), data, zipfile.ZIP_DEFLATED, 9)


def convert(src, dst, cfg=None, keep=None):
    """dst(序号) → 输出路径。返回每个 \\score 的 (序号, 摘要或错误)。"""
    cfg = cfg or {}
    res = []
    with tempfile.TemporaryDirectory(prefix="ly2mxl-") as tmp, guarded(tmp):
        tsv, log = export(src, Path(tmp) / "w", cfg.get("edit", []), cfg.get("version"))
        for p in tsv:
            i = int(p.stem[2:])
            if cfg.get("score", i) != i:
                continue
            try:
                sc = Score(p)
                xml, info = build(sc, cfg)
                info |= {"layout": sc.has_layout, "midi": sc.has_midi, "header": sc.header, "log": log}
                write_mxl(dst(i), xml)
                to = keep or dst(i).parent
                to.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(p.with_suffix(".midi"), to / (dst(i).stem + ".mid"))
                shutil.copyfile(p.with_suffix(".unfold.midi"), to / (dst(i).stem + ".unfold.mid"))
                res.append((i, info))
            except (Fail, KeyError, IndexError, ValueError) as e:
                res.append((i, f"{type(e).__name__}: {e}" if not isinstance(e, Fail) else str(e)))
    return res


def report(res, quiet=False):
    bad = 0
    for i, r in res:
        if isinstance(r, str):
            bad += 1
            print(f"[{i}] 失败：{r}")
            continue
        print(f"[{i}] {r['title']}：{r['measures']} 小节 {r['notes']} 音，速度 {r['tempo'][:6]}")
        if not quiet:
            for w in r["log"] + r["warn"]:
                print("   ", w)
    return bad


def main():
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help"):
        sys.exit(__doc__)
    if a[0] == "-o":
        out = Path(a[1])
        for s in a[2:]:
            s = Path(s) if Path(s).exists() else MUTOPIA / s
            report(convert(s, lambda i: out / f"{s.stem}-{i}.mxl"))
        return
    bad = 0
    for c in a:
        cfg = tomllib.loads(Path(c).read_text("utf-8"))
        out = ROOT / cfg["out"]
        work = ROOT / "work/ly" / out.parent.name
        try:
            res = convert(MUTOPIA / cfg["source"], lambda i: out, cfg, keep=work)
            bad += report(res) or not res
            if cfg.get("edit"):  # 修正到底改了哪些音
                plain = dict(cfg, edit=[])
                convert(MUTOPIA / cfg["source"], lambda i: work / f"{out.stem}-原样.mxl", plain, keep=work)
        except Fail as e:
            bad += 1
            print(f"{c}：{e}")
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
