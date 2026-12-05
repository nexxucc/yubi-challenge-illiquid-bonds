//! Parity with the C5 golden tail of the Python reference model. Needs the full history in `data/raw` (not committed), so it
//! skips with a message when that directory is absent.

use engine::model::{self, Target, BUCKETS};
use std::collections::HashMap;
use std::path::Path;

#[test]
fn c5_golden_tail() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let raw = root.join("data/raw");
    if !raw.join("nse_cbm_trades").is_dir() {
        eprintln!("SKIPPED c5_golden_tail: data/raw is not present");
        return;
    }
    // C5_GOLDEN can point at the full golden file `c5_full.csv` to check every score row, burn-in included.
    let path = std::env::var_os("C5_GOLDEN")
        .map_or_else(|| root.join("tests/golden/c5_tail.csv"), Into::into);
    let golden = std::fs::read_to_string(path).unwrap();
    let mut lines = golden.lines();
    let cols: Vec<&str> = lines.next().unwrap().split(',').collect();
    let col = |n: &str| cols.iter().position(|c| *c == n).unwrap();

    let d = engine::io::load(&raw);
    let p = engine::panel::build(&d);
    let rows: Vec<usize> = (0..p.len())
        .filter(|&r| p.valid[r] && p.price_ok[r])
        .collect();
    let targets: Vec<Target> = rows
        .iter()
        .map(|&r| Target {
            date: p.date[r],
            isin: p.isin[r],
            static_idx: p.static_idx[r],
            tau_y: p.tau_y[r],
            zero_pct: p.zero_pct[r],
        })
        .collect();
    let values = model::value_with_threads(&d, &p, &targets, 8);
    // Every field, bit for bit, as on a single thread.
    let single = model::value_with_threads(&d, &p, &targets, 1);
    assert_eq!(values.len(), single.len());
    for (a, b) in values.iter().zip(&single) {
        assert_eq!(format!("{a:?}"), format!("{b:?}"));
    }
    let by_key: HashMap<(String, &str), usize> = rows
        .iter()
        .enumerate()
        .map(|(i, &r)| {
            let key = (engine::date::format(p.date[r]), d.isins.name(p.isin[r]));
            (key, i)
        })
        .collect();

    let (mut n, mut bad, mut worst) = (0, Vec::new(), [0.0f64; 4]);
    for line in lines {
        let f: Vec<&str> = line.split(',').collect();
        let num = |name: &str| f[col(name)].parse::<f64>().unwrap();
        let key = (f[col("date")].to_string(), f[col("isin")]);
        let &i = by_key
            .get(&key)
            .unwrap_or_else(|| panic!("missing {key:?}"));
        let (v, r) = (&values[i], rows[i]);
        assert_eq!(BUCKETS[v.bucket], f[col("bucket")], "{key:?}");
        assert_eq!(v.tier.to_string(), f[col("credit_tier")], "{key:?}");
        let mu = p.zero_pct[r] * 100.0 + v.spread_bp;
        // An infinite golden quantile means "no finite window yet": the engine must then have used
        // the static quantile and flagged the row UNBOUNDED.
        let qdiff = |ours: f64, name: &str| match num(name) {
            g if g.is_finite() => (ours - g).abs(),
            _ if v.unbounded => 0.0,
            _ => f64::INFINITY,
        };
        let diff = [
            (mu - num("mu")).abs(),
            (v.sigma_bp - num("sigma")).abs(),
            qdiff(v.q[0], "q90"),
            qdiff(v.q[1], "q95"),
        ];
        // Corrector inputs (golden prints 10 decimals; empty = NaN) and its output.
        let first = col("gap");
        for (j, ours) in v.features.iter().chain([&v.corr_bp]).enumerate() {
            let at = if j < v.features.len() {
                first + j
            } else {
                col("corr")
            };
            let ok = match f[at].parse::<f64>() {
                Ok(g) if !g.is_nan() => (ours - g).abs() < 1e-6,
                _ => ours.is_nan(),
            };
            assert!(ok, "{key:?} {}: {ours} vs '{}'", cols[at], f[at]);
        }
        for k in 0..4 {
            worst[k] = worst[k].max(diff[k]);
        }
        if diff.iter().any(|&x| x.is_nan() || x >= 1e-6) {
            bad.push((key.0.clone(), key.1.to_string(), diff));
        }
        n += 1;
    }
    eprintln!(
        "parity rows={n} worst mu/sigma/q90/q95 = {worst:?} bad={}",
        bad.len()
    );
    assert!(n > 3000);
    assert!(
        bad.is_empty(),
        "first mismatches: {:?}",
        &bad[..bad.len().min(5)]
    );
}
