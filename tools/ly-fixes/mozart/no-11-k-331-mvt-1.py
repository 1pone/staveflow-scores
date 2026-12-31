#!/usr/bin/env python3
"""K. 331 第一乐章：Mutopia 上主题和六个变奏是七个 .ly，逐个改错、转换，再接成一个 .mxl。
用法：python3 -I tools/ly-fixes/mozart/no-11-k-331-mvt-1.py"""
import re, shutil, sys, tempfile, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.append(str(ROOT / "tools"))
import ly2mxl as L

NAMES = ["1_tema", "2_var1", "3_var2", "4_var3", "5_var4", "6_var5", "7_var6"]
# 每分钟四分音符数；来源的 MIDI 速度彼此不成比例，不用
TEMPO = [60, 60, 60, 60, 60, 38, 126]
TITLE = "Piano Sonata No. 11 in A major, K. 331 – I. Andante grazioso (Theme and Variations)"
RIGHTS = "Typeset by Stelios Samelis for the Mutopia Project. CC0 1.0"
# (第几段, 原文, 改成, 出现次数)。同一份文件里排版和 MIDI 两个 \score 各写一遍，所以是 2 次
FIX = [
    # 变奏二第 9 小节左手第二组三连音是 A3 B3 D4
    (2, "e'] a[ cis' e'] a[ cis' e']\n          a[ d' fis']", "e'] a[ b d'] a[ cis' e']\n          a[ d' fis']", 2),
    # 变奏二第 16 小节左手最后一个音是 D4
    (2, "e[ a cis'] e[ a cis'] e[ gis b]\n        }\n        << { d'4(", "e[ a cis'] e[ a cis'] e[ gis d']\n        }\n        << { d'4(", 2),
    # 变奏四第 7 小节右手伴随的低音是 F#4（第 15 小节再现处来源就是 fis'）
    (4, "<gis' b'> e' <a' cis''> e' <a' cis''> e' <b' d''> e'", "<gis' b'> e' <a' cis''> e' <a' cis''> fis' <b' d''> fis'", 2),
    # 变奏六第 16 小节左手第 3 拍的和弦：旧全集版印的是两条延音线（A3、E4），来源误作连线
    (6, "<a d' e'>4( <a cis' e'>8) r", "<a~ d' e'~>4 <a cis' e'>8 r", 2),
]


def main():
    work = ROOT / "work/ly/piano-sonatas"
    work.mkdir(parents=True, exist_ok=True)
    measures, base, head = [], 0, None
    with tempfile.TemporaryDirectory() as tmp:
        for k, (name, q) in enumerate(zip(NAMES, TEMPO)):
            stem = f"KV331_1_{name}"
            src = L.MUTOPIA / "ftp/MozartWA/KV331" / stem / f"{stem}.ly"
            text = src.read_text("utf-8").replace("\r\n", "\n")
            for part, old, new, count in FIX:
                if part == k:
                    if text.count(old) != count:
                        sys.exit(f"{stem}：原文出现 {text.count(old)} 次，应为 {count} 次：{old!r}")
                    text = text.replace(old, new)
            patched, out = Path(tmp) / f"{stem}.ly", Path(tmp) / f"{stem}.mxl"
            patched.write_text(text, "utf-8")
            cfg = {"score": 1, "title": TITLE, "composer": "Wolfgang Amadeus Mozart", "rights": RIGHTS,
                   "tempo": [{"measure": 1, "quarter": q}]}
            if L.report(L.convert(patched, lambda i: out, cfg, keep=Path(tmp)), quiet=False):
                sys.exit(1)
            shutil.copyfile(out, work / f"k331-1-{k}.mxl")
            shutil.copyfile(Path(tmp) / f"{stem}.mid", work / f"k331-1-{k}.mid")
            xml = zipfile.ZipFile(out).read("score.xml").decode()
            head = head or xml[:xml.index('<part id="P1">') + len('<part id="P1">')]
            top = 0
            for m in re.findall(r"<measure number=.*?</measure>", xml, re.S):
                n, suffix = re.match(r'<measure number="(\d+)([a-z]*)"', m).groups()
                top = max(top, int(n))
                measures.append(re.sub(r'^<measure number="[^"]*"', f'<measure number="{int(n) + base}{suffix}"', m))
            base += top
    dst = ROOT / "scores/mozart/piano-sonatas/no-11-k-331-mvt-1.mxl"
    L.write_mxl(dst, head + "\n" + "\n".join(measures) + "\n</part></score-partwise>\n")
    print(dst.name, len(measures), "小节")


main()
