# LilyPond 源文件 → .mxl

给 Mutopia 上的 `.ly` 用。语法全部交给真正的 lilypond 展开，再把导出的音写成 MusicXML。

| 文件 | 用途 |
|---|---|
| `ly2mxl.py` | 转换 |
| `ly-export.ily` | 由 ly2mxl.py 载入 lilypond，导出音、谱号、反复、力度、连线和各种记号 |
| `ly-fixes/<作曲家>/<曲目>.toml` | 每首的转换配置和修正 |
| `test_ly2mxl.py` | 文字部分的最小例子检查，改了转换就跑一遍 |
| `samenotes.py` | 重新生成之后查音符有没有变：和 git 里的旧版逐元素比，只放过连线、指法、力度文字等记号 |
| `lycheck.py` | 和 MIDI 或另一份 .mxl 逐音比较 |
| `ly-play/` | lycheck.py 用的小程序：用 Staveflow 自己的代码读 .mxl，列出实际发声的音 |

## 准备（只做一次）

工作目录默认是本仓库旁边的 `score-library-work`，可用环境变量 `SCORE_LIBRARY_WORK` 改。里面要有：

- `lilypond/lilypond-2.26.0/`：官方独立压缩包，解开就能用
- `src/mutopia/`：`git clone --depth 1 https://github.com/MutopiaProject/MutopiaProject`

`lyplay` 的编译（Staveflow 的源码放在本仓库旁边）：

    cargo build --release --manifest-path tools/ly-play/Cargo.toml --target-dir /tmp/lyplay
    cp /tmp/lyplay/release/lyplay work/bin/ && rm -r /tmp/lyplay

## 转一首

1. 试转，看有几个 `\score`、有什么警告：

       python3 -I tools/ly2mxl.py -o work/ly-try ftp/BeethovenLv/O27/moonlight/moonlight-lys/moonlight1-a4.ly

   每个 `\score` 得到 `名-N.mxl`、`名-N.mid`（按书写顺序）、`名-N.unfold.mid`（反复展开）。两份 MIDI 由 lilypond 自己生成，不经过导出器。
2. 写配置 `tools/ly-fixes/<作曲家>/<曲目>.toml`，再转：

       python3 -I tools/ly2mxl.py tools/ly-fixes/beethoven/no-14-op-27-no-2-mvt-1.toml

   .mxl 写到 `out`；MIDI 放在 `work/ly/<作品集>/`；有 `[[edit]]` 时那里还有一份没修正的 `…-原样.mxl`。

转一首最多用 2 GB 内存、180 秒，超过就强行结束（退出码 137），可用环境变量 `LY2MXL_GB`、`LY2MXL_SECONDS` 改。不要把 ly2mxl.py 复制到别处用：旧的副本没有这个保护，有一份曾经把电脑的内存吃光。

## 配置

```toml
source = "ftp/…/x.ly"            # 相对 src/mutopia
score = 1                        # 第几个 \score，只有一个时可省
out = "scores/…/x.mxl"
title = "…"
composer = "…"
rights = "Typeset by … for the Mutopia Project. CC BY-SA 2.5"

# 以下都可省
version = "2.10.0"               # 源文件没写 \version 时
staves = { up = 1, down = 2 }    # 谱表名 → 第几行，自动判断不对时
hidden = "keep"                  # 保留隐藏的音头（默认去掉，只画延音线的除外）
cadenza = { limit = 8, scale = "1/2" }   # 多于 limit 个的一串倚音写成占时值的音，长度乘 scale；false 关掉

[[edit]]                         # 改源文件的文字；old 是 convert-ly 之后的样子，必须正好出现一次
old = '''cis |'''
new = '''cis2 s2 |'''
why = "依据……"

[[tempo]]                        # 有这一项就不用源文件的速度
measure = 1
at = 0                           # 从小节开头数的四分音符数
quarter = 54

[[dynamic]]
measure = 49
value = "p"

[[jump]]                         # 有这一项就不用自动识别的 D.C. / D.S.
measure = 36
kind = "fine"                    # fine dacapo dalsegno tocoda segno coda
```

小节号按谱面：弱起是 0；小节中途有反复记号时切成两半，后半是 `16b`。

## 核对

    python3 -I tools/check.py x.mxl                       # 能导入，每小节时值，演奏顺序，可疑的音
    python3 -I tools/lycheck.py x.mxl work/ly/…/x.mid     # 导出对不对：和 lilypond 自己的 MIDI 比
    python3 -I tools/lycheck.py x.mxl work/ly/…/x.unfold.mid
    python3 -I tools/lycheck.py x.mxl 网站.mid            # Mutopia 网站上的 MIDI
    python3 -I tools/lycheck.py --diff …-原样.mxl x.mxl   # 修正改了什么
    python3 -I tools/check.py x.mxl --against 乙.mxl      # 和第二份独立录入比

- 前三项只能证明**转换**没错。它们和 .ly 同源，录入者打错的音在 MIDI 里一样错。
- 音对不对要靠独立的资料：另一个人录入的数字乐谱（带 NC 的可以比，不能收），每处不同查公版扫描件（IMSLP），最好查两个版本。
- 演奏顺序看 `check.py` 打印的那一行，对照扫描件上的反复记号。
- 试转时 `check.py` 几乎总会报"没有速度"，写了 `[[tempo]]` 就没有了。其他错误都要解决。
- 源文件常有两个 `\score`：一个排版用，一个给 MIDI 用（反复已写开、装饰音写成实际音符）。取排版用的那个。网站 MIDI 往往来自后一个，所以在颤音、琶音、反复处不一样是正常的。
- 渲染开头、最密处、换谱号处和结尾看一遍：`W=1800 H=600 SECS=1 work/bin/snapshot x.mxl 前缀 0 60 120`。

改了 `ly2mxl.py` 或 `ly-export.ily`，或者为了补记号重新生成之后，必须跑：

    python3 -I tools/samenotes.py                 # 全部 .mxl 和 HEAD 比；已经提交时用 --base 提交号

除了记号以外有任何不同就退出码 1。不是有意改音符就不能提交。

## 记号（连线、指法、装饰音、琶音、奏法、渐强渐弱、文字）

**记号照来源，没有逐个对过印刷谱。** 有些曲子的音符后来照印刷谱改过（巴赫多数照 Bach-Gesellschaft），记号仍然是来源的；来源常常取自现代版本，里面的连线、指法、奏法，原谱上不一定有。

| 来源 | .mxl |
|---|---|
| Slur、PhrasingSlur | `<slur>`。起止相同的重复只留一条 |
| Fingering，以及用文字画出来的数字 | `<fingering>`；换指 `4-3` 写成两个，后一个带 `substitution="yes"`；一列数字对着和弦时从下往上分给各音 |
| `\trill`、`\mordent`、`\prall`、`\turn`、`\reverseturn` | `trill-mark`、`mordent`、`inverted-mordent`、`turn`、`inverted-turn`。写在音后面的回音是 `delayed-turn` |
| 带波浪线的颤音 | `trill-mark` 加 `wavy-line` 起止，止在波浪线结束前的最后一个音 |
| 装饰音上下的升降号 | `accidental-mark` |
| `\arpeggio` | 和弦里每个音都写 `<arpeggiate>`；几个声部或两行谱表连成一条的用同一个号 |
| 点、楔形点、重音、`^`、保持线、点加线 | `staccato`、`staccatissimo`、`accent`、`strong-accent`、`tenuto`、`detached-legato` |
| 延长号 | `<fermata/>`，倒着的带 `type="inverted"`；休止符上的也写 |
| `\<` `\>` 画成的夹子 | `<wedge>` |
| `\cresc`、`\dim` 一类，`\startTextSpan` 前面的文字 | `<words>` 加 `<dashes>` 起止 |
| `\markup` 写的力度文字 | `<words>` |
| 文字里夹着力度（`sempre pp`、`più f`、`p dolce`） | 同一个 `<direction>` 里的 `<words>` 和 `<dynamics>` |

巴洛克的几种长波音在 MusicXML 里没有单独的名字，用 `long`、`approach`、`departure` 属性区分：

| LilyPond | MusicXML |
|---|---|
| `\prallprall`、`\lineprall` | `<inverted-mordent long="yes"/>` |
| `\upprall` / `\downprall` | 同上，`approach="below"` / `"above"` |
| `\prallup` / `\pralldown` | 同上，`departure="above"` / `"below"` |
| `\prallmordent` | `<mordent long="yes"/>` |
| `\upmordent` / `\downmordent` | 同上，`approach="below"` / `"above"` |

不转的：来源里隐藏的记号、`\arpeggioBracket`（不是琶音）、`\espressivo`（`<>`）、音符上方单独的升降号。

力度文字：

- 说强弱的见 `ly2mxl.py` 的 `LOUD`；一句话里同时说速度的整句算在这里。
- "cresc." 后面另写的 "poco a poco"、`f` 前面另写的 "più"，旁边有力度文字或力度时才收（`LOUD_PART`）。
- 有 `<dashes>` 的都是来源写了终点的：`\cresc … \!`，或到下一个力度为止。来源把虚线关掉的（`style = #'none`）终点照写。
- `\markup` 里只有力度字母的当力度写，MusicXML 没有现成元素的（sffff）写 `<other-dynamics>`。一条里有几个力度的（1st time p / 2nd time f）不收。
- 力度字母已经在同一时刻写过，或者 `[[dynamic]]` 在前后一小节内补过同一个，就只写文字。

其余文字（速度、表情、技法、段落名）：

- 只是显示，不带 `<sound>`，不影响演奏速度；演奏速度仍然只看 `[[tempo]]`。
- 来源是 `\tempo`、`\mark`、`\markup`、`\startTextSpan`，还有标题里的 `meter` 和整条都是速度的 `piece`（开头没有别的速度标题时才用）。
- 速度标题和段落名（`HEADING`，来源用粗体的，`\tempo`、`\mark` 里的）写 `font-weight="bold"`，放在上方；来源是斜体的写斜体，又粗又斜的两样都写。渐变速度（`GRADUAL`）和其余的一律斜体。
- `\tempo` 里的节拍器数字去掉；拆成音节写在几个小节里的 `ri -- tar --`、`dan --`、`do` 连成一个词，虚线到最后一个音节；凑不成的照原样。
- 同一时刻同样的速度文字只写一次；表情每行谱表一次。
- 不收：隐藏的、单个字母和数字（排练号、脚注号）、D.C. 和 Fine 一类（另写）、loco。录入者加的说明用 `[[edit]]` 去掉。
- 来源的旧拼法（ligato）和拿不准的字照抄；没有歧义的录入笔误用 `[[edit]]` 改，写进 `changes`。

记号挂在哪个音上：

- 先看同一个声部同一时刻的音；那个声部没有音时（记号另写一个声部很常见），挂到同一行谱表同一时刻的音上，报告里写着有几处。
- 隐藏的音头上的记号跟着顶替它的那个看得见的音走。
- 连线一端在休止符或空白上时，连到弧线里面挨着的那个音。
- `\repeat tremolo` 写开之后，记号只写一次，不每个音都写。
- 找不到音的丢掉，"记号丢掉 N 个"那几行逐个列出位置，要看一遍：常常是 `[[edit]]` 删掉或换掉了那个音，或者 `new` 里忘了照抄原来的记号。
- `[[edit]]` 用 `<< … \\ … >>` 把一段拆成两个声部会切断从外面连进来的弧线。在新声部里放一个同音的隐藏音开始弧线就能接上，见 `ly-fixes/mozart/no-16-k-545-mvt-2.toml`。

## 许可证

- 2026 年 12 月 Mutopia 仓库把所有 .ly 里的 CC BY、CC BY-SA 批量改成了 4.0，不是录入者自己改的。版本号以作品在 Mutopia 网站上的页面为准（或者看这次批量修改之前的文件，提交 `cb1527be8168c8f264fab56994f2f3faf3141303`）。
- 署名看 `maintainer`，也看 `tagline`、`copyright` 里的 "Typeset by"，可能不止一人。
- `source` 用带提交号的 GitHub 地址，不用 `master`。
- `arranger` 也要去世满 70 年。

## 常见的坑

- **D.C. / D.S. / Fine 只是文字**：按文字自动识别，警告里写着识别成了什么。Fine 常常只画了双小节线，要自己加 `[[jump]]`。文字写在小节的第一个音上时，属于这一小节还是前一小节末尾，按段落线（双线、反复、终止线）在哪边来定，两边都有时警告里会写“要核对”。
- **结尾多出空白**：弱起的曲子最后一小节应该缺几拍，来源却常写满，反复时会空一拍，用 `[[edit]]` 删掉。
- **同一个反复里几个声部写得不一样**（主声部 `\repeat`，副声部用 `s1*163` 跳过）：`.unfold.mid` 会错位，改和 `.mid` 比。
- **隐藏的音头**（`\hideNotes`、`transparent`）多半是为了画延音线。转换器把线接到同一位置看得见的音上，lilypond 的 MIDI 则会重弹。
- **倚音用延音线连到主音**（《梦幻曲》第 2 小节的 F3）：应用里倚音和主音各弹一次，警告里写"延音线两端不相接"。没有办法表示时，写进 `changes`。
- **两个声部同时写同一个音，一个用延音线连下去、另一个不连**：Staveflow 会接错。转换器会调整声部次序，或把不连的那个减短（音符样子不变），警告里会写。两个声部都用延音线连着同一个键时，应用只接得上一个，转换器去掉被盖住的那个后续音，警告里写明位置。
- **延音线跨过反复**：`\repeatTie` 会和反复前的同音连上，`\laissezVibrer` 在跳回去的地方有同音的延音线终点时也连上。第 2 房子开头漏写 `\repeatTie` 很常见，警告里会写“要核对”，确认后用 `[[edit]]` 补。
- **长串倚音**：Staveflow 每个倚音只给 1/8 拍，超过 12 个会叠在一起，默认超过 8 个就写成占时值的音。这一处之后 MIDI 会整体错开；要比较就先用 `cadenza = false` 转一份。
- **"Going back in MIDI time"**：有倚音时 lilypond 的 MIDI 会从某处起整体晚一点，lycheck 会找出来并写明。
- **MIDI 合并同音**：两个声部同时弹同一个键，MIDI 里只有一个音，时值也会变。
- **力度**：Staveflow 只认 p、f 这类记号，"sempre pp" 这类夹着字母的文字会自动拆开；"sempre pianissimo"、"dolce" 这类要用 `[[dynamic]]` 补，否则按 80 播放。
- **速度**：没有 `\tempo` 时播放是 120。源文件 `\midi` 块里的数不一定合理，按常见演奏取值，写进 `changes`。
- **颤音、波音、琶音**：只写成记号，不写开成音符。源文件专门给 MIDI 写开的声部也不要用。
- 源文件里有可疑的 Scheme（读写文件、执行命令）会直接拒绝。正常的也在沙箱里跑：不能上网，只能写临时目录。

## 不支持

三行以上的谱表：名字能看出上下（up… / down…）就自动并成两行，看不出时用 `staves` 指明；带 8 的移调谱号；微分音；小节中途变调号（推到下一小节）。
