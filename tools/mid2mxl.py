"""把 MIDI 转成只用来核对音高的 .mxl（给 check.py --against 用，不能当乐谱收录）。只用标准库。

python3 -I tools/mid2mxl.py 输入.mid 输出.mxl

小节按文件里的拍号切；有两条以上带音符的音轨时，名字含 L/LEFT 的归左手，否则后一条归左手；只有一条时以中央 C 分手。
check.py 看到这种文件只比每个音出现在哪一拍附近，不比时值。
"""
import struct, sys, zipfile
from fractions import Fraction as F

src, dst = sys.argv[1:]
d = open(src, 'rb').read()
_, count, ppq = struct.unpack('>HHH', d[8:14])
i, tracks, times = 14, [], {}
for _ in range(count):
    size = struct.unpack('>I', d[i + 4:i + 8])[0]
    e, i = d[i + 8:i + 8 + size], i + 8 + size
    k = t = st = 0
    name, notes, on = '', [], {}

    def num(k):
        v = 0
        while True:
            v, k = v << 7 | e[k] & 127, k + 1
            if e[k - 1] < 128:
                return v, k
    while k < len(e):
        dt, k = num(k)
        t += dt
        if e[k] >= 128:
            st, k = e[k], k + 1
        if st == 255:
            kind = e[k]
            n, k = num(k + 1)
            if kind == 0x58:
                times[t] = (e[k], 1 << e[k + 1])
            elif kind == 3:
                name = e[k:k + n].decode('latin1')
            k += n
        elif st in (240, 247):
            n, k = num(k)
            k += n
        elif st >> 4 in (12, 13):
            k += 1
        else:
            if st >> 4 in (8, 9):
                p, v = e[k], e[k + 1] if st >> 4 == 9 else 0
                if p in on:
                    notes.append((on.pop(p), t, p))
                if v:
                    on[p] = t
            k += 2
    if notes:
        tracks.append((name.upper(), notes))
hands = []
for j, (name, notes) in enumerate(tracks):
    words = name.replace('.', ' ').split()
    left = 'LEFT' in name or 'L' in words or ('RIGHT' not in name and 'R' not in words and len(tracks) > 1 and j == len(tracks) - 1)
    hands += [(a, b, p, 2 if left or len(tracks) == 1 and p < 60 else 1) for a, b, p in notes]
end = max(b for _, b, _, _ in hands)
bars, t, sig = [], 0, (4, 4)
while t < end:
    past = [x for x in times if x <= t]
    sig = times[max(past)] if past else sig
    size = ppq * 4 * sig[0] // sig[1]
    cut = min([x for x in times if t < x < t + size], default=t + size)  # 弱起常用一个短拍号，或者提前换拍号
    bars.append((t, cut, sig))
    t = cut
NAMES = [('C', 0), ('C', 1), ('D', 0), ('E', -1), ('E', 0), ('F', 0), ('F', 1), ('G', 0), ('A', -1), ('A', 0), ('B', -1), ('B', 0)]
o = ['<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0"><work><work-title>MIDI</work-title></work><identification><encoding><software>mid2mxl</software></encoding></identification>'
     '<part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list><part id="P1">']
hands.sort()
div, x = ppq, 0
for n, (a, z, sig) in enumerate(bars, 1):
    o.append(f'<measure number="{n}"><attributes><divisions>{div}</divisions><time><beats>{sig[0]}</beats><beat-type>{sig[1]}</beat-type></time><staves>2</staves></attributes>')
    pos = voice = 0
    for s, f, p, st in [h for h in hands if a <= h[0] < z]:
        # 每个音各占一个声部，不管重叠
        voice += 1
        move = s - a - pos
        if move:
            o.append(f'<{"forward" if move > 0 else "backup"}><duration>{abs(move)}</duration></{"forward" if move > 0 else "backup"}>')
        size = max(1, min(f, z) - s)
        step, alter = NAMES[p % 12]
        o.append(f'<note><pitch><step>{step}</step><alter>{alter}</alter><octave>{p // 12 - 1}</octave></pitch><duration>{size}</duration><voice>{voice}</voice><staff>{st}</staff></note>')
        pos = s - a + size
    if pos != z - a:
        o.append(f'<{"forward" if z - a > pos else "backup"}><duration>{abs(z - a - pos)}</duration></{"forward" if z - a > pos else "backup"}>')
    o.append('</measure>')
o.append('</part></score-partwise>')
with zipfile.ZipFile(dst, 'w', zipfile.ZIP_DEFLATED) as f:
    f.writestr('META-INF/container.xml', '<?xml version="1.0"?><container><rootfiles><rootfile full-path="score.xml"/></rootfiles></container>')
    f.writestr('score.xml', ''.join(o))
print(f'{len(bars)} 小节 {len(hands)} 音')
