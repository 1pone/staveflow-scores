#!/usr/bin/env python3
"""重新生成之后检查音符有没有变：逐份和 git 里的旧版比，除了连线、指法、装饰音、琶音、奏法、延长号、渐强渐弱、力度文字，
其他一切（音高、时值、声部、延音线、符杠、踏板、速度、力度、反复……）必须逐元素相同，位置也相同。

python3 -I tools/samenotes.py                       # 全部 .mxl 和 HEAD 比
python3 -I tools/samenotes.py --base main scores/bach scores/x/y.mxl
旧版里本来就有的记号如果少了，单独列出来。有音符不同的退出码是 1。
"""
import collections, io, subprocess, sys, xml.etree.ElementTree as ET, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GROUPS = {"technical": {"fingering"}, "ornaments": None, "articulations": None}  # None：里面的全算
MARKS = {"slur", "arpeggiate", "fermata"}


def root_of(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        name = ET.fromstring(z.read("META-INF/container.xml")).find(".//rootfile").get("full-path")
        return ET.fromstring(z.read(name))


def flat(e):
    return (e.tag, tuple(sorted(e.attrib.items())), (e.text or "").strip(), tuple(flat(c) for c in e))


def strip(e):
    """从一个元素里拿掉记号，返回 (剩下的内容或 None, 拿掉的记号)。"""
    marks = []
    for n in e.findall("notations"):
        for c in list(n):
            if c.tag in MARKS:
                marks.append(c.tag)
                n.remove(c)
            elif c.tag in GROUPS:
                for x in list(c):
                    if GROUPS[c.tag] is None or x.tag in GROUPS[c.tag]:
                        marks.append(x.tag)
                        c.remove(x)
                if not len(c):
                    n.remove(c)
        if not len(n):
            e.remove(n)
    if e.tag == "direction":
        text = e.find("sound") is None and e.find("direction-type/words") is not None  # 速度、D.C.、Fine 的文字都带 <sound>，不放过
        for t in e.findall("direction-type"):
            for w in t.findall("wedge") + t.findall("dashes") + (t.findall("words") + t.findall("dynamics") if text else []):
                marks.append(f"{w.tag} {w.get('type')}" if w.get("type") else w.tag)
                t.remove(w)
            if not len(t):
                e.remove(t)
        if e.find("direction-type") is None:
            return None, marks
    return flat(e), marks


def read(data):
    """→ (逐元素的列表, 记号列表)。backup / forward 换算成每个元素的位置：多写一个渐强记号只会多出来回移动，不算不同。"""
    root, seq, marks = root_of(data), [], collections.Counter()
    for c in root:
        if c.tag != "part":
            seq.append((None, None, flat(c)))
    for part in root.findall("part"):
        for i, m in enumerate(part.findall("measure")):
            at = last = 0
            seq.append((i, 0, ("measure", tuple(sorted(m.attrib.items())))))
            for e in m:
                if e.tag in ("backup", "forward"):
                    at += int(e.findtext("duration")) * (1 if e.tag == "forward" else -1)
                    continue
                here = last if e.find("chord") is not None else at
                if e.tag == "note" and e.find("chord") is None and e.find("grace") is None:
                    last, at = at, at + int(e.findtext("duration") or 0)
                elif e.tag == "note" and e.find("chord") is None:
                    last = at
                x, k = strip(e)
                marks.update(k)
                if x:
                    seq.append((i, here, x))
            seq.append((i, at, "end"))
    return seq, marks


def main():
    a, base = sys.argv[1:], "HEAD"
    if a[:1] == ["--base"]:
        base, a = a[1], a[2:]
    files = []
    for p in map(lambda x: Path(x).resolve(), a or [ROOT / "scores"]):
        files += sorted(p.rglob("*.mxl")) if p.is_dir() else [p]
    same = new = bad = byte = 0
    for p in files:
        name = p.relative_to(ROOT).as_posix()
        r = subprocess.run(["git", "-C", str(ROOT), "show", f"{base}:{name}"], capture_output=True)
        if r.returncode:
            new += 1
            print(f"{name}：旧版里没有")
            continue
        data = p.read_bytes()
        if data == r.stdout:
            same, byte = same + 1, byte + 1
            continue
        (x, k), (y, l) = read(r.stdout), read(data)
        if gone := k - l:
            print(f"{name}：旧版已有的记号少了 {dict(gone)}（旧 {dict(k)}）")
        if x == y:
            same += 1
            continue
        bad += 1
        i = next((i for i, (u, v) in enumerate(zip(x, y)) if u != v), min(len(x), len(y)))
        print(f"{name}：不同！第 {i} 个元素起，旧 {len(x)} 个新 {len(y)} 个\n  旧 {x[i:i + 1]}\n  新 {y[i:i + 1]}")
    print(f"比较 {len(files)} 份：音符相同 {same}（其中文件完全没变 {byte}），不同 {bad}，旧版没有 {new}")
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
