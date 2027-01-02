"""krn2mxl.py 的最小例子检查：python3 -I tools/test_krn2mxl.py"""
import importlib.util, tempfile, tomllib, unittest
import xml.etree.ElementTree as ET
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


FIX = {'title': 'T', 'title_zh': 'T', 'level': 1, 'edition': 'E', 'status': 'draft'}


def marks(*rows, head='**kern **kern', key='*k[]', top=(), fix=()):
    """一小节 4/4，每个参数一行（空格分列，和弦里的音用 | 隔开）：成品里各音（休止是 r）的记号、方向记号（力度、文字、楔形）、没转的记号。"""
    cols = head.split(' ')
    same = lambda f: '\t'.join(f(c) for c in cols)
    staff = iter((2, 1))
    staves = [next(staff) if c == '**kern' else None for c in cols]
    for i, c in enumerate(cols):
        staves[i] = staves[i] or staves[i - 1]  # 力度列、指法列跟着左边那列的谱表
    lines = ['\t'.join(cols), '\t'.join(f'*staff{x}' for x in staves), same(lambda c: key if c == '**kern' else '*'), same(lambda c: '*M4/4' if c == '**kern' else '*'), same(lambda c: '=1')]
    lines += [r.replace(' ', '\t').replace('|', ' ') for r in rows] + [same(lambda c: '=='), same(lambda c: '*-'), *top]
    with tempfile.TemporaryDirectory() as d:
        p = Path(d, 'x.krn')
        p.write_text('\n'.join(lines) + '\n', 'utf-8')
        k = krn2mxl.Krn(p, FIX | {'fix': list(fix)})
    krn2mxl.tuplets(k)
    root = ET.fromstring(krn2mxl.xml(k, {}, 'x'))
    notes, wedges = [], []
    for e in root.iter('measure'):
        t = 0
        for x in e:
            if x.tag in ('note', 'backup', 'forward') and x.find('chord') is None:
                t += int(x.findtext('duration', '0')) * (-1 if x.tag == 'backup' else 1)
            if x.tag == 'note':
                s, a, o = (x.findtext(f'pitch/{t}') for t in ('step', 'alter', 'octave'))
                got = []
                for g in x.iterfind('notations/*'):
                    for m in [g] if g.tag in ('slur', 'arpeggiate', 'fermata') else g if g.tag in ('ornaments', 'technical', 'articulations') else ():
                        got.append(' '.join([m.tag, *m.attrib.values(), *([m.text] if m.text else [])]))
                notes.append((s + {None: '', '1': '#', '-1': 'b'}[a] + o if s else 'r', got))
            elif x.tag == 'direction':
                at = (t + int(x.findtext('offset', '0'))) / krn2mxl.DIV
                for kind in x.iterfind('direction-type/*'):
                    if x.find('sound') is None and kind.tag in ('words', 'dashes', 'dynamics'):
                        said = {'words': kind.text, 'dashes': f'虚线 {kind.get("type")} {kind.get("number")}', 'dynamics': kind[0].tag if len(kind) else ''}[kind.tag]
                        wedges.append(f'{said} {x.get("placement", "-")} {x.findtext("staff")} @{at:g}')
                wedges += [' '.join([*w.attrib.values(), x.get('placement', '-'), x.findtext('staff'), f'@{at:g}']) for w in x.iter('wedge')]
    marks.bold = [x.text for x in root.iter('words') if x.get('font-weight') == 'bold']
    marks.k = k
    return {n: g for n, g in notes if g}, wedges, [(kind, msg) for _, kind, msg in k.lost]


class Slurs(unittest.TestCase):
    def test_nested(self):
        got, _, lost = marks('1r ((4c', '. 4d)', '. (4e', '. 4f))')
        self.assertEqual(sorted(got['C4']), ['slur start 1', 'slur start 2'])
        self.assertEqual(len(got['F4']), 2)
        self.assertEqual(len(got['D4'] + got['E4']), 2)
        self.assertEqual(lost, [])

    def test_elided_and_numbers_are_free_again(self):
        got, _, lost = marks('1r (4c', '. &(4d', '. 4e)', '. 4f&)')  # & 的那条和外面的交叉，各自配对
        self.assertEqual((got['C4'], got['D4'], got['E4'], got['F4'], lost), (['slur start 1'], ['slur start 2'], ['slur stop 1'], ['slur stop 2'], []))
        got, _, _ = marks('1r (4c', '. 4d)', '. (4e', '. 4f)')
        self.assertEqual((got['C4'], got['E4']), (['slur start 1'], ['slur start 1']))

    def test_side_only_from_the_source(self):
        for tok, want in {'(2c': 'slur start 1', '(>2c': 'slur start 1 above', '(<2c': 'slur start 1 below'}.items():
            with self.subTest(tok):
                got, *_ = marks(f'1r {tok}', '. 2d)', top=['!!!RDF**kern: > = above', '!!!RDF**kern: < = below'])
                self.assertEqual(got, {'C4': [want], 'D4': ['slur stop 1']})

    def test_to_the_other_staff(self):
        got, _, lost = marks('N(2C 1r', '2r .')
        self.assertEqual((got, len(lost)), ({}, 1))
        got, _, lost = marks('N(2C 2r', '2r 2c N)'.replace(' N)', 'N)'))
        self.assertEqual((got, lost), ({'C3': ['slur start 1'], 'C4': ['slur stop 1']}, []))

    def test_from_a_grace_note_and_on_chords(self):
        got, _, lost = marks('. (qd', '1r 2e|2g)', '. 2r')
        self.assertEqual((got, lost), ({'D4': ['slur start 1'], 'E4': ['slur stop 1']}, []))

    def test_end_on_a_rest_moves_inside(self):
        got, _, _ = marks('1r (4c', '. 4d', '. 4r)', '. 4e')
        self.assertEqual(got, {'C4': ['slur start 1'], 'D4': ['slur stop 1']})

    def test_unpaired_is_dropped_and_reported(self):
        got, _, lost = marks('1r 2c)', '. (2d')
        self.assertEqual((got, [k for k, _ in lost]), ({}, ['连线', '连线']))


class Ornaments(unittest.TestCase):
    def test_kinds(self):
        for tok, want in {'1cc#T': 'trill-mark', '1ccW': 'mordent', '1ccM': 'inverted-mordent', '1ccS': 'turn', '1cc$': 'inverted-turn'}.items():
            with self.subTest(tok):
                self.assertEqual([m.split()[0] for m in next(iter(marks(f'1r {tok}')[0].values()))][0], want)

    def test_accidental_only_when_the_key_says_otherwise(self):
        for key, tok, want in (('*k[]', '1ddT', []), ('*k[]', '1ddt', ['flat']), ('*k[]', '1eet', []), ('*k[]', '1eeT', ['sharp']), ('*k[b-]', '1aaT', ['natural']), ('*k[b-]', '1aat', []), ('*k[]', '1ddm', ['flat'])):
            with self.subTest(key + tok):
                got = next(iter(marks(f'1r {tok}', key=key)[0].values()))
                self.assertEqual([m.split()[-1] for m in got if m.startswith('accidental-mark')], want)

    def test_accidental_earlier_in_the_bar(self):
        got, *_ = marks('1r 2ee-', '. 2ddT')
        self.assertEqual(got['D5'], ['trill-mark', 'accidental-mark above natural'])

    def test_long_trill(self):
        got, _, lost = marks('1r 2ddTT', '. 4eeTTT', '. 4ff')  # TTT 接着前面的颤音，不是新的
        self.assertEqual((got, lost), ({'D5': ['trill-mark', 'wavy-line start 1'], 'E5': ['wavy-line stop 1']}, []))


class Arpeggios(unittest.TestCase):
    def test_one_or_two_staves(self):
        for m, same in (':', False), ('::', True):
            with self.subTest(m):
                got, *_ = marks(f'1C{m}|1G{m} 1c{m}|1e{m}')
                self.assertEqual(len({*got['C3'], *got['G3']}), 1)
                self.assertEqual(len({*got['C4'], *got['E4']}), 1)
                self.assertEqual(got['C3'] == got['C4'], same)


class Fingering(unittest.TestCase):
    HEAD = '**kern **fing **kern **fing'

    def test_chords_follow_the_hand(self):
        got, *_ = marks('1C|1G 1|5 1c|1e|1g 1|3|5', head=self.HEAD)
        self.assertEqual(got, {'C3': ['fingering 5'], 'G3': ['fingering 1'], 'C4': ['fingering 1'], 'E4': ['fingering 3'], 'G4': ['fingering 5']})

    def test_substitution(self):
        got, *_ = marks('1r . 1c 45', head=self.HEAD)
        self.assertEqual(got, {'C4': ['fingering 4', 'fingering yes 5']})


class Wedges(unittest.TestCase):
    HEAD = '**kern **kern **dynam'

    def test_ends(self):
        # [ 在那一行开始时收住，[[ 到那一行结束才收住
        self.assertEqual(marks('1r 2c <', '. 2d [', head=self.HEAD)[1:], (['crescendo 1 - 1 @0', 'stop 1 - 1 @2'], []))
        self.assertEqual(marks('1r 2c >', '. 2d ]]', head=self.HEAD)[1:], (['diminuendo 1 - 1 @0', 'stop 1 - 1 @4'], []))

    def test_words_are_not_hairpins(self):
        self.assertEqual(self.said('1r 2c <', '. 2d .'), ['cresc. - 1 @0'])  # 没有收尾：只有字
        self.assertEqual(self.said('1r 2c >', '. 2d .', top=['!!!RDF**dynam: > = "dimin.", fontstyle="italic"']), ['dimin. - 1 @0'])
        self.assertEqual(self.said('! ! !LO:HP:b:t=cres-cen-do.:ext=ud', '1r 2c <', '. 2d ['), ['crescendo. below 1 @0', '虚线 start 1 below 1 @0', '虚线 stop 1 - 1 @2'])

    def said(self, *rows, **k):
        _, got, lost = marks(*rows, head=self.HEAD, **k)
        self.assertEqual(lost, [])
        return got

    def test_text_comments(self):
        self.assertEqual(self.said('! !LO:TX:a:i:t=smorz. !', '1r 1c .'), ['smorz. above 1 @0'])
        self.assertEqual(self.said('!LO:TX:t=sotto|voce. ! !', '1C 1c .'), ['sotto voce. - 2 @0'])
        self.assertEqual(self.said('! !LO:TX:b:t=calan-do.:dur=qe:ext=ud:problem:text !', '1r 1c .'), ['calando. below 1 @0', '虚线 start 1 below 1 @0', '虚线 stop 1 - 1 @1.5'])
        for t in ('dolce', 'ritenuto.'):
            self.assertEqual(self.said(f'! !LO:TX:t={t} !', '1r 1c .'), [f'{t} - 1 @0'])
            self.assertEqual(marks.bold, [])
        self.assertEqual(self.said('! !LO:TX:t=P:cresc.:problem !', '1r 1c .'), [])

    def test_not_collected(self):
        for t in ('loco.', 'FINE.', 'Fin', 'Dal|Segno|al|Fine.', 'D.|C.|AL|FINE.', '[segno]', '1', '2.', '1a.', 'V.|S.', 'fz', 'XXII.', '4.G<', 'arpeggio|do|8b'):
            with self.subTest(t):
                self.assertEqual(self.said(f'! !LO:TX:a:t={t} !', '1r 1c .'), [])
                self.assertEqual(len(marks.k.unsaid), 1)
        self.assertEqual(self.said('! !LO:TX:a:t=loco.|ten&colon; !', '1r 1c .'), ['ten: above 1 @0'])
        self.assertEqual(self.said('! !LO:TX:a:t=accel.|sin|al|Fine. !', '1r 1c .'), ['accel. sin al Fine. above 1 @0'])

    def test_headings(self):
        for opts, t, place, bold in (('', 'a|tempo.', 'above', True), ('a:i:', 'a|Tempo.', 'above', False), ('b:B:', 'in|tempo', 'below', True), ('a:', 'Più|lento|[eighth]|=|104', 'above', True),
                                     ('a:B:', 'Tranquillo.', 'above', True), ('a:i:', 'Agitato.', 'above', False), ('a:B:', 'legato', 'above', False), ('b:B:', 'sostenuto.', 'below', False),
                                     ('Bi:', 'stretto|piu|mosso', '-', False), ('a:B:', 'TRIO.', 'above', True)):
            with self.subTest(opts + t):
                text = t.replace('|', ' ').split(' [')[0]
                self.assertEqual(self.said(f'! !LO:TX:{opts}t={t} !', '1r 1c .'), [f'{text} {place} 1 @0'])
                self.assertEqual(marks.bold, [text] * bold)

    def test_reference_records(self):
        # 曲首的几行合成一句，节拍器数值、曲号不要；曲中的落在后面那个音上
        rows = '!!!OMD:|Vivace.', '!!!OMD:|M.M.|[quarter]|=|132.', '!!!OMD:|No.|3.', '!!!OMD:|Brillante.|([half-dot]|=|69.)', '1r 2c .', '!!!OMD:|Meno|mosso', '. 2d .'
        self.assertEqual(self.said(*rows), ['Vivace. Brillante. above 1 @0', 'Meno mosso above 1 @2'])
        self.assertEqual(marks.bold, ['Vivace. Brillante.', 'Meno mosso'])
        self.assertEqual(self.said('!!!OMD:|Lento.', '! !LO:TX:a:B:t=Lento !', '1r 1c .'), ['Lento. above 1 @0'])

    def test_spelling_fixed_by_line(self):
        fix = [{'line': 6, 'find': 'Sostetuno', 'replace': 'Sostenuto', 'why': 'a'}, {'line': 7, 'find': 't=pesani.', 'replace': 't=pesante.', 'why': 'b'}]
        self.assertEqual(self.said('!!!OMD:|Sostetuno.', '! !LO:TX:t=pesani. !', '1r 1c .', fix=fix), ['Sostenuto. above 1 @0', 'pesante. - 1 @0'])

    def test_lines_and_syllables(self):
        self.assertEqual(self.said('! !LO:TX:b:i:t=poco|riten._:dur=2q:ext=ud !', '1r 1c .'), ['poco riten. below 1 @0', '虚线 start 1 below 1 @0', '虚线 stop 1 - 1 @2'])
        # 强弱文字的虚线编号不受别的文字影响
        self.assertEqual(self.said('! !LO:TX:t=stretto:dur=4q:ext=ud !', '1r 2c .', '! !LO:TX:t=smorz.:dur=2q:ext=ud !', '. 2d .')[:4], ['stretto - 1 @0', '虚线 start 2 - 1 @0', 'smorz. - 1 @2', '虚线 start 1 - 1 @2'])
        self.assertEqual(self.said('! !LO:TX:t=ri|_ !', '1r 4c .', '! !LO:TX:t=te|_ !', '. 4d .', '! !LO:TX:t=nu|_ !', '. 4e .', '! !LO:TX:t=to !', '. 4f .'), ['ritenuto - 1 @0'])
        self.assertEqual(self.said('! !LO:DY:t=sempre|%s|e|Legato. !', '1r 1c p'), ['sempre - 1 @0', 'e Legato. - 1 @0', 'p - 1 @0'])

    def test_note_about_lines_is_not_a_second_text(self):
        note = '! !LO:TX:t=cresc._:problem:dynamics|with|extention|lines !'
        got = marks(note, '! ! !LO:HP:t=cresc.', '1r 2c <', '. 2d [', head=self.HEAD)
        self.assertEqual(got[1], ['cresc. - 1 @0', '虚线 start 1 - 1 @0', '虚线 stop 1 - 1 @2'])
        # 力度列没写明是字，说明里写了：不再画成开叉
        self.assertEqual(marks(note, '1r 2c <', '. 2d [', head=self.HEAD)[1], got[1])

    def test_half_sentences(self):
        self.assertEqual(self.said('! !LO:TX:t=sempre !', '1r 2c .', '. 2d ff'), ['sempre - 1 @0', 'ff - 1 @2'])
        self.assertEqual(self.said('! !LO:TX:t=sempre !', '1r 2c .', '! !LO:TX:t=legato !', '. 2d .'), ['sempre - 1 @0', 'legato - 1 @2'])
        self.assertEqual(self.said('! !LO:TX:t=sempre|pp !', '1r 1c .'), ['sempre - 1 @0', 'pp - 1 @0'])
        self.assertEqual(self.said('! !LO:TX:t=sempre|pp !', '1r 1c pp'), ['sempre - 1 @0', 'pp - 1 @0'])


class Others(unittest.TestCase):
    def test_fermata_and_articulations(self):
        got, *_ = marks("1r 4c;", '. 4d;<', ". 4e'^", '. 4r;')
        self.assertEqual(got, {'C4': ['fermata'], 'D4': ['fermata inverted'], 'E4': ['staccato', 'accent'], 'r': ['fermata']})

    def test_marks_of_a_removed_note(self):
        rows = '1r 2c|2e^T', '. 2d'
        self.assertIn('accent', marks(*rows)[0]['C4'] + marks(*rows)[0].get('E4', []))
        got, _, lost = marks(*rows, fix=[{'bar': 1, 'hand': 'RH', 'at': 0, 'note': 'E4', 'to': '', 'why': 'a'}])
        self.assertNotIn('trill-mark', [m for g in got.values() for m in g])
        self.assertIn('装饰音', [k for k, _ in lost])

    def test_marks_stay_on_a_changed_note(self):
        got, *_ = marks('1r (2eT', '. 2d)', fix=[{'bar': 1, 'hand': 'RH', 'at': 0, 'note': 'E4', 'to': 'Eb4', 'why': 'a'}])
        self.assertEqual(got['Eb4'][0], 'slur start 1')
        self.assertIn('trill-mark', got['Eb4'])

    def test_trill_after_a_changed_accidental(self):
        # 来源是 A 和 Bb 的颤音；A 改成 Ab，辅助音仍是 Bb，和调号一样，不用写
        got, *_ = marks('1r 1at', key='*k[b-e-a-]', fix=[{'bar': 1, 'hand': 'RH', 'at': 0, 'note': 'A4', 'to': 'Ab4', 'why': 'a'}])
        self.assertEqual(got, {'Ab4': ['trill-mark']})


if __name__ == '__main__':
    unittest.main()
