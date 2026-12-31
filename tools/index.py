"""由 scores/ 下的 .toml 和 collections.tsv 生成 index.tsv。有问题就报错退出，不写文件。

python3 -I tools/index.py            # 需要 Python 3.11+
python3 -I tools/index.py --check    # 只检查 index.tsv 是不是最新的
"""
import re, sys, tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COLUMNS = ["path", "bytes", "title", "title_zh", "composer", "composer_zh", "collection", "collection_zh",
           "level", "aliases", "license", "credit", "source"]
LICENSE = re.compile(r"Public Domain|CC0 1\.0|CC BY(-SA)? [1-4]\.\d")

names = {}
for l in (ROOT / "collections.tsv").read_text("utf-8").splitlines():
    if l and not l.startswith("#"):
        key, en, zh = l.split("\t")
        names[key] = (en, zh)

rows, errors, drafts = [], [], 0
files = sorted((ROOT / "scores").rglob("*"))
for f in files:
    if f.is_file() and f.suffix not in (".mxl", ".toml") and f.name != ".DS_Store":
        errors.append(f"{f.relative_to(ROOT)}: 多余的文件")
    if f.suffix == ".toml" and not f.with_suffix(".mxl").exists():
        errors.append(f"{f.relative_to(ROOT)}: 没有对应的 .mxl")
for f in files:
    if f.suffix != ".mxl":
        continue
    rel = f.relative_to(ROOT).as_posix()
    try:
        if not re.fullmatch(r"scores/[a-z0-9-]+/[a-z0-9-]+/[a-z0-9-]+\.mxl", rel):
            raise ValueError("路径不合规则")
        m = tomllib.loads(f.with_suffix(".toml").read_text("utf-8"))
        if m["status"] not in ("checked", "draft"):
            raise ValueError("status 只能是 checked 或 draft")
        if not LICENSE.fullmatch(m["license"]):
            raise ValueError(f"许可证不能收：{m['license']}")
        if m["level"] not in (1, 2, 3, 4, 5):
            raise ValueError("level 只能是 1–5")
        _, composer, collection, _ = rel.split("/")
        c, k = names[composer], names[f"{composer}/{collection}"]
        row = [rel, str(f.stat().st_size), m["title"], m["title_zh"], *c, *k, str(m["level"]),
               "; ".join(m.get("aliases", [])), m["license"], m["credit"], m["source"]]
        if m["status"] == "checked" and not m.get("checks"):
            raise ValueError("checked 但没有写 checks")
        if any(re.search(r"[\t\r\n]", x) for x in row):
            raise ValueError("字段里有制表符或换行")
        if m["status"] == "draft":
            drafts += 1
        else:
            rows.append(row)
    except (OSError, KeyError, ValueError) as e:
        errors.append(f"{rel}: {type(e).__name__} {e}")
if errors:
    sys.exit("\n".join(errors))
text = "# Staveflow 官方曲库索引，由 tools/index.py 生成\n" + "".join("\t".join(r) + "\n" for r in [COLUMNS, *rows])
out = ROOT / "index.tsv"
if "--check" in sys.argv:
    if not out.exists() or out.read_text("utf-8") != text:
        sys.exit("index.tsv 不是最新的")
else:
    out.write_text(text, "utf-8")
print(f"{len(rows)} 首，另有 {drafts} 首 draft")
