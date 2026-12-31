"""krn2mxl.py 的最小例子检查：python3 -I tools/test_krn2mxl.py"""
import importlib.util, tempfile, unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('krn2mxl', Path(__file__).with_name('krn2mxl.py'))
krn2mxl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(krn2mxl)


def right(*notes):
    """每个记号一小节（四分音符，1/4 拍），返回右手各音的（音名, 延音线）和问题。"""
    rows = ['**kern\t**kern', '*M1/4\t*M1/4'] + [f'={i}\t={i}\n4r\t{t}' for i, t in enumerate(notes, 1)] + ['==\t==', '*-\t*-']
    with tempfile.TemporaryDirectory() as d:
        p = Path(d, 'x.krn')
        p.write_text('\n'.join(rows) + '\n', 'utf-8')
        k = krn2mxl.Krn(p, {})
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


if __name__ == '__main__':
    unittest.main()
