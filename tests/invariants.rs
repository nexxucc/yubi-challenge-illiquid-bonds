//! Output invariants I1–I10 (CONTRACTS/output_schema.md) on a small synthetic data set.

use engine::{date, io, panel, predict, schedule};
use std::collections::HashMap;
use std::fmt::Write as _;
use std::path::{Path, PathBuf};
use std::process::Command;

const BONDS: [(&str, &str, &str, u32); 5] = [
    // isin, coupon, maturity, first trading day it prints on
    ("INE001A07AA1", "8.00%", "15-Jun-2030", 0),
    ("INE001A07AB9", "7.50%", "01-Mar-2028", 0),
    ("INE002A08AC5", "9.10%", "30-Sep-2027", 3),
    ("INE001A07AD3", "8.20%", "20-Mar-2024", 0), // near maturity at the end, then matured
    ("INE003A07AE7", "8.40%", "10-Oct-2031", u32::MAX), // never trades
];
const FLAT_ZERO: f64 = 7.0;

fn days(n: usize) -> Vec<i32> {
    let start = date::ymd(2024, 1, 1).unwrap();
    (0..)
        .map(|k| start + k)
        .filter(|&d| date::weekday(d) < 5)
        .take(n)
        .collect()
}

fn dmy(d: i32) -> String {
    const M: [&str; 12] = [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ];
    let (y, m, dd) = date::civil_from_days(d);
    format!("{dd:02}-{}-{y}", M[m as usize - 1])
}

/// Write a data root with `n` trading days; `extra` is appended to the trade files verbatim.
fn fixture(name: &str, n: usize, curve_days: usize, extra: &str) -> PathBuf {
    let root = Path::new(env!("CARGO_TARGET_TMPDIR")).join(name);
    let _ = std::fs::remove_dir_all(&root);
    for sub in ["nse_cbm_trades", "nse_bond_report", "ccil_zero_rates"] {
        std::fs::create_dir_all(root.join(sub)).unwrap();
    }
    let all = days(n.max(curve_days));
    for (k, &d) in all.iter().take(n).enumerate() {
        let mut s = String::from("Trade Date,ISIN,a,b,c,d,e,f\n");
        for (j, &(isin, cpn, mat, first)) in BONDS.iter().enumerate() {
            let maturity = date::parse(mat.as_bytes()).unwrap();
            if first == u32::MAX || (k as u32) < first || (k + j) % 3 == 2 || maturity <= d {
                continue;
            }
            let b = schedule::Bond {
                coupon_pct: cpn.trim_end_matches('%').parse().unwrap(),
                freq: 1,
                maturity,
                issue: None,
            };
            let way = 8.5 + 0.3 * j as f64 + 0.05 * ((k * 7 + j) % 5) as f64;
            let mut f = schedule::Flows::default();
            assert!(f.build(&b, d));
            let wap = f.price(way).0;
            writeln!(
                s,
                "{},{isin} ,{wap:.4},5.00,{}.00,{way:.4},{wap:.4},{way:.4}",
                dmy(d),
                100 + k
            )
            .unwrap();
        }
        s.push_str(extra);
        std::fs::write(
            root.join(format!(
                "nse_cbm_trades/cbm_trd{}.csv",
                date::format(d).replace('-', "")
            )),
            s,
        )
        .unwrap();
    }
    let mut r = String::from("title\n\n\n\n\nSectype,Issue Name,Issue Desc,Issuer,Face Value,Issue Date,Maturity Date,Coupon Frequency,Day Count Convention,ISIN\n");
    for (isin, cpn, mat, _) in BONDS {
        writeln!(
            r,
            "DB,{cpn},x,\"ACME, LTD\",100.00,01-Jan-2020,{mat},Yearly,ACTUALby365,{isin}"
        )
        .unwrap();
    }
    r.push_str("garbage,row\n");
    std::fs::write(
        root.join("nse_bond_report/Corporate_bond_report_2024-01-31.csv"),
        r,
    )
    .unwrap();
    for &d in all.iter().take(curve_days) {
        let iso = date::format(d);
        let json = format!("[{{\"date\": \"{iso} 00:00:00.0\", \"zerorate00\": {FLAT_ZERO}, \"zerorate_10\": {FLAT_ZERO}, \"zerorate_50\": 0.0}}]");
        std::fs::write(
            root.join(format!("ccil_zero_rates/zero_rates_{iso}.json")),
            json,
        )
        .unwrap();
    }
    root
}

fn requests() -> String {
    let d = days(120);
    let mut s = String::from("valuation_date,isin\n");
    for k in [0usize, 1, 5, 40, 56, 79] {
        for (isin, ..) in BONDS {
            writeln!(s, "{},{isin}", date::format(d[k])).unwrap();
        }
    }
    // Out of scope, unknown, and an exact duplicate.
    let last = date::format(d[79]);
    write!(
        s,
        "{last},INE999Z01ZZ9\n{last},NOTANISIN\n{last},INE001A07AA1\n"
    )
    .unwrap();
    s
}

fn value(root: &Path, reqs: &str) -> String {
    let data = io::load(root);
    let p = panel::build(&data);
    let mut st = io::Stats::default();
    let r = predict::parse_requests(reqs.as_bytes(), &mut st).unwrap();
    predict::run(&data, &p, &r, &mut st)
}

fn rows(csv: &str) -> Vec<HashMap<&str, &str>> {
    let mut it = csv.lines();
    let h: Vec<&str> = it.next().unwrap().split(',').collect();
    it.map(|l| {
        let v: Vec<&str> = l.split(',').collect();
        assert_eq!(v.len(), h.len(), "{l}");
        h.iter().copied().zip(v).collect()
    })
    .collect()
}

#[test]
fn schema_echo_and_numeric_invariants() {
    let root = fixture("inv_main", 80, 80, "");
    let reqs = requests();
    let csv = value(&root, &reqs);
    // I1
    assert_eq!(csv.lines().next().unwrap(), predict::HEADER);
    let out = rows(&csv);
    // I2
    assert_eq!(out.len(), reqs.lines().count() - 1);
    for (r, q) in out.iter().zip(reqs.lines().skip(1)) {
        assert_eq!(format!("{},{}", r["valuation_date"], r["isin"]), q);
    }
    let mut seen = std::collections::HashSet::new();
    for r in &out {
        let status = r["status"];
        seen.insert(status);
        let num = |k: &str| -> f64 {
            let v: f64 = r[k]
                .parse()
                .unwrap_or_else(|_| panic!("{k} empty in {r:?}"));
            assert!(v.is_finite(), "{k}"); // I3
            v
        };
        if status == "OUT_OF_SCOPE" || status == "MATURED" {
            assert_eq!(r["clean_price"], "");
            assert_eq!(r["spread_bp"], "");
            continue;
        }
        // I4
        let s: Vec<f64> = [
            "spread_lo95_bp",
            "spread_lo90_bp",
            "spread_bp",
            "spread_hi90_bp",
            "spread_hi95_bp",
        ]
        .map(num)
        .into();
        let p: Vec<f64> = [
            "price_lo95",
            "price_lo90",
            "clean_price",
            "price_hi90",
            "price_hi95",
        ]
        .map(num)
        .into();
        assert!(s.windows(2).all(|w| w[0] <= w[1]), "{s:?}");
        assert!(p.windows(2).all(|w| w[0] <= w[1]), "{p:?}");
        // I5
        assert!(num("sigma_bp") > 0.0 && num("clean_price") > 0.0);
        if status == "COLD_START" {
            assert_eq!(r["days_since_trade"], "");
        }
        // I6 and I7
        let (_, cpn, mat, _) = BONDS.iter().find(|b| b.0 == r["isin"]).unwrap();
        let b = schedule::Bond {
            coupon_pct: cpn.trim_end_matches('%').parse().unwrap(),
            freq: 1,
            maturity: date::parse(mat.as_bytes()).unwrap(),
            issue: None,
        };
        let mut f = schedule::Flows::default();
        assert!(f.build(&b, date::parse(r["valuation_date"].as_bytes()).unwrap()));
        assert!((f.price(num("ytm_pct")).0 - num("clean_price")).abs() < 1e-6);
        assert!((FLAT_ZERO + num("spread_bp") / 100.0 - num("ytm_pct")).abs() < 1e-9);
    }
    for s in [
        "OK",
        "COLD_START",
        "OUT_OF_SCOPE",
        "MATURED",
        "NEAR_MATURITY",
    ] {
        assert!(seen.contains(s), "status {s} not exercised: {seen:?}");
    }
    // I8
    assert_eq!(csv, value(&root, &reqs));
}

/// I9: trades dated >= t and curves dated > t must not change any row for date t.
#[test]
fn no_lookahead() {
    let t = days(60)[59];
    let mut reqs = String::from("valuation_date,isin\n");
    for (isin, ..) in BONDS {
        writeln!(reqs, "{},{isin}", date::format(t)).unwrap();
    }
    // History strictly before t, curve up to t ...
    let before = value(&fixture("inv_before", 59, 60, ""), &reqs);
    // ... versus trades through day 100 and curves through day 100.
    let after = value(&fixture("inv_after", 100, 100, ""), &reqs);
    assert_eq!(before, after);

    // Same with several sessions missing between the last known trade and t.
    let short = value(&fixture("inv_gap_before", 50, 60, ""), &reqs);
    let root = fixture("inv_gap_after", 100, 100, "");
    for &d in &days(59)[50..] {
        let name = format!("cbm_trd{}.csv", date::format(d).replace('-', ""));
        std::fs::remove_file(root.join("nse_cbm_trades").join(name)).unwrap();
    }
    assert_eq!(short, value(&root, &reqs));
}

/// I10: bad input is skipped and counted; the binary never panics.
#[test]
fn bad_rows_are_skipped_not_fatal() {
    let junk = "garbage\n\u{0}\u{1},,,,,,,\n99-Zzz-2024,X,1,2,3,4,5,6\n01-Jan-2024,INE001A07AA1,NaN,inf,-,1e999,NaN,NaN\n,,,\n";
    let root = fixture("inv_junk", 30, 30, junk);
    let huge = days(30)[29];
    let iso = date::format(huge);
    std::fs::write(
        root.join(format!("ccil_zero_rates/zero_rates_{iso}.json")),
        format!("[{{\"date\": \"{iso}\", \"zerorate00\": 7.0, \"zerorate05\": 1e300, \"zerorate_10\": 7.0}}]"),
    )
    .unwrap();
    std::fs::write(
        root.join("ccil_zero_rates/zero_rates_2030-01-01.json"),
        b"{not json",
    )
    .unwrap();
    std::fs::write(
        root.join("nse_bond_report/Corporate_bond_report_2030-01-01.csv"),
        b"\xff\xfe\x00junk",
    )
    .unwrap();
    std::fs::write(
        root.join("req.csv"),
        "valuation_date,isin\nbad,row\n2024-02-01,INE001A07AA1\n1800-01-01,X\n,\n",
    )
    .unwrap();
    let out = root.join("out");
    let o = Command::new(env!("CARGO_BIN_EXE_engine"))
        .arg("run")
        .arg("--in")
        .arg(&root)
        .arg("--out")
        .arg(&out)
        .arg("--requests")
        .arg(root.join("req.csv"))
        .output()
        .unwrap();
    let err = String::from_utf8_lossy(&o.stderr);
    assert!(o.status.success(), "{err}");
    for k in [
        "trades: wrong field count",
        "trades: bad date",
        "ccil: bad json",
        "ccil: implausible rate dropped",
        "requests: bad row (reported OUT_OF_SCOPE)",
    ] {
        assert!(err.contains(k), "missing '{k}' in: {err}");
    }
    let csv = std::fs::read_to_string(out.join("predictions.csv")).unwrap();
    assert!(!csv.contains("NaN") && !csv.contains("inf"), "{csv}");
    assert_eq!(
        csv.lines().count(),
        5 // header + one row per non-blank request line
    );
}

#[test]
fn empty_input_is_a_clean_error() {
    let root = Path::new(env!("CARGO_TARGET_TMPDIR")).join("inv_empty");
    std::fs::create_dir_all(&root).unwrap();
    let o = Command::new(env!("CARGO_BIN_EXE_engine"))
        .arg("run")
        .arg("--in")
        .arg(&root)
        .arg("--out")
        .arg(root.join("out"))
        .output()
        .unwrap();
    assert_eq!(o.status.code(), Some(2));
}

/// I8 across thread counts: the binary writes the same bytes on one thread and on many.
#[test]
fn output_bytes_do_not_depend_on_thread_count() {
    // Long enough that the corrector stage has several blocks to share out.
    let root = fixture("inv_threads", 250, 250, "");
    let all = days(250);
    let mut reqs = String::from("valuation_date,isin\n");
    for k in [249usize, 3, 120, 0, 200] {
        for (isin, ..) in BONDS {
            writeln!(reqs, "{},{isin}", date::format(all[k])).unwrap();
        }
    }
    let req_file = root.join("requests.csv");
    std::fs::write(&req_file, reqs).unwrap();
    let run = |threads: &str| {
        let out = root.join(format!("out{threads}"));
        let status = Command::new(env!("CARGO_BIN_EXE_engine"))
            .env("ENGINE_THREADS", threads)
            .arg("run")
            .arg("--in")
            .arg(&root)
            .arg("--out")
            .arg(&out)
            .arg("--requests")
            .arg(&req_file)
            .output()
            .unwrap()
            .status;
        assert!(status.success());
        std::fs::read(out.join("predictions.csv")).unwrap()
    };
    let one = run("1");
    assert_eq!(one.iter().filter(|&&b| b == b'\n').count(), 26);
    for threads in ["2", "3", "8"] {
        assert!(run(threads) == one, "{threads} threads");
    }
}

/// Run the binary on `root`; returns the predictions and stderr.
fn run_binary(root: &Path, out: &str, requests: Option<&str>) -> (String, String) {
    let out = root.join(out);
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_engine"));
    cmd.arg("run").arg("--in").arg(root).arg("--out").arg(&out);
    if let Some(r) = requests {
        let file = root.join("requests.csv");
        std::fs::write(&file, r).unwrap();
        cmd.arg("--requests").arg(file);
    }
    let o = cmd.output().unwrap();
    let err = String::from_utf8_lossy(&o.stderr).into_owned();
    assert!(o.status.success(), "{err}");
    let csv = std::fs::read_to_string(out.join("predictions.csv")).unwrap();
    (csv, err)
}

/// A bond report dated `date` that changes the first bond's terms and adds an ISIN.
fn later_report(root: &Path, date: &str) {
    let mut r = String::from("title\n\n\n\n\nSectype,Issue Name,Issue Desc,Issuer,Face Value,Issue Date,Maturity Date,Coupon Frequency,Day Count Convention,ISIN\n");
    for isin in [BONDS[0].0, "INE004A07AF0"] {
        writeln!(
            r,
            "DB,12.00%,x,NEWCO,100.00,01-Jan-2020,15-Jun-2035,Half Yearly,ACTUALby365,{isin}"
        )
        .unwrap();
    }
    std::fs::write(
        root.join(format!("nse_bond_report/Corporate_bond_report_{date}.csv")),
        r,
    )
    .unwrap();
}

/// I9 for bond terms: a report dated after the valuation date changes nothing.
#[test]
fn later_bond_reports_leave_rows_unchanged() {
    let root = fixture("inv_pit", 80, 80, "");
    let all = days(80);
    let mut reqs = String::from("valuation_date,isin\n");
    for k in [40usize, 25] {
        for isin in BONDS.map(|b| b.0).into_iter().chain(["INE004A07AF0"]) {
            writeln!(reqs, "{},{isin}", date::format(all[k])).unwrap();
        }
    }
    let t = date::format(all[40]);
    let (asked, err) = run_binary(&root, "asked", Some(&reqs));
    assert!(!err.contains("after valuation date"), "{err}");
    let (default, _) = run_binary(&root, "default", None);

    // After t but before the last trading date: hidden from the requests, seen by the default run.
    later_report(&root, &date::format(all[41]));
    let (again, err) = run_binary(&root, "asked2", Some(&reqs));
    assert!(again == asked, "a report after {t} changed rows");
    assert!(
        err.contains("bond report: after valuation date, ignored: 1"),
        "{err}"
    );
    assert!(run_binary(&root, "seen", None).0 != default);

    // After the last trading date: hidden from the default run too.
    std::fs::remove_file(root.join(format!(
        "nse_bond_report/Corporate_bond_report_{}.csv",
        date::format(all[41])
    )))
    .unwrap();
    later_report(&root, "2025-01-31");
    let (again, err) = run_binary(&root, "default2", None);
    assert!(again == default);
    assert!(err.contains("ignored: 1"), "{err}");

    // A report dated t itself is known at t.
    later_report(&root, &t);
    assert!(run_binary(&root, "same_day", Some(&reqs)).0 != asked);

    // Every report postdates the valuation date: rows are present and out of scope.
    let early = format!("valuation_date,isin\n{},{}\n", "2023-06-01", BONDS[0].0);
    let (out, err) = run_binary(&root, "early", Some(&early));
    assert_eq!(rows(&out)[0]["status"], "OUT_OF_SCOPE");
    assert!(err.contains("ignored: 3"), "{err}");
}

/// A report kept for the valuation date that yields no bonds is a broken input, even when
/// another report postdates the valuation date.
#[test]
fn unusable_report_is_an_error_beside_a_later_one() {
    let root = fixture("inv_bad_report", 40, 40, "");
    for e in std::fs::read_dir(root.join("nse_bond_report")).unwrap() {
        std::fs::remove_file(e.unwrap().path()).unwrap();
    }
    std::fs::write(
        root.join("nse_bond_report/Corporate_bond_report_2023-12-29.csv"),
        "no header here\n",
    )
    .unwrap();
    later_report(&root, "2030-01-31");
    let o = Command::new(env!("CARGO_BIN_EXE_engine"))
        .arg("run")
        .arg("--in")
        .arg(&root)
        .arg("--out")
        .arg(root.join("out"))
        .output()
        .unwrap();
    let err = String::from_utf8_lossy(&o.stderr);
    assert_eq!(o.status.code(), Some(2), "{err}");
    assert!(err.contains("ignored: 1"), "{err}");
}
