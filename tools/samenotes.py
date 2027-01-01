"""重新生成之后必跑：和 git 里的旧版逐元素比较，除了记号以外必须完全相同。只用标准库。

python3 -I tools/samenotes.py                       # 比较 scores/chopin 下全部 .mxl 和 HEAD 里的旧版；有不同时退出码为 1
python3 -I tools/samenotes.py --rev 79e1483 a.mxl   # 和指定版本比，只比这几份
python3 -I tools/samenotes.py --marks               # 另外列出原来就有的记号（装饰音、奏法、琶音、延长号）变了什么

记号是指：连线、指法、装饰音、琶音、奏法、延长号、渐强渐弱。backup / forward 只是换个写法，按合起来的位移比较。
"""
import argparse, io, subprocess, sys, zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MARKS = {'slur', 'technical', 'ornaments', 'arpeggiate', 'articulations', 'fermata'}


def score(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return ET.fromstring(z.read(ET.fromstring(z.read('META-INF/container.xml')).find('.//{*}rootfile').get('full-path')))


def plain(root):
    """[(位置, 元素)]：去掉记号，位移合并。"""
    out = []
    for e in root:
        if e.tag != 'part':
            out.append(('', ET.tostring(e)))
            continue
        for m in e:
            out.append((m.get('number'), str(sorted(m.attrib.items()))))
            jump = 0
            for x in m:
                if x.tag in ('backup', 'forward'):
                    jump += int(x.findtext('duration')) * (1 if x.tag == 'forward' else -1)
                    continue
                if x.tag == 'direction' and x.find('direction-type/wedge') is not None:
                    continue
                for n in x.findall('notations'):
                    for y in [y for y in n if y.tag in MARKS]:
                        n.remove(y)
                    if not len(n):
                        x.remove(n)
                out.append((m.get('number'), f'{jump} '.encode() + ET.tostring(x)))
                jump = 0
            out.append((m.get('number'), f'{jump} 小节结束'))
    return out


def marks(root):
    """[(小节, 谱表, 声部, 第几个音, 记号)]：只看旧版也会写的种类。琶音只看有没有，不看编号。"""
    out = Counter()
    for m in root.iter('measure'):
        at = Counter()
        for n in m.iter('note'):
            where = n.findtext('staff'), n.findtext('voice')
            if n.find('chord') is None:
                at[where] += 1
            for tag in ('ornaments/*', 'articulations/*', 'arpeggiate', 'fermata'):
                for x in n.findall('notations/' + tag):
                    if x.tag not in ('accidental-mark', 'wavy-line'):
                        out[m.get('number'), *where, at[where], x.tag + (' ' + x.get('type') if x.get('type') else '')] += 1
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('files', nargs='*')
    ap.add_argument('--rev', default='HEAD')
    ap.add_argument('--marks', action='store_true')
    a = ap.parse_args()
    files = [Path(f).resolve() for f in a.files] or sorted((ROOT / 'scores' / 'chopin').rglob('*.mxl'))
    same = bad = new = 0
    for f in files:
        name = f.relative_to(ROOT).as_posix()
        old = subprocess.run(['git', '-C', str(ROOT), 'show', f'{a.rev}:{name}'], capture_output=True)
        if old.returncode:
            new += 1
            print(f'{name}：旧版里没有')
            continue
        x, y = score(old.stdout), score(f.read_bytes())
        if a.marks:
            p, q = marks(x), marks(y)
            for s, diff in (('去掉', p - q), ('加上', q - p)):
                for (bar, st, voice, i, tag), k in sorted(diff.items(), key=lambda d: (int(d[0][0]), d[0][1:])):
                    print(f'{name} 第 {bar} 小节 谱表 {st} 声部 {voice} 第 {i} 个：{s} {tag}' + (f' ×{k}' if k > 1 else ''))
        p, q = plain(x), plain(y)
        if p == q:
            same += 1
        else:
            bad += 1
            i = next((i for i, (u, v) in enumerate(zip(p, q)) if u != v), min(len(p), len(q)))
            print(f'{name}：不同，从第 {(p + q)[i][0]} 小节起\n  旧 {p[i:i + 1]}\n  新 {q[i:i + 1]}')
    print(f'{len(files)} 份，相同 {same}，不同 {bad}' + (f'，没有旧版 {new}' if new else ''))
    sys.exit(bad > 0)


if __name__ == '__main__':
    main()
