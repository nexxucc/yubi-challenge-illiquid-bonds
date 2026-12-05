//! Dev tool: dump parsed statics and curves as CSV for parity checks against `research/data/out`.
use std::io::Write;
fn o(v: Option<f64>) -> String {
    v.map_or(String::new(), |x| format!("{x}"))
}
fn d(v: Option<i32>) -> String {
    v.map_or(String::new(), engine::date::format)
}
fn main() {
    let a: Vec<String> = std::env::args().collect();
    let data = engine::io::load(std::path::Path::new(&a[1]));
    let mut f =
        std::io::BufWriter::new(std::fs::File::create(format!("{}/static.csv", a[2])).unwrap());
    writeln!(f, "isin,issuer_name,sectype,tax_free,coupon_pct,floating,daycount,coupon_freq,face_value,issue_date,maturity_date").unwrap();
    for s in &data.statics {
        let q = |x: &str| format!("\"{}\"", x.replace('"', "\"\""));
        writeln!(
            f,
            "{},{},{},{},{},{},{},{},{},{},{}",
            q(&s.isin),
            q(&s.issuer_name),
            q(&s.sectype),
            s.tax_free,
            o(s.coupon_pct),
            s.floating,
            q(&s.daycount),
            s.coupon_freq.map_or(String::new(), |x| x.to_string()),
            o(s.face_value),
            d(s.issue_date),
            d(s.maturity)
        )
        .unwrap();
    }
    let mut f =
        std::io::BufWriter::new(std::fs::File::create(format!("{}/curve.csv", a[2])).unwrap());
    writeln!(f, "date,tenor_y,zero_pct").unwrap();
    for k in 0..data.curves.len() {
        let (t, z) = data.curves.points(k);
        for (t, z) in t.iter().zip(z) {
            writeln!(f, "{},{t},{z}", engine::date::format(data.curves.dates[k])).unwrap();
        }
    }
    let t0 = std::time::Instant::now();
    let p = engine::panel::build(&data);
    eprintln!(
        "panel {} rows in {:?}; removed {:?}",
        p.len(),
        t0.elapsed(),
        p.removed
    );
    let mut f =
        std::io::BufWriter::new(std::fs::File::create(format!("{}/panel.csv", a[2])).unwrap());
    writeln!(f, "date,day_idx,isin,tax_free,tau_y,mod_duration,accrued,zero_pct,spread_bp,px_err,price_ok,outlier,valid").unwrap();
    for r in 0..p.len() {
        let s = &data.statics[p.static_idx[r] as usize];
        writeln!(
            f,
            "{},{},{},{},{},{},{},{},{},{},{},{},{}",
            engine::date::format(p.date[r]),
            p.day_idx[r],
            data.isins.name(p.isin[r]),
            s.tax_free,
            p.tau_y[r],
            p.mod_duration[r],
            p.accrued[r],
            p.zero_pct[r],
            p.spread_bp[r],
            p.px_err[r],
            p.price_ok[r],
            p.outlier[r],
            p.valid[r]
        )
        .unwrap();
    }
}
