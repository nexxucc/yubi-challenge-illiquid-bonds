//! Dev tool: value every model row and dump mu/sigma/bounds (yield bp) to compare with `research/model/out`.
use std::io::Write;
fn main() {
    let a: Vec<String> = std::env::args().collect();
    let d = engine::io::load(std::path::Path::new(&a[1]));
    let p = engine::panel::build(&d);
    let rows: Vec<usize> = (0..p.len())
        .filter(|&r| p.valid[r] && p.price_ok[r])
        .collect();
    let t: Vec<_> = rows
        .iter()
        .map(|&r| engine::model::Target {
            date: p.date[r],
            isin: p.isin[r],
            static_idx: p.static_idx[r],
            tau_y: p.tau_y[r],
            zero_pct: p.zero_pct[r],
        })
        .collect();
    let t0 = std::time::Instant::now();
    let v = engine::model::value(&d, &p, &t);
    eprintln!("valued {} rows in {:?}", v.len(), t0.elapsed());
    let mut f = std::io::BufWriter::new(std::fs::File::create(&a[2]).unwrap());
    writeln!(f, "date,isin,bucket,mu,sigma,lo90,hi90,lo95,hi95").unwrap();
    for (&r, v) in rows.iter().zip(&v) {
        let mu = p.zero_pct[r] * 100.0 + v.spread_bp;
        let (a90, a95) = (v.q[0] * v.sigma_bp, v.q[1] * v.sigma_bp);
        writeln!(
            f,
            "{},{},{},{},{},{},{},{},{}",
            engine::date::format(p.date[r]),
            d.isins.name(p.isin[r]),
            engine::model::BUCKETS[v.bucket],
            mu,
            v.sigma_bp,
            mu - a90,
            mu + a90,
            mu - a95,
            mu + a95
        )
        .unwrap();
    }
}
