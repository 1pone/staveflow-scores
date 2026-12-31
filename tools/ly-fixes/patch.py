#!/usr/bin/env python3
"""源文件里要改的文字出现不止一次时用（排版和 MIDI 两个 \\score 各写一遍），ly2mxl.py 的 [[edit]] 只接受正好一次。
配置和 ly2mxl.py 的一样，[[edit]] 多两项：count（应出现的次数，默认 1）、regex（old 是正则，new 里可用 \\1）；
old 按原文件写（convert-ly 之前）。
用法：python3 -I tools/ly-fixes/patch.py tools/ly-fixes/<作曲家>/<曲目>.toml"""
import re, shutil, sys, tempfile, tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "tools"))
import ly2mxl as L


def main(path):
    cfg = tomllib.loads(Path(path).read_text("utf-8"))
    src = L.MUTOPIA / cfg["source"]
    out = ROOT / cfg["out"]
    work = ROOT / "work/ly" / out.parent.name
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp) / "src"
        shutil.copytree(src.parent, d)
        for e in cfg.pop("edit", []):
            files = [p for p in d.rglob("*ly") if re.search(e["old"] if e.get("regex") else re.escape(e["old"]), p.read_text("utf-8").replace("\r\n", "\n"))]
            texts = [p.read_text("utf-8").replace("\r\n", "\n") for p in files]
            pat = e["old"] if e.get("regex") else re.escape(e["old"])
            found = sum(len(re.findall(pat, t)) for t in texts)
            if found != e.get("count", 1):
                sys.exit(f"原文出现 {found} 次，应为 {e.get('count', 1)} 次：{e['old']!r}")
            for p, t in zip(files, texts):
                new = e["new"] if e.get("regex") else e["new"].replace("\\", "\\\\")
                p.write_text(re.sub(pat, new, t), "utf-8")
        sys.exit(1 if L.report(L.convert(d / src.name, lambda i: out, cfg, keep=work)) else 0)


main(sys.argv[1])
