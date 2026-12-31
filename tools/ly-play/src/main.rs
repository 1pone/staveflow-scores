//! 把 .mxl 经过 Staveflow 自己的读取和反复展开以后的内容打印成制表符分隔的文本。
use staveflow::{library::load_bytes, score::TPQ};
fn main() -> anyhow::Result<()> {
    for f in std::env::args().skip(1) {
        let s = load_bytes(f.as_ref(), &std::fs::read(&f)?)?;
        println!("score\t{f}\t{TPQ}\t{}\t{}", s.title, s.composer);
        for m in &s.measures {
            println!("measure\t{}\t{}\t{}\t{}/{}\t{}", m.start, m.len, m.number, m.time.0, m.time.1, m.key);
        }
        for (t, b) in &s.tempos {
            println!("tempo\t{t}\t{b}");
        }
        for (t, d) in &s.pedals {
            println!("pedal\t{t}\t{}", *d as u8);
        }
        // 写在谱上的音：起点 时值 midi 级 升降 谱表 声部 倚音序号 延音起 延音止 八度记号
        for n in &s.notes {
            println!("note\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}", n.start, n.dur, n.midi, n.step, n.alter,
                n.staff + 1, n.voice, n.grace, n.tie_start as u8, n.tie_stop as u8, n.ottava);
        }
        // 实际发声：起 止 midi 手 力度
        for p in &s.play {
            println!("play\t{}\t{}\t{}\t{}\t{}", p.start, p.end, p.midi, p.hand + 1, p.vel);
        }
    }
    Ok(())
}
