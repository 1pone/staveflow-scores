"""krn2mxl.py 的最小例子检查：python3 -I tools/test_krn2mxl.py"""
import importlib.util, tempfile, tomllib, unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('krn2mxl', Path(__file__).with_name('krn2mxl.py'))
krn2mxl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(krn2mxl)


def convert(notes, fix={}):
    """每个记号一小节（四分音符，1/4 拍），第 n 个在第 2n+2 行右手。"""
    rows = ['**kern\t**kern', '*M1/4\t*M1/4'] + [f'={i}\t={i}\n4r\t{t}' for i, t in enumerate(notes, 1)] + ['==\t==', '*-\t*-']
    with tempfile.TemporaryDirectory() as d:
        p = Path(d, 'x.krn')
        p.write_text('\n'.join(rows) + '\n', 'utf-8')
        return krn2mxl.Krn(p, fix)


def right(*notes):
    """右手各音的（音名, 延音线）和问题。"""
    k = convert(notes)
    return [(krn2mxl.show(q[0]), q[1]) for b in k.bars for n in b.notes if n.staff == 1 for q in n.pitches], [m for _, m in k.problems]


class Accidentals(unittest.TestCase):
    def test_behind_other_marks(self):
        for tok, want in {'4ee-': 'Eb5', '4ee^-': 'Eb5', '4dd^<-': 'Db5', '4ee)-': 'Eb5', '4A/-': 'Ab3', "4gg'-": 'Gb5', '4aa`-)': 'Ab5', '4d\\-': 'Db4',
                          '4CC:#': 'C#2', '4CC;<#\\': 'C#2', '4f)#': 'F#4', '4C##X': 'C##3', '4CL##X': 'C##3', '4B--': 'Bbb3', '4D^n': 'D3', '4a=ny': 'A4', '4fn#': 'F#4', '4c/': 'C4'}.items():
            with self.subTest(tok):
                self.assertEqual(right(tok), ([(want, None)], []))

    def test_unclear_is_reported(self):
        for tok in ('4c#n', '4c#/n', '4bc-'):
            with self.subTest(tok):
                self.assertEqual(len(right(tok)[1]), 1)


class Ties(unittest.TestCase):
    def test_start_on_a_held_note(self):
        for middle in ('4cc#_', '[4cc#_', '[4cc#]'):  # 三种写法都是前后都连，只响一次
            with self.subTest(middle):
                self.assertEqual(right('[4cc#', middle, '4cc#]')[0], [('C#5', '['), ('C#5', '_'), ('C#5', ']')])

    def test_fix_joins_a_respelled_note(self):
        fix = {'title': 'T', 'title_zh': 'T', 'level': 1, 'edition': 'E', 'status': 'draft', 'fix': [
            {'bar': 1, 'hand': 'RH', 'at': 0, 'note': 'Ab4', 'tie': True, 'why': 'a'}]}
        k = convert(['4a-', '4g#'], fix)
        self.assertEqual([(krn2mxl.show(q[0]), q[1]) for b in k.bars for n in b.notes if n.staff == 1 for q in n.pitches], [('Ab4', '['), ('G#4', ']')])


class Changes(unittest.TestCase):
    def test_text_of_line_fixes(self):
        fix = {'title': 'T', 'title_zh': 'T', 'level': 1, 'edition': 'E', 'status': 'draft', 'fix': [
            {'line': 4, 'find': '4c', 'replace': '4c\n!! 段落', 'why': 'a'},  # 没写 note、又带换行
            {'line': 6, 'find': '4d', 'replace': '4e', 'note': '第 2 小节是 E4', 'why': 'b'},
            {'line': 8, 'find': '4e', 'replace': '4f', 'note': '第 3–4 小节是 F4', 'why': 'c'}]}
        k = convert(['4c', '4d', '4e', '4f'], fix)
        got = tomllib.loads(krn2mxl.meta_toml(k, fix, 'x'))['changes']
        self.assertEqual(got, ['第 1 小节原文“4c”改为“4c（换行）!! 段落”：a', '第 2 小节是 E4：b', '第 3–4 小节是 F4：c'])


if __name__ == '__main__':
    unittest.main()
