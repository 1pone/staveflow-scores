# 收录规则

## 能收什么

1. 作品是公版：作曲者（改编曲还有改编者）去世满 70 年。
2. **数字乐谱文件**的许可证允许任何人再分发、修改和商用：公有领域、CC0、CC BY、CC BY-SA。
   带 NC（非商业）或 ND（禁止演绎）的不收，查不到许可证的不收。许可证以来源文件或来源网站自己写的为准，不靠推断。
3. 独奏钢琴，两行谱表。

## 目录和文件名

`scores/<作曲家>/<作品集>/<曲目>.mxl`，只用小写字母、数字和连字符。作品号补足两位；一套超过 9 首的，曲号也补足两位（`op-10-no-03`），排序才对：
`scores/chopin/nocturnes/op-09-no-2.mxl`、`scores/beethoven/piano-sonatas/no-14-op-27-no-2-mvt-1.mxl`。
多乐章的作品每个乐章一个文件。

新的作曲家或作品集要在 `collections.tsv` 里加一行。

## 每份乐谱旁边的 .toml

```toml
title = "Nocturne in E-flat major, Op. 9 No. 2"
title_zh = "降E大调夜曲 Op. 9 No. 2"
aliases = []                    # 俗称，中英文都可以，供搜索用，如 ["Moonlight", "月光"]
level = 4                       # 难度 1–5
license = "CC BY 4.0"           # 只能是 Public Domain、CC0 1.0、CC BY x.0、CC BY-SA x.0
credit = "The Fryderyk Chopin Institute, chopinscores.org"
source = "https://github.com/pl-wnifc/humdrum-chopin-first-editions/blob/main/kern/009-1-KI-002.krn"
edition = "Kistner, Leipzig 1832（初版）"
status = "checked"              # checked 或 draft，见下
checks = ["…做过哪些核对，结果是什么"]
changes = ["第 12 小节左手第 3 拍 c 改为 cis：……依据"]   # 相对来源改了哪些音
issues = []                     # 已知但没解决的问题，写明小节
```

- `checked`：下面"核对"里的每一条都做过，并且没有悬而未决的音符错误。
- `draft`：还有没解决的疑点，或者有没做的核对。`draft` 不进 `index.tsv`，应用里看不到。

拿不准就写 `draft` 并在 `issues` 里说明。宁可少收，不要收错。`checks` 只写真的做过的事。

## 核对

1. `tools/check.py` 通过：能被 Staveflow 导入，每小节时值正确，没有异常音高。
2. 用第二份独立的资料逐音比较过（另一个版本的数字乐谱、来源自带的 MIDI……），差异逐条看过、有结论。
3. 反复、房子、D.C. / D.S. 展开后的演奏顺序正确。
4. 速度合理：Staveflow 按谱上的速度播放，来源没有数值时按常见演奏取近似值，并写进 `changes`。
5. 用 Staveflow 渲染几处（开头、最密的地方、结尾）看过。
