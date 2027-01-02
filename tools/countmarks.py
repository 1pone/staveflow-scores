"""数记号：来源里写了多少、成品里有多少，差的由转换器说明去向。只用标准库。

python3 -I tools/countmarks.py ../score-library-work/src/nifc/kern            # 全部有修正文件的曲子，列出对不上的和总数；对不上时退出码为 1
python3 -I tools/countmarks.py ../score-library-work/src/nifc/kern 028-1-BH-003 -v   # 只数这几首，列出每首的各项

来源直接按列数原文里的字符，不经过转换器的配对；"没转"取自转换器的说明。修正文件、来源的 SIC 更正改掉的另算一项。
"""
import argparse, importlib.util, re, sys, tomllib, zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('krn2mxl', Path(__file__).with_name('krn2mxl.py'))
krn2mxl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(krn2mxl)
SIGNS = {"'": 'staccato', '^': 'accent', '~': 'tenuto', '`': 'staccatissimo'}


def source(lines):
    out, kinds = Counter(), []
    for l in lines:
        out['其他文字'] += bool(re.match(r'!!!OMD:\s*\S', l or ''))  # 速度标题
        for t in l.split('\t') if l and l[0] == '!' and l[:2] != '!!' else ():  # 说明“dynamics with extention lines”的字在力度列里，不算
            m = re.match(r'!LO:TX:(?:.*:)?t=([^:]+)', t)
            if m and ':problem:dynamic' not in t:
                x = krn2mxl.tidy(m[1])
                out['力度文字'] += bool(krn2mxl.LOUDNESS.search(x) or re.match('sempre piu p', x))  # “sempre pp”只剩“sempre”，算其他文字
            m = re.match(r'!LO:(?:TX|DY):(?:.*:)?t=([^:]*)', t)
            x = krn2mxl.tidy(m[1]) if m else ''
            out['其他文字'] += x not in ('', 'P') and ':problem:dynamic' not in t and not krn2mxl.LOUDNESS.search(x) and not re.match('sempre piu p', x)
        if not l or l[0] == '!':
            continue
        c = l.split('\t')
        if l.startswith('**'):
            kinds = c
            continue
        if l[0] == '*':
            new, i = [], 0
            while i < len(c):
                if c[i] == '*^':
                    new += [kinds[i]] * 2
                elif c[i] == '*v':
                    while i + 1 < len(c) and c[i + 1] == '*v' and kinds[i + 1] == kinds[i]:
                        i += 1
                    new.append(kinds[i])
                elif c[i] != '*-':
                    new.append(kinds[i])
                i += 1
            kinds = new
            continue
        if l[0] == '=':
            continue
        for kind, t in zip(kinds, c):
            if kind == '**kern':
                out['连线起点'] += t.count('(')
                for p in t.split(' '):
                    if 'r' in p:
                        continue
                    for m in re.findall(r'[Tt]+|[MmWw]+|[Ss$]+', p):
                        if len(m) < 3:
                            out['颤音' if m[0] in 'Tt' else '回音' if m[0] in 'Ss$' else '波音'] += 1
                for ch, name in SIGNS.items():
                    out[name] += ch in t
                out['琶音'] += ':' in t
                out['延长号'] += ';' in t
            elif kind in ('**dynam', '**fing') and t != '.':
                out['渐强渐弱'] += len(re.findall('[<>]', t))
                out['指法'] += len(re.findall('[1-5]', t))
    return out


def product(path):
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read('score.xml'))
    out = Counter()
    chord = []
    for n in root.iter('note'):
        has = lambda t: n.findall('notations/' + t)
        out['连线起点'] += sum(x.get('type') == 'start' for x in has('slur'))
        out['连线收尾'] += sum(x.get('type') == 'stop' for x in has('slur'))
        out['颤音'] += len(has('ornaments/trill-mark'))
        out['波浪线'] += sum(x.get('type') == 'start' for x in has('ornaments/wavy-line'))
        out['波音'] += len(has('ornaments/mordent')) + len(has('ornaments/inverted-mordent'))
        out['回音'] += len(has('ornaments/turn')) + len(has('ornaments/inverted-turn'))
        out['装饰音的升降号'] += len(has('ornaments/accidental-mark'))
        out['指法'] += len(has('technical/fingering'))
        out['延长号'] += len(has('fermata'))
        for name in SIGNS.values():
            out[name] += len(has('articulations/' + name))
        # 一个和弦里的琶音算一个
        now = (chord[0] if n.find('chord') is not None else 0), bool(has('arpeggiate'))
        out['琶音'] += now[1] and not now[0]
        chord = [now[0] or now[1]]
    out['渐强渐弱'] = sum(x.get('type') != 'stop' for x in root.iter('wedge'))
    words = [x for e in root.iter('direction') if e.find('sound') is None and (x := ' '.join(x.text for x in e.findall('direction-type/words')))]
    out['力度文字'] = sum(bool(krn2mxl.LOUDNESS.search(x) or re.search('sempre piu$|\\bcre$', x)) for x in words)
    out['其他文字'] = len(words) - out['力度文字']
    out['其中粗体的标题'] = sum(x.get('font-weight') == 'bold' for x in root.iter('words'))
    out['文字的虚线'] = sum(x.get('type') == 'start' for x in root.iter('dashes'))
    out['文字的虚线收尾'] = sum(x.get('type') == 'stop' for x in root.iter('dashes'))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('kern')
    ap.add_argument('names', nargs='*')
    ap.add_argument('-v', action='store_true')
    a = ap.parse_args()
    total, pieces, bad, unsaid = Counter(), Counter(), 0, {}
    for path in sorted((ROOT / 'tools' / 'fixes').glob('*.toml')):
        name = path.stem
        if a.names and name not in a.names:
            continue
        fix = tomllib.loads(path.read_text('utf-8'))
        krn = Path(a.kern, name + '.krn')
        k = krn2mxl.Krn(krn, fix)
        raw, text, got = source(krn.read_text('utf-8').splitlines()), source(k.text), product(ROOT / 'scores' / 'chopin' / (fix['out'] + '.mxl'))
        lost = Counter()
        for ln, kind, msg in k.lost:
            lost[{'连线': '连线起点'}.get(kind, kind)] += not ('收尾' in msg and '没有起点' in msg or kind == '渐强渐弱' and '没有起点' in msg)
        printed = sum(hasattr(w, 'hair') or getattr(w, 'note', False) for w in k.words)  # 力度列里的 < >，原谱印的是字
        lost['渐强渐弱'] += printed + sum(getattr(w, 'note', None) is False for w in k.words)
        raw['力度文字'] += printed
        text['力度文字'] += printed
        for _, x, why in k.unsaid:
            lost['其他文字'] += 1
            unsaid.setdefault(why, Counter())[x] += 1
        raw['琶音'] += (rolled := sum('改成琶音记号' in m for _, m in k.info))  # 写开的琶音（连进和弦的一串倚音）改成的
        text['琶音'] += rolled
        for key in ('颤音', '波音', '回音', '连线起点', '指法', '渐强渐弱', '力度文字', '其他文字', '琶音', '延长号', *SIGNS.values()):
            left = text[key] - got[key] - lost[key]
            if left or a.v and raw[key]:
                bad += bool(left)
                print(f'{name} {key}：来源 {raw[key]}，修正后 {text[key]}，成品 {got[key]}，没转 {lost[key]}' + (f'，对不上 {left:+d}' if left else ''))
            total['来源', key] += raw[key]
            total['没转', key] += lost[key]
        if got['连线起点'] != got['连线收尾']:
            bad += 1
            print(f'{name} 连线起点 {got["连线起点"]}、收尾 {got["连线收尾"]}')
        if got['文字的虚线'] != got['文字的虚线收尾']:
            bad += 1
            print(f'{name} 文字的虚线起 {got["文字的虚线"]}、止 {got["文字的虚线收尾"]}')
        for key, v in got.items():
            total['成品', key] += v
            pieces[key] += v > 0
    for key in pieces:
        print(f'{key}：来源 {total["来源", key] or "—"}，没转 {total["没转", key]}，成品 {total["成品", key]}，{pieces[key]} 首')
    for why, c in unsaid.items():
        print(f'没收的文字 {sum(c.values())}，{why}：' + ' | '.join(f'{x}×{n}' if n > 1 else x for x, n in c.most_common(12)) + (' …' if len(c) > 12 else ''))
    sys.exit(bad > 0)


if __name__ == '__main__':
    main()
