//! Raw-file loaders: NSE ISIN-day trades, NSE month-end bond reports, CCIL zero curves.
//! Raw files are untrusted: every bad row/file is skipped and counted, never a panic.
//! Semantics mirror `research/data/common.py` + `build.py` (parity reference).

use crate::csv::{f64_field, latin1, lines, split_plain, split_quoted};
use crate::date::{self, Day};
use crate::dict::{FxMap, Interner};
use crate::json::{self, Val};
use crate::par;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

/// Skip/oddity counters by reason; printed to stderr by the CLI.
#[derive(Debug, Default, Clone)]
pub struct Stats {
    pub counts: BTreeMap<&'static str, usize>,
}

impl Stats {
    pub fn add(&mut self, k: &'static str, n: usize) {
        *self.counts.entry(k).or_default() += n;
    }
    pub fn get(&self, k: &str) -> usize {
        self.counts.get(k).copied().unwrap_or(0)
    }
}

/// Recursively list files under `dir` whose name starts with `prefix` and ends with `suffix`, sorted.
pub fn find_files(dir: &Path, prefix: &str, suffix: &str) -> Vec<PathBuf> {
    let mut out = Vec::new();
    let mut stack = vec![dir.to_path_buf()];
    while let Some(d) = stack.pop() {
        let Ok(rd) = std::fs::read_dir(&d) else {
            continue;
        };
        for e in rd.flatten() {
            let p = e.path();
            let Ok(ft) = e.file_type() else { continue };
            if ft.is_dir() {
                stack.push(p);
            } else if ft.is_file() {
                let n = e.file_name();
                let n = n.to_string_lossy();
                if n.starts_with(prefix) && n.ends_with(suffix) {
                    out.push(p);
                }
            }
        }
    }
    out.sort();
    out
}

// ---------------------------------------------------------------- trades

/// ISIN-day trade aggregates, structure of arrays. Missing numbers are NaN.
#[derive(Debug, Default, Clone)]
pub struct Trades {
    pub date: Vec<Day>,
    pub isin: Vec<u32>,
    pub ltp: Vec<f64>,
    pub ltv_lakh: Vec<f64>,
    pub ttv_lakh: Vec<f64>,
    pub lty_pct: Vec<f64>,
    pub wap: Vec<f64>,
    pub way_pct: Vec<f64>,
}

impl Trades {
    pub fn len(&self) -> usize {
        self.date.len()
    }
    pub fn is_empty(&self) -> bool {
        self.date.is_empty()
    }
}

/// Parse one `cbm_trd*.csv` buffer (header line first) and append to `t`.
pub fn parse_trades(buf: &[u8], isins: &mut Interner, t: &mut Trades, st: &mut Stats) {
    let mut f: Vec<&[u8]> = Vec::with_capacity(8);
    for (i, line) in lines(buf).enumerate() {
        if i == 0 {
            if !line.starts_with(b"Trade Date") {
                st.add("trades: file without header", 1);
            } else {
                continue;
            }
        }
        split_plain(line, &mut f);
        if f.len() != 8 {
            st.add("trades: wrong field count", 1);
            continue;
        }
        let Some(d) = date::parse(f[0]) else {
            st.add("trades: bad date", 1);
            continue;
        };
        let Ok(isin) = std::str::from_utf8(f[1]) else {
            st.add("trades: non-utf8 isin", 1);
            continue;
        };
        if isin.is_empty() {
            st.add("trades: empty isin", 1);
            continue;
        }
        let num = |b: &[u8]| f64_field(b).unwrap_or(f64::NAN);
        t.date.push(d);
        t.isin.push(isins.id(isin));
        t.ltp.push(num(f[2]));
        t.ltv_lakh.push(num(f[3]));
        t.ttv_lakh.push(num(f[4]));
        t.lty_pct.push(num(f[5]));
        t.wap.push(num(f[6]));
        t.way_pct.push(num(f[7]));
    }
}

pub fn load_trades(dir: &Path, isins: &mut Interner, st: &mut Stats) -> Trades {
    let files = find_files(dir, "cbm_trd", ".csv");
    let nthreads = std::thread::available_parallelism()
        .map_or(1, |n| n.get())
        .clamp(1, 8);
    let groups: Vec<&[PathBuf]> = files
        .chunks(files.len().div_ceil(nthreads).max(1))
        .collect();
    let parts = par::map(&groups, par::threads(), |g| {
        let (mut li, mut t, mut s) = (Interner::default(), Trades::default(), Stats::default());
        for p in g.iter() {
            match std::fs::read(p) {
                Ok(b) => {
                    s.add("trades: files", 1);
                    parse_trades(&b, &mut li, &mut t, &mut s);
                }
                Err(_) => s.add("trades: unreadable file", 1),
            }
        }
        (li, t, s)
    });
    // Merge in file order so global ids are deterministic.
    let mut t = Trades::default();
    for (li, p, s) in parts {
        for (k, v) in s.counts {
            st.add(k, v);
        }
        let map: Vec<u32> = (0..li.len() as u32).map(|i| isins.id(li.name(i))).collect();
        t.date.extend_from_slice(&p.date);
        t.isin.extend(p.isin.iter().map(|&i| map[i as usize]));
        t.ltp.extend_from_slice(&p.ltp);
        t.ltv_lakh.extend_from_slice(&p.ltv_lakh);
        t.ttv_lakh.extend_from_slice(&p.ttv_lakh);
        t.lty_pct.extend_from_slice(&p.lty_pct);
        t.wap.extend_from_slice(&p.wap);
        t.way_pct.extend_from_slice(&p.way_pct);
    }
    st.add("trades: rows", t.len());
    t
}

// ---------------------------------------------------------------- bond reports (static terms)

/// Static terms of one ISIN: the latest non-empty value of each field across all reports.
#[derive(Debug, Default, Clone, PartialEq)]
pub struct Static {
    pub isin: String,
    pub issuer_name: String,
    pub sectype: String,
    pub issue_desc: String,
    pub daycount: String,
    pub coupon_pct: Option<f64>,
    pub floating: bool,
    pub coupon_freq: Option<u32>,
    pub face_value: Option<f64>,
    pub issue_date: Option<Day>,
    pub maturity: Option<Day>,
    pub tax_free: bool,
    /// Listed in the newest bond report (default request universe).
    pub in_latest: bool,
}

impl Static {
    /// First 7 ISIN characters (issuer code).
    pub fn issuer_code(&self) -> &str {
        self.isin.get(..7).unwrap_or(&self.isin)
    }
}

const ST_COLS: [&str; 9] = [
    "Issue Name",
    "Maturity Date",
    "Issue Date",
    "Coupon Frequency",
    "Face Value",
    "Issuer",
    "Sectype",
    "Issue Desc",
    "Day Count Convention",
];

/// Raw latest-non-empty text per field, plus the floating flag.
#[derive(Debug, Default, Clone)]
struct RawStatic {
    f: [String; 9],
    floating: bool,
}

pub fn freq_from(s: &str) -> Option<u32> {
    match s {
        "Yearly" => Some(1),
        "Half Yearly" => Some(2),
        "Quarterly" => Some(4),
        "Monthly" => Some(12),
        _ => None,
    }
}

fn is_word(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

/// The `research/data` regex `TAX.?FREE|(?:\b|\d)TF(?:[^A-Z]|$)` on the upper-cased issue
/// description: "TF" must not run on into letters (TFCI, TFBL, TFSIL are issuer tickers).
pub fn desc_tax_free(desc: &str) -> bool {
    let u: Vec<char> = desc.to_uppercase().chars().collect();
    let at = |i: usize, s: &str| s.chars().enumerate().all(|(k, c)| u.get(i + k) == Some(&c));
    (0..u.len()).any(|i| {
        (at(i, "TAX") && (at(i + 3, "FREE") || at(i + 4, "FREE")))
            || (at(i, "TF")
                && (i == 0 || !is_word(u[i - 1]) || u[i - 1].is_ascii_digit())
                && !u.get(i + 2).is_some_and(char::is_ascii_uppercase))
    })
}

fn finish_static(isin: &str, r: &RawStatic) -> Static {
    let [name, mat, iss, freq, face, issuer, sectype, desc, dc] = &r.f;
    let sectype = sectype.clone();
    let tax_free = sectype == "PF" || sectype == "IF" || desc_tax_free(desc);
    Static {
        isin: isin.to_owned(),
        issuer_name: issuer.clone(),
        issue_desc: desc.clone(),
        daycount: dc.clone(),
        coupon_pct: f64_field(name.strip_suffix('%').unwrap_or(name).as_bytes()),
        floating: r.floating,
        coupon_freq: freq_from(freq),
        face_value: f64_field(face.as_bytes()),
        issue_date: date::parse(iss.as_bytes()),
        maturity: date::parse(mat.as_bytes()),
        tax_free,
        sectype,
        in_latest: false,
    }
}

/// Parse one bond report into `acc`, rows in REVERSE order, filling only still-empty fields.
/// Applied to reports newest-first this equals "latest non-empty value" (the `build.py` rule) while
/// allocating each kept string once.
fn parse_report_rev(buf: &[u8], acc: &mut FxMap<String, RawStatic>, st: &mut Stats) {
    let all: Vec<&[u8]> = lines(buf).collect();
    let mut f = Vec::new();
    let Some(h) = all.iter().position(|l| l.starts_with(b"Sectype")) else {
        st.add("bond report: no header (file skipped)", 1);
        return;
    };
    let n = split_quoted(all[h], &mut f);
    let names: Vec<String> = f[..n].iter().map(|c| latin1(c)).collect();
    let pos = |n: &str| names.iter().position(|h| h == n);
    let mut idx = [0; 9];
    for (k, c) in ST_COLS.iter().enumerate() {
        match pos(c) {
            Some(i) => idx[k] = i,
            None => {
                st.add("bond report: missing column (file skipped)", 1);
                return;
            }
        }
    }
    let Some(isin_i) = pos("ISIN") else {
        st.add("bond report: missing column (file skipped)", 1);
        return;
    };
    let mut plain: Vec<&[u8]> = Vec::with_capacity(n);
    for line in all[h + 1..].iter().rev() {
        let quoted = line.contains(&b'"');
        let nf = if quoted {
            split_quoted(line, &mut f)
        } else {
            split_plain(line, &mut plain);
            plain.len()
        };
        if nf != n {
            st.add("bond report: wrong field count", 1);
            continue;
        }
        st.add("bond report: rows", 1);
        let field = |i: usize| -> &[u8] {
            if quoted {
                &f[i]
            } else {
                plain[i]
            }
        };
        let isin = latin1(field(isin_i));
        let e = match acc.get_mut(&isin) {
            Some(e) => e,
            None => acc.entry(isin).or_default(),
        };
        for (k, &i) in idx.iter().enumerate() {
            let v = field(i);
            if e.f[k].is_empty() && !v.is_empty() {
                e.f[k] = latin1(v);
            }
        }
        e.floating |= field(idx[0]).eq_ignore_ascii_case(b"RESET");
    }
}

/// The ISO date in a report's file name, if it has a readable one.
fn report_date(p: &Path) -> Option<Day> {
    p.file_name()?
        .to_string_lossy()
        .strip_prefix("Corporate_bond_report_")
        .and_then(|n| n.get(..10))
        .and_then(|n| date::parse(n.as_bytes()))
}

/// Order reports by the ISO date in the file name (not by path), newest first; equal dates by file
/// name then path, descending. Names without a readable date count as oldest.
fn sort_newest_first(files: &mut [PathBuf]) {
    let key = |p: &PathBuf| {
        let name = p.file_name().map(|n| n.to_string_lossy().into_owned());
        (report_date(p), name, p.clone())
    };
    files.sort_by_cached_key(|p| std::cmp::Reverse(key(p)));
}

/// Zero rates above this (percent p.a.) are junk, not market data.
const MAX_ZERO_PCT: f64 = 100.0;

/// Stats key: reports left out because their file-name date is after the valuation date.
pub const REPORTS_AFTER: &str = "bond report: after valuation date, ignored";
/// Stats key: reports kept for the valuation date and read.
pub const REPORTS_READ: &str = "bond report: files";
/// Stats key: reports kept for the valuation date that could not be read.
pub const REPORTS_UNREADABLE: &str = "bond report: unreadable file";

/// Load the `Corporate_bond_report_*.csv` files whose file-name date is not after `until` (all of
/// them if `None`). Returns statics sorted by ISIN.
pub fn load_static(dir: &Path, until: Option<Day>, st: &mut Stats) -> Vec<Static> {
    let mut files = find_files(dir, "Corporate_bond_report_", ".csv");
    if let Some(until) = until {
        let found = files.len();
        // Dropped before any parsing, so a later report cannot influence anything.
        files.retain(|p| report_date(p).map_or(true, |d| d <= until));
        if files.len() < found {
            st.add(REPORTS_AFTER, found - files.len());
        }
    }
    sort_newest_first(&mut files);
    let mut newest: FxMap<String, RawStatic> = FxMap::default();
    if let Some(Ok(b)) = files.first().map(std::fs::read) {
        parse_report_rev(&b, &mut newest, &mut Stats::default());
    }
    let nthreads = std::thread::available_parallelism()
        .map_or(1, |n| n.get())
        .clamp(1, 8);
    let groups: Vec<&[PathBuf]> = files
        .chunks(files.len().div_ceil(nthreads).max(1))
        .collect();
    let parts = par::map(&groups, par::threads(), |g| {
        let (mut acc, mut s) = (FxMap::default(), Stats::default());
        for p in g.iter() {
            match std::fs::read(p) {
                Ok(b) => {
                    s.add(REPORTS_READ, 1);
                    parse_report_rev(&b, &mut acc, &mut s);
                }
                Err(_) => s.add(REPORTS_UNREADABLE, 1),
            }
        }
        (acc, s)
    });
    // Groups are newest-first too: fill-if-empty merge keeps the newest non-empty value.
    let mut acc: FxMap<String, RawStatic> = FxMap::default();
    for (part, s) in parts {
        for (k, v) in s.counts {
            st.add(k, v);
        }
        for (isin, r) in part {
            match acc.get_mut(&isin) {
                None => {
                    acc.insert(isin, r);
                }
                Some(e) => {
                    for (k, v) in r.f.into_iter().enumerate() {
                        if e.f[k].is_empty() {
                            e.f[k] = v;
                        }
                    }
                    e.floating |= r.floating;
                }
            }
        }
    }
    let mut out: Vec<Static> = acc.iter().map(|(k, v)| finish_static(k, v)).collect();
    out.sort_by(|a, b| a.isin.cmp(&b.isin));
    for s in &mut out {
        s.in_latest = newest.contains_key(&s.isin);
    }
    out
}

// ---------------------------------------------------------------- CCIL zero curves

/// Daily zero curves, flat storage: curve `k` has tenors `tenor[off[k]..off[k+1]]` (ascending).
#[derive(Debug, Default, Clone)]
pub struct Curves {
    pub dates: Vec<Day>,
    pub off: Vec<usize>,
    pub tenor: Vec<f64>,
    pub zero_pct: Vec<f64>,
}

/// `zerorate0_5` → 0.5, `zerorate_10_5` → 10.5, `zerorate00` → 0.
pub fn tenor_from_key(k: &str) -> Option<f64> {
    let t = k
        .strip_prefix("zerorate")?
        .trim_matches('_')
        .replace('_', ".");
    t.parse::<f64>().ok().filter(|v| v.is_finite() && *v >= 0.0)
}

impl Curves {
    pub fn len(&self) -> usize {
        self.dates.len()
    }
    pub fn is_empty(&self) -> bool {
        self.dates.is_empty()
    }
    pub fn points(&self, k: usize) -> (&[f64], &[f64]) {
        let r = self.off[k]..self.off[k + 1];
        (&self.tenor[r.clone()], &self.zero_pct[r])
    }
    /// Index of the latest curve dated ≤ `d` (the `build.py` convention for observed spreads).
    pub fn at_or_before(&self, d: Day) -> Option<usize> {
        self.dates.partition_point(|&x| x <= d).checked_sub(1)
    }
    /// Index of the latest curve dated < `d` (strict real-time information set).
    pub fn before(&self, d: Day) -> Option<usize> {
        self.dates.partition_point(|&x| x < d).checked_sub(1)
    }
    /// Linear interpolation in tenor, flat outside the grid (numpy `interp`).
    pub fn zero(&self, k: usize, tau: f64) -> f64 {
        let (t, z) = self.points(k);
        interp(t, z, tau)
    }
}

pub fn interp(t: &[f64], z: &[f64], x: f64) -> f64 {
    let n = t.len();
    if n == 0 {
        return f64::NAN;
    }
    if x <= t[0] {
        return z[0];
    }
    if x >= t[n - 1] {
        return z[n - 1];
    }
    let j = t.partition_point(|&v| v <= x); // 1..n-1
    let (t0, t1, z0, z1) = (t[j - 1], t[j], z[j - 1], z[j]);
    // numpy.interp's operation order: the corrector's trees split on exact derived values.
    (z1 - z0) / (t1 - t0) * (x - t0) + z0
}

/// Load all `zero_rates_*.json`. Drops placeholder zeros (≤ 0) and nulls; first (date, tenor) wins.
pub fn load_curves(dir: &Path, st: &mut Stats) -> Curves {
    let files = find_files(dir, "zero_rates_", ".json");
    let parsed = par::map(&files, par::threads(), |p| match std::fs::read(p) {
        Ok(b) => json::parse_array_of_objects(&b).map_err(|_| "ccil: bad json (file skipped)"),
        Err(_) => Err("ccil: unreadable file"),
    });
    // Sequential merge in file order: first (date, tenor) wins, like `unique(keep="first")` in `build.py`.
    let mut by_date: BTreeMap<Day, BTreeMap<u64, f64>> = BTreeMap::new();
    for recs in parsed {
        let recs = match recs {
            Ok(r) => r,
            Err(e) => {
                st.add(e, 1);
                continue;
            }
        };
        st.add("ccil: files", 1);
        for rec in recs {
            let d = rec.iter().find_map(|(k, v)| match (k.as_str(), v) {
                ("date", Val::Str(s)) => date::parse(s.as_bytes().get(..10).unwrap_or(b"")),
                _ => None,
            });
            let Some(d) = d else {
                st.add("ccil: record without date", 1);
                continue;
            };
            let m = by_date.entry(d).or_default();
            for (k, v) in &rec {
                let Some(t) = tenor_from_key(k) else { continue };
                match v {
                    Val::Num(z) if *z > MAX_ZERO_PCT => {
                        st.add("ccil: implausible rate dropped", 1);
                    }
                    Val::Num(z) if *z > 0.0 => {
                        m.entry(t.to_bits()).or_insert(*z);
                    }
                    _ => st.add("ccil: placeholder/null point dropped", 1),
                }
            }
        }
    }
    let mut c = Curves {
        off: vec![0],
        ..Default::default()
    };
    for (d, m) in by_date {
        let mut pts: Vec<(f64, f64)> = m.into_iter().map(|(t, z)| (f64::from_bits(t), z)).collect();
        if pts.is_empty() {
            st.add("ccil: empty curve dropped", 1);
            continue;
        }
        pts.sort_by(|a, b| a.0.total_cmp(&b.0));
        c.dates.push(d);
        for (t, z) in pts {
            c.tenor.push(t);
            c.zero_pct.push(z);
        }
        c.off.push(c.tenor.len());
    }
    c
}

// ---------------------------------------------------------------- everything

#[derive(Debug, Default, Clone)]
pub struct Data {
    pub isins: Interner,
    pub trades: Trades,
    pub statics: Vec<Static>,
    /// isin id → index into `statics` (u32::MAX = none).
    pub static_of: Vec<u32>,
    pub curves: Curves,
    pub stats: Stats,
}

impl Data {
    pub fn static_for(&self, isin: u32) -> Option<&Static> {
        let k = *self.static_of.get(isin as usize)?;
        self.statics.get(k as usize)
    }
}

/// The latest valuation date of a run: bond terms come only from reports dated up to it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AsOf {
    /// No limit (evaluation over the whole history).
    All,
    Date(Day),
    /// The last trading date in the data (the default valuation date).
    LastTradeDate,
}

/// Load a data root laid out like `data/raw` (nse_cbm_trades/, nse_bond_report/, ccil_zero_rates/),
/// using every bond report.
pub fn load(root: &Path) -> Data {
    load_as_of(root, AsOf::All)
}

/// `load`, with bond terms limited to the reports known at `as_of`.
pub fn load_as_of(root: &Path, as_of: AsOf) -> Data {
    let (mut st, mut st2, mut st3) = (Stats::default(), Stats::default(), Stats::default());
    let mut isins = Interner::default();
    // Trades first: the default valuation date, which limits the reports, comes from them.
    let (trades, curves) = std::thread::scope(|s| {
        let hc = s.spawn(|| load_curves(&root.join("ccil_zero_rates"), &mut st3));
        let t = load_trades(&root.join("nse_cbm_trades"), &mut isins, &mut st);
        // Workers only fail by panicking, which aborts the process (panic = "abort").
        (t, hc.join().unwrap_or_default())
    });
    let until = match as_of {
        AsOf::All => None,
        AsOf::Date(d) => Some(d),
        AsOf::LastTradeDate => trades.date.iter().copied().max(),
    };
    let statics = load_static(&root.join("nse_bond_report"), until, &mut st2);
    for (k, v) in st2.counts.into_iter().chain(st3.counts) {
        st.add(k, v);
    }
    for s in &statics {
        isins.id(&s.isin);
    }
    let mut static_of = vec![u32::MAX; isins.len()];
    for (k, s) in statics.iter().enumerate() {
        if let Some(i) = isins.get(&s.isin) {
            static_of[i as usize] = k as u32;
        }
    }
    Data {
        isins,
        trades,
        statics,
        static_of,
        curves,
        stats: st,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tenor_keys() {
        assert_eq!(tenor_from_key("zerorate00"), Some(0.0));
        assert_eq!(tenor_from_key("zerorate0_5"), Some(0.5));
        assert_eq!(tenor_from_key("zerorate09"), Some(9.0));
        assert_eq!(tenor_from_key("zerorate_10_5"), Some(10.5));
        assert_eq!(tenor_from_key("zerorate_50"), Some(50.0));
        assert_eq!(tenor_from_key("id"), None);
    }

    #[test]
    fn reports_ordered_by_date_in_name_not_path() {
        let mut f: Vec<PathBuf> = [
            "z/Corporate_bond_report_2023-01-31.csv",
            "a/Corporate_bond_report_2024-01-31.csv",
            "m/Corporate_bond_report_latest.csv",
            "b/Corporate_bond_report_2023-01-31.csv",
        ]
        .iter()
        .map(PathBuf::from)
        .collect();
        sort_newest_first(&mut f);
        let got: Vec<_> = f.iter().map(|p| p.to_str().unwrap()).collect();
        assert_eq!(
            got,
            [
                "a/Corporate_bond_report_2024-01-31.csv",
                "z/Corporate_bond_report_2023-01-31.csv",
                "b/Corporate_bond_report_2023-01-31.csv",
                "m/Corporate_bond_report_latest.csv",
            ]
        );
    }

    #[test]
    fn tax_free_regex() {
        assert!(desc_tax_free("NHAI Tax Free 2031"));
        assert!(desc_tax_free("PFC TAX-FREE"));
        assert!(desc_tax_free("IRFC 8.1% TF 2027"));
        assert!(desc_tax_free("8.1TF NHAI"));
        assert!(desc_tax_free("NHAI TF"));
        assert!(!desc_tax_free("TFCI 9% 2027"));
        assert!(!desc_tax_free("8.1TFSIL"));
        assert!(!desc_tax_free("SOFTFLOW 2027"));
        assert!(!desc_tax_free("TAXABLE"));
    }

    #[test]
    fn interp_flat_outside() {
        let t = [0.0, 1.0, 2.0];
        let z = [5.0, 6.0, 8.0];
        assert_eq!(interp(&t, &z, -1.0), 5.0);
        assert_eq!(interp(&t, &z, 1.5), 7.0);
        assert_eq!(interp(&t, &z, 1.0), 6.0);
        assert_eq!(interp(&t, &z, 9.0), 8.0);
    }

    #[test]
    fn trades_skip_bad_rows() {
        let buf = b"Trade Date,ISIN,a,b,c,d,e,f\n04-Dec-2026,INE1 ,1,2,3,-,5,6\nbad,row\nxx-Dec-2026,I,1,2,3,4,5,6\n";
        let (mut i, mut t, mut s) = (Interner::default(), Trades::default(), Stats::default());
        parse_trades(buf, &mut i, &mut t, &mut s);
        assert_eq!(t.len(), 1);
        assert!(t.lty_pct[0].is_nan());
        assert_eq!(i.name(t.isin[0]), "INE1");
        assert_eq!(s.get("trades: wrong field count"), 1);
        assert_eq!(s.get("trades: bad date"), 1);
    }
}
