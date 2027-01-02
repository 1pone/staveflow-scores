"""ly2mxl.py 里文字部分的最小例子检查：python3 -I tools/test_ly2mxl.py（要有 lilypond，见 ly-README.md）"""
import importlib.util, tempfile, unittest, zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

spec = importlib.util.spec_from_file_location("ly2mxl", Path(__file__).with_name("ly2mxl.py"))
ly2mxl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ly2mxl)

PIECE = r"""\version "2.26.0"
\header { %s }
\score { << \new Staff = "up" { %s } \new Staff = "down" { \clef bass %s } >> \layout { } }
"""


def said(up, down="c1 c1 c1 c1", header=""):
    """每小节一个全音符或四个四分音符 → [(小节, 拍, 谱表, 方向, 粗斜, 内容)]，虚线写成 [ 和 ]。"""
    with tempfile.TemporaryDirectory() as d:
        src = Path(d, "src", "x.ly")
        src.parent.mkdir()
        src.write_text(PIECE % (header, up, down), "utf-8")
        res = ly2mxl.convert(src, lambda i: Path(d, "x.mxl"))
        assert isinstance(res[0][1], dict), res
        with zipfile.ZipFile(Path(d, "x.mxl")) as z:
            root = ET.fromstring(z.read("score.xml"))
    out = []
    for m in root.iter("measure"):
        at = 0
        for e in m:
            if e.tag in ("backup", "forward"):
                at += int(e.findtext("duration")) * (1 if e.tag == "forward" else -1)
            elif e.tag == "note" and e.find("chord") is None:
                at += int(e.findtext("duration"))
            elif e.tag == "direction" and e.find("sound") is None:
                parts, look = [], ""
                for x in e.findall("direction-type/*"):
                    parts.append(x.text if x.tag == "words" else {"start": "[", "stop": "]"}[x.get("type")] if x.tag == "dashes" else "<" + x[0].tag + ">" if x.tag == "dynamics" else "?")
                    look += ("B" if x.get("font-weight") == "bold" else "") + ("I" if x.get("font-style") == "italic" else "")
                out.append((m.get("number"), at / ly2mxl.TPQ, e.findtext("staff"), e.get("placement"), look, " ".join(parts)))
    return out


class Sayings(unittest.TestCase):
    def test_headings(self):
        got = said(r'''\tempo "Andante" 4 = 60 c'1 \tempo 4 = 80 c'1^\markup { "Tempo I." } \mark "Trio" c'1 c'1_\markup \bold \italic "più lento" ''')
        self.assertEqual(got, [("1", 0, "1", "above", "B", "Andante"), ("2", 0, "1", "above", "B", "Tempo I."),
                               ("3", 0, "1", "above", "B", "Trio"), ("4", 0, "1", "above", "BI", "più lento")])

    def test_expressions(self):
        got = said(r'''c'4 c'4_\markup \italic dolce c'2 c'1^"ritard." c'1^\markup \italic "a tempo" c'1''', r'''c1 c1^"ritard." c1_\markup \italic "una corda" c1^"m.d."''')
        self.assertEqual(got, [("1", 1, "1", "below", "I", "dolce"), ("2", 0, "1", "above", "I", "ritard."), ("3", 0, "1", "above", "I", "a tempo"),
                               ("3", 0, "2", "below", "I", "una corda"), ("4", 0, "2", "above", "I", "m.d.")])

    def test_spanner(self):
        got = said(r'''\override TextSpanner.bound-details.left.text = "rit." c'4 c'4\startTextSpan c'2 c'4 c'4\stopTextSpan c'2 c'1 c'1''')
        self.assertEqual([(g[0], g[1], g[5]) for g in got], [("1", 1, "rit. ["), ("2", 1, "]")])

    def test_syllables(self):
        got = said(r'''c'1_"ri -- -- tar --" c'1_"dan -- --" c'1_"-- do" c'1''')
        self.assertEqual([(g[0], g[1], g[5]) for g in got], [("1", 0, "ritardando ["), ("2", 4, "]")])
        self.assertEqual([g[5] for g in said(r'''c'1_"ri -- -- tar --" c'1 c'1 c'1''')], ["ri -- -- tar --"])

    def test_header(self):
        self.assertEqual(said("c'1 c'1 c'1 c'1", header='meter = "Allegro moderato"'), [("1", 0, "1", "above", "B", "Allegro moderato")])
        self.assertEqual(said("c'1 c'1 c'1 c'1", header='piece = "Adagio cantabile"'), [("1", 0, "1", "above", "B", "Adagio cantabile")])
        self.assertEqual(said("c'1 c'1 c'1 c'1", header='piece = "2. Allemande"'), [])
        self.assertEqual(said(r'''\tempo "Lento" c'1 c'1 c'1 c'1''', header='meter = "Largo"'), [("1", 0, "1", "above", "B", "Lento")])

    def test_left_out(self):
        got = said(r'''\omit Score.MetronomeMark \tempo "Hidden" 4 = 60 c'1-"(1)" \mark "A" c'1-"5 - 4" \once \omit TextScript c'1^"dolce" c'1^"D.C. al Fine"''')
        self.assertEqual([g for g in got if g[5] != "D.C."], [])

    def test_loudness_stays(self):
        got = said(r'''c'1\p_\markup \italic "sempre cresc." c'1_\markup { \dynamic p \italic dolce } c'1 c'1''')
        self.assertEqual([g[5] for g in got], ["<p>", "sempre cresc.", "<p> dolce"])

    def test_letters_in_markup(self):
        got = said(r'''c'1_\markup \dynamic sffff c'1_\markup { \italic "r" \dynamic "f" } R1_\markup { \dynamic "pp   " } c'1''')
        self.assertEqual([(g[0], g[5]) for g in got], [("1", "<other-dynamics>"), ("2", "<rf>"), ("3", "<pp>")])


class Words(unittest.TestCase):
    def test_metronome_numbers(self):
        for markup, want in {r"\line{\concat{\bold{Presto}| (|\general-align{1 -1 \smaller{\note-by-number{1 0 1}}}| = |120|)}}": "Presto",
                             r"\line{\bold{\line{Vivace|\normal-weight{\fontsize{-2 \note{ 1}}}|\normal-weight{= 63–76}}}}": "Vivace",
                             r"\line{|\raise{1 Menuet}|\raise{1 1.}}": "Menuet 1."}.items():
            with self.subTest(markup):
                self.assertEqual(ly2mxl.plain_words(markup)[0], want)

    def test_look(self):
        self.assertEqual(ly2mxl.look(r"\line{\bold{\hspace{-5}}|\bold{\italic{Allegro.}}}", ","), (True, True))
        self.assertEqual(ly2mxl.look(r"\line{\upright{Cédez}}", ",italic"), (False, False))
        self.assertEqual(ly2mxl.look("rit.", ",italic"), (False, True))


if __name__ == "__main__":
    unittest.main()
