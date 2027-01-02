# 工具说明：把一首 Humdrum 乐谱（NIFC 肖邦初版）转成 .mxl 并核对

LilyPond（Mutopia）来源见 [ly-README.md](ly-README.md)。收录规则见 [CONTRIBUTING.md](../CONTRIBUTING.md)，先读那份。

| 文件 | 用途 |
|---|---|
| `krn2mxl.py` | 转换；用法在文件开头 |
| `fixes/<krn 名>.toml` | 每首的曲目信息和修正。成品的 .mxl 和 .toml 都由它生成，不要手改成品 |
| `check.py` | 检查一份 .mxl，或逐音比较同一首的几个版本；.mxl 来自哪里都行 |
| `mid2mxl.py` | MIDI → 只供比较用的 .mxl |
| `index.py` | 生成 `index.tsv` |
| `align.py` | 把演奏录音的 MIDI 和 .mxl 对齐，找两边不一样的音 |
| `test_krn2mxl.py` | `krn2mxl.py` 的最小例子检查，改了它就跑一遍 |
| `samenotes.py` | 确认 .mxl 和 git 里的版本只差记号，音符一个没变；原来就有的记号少了会列出来 |
| `countmarks.py` | 数来源和成品里各种记号，对不上的列出来：`python3 -I tools/countmarks.py $K` |

Python 3.11+；除 `align.py` 要 numpy 外都只用标准库。下面的命令在仓库根目录运行。

## 准备

`work/` 不入库，中间产物放在 `work/<自己的名字>/`，用完删掉。仓库旁边的 `score-library-work/src/` 放来源：

```sh
L=../score-library-work/src; K=$L/nifc/kern; W=work/waltz; mkdir -p $W
# 没有 $L/nifc 时：git clone --depth 1 https://github.com/pl-wnifc/humdrum-chopin-first-editions $L/nifc
```

`work/bin/staveflow`、`work/bin/snapshot` 是编译好的 Staveflow 和截图程序。`check.py` 会自己设好临时的 `STAVEFLOW_HOME`；手动运行这两个程序时一定要设，不然会写进用户真正的曲库：`export STAVEFLOW_HOME=$PWD/$W/home`。

### 来源的文件名

`028-1-BH-004.krn` = Op. 28，出版社 BH，文件里第 4 首。常见出版社：BH 德国（莱比锡），KI Kistner，Sm / BR / TR / MEI 法国（巴黎），W Wessel（伦敦）。同一首的几个版本号码段写法不同，如 `064-1a-BH-001` 和 `064_1-1-BR-001`；`010_1-6-…` 是 1–6 首。看 `!!!OTL`、`!!!OPS`、`!!!PPR`（出版社）、`!!!OMD`（速度文字）确认是哪首。三行以上谱表的（协奏曲、歌曲、室内乐）不支持。

### 现代版从哪里拿（只用来核对，不收录、不抄进成品）

1. Mutopia，在 `$L/mutopia/ftp/ChopinFF/O<作品号>/`，已克隆。有 O28 全套和部分练习曲、圆舞曲、玛祖卡。
2. Knute Snortum 的 LilyPond，CC BY-SA 4.0，质量最好：`git clone --depth 1 https://github.com/ksnortum/chopin-opus-64 $L/snortum/chopin-opus-64`。有 Op. 12 17 18 19 20 23–31 34 37 38 40 42 47 48 52 54 55 57 58 60 62 64 66 69 70 和 `chopin-b130`。
3. MIDI：`https://huggingface.co/datasets/drengskapur/midi-classical-music/resolve/main/data/chopin-<名>.mid`，如 `chopin-etude_op10_n01`、`chopin-prelude_n04_op28_suffocation`、`chopin-waltz_op64_n1`；文件列表在 `https://huggingface.co/api/datasets/drengskapur/midi-classical-music`。放到 `$L/hfmidi/`。人工录入，偶有错音，只作旁证。

IMSLP 的下载会出人机验证，不要绕；许可证不清楚的文件不要用来凑成品。

```sh
python3 -I tools/ly2mxl.py -o $W $PWD/$L/snortum/chopin-opus-64/waltz-op64-no1.ly   # → $W/waltz-op64-no1-1.mxl
python3 -I tools/ly2mxl.py -o $W ftp/ChopinFF/O28/Chop-28-4/Chop-28-4.ly            # Mutopia 用相对路径
python3 -I tools/mid2mxl.py $L/hfmidi/x.mid $W/x-midi.mxl
```

一个 .ly 里有几个 `\score` 就出几份（`-1`、`-2`…），后面的常是只为 MIDI 展开反复的，失败了也不要紧，用 `-1`。书本版（`-book`）失败就换单曲版，反过来也行。

## 转一首

1. **每个版本都试转**，看来源有多少问题：

   ```sh
   for x in 064-1a-BH-001 064_1-1-BR-001; do python3 -I tools/krn2mxl.py $K/$x.krn $W/$x.mxl --raw; done
   python3 -I tools/check.py $W/064-1a-BH-001.mxl --quiet --krn $K/064-1a-BH-001.krn
   ```

   第二条不经过转换器，直接数 krn 里的音来对照，查转换有没有丢音、错音，也会列出写错位置的附点（`2F.` 应为 `2.F`）。底本一定要跑；多出或少了的音要能用来源的 `!LO:SIC` 更正、琶音倚音或写坏的记号解释。

2. **选底本**：把各版本分别放在第一个，和现代版（放最后，MIDI 再往后）比，选 ★ 行最少的，★ 表示只有第一个和别的都不同。差不多就选转换问题少的。

   ```sh
   python3 -I tools/check.py $W/064-1a-BH-001.mxl --quiet --brief --against $W/064_1-1-BR-001.mxl $W/waltz-op64-no1-1.mxl $W/x-midi.mxl
   ```

   `--brief` 只列底本和现代版不同的行。去掉它能看到全部差异；收尾时要看一遍全部的 ★ 行。小节数不同会自动对齐，只要不是大段缺失就没关系（现代版常把反复写开）。
3. **逐条给结论**，写 `tools/fixes/<底本 krn 名>.toml`（格式见下）。看原文用 `--bar`，会列出行号和拍位；看别的版本用 `check.py x.mxl --bars 12 13`。

   ```sh
   python3 -I tools/krn2mxl.py $K/064-1a-BH-001.krn --bar 51 52
   ```

4. **曲内互查**：`python3 -I tools/check.py x.mxl --twins` 列出只差一两个音的小节。同一段落别处都有升降号、只有一处没有，多半是漏了。
5. **生成成品并检查**，要做到 0 个问题、0 处错误；"留意"逐条看过。再和各版本比一遍：

   ```sh
   python3 -I tools/krn2mxl.py $K/064-1a-BH-001.krn && python3 -I tools/check.py scores/chopin/waltzes/op-64-no-1.mxl
   ```

   有钢琴演奏录音的 MIDI（如 MAESTRO）时可以再对一遍。演奏只作旁证，它和谱不一样的地方回到扫描上下结论。演奏者不弹反复时加 `--no-repeats`。

   ```sh
   python3 -I tools/align.py x.mxl 演奏1.mid 演奏2.mid
   python3 -I tools/align.py x.mxl 演奏1.mid 演奏2.mid --show 12 13
   ```

6. **看演奏顺序**：检查输出里的"演奏顺序 1–36 21–35 37–125"要和谱面的反复、房子、D.C.、Fine 对得上。
7. **看渲染**：开头、最密处、改过的地方、换谱号处、结尾。参数是第几秒，`--bars` 会告诉你某小节从第几秒起。输出 PNG（和一个 .wav），直接打开图看，看完都删。

   ```sh
   W=1800 H=600 SECS=0.1 STAVEFLOW_HOME=$PWD/work/home work/bin/snapshot 成品.mxl $W/s 0 12.5 40
   ```

8. 写好 `checks`，只写真的做过的事，重新生成，提交。还有没解决的疑点就标 `draft` 并写进 `issues`。

### 怎么判断

| 情况 | 处理 |
|---|---|
| 只有底本不同，别的版本都一致 | 改成一致的，`why` 写"德国初版、现代版和 MIDI 都是…" |
| 几种初版互不相同 | 取和现代版一致的那个 |
| 初版都一致，只有现代版不同 | 照初版，写进 `checks`。但初版明显漏了升降号时要改，至少有两样依据：相同段落、和声、另一只手同时响的音、两份现代版 |
| 只有时值写法不同（长音写成附点还是另加声部，听起来几乎一样） | 不改 |
| 只有一种初版 | 用现代版和 MIDI；都没有就靠 `--twins` 和和声，如实写，有疑点标 `draft` |

速度：来源有节拍器数值（`!!!OMD` 或 `*MM`）就照用，注意附点四分 = 50 要写成 75，录入的 `*MM` 有写错的。没有数值按常见演奏取，在 `changes` 里说明。曲中有 Più lento、Agitato、Tempo primo 也要各给一个速度。

## 修正文件

真实例子（`fixes/037-1a-TR-002.toml`，有删节）：

```toml
out = "nocturnes/op-37-no-2"             # scores/chopin/ 下的路径，不带后缀；新作品集先在 collections.tsv 加一行
title = "Nocturne in G major, Op. 37 No. 2"
title_zh = "G大调夜曲 Op. 37 No. 2"
aliases = []                             # 可省
level = 5
edition = "Troupenas, Paris 1840（法国初版）"
status = "checked"
tempo = { 1 = 108 }                      # 小节号 = 每分钟四分音符数；小节中间写 "48+1.5" = 40；弱起小节是 0。来源有正确的 *MM 时可省
changes = ["速度：来源只有 Andantino，按常见演奏取 ♩=108（附点四分音符 72）"]   # 修正条目会自动列进去，这里只写其余的
fix = [
  { bar = 12, hand = "RH", at = 0.5, note = "F#6", to = "F6", why = "@v" },
  { bar = 22, hand = "RH", at = 2, add = "D4", grace = true, why = "@g" },
  { bar = 40, hand = "LH", at = 0, note = "E3", tie = true, why = "@t" },
  { bar = 91, hand = "RH", at = 2.5, note = "G#3", staff = "LH", why = "这个音连到下一小节左手的 G#3，放在同一行谱表才能接上，不会重弹" },
  { line = 256, find = "8e])", replace = "8e)", note = "右手 @0 E4 前面没有延音线", why = "录入时把弧线当成了延音线" },
]
checks = [
  "和德国初版（Breitkopf & Härtel）的录入逐音比较，差异逐条看过",
  "用 Staveflow 渲染看过第 20–22、46–49 小节",
]
issues = []                              # 可省
[allow]
473 = "两个音的时值本来就不同"            # krn 行号 = 为什么这条转换问题无害
[why]                                    # 几条共用的依据，用 why = "@v" 引用
v = "德国初版、现代版和 MIDI 都是这样"
g = "倚音 D4、E4 漏录：德国初版、现代版和 MIDI 都有"
t = "德国初版和现代版都连着；同类的长低音都是两小节一条"
```

每条修正都必须有 `why`。`bar` 是成品的小节号，`at` 是从小节开头数的四分音符数（从 0 起，6/8 的第二个八分是 0.5，三连音写 0.333），`hand` 是谱表（RH 上行，LH 下行），音名 C4 = 中央 C，如 `F#5`、`Bb3`、`Abb2`。

| 写法 | 作用 |
|---|---|
| `note = "A4", to = "Ab4"` | 换音，延音线后面的同音一起换 |
| `note = "A4", to = ""` | 删掉；加 `hide = true` 连休止符也不留 |
| `add = "E4", dur = 2` | 补音，`dur` 是拍数 |
| `note = "A4", dur = 1.5` | 改时值 |
| `note = "A4", tie = true` / `false` | 和后面的同音连 / 不连；换了写法的同一个音（Ab4→G#4）也能连 |
| `note = "A4", staff = "LH"` | 移到另一行谱表 |
| `grace = true` | 上面几种用在倚音上；补倚音默认排在最后，`first = true` 排在最前 |
| `nth = 2` | 同一处有两个同名音时选第几个（写了 `dur` 时按时值从长到短数） |
| `spread = 1` | 把 `at` 处的一串倚音写成匀速的音，占 `at` 前面 1 拍，同声部的长音相应缩短；`before = 0.5` 再提前半拍结束，写成负数就从 `at` 之后开始，如 `spread = 2, before = -2`；`keep = true` 长音不动 |
| `line = 256, find = …, replace = …, note = "改了什么"` | 改原文的一行，`find` 要正好出现一次。`line = [a, b]` 是一段，`regex = true` 用正则；`replace` 里写 `\n` 会插入新行 |

原文用 `!!!RDF**kern: > = above` 标出印在另一行谱表的音，默认仍留在录入的那行。整段旋律写错了行时用 `cross = [[起小节, 止小节, "依据"]]`（和 `fix` 并列）把这些小节里带标记的音移过去，见 `061-1-BH`。

草稿：`check.py 底本.mxl --against 别版.mxl 现代版.mxl --draft` 会把"别的版本一致、只有底本不同"的地方写成条目，每条都要自己看过、补上 `why`。

## 来源里常见的问题

- **漏升降号**，最多。临时记号带 `y`（`4F-y`）的意思是初版没有印、录入者推的，常按别的八度推，和现代版不一致时按谱面读；`X` 是初版印出来的。
- **该还原没还原**：初版在一小节里换了和声却没印还原号，录入照规则管到小节末。
- **弧线录成延音线，或反过来**：检查报"没有接上的音"。
- **延音线跨谱表**：Staveflow 只在同一行谱表里接，另一行会重弹，用 `staff` 移过去。
- **长音后接一串用延音线连着的倚音**，实际是琶音。整串都连进和弦时自动改成琶音记号；只有一部分连着时要手工改行，见 `037-1a-TR-002` 第 119 小节。
- **华彩写成倚音**：Staveflow 一处最多响 12 个，两只手的倚音会同时响，用 `spread`，见 `027-1e-W-002`、`037-1-BH-001`。
- **漏附点、漏三连音记号**：报"小节长 5.5 拍"，用 `line = [a, b]` 加正则改时值，如把 `(?<![\d.])16(?!\d)` 换成 `24`（十六分三连音）。
- **附点写在音名后面**（`2F.`、`2r.`）：会读成没有附点，按行修正改成 `2.F`。`check.py --krn` 会列出来。
- **来源的 `!LO:SIC` 更正**自动套用，但它也只是录入者的意见：和别的版本都不同时（★ 行）照样要查，`checks` 里不要笼统写“都吻合”。
- **漏音名**：报"看不懂的音“4”"，对照别的版本补，或改用另一个底本。
- **某行列数不对**：多半是 `*v *v` 合错了声部，如 `*v *v * *` 应为 `* *v *v *`（中间是制表符）。
- **演奏顺序和来源的 `*>[…]` 不同**：来源的顺序表或反复记号有一处错。看谱面决定，用按行修正改 `*>[…]` 那行或小节线。D.C. / D.S. 之后 Staveflow 不再反复，直接走第二个房子，顺序表要写成 `…,B,C,C2`。
- 八度记号里的音在原文中已经是实际音高，不用再移。

## 记号

连线、指法、装饰音、琶音、奏法、延长号、渐强渐弱的楔形、各种文字都从来源照搬，不补不猜。读法以 Humdrum 的定义为准，来源没说清的按 verovio，录入者是用它校看的：

- **连线**：`(` `)` 按一列里的先后嵌套配对，`&` 的另配一层，`N(` `N)` 可以跨谱表。上下方向只在来源写了 `>` `<` 时写出。一头落在休止上的，挪到里面最近的音。
- **装饰音**：大写全音，小写半音。算出的辅助音和调号或小节里前面的升降号不一样时，写出升降号；修正只改了这个音的升降号时，辅助音仍是来源那个。`TT` 带波浪线，`TTT` 是前一个颤音的延续，不另写颤音记号。`M` 是没有竖线的短颤，即 MusicXML 的 `inverted-mordent`。
- **琶音**：`:` 每行谱表各一条，`::` 两行共一条。
- **指法**：来源只写了谱表和时刻，同一刻的几个数字按手形分给和弦里的音（右手由低到高是小号到大号，左手相反）。一个音上写两个数字（`45`）是换指。
- **渐强渐弱**：`<`…`[`、`>`…`]` 是楔形；没有收尾的，或 `!LO:HP` 带 `t=` 的，原谱印的是字，写什么字看 `t=`，没有就看文件末尾的 `!!!RDF**dynam`，再没有就是 verovio 缺省的 *cresc.* / *decresc.*。
- **力度文字**：除了上面那种，还有 `!LO:TX` 里的 *smorz.*、*sotto voce*、*calando* 等，写成 `<words>`；来源写了虚线到哪里（收尾或 `dur=`）才写 `<dashes>`。录入者注的“dynamics with extention lines”是说明，不重复收；有这种说明而力度列里没写明是字的，改成文字，不画楔形。拆开的音节（`cres-cen-do`）拼回一个词。“sempre”“poco”“a”“poco”单独成条的，后面接着强弱的算力度文字。
- **速度、表情文字**：`!LO:TX` 里其余的（*rit.*、*dolce*、*legato*、*ten.*、*m. d.*），连同 `!!!OMD` 的速度标题（曲中也有），只写显示用的 `<words>`，不动速度。字体照来源的 `i`、`B`、`Bi`：带 `i` 的写斜体；没写或只写 `B` 的，速度标题和段落名（*a tempo*、*Più lento*、*Trio*，见 `HEADING`）写粗体，表情一律斜体。标题没写方向的放上方。同一处的几行 `!!!OMD` 合成一句，节拍器数值去掉。
- **不收的文字**：`t=P`（录入者的 problem 标记）、*loco*、*Fine*、*D.C.*、*V. S.*、单独的数字和力度字母、房子编号、曲号曲名、录入者的说明，规则在 `UNSAID`；每首没收的用 `-v` 看，全部的由 `countmarks.py` 列在最后。来源的拼写照录；同曲别的版本能证明是录入笔误的，用 `line` 改，写明依据。
- **漏印的力度字母**：上面这些不补，力度字母（`pp`、`f` 等）可以补，但要有依据：另外两种早期印本（初版、米库利版）都有；或另一种早期印本有，本版的平行段落或现代版也有；或平行段落一模一样，只有这里漏了。只有一种版本有、本版自己写了别的（*dim.*、*dolce*、*sotto voce*）、或整首记号疏密本来就不同的，是版本差异，不补。现代版只作旁证。补之前看到下一个力度为止：新的级别会一直延续，别的版本在中间又换了级别，就要一起补，没有依据一起补就都不补。写法是用 `line` 改力度列那一格，`why` 里写明依据。

配不上对的、挂在被修正删掉的音上的，转换时打印成“记号没转：…”，不算问题。修正只改音高、时值、谱表时记号跟着走；用 `line` 改原文时要自己留住记号。

## 谱号

换在小节开头的谱号必须写在**前一小节末尾**，写在小节开头 Staveflow 不画。`krn2mxl.py` 已经这样输出（反复、房子、D.C. 交界处除外），`check.py` 会把写在开头的列进"留意"。

## 提交

```sh
git add tools/fixes/<自己的>.toml scores/chopin/waltzes/<自己的>.*
git commit -m "Chopin waltzes: Op. 64 No. 1" -- 上面这些路径
```

- 只 add、只 commit 自己的路径；遇到 `index.lock` 等几秒重试。不要 push。
- 内容里不能有本机路径、用户名、邮箱。
- 单独工作时先运行 `python3 -I tools/index.py` 并一起提交 `index.tsv`。**几个人同时工作时不要动 `index.tsv`**，由协调的人最后统一生成；别人写了一半的曲子会让它报错。
- `collections.tsv` 只加自己的行。

### 要改 krn2mxl.py 或 check.py 时

1. 先确认不是来源的问题。能用修正文件解决的，不改工具。
2. 改之前看 `git status`：文件有别人没提交的改动就等一下再改。只改必要的几行，不整理、不改名、不改默认行为；改完马上验证、马上提交，不要留在工作区。
3. 提交前跑 `python3 -I tools/test_krn2mxl.py`，再把已收录的全部重转，成品必须没有变化（只改记号时，音符必须没有变化）：

   ```sh
   for t in tools/fixes/*.toml; do python3 -I tools/krn2mxl.py $K/$(basename $t .toml).krn | tail -1; done
   git status --short scores        # 除了自己正在做的，不应该有别的
   python3 -I tools/samenotes.py    # 改了记号时：音符要全部相同
   python3 -I tools/countmarks.py $K
   python3 -I tools/check.py scores/chopin/*/*.mxl --quiet | grep 处错误
   ```

   有变化就看是不是本来就该变（比如修了一个真正的错）：用 `git show HEAD:<路径> > 旧.mxl`，再 `check.py 新.mxl --against 旧.mxl`。说不清就撤回。
4. 提交信息写明改了什么、为什么。
