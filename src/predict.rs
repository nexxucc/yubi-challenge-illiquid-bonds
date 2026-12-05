//! Requests → statuses → model values → `predictions.csv` (CONTRACTS/output_schema.md).

use crate::csv::{lines, split_quoted};
use crate::date::{self, Day};
use crate::io::{Data, Stats};
use crate::model::{self, Target, Valuation, BUCKETS};
use crate::panel::{bond_of, isin_out_of_scope, year_fraction, Panel, MIN_TAU_Y};
use crate::schedule::Flows;
use std::fmt::Write as _;
use std::time::{Duration, Instant};

pub const HEADER: &str = "valuation_date,isin,status,clean_price,ytm_pct,spread_bp,sigma_bp,spread_lo90_bp,spread_hi90_bp,spread_lo95_bp,spread_hi95_bp,price_lo90,price_hi90,price_lo95,price_hi95,days_since_trade,liquidity_bucket,credit_tier";

/// Yields are kept inside this range (percent) so every price stays finite and positive.
const YTM_RANGE: (f64, f64) = (-50.0, 500.0);

/// One requested row. `date` is `None` when the file's date cannot be parsed; the row is still
/// emitted (I2), with `date_text` echoed.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Request {
    pub date: Option<Day>,
    pub date_text: String,
    pub isin: String,
    /// The ISIN cell as read is a plain alphanumeric code; otherwise `isin` is only an echo.
    pub isin_ok: bool,
}

/// Request text made safe to echo into one CSV cell.
fn echo(raw: &[u8]) -> String {
    raw.iter()
        .filter(|&&c| (c.is_ascii_graphic() || c == b' ') && c != b',' && c != b'"')
        .take(32)
        .map(|&c| c as char)
        .collect::<String>()
        .trim()
        .to_string()
}

/// Parse a `valuation_date,isin` file (quoted fields allowed). Every non-blank data line becomes
/// a request; unreadable ones are counted and later reported as OUT_OF_SCOPE.
pub fn parse_requests(buf: &[u8], st: &mut Stats) -> Result<Vec<Request>, String> {
    let mut f = Vec::new();
    let mut it = lines(buf);
    let header = it.next().ok_or("requests file is empty")?;
    let n = split_quoted(
        header.strip_prefix(b"\xef\xbb\xbf").unwrap_or(header),
        &mut f,
    );
    let col = |name: &[u8]| f[..n].iter().position(|c| c.eq_ignore_ascii_case(name));
    let (Some(di), Some(ii)) = (col(b"valuation_date"), col(b"isin")) else {
        return Err("requests header must contain valuation_date,isin".into());
    };
    let mut out = Vec::new();
    for line in it {
        if line.iter().all(u8::is_ascii_whitespace) {
            continue;
        }
        let n = split_quoted(line, &mut f);
        let cell = |i: usize| f[..n].get(i).map_or(&[][..], Vec::as_slice);
        let date = date::parse(cell(di));
        // Validate the cell itself: sanitising first could turn junk into a real ISIN.
        let raw = cell(ii).trim_ascii();
        let isin_ok =
            !raw.is_empty() && raw.len() <= 32 && raw.iter().all(u8::is_ascii_alphanumeric);
        let isin = echo(raw).to_ascii_uppercase();
        if date.is_none() || !isin_ok {
            st.add("requests: bad row (reported OUT_OF_SCOPE)", 1);
        }
        out.push(Request {
            date,
            date_text: date.map_or_else(|| echo(cell(di)), date::format),
            isin,
            isin_ok,
        });
    }
    Ok(out)
}

/// Every unmatured ISIN of the newest bond report, valued at the last trading date in the data.
pub fn default_requests(d: &Data, p: &Panel) -> Vec<Request> {
    let Some(&date) = p.calendar.last() else {
        return Vec::new();
    };
    d.statics
        .iter()
        .filter(|s| s.in_latest && s.maturity.map_or(true, |m| m > date))
        .map(|s| Request {
            date: Some(date),
            date_text: date::format(date),
            isin: s.isin.clone(),
            isin_ok: true,
        })
        .collect()
}

enum Plan {
    Empty(&'static str),
    /// Index into the model targets, plus the curve used.
    Value {
        t: usize,
        curve: usize,
    },
}

fn cell(out: &mut String, v: f64) {
    // `Display` prints the shortest exact decimal: deterministic and round-trip safe.
    let _ = write!(out, ",{v}");
}

/// Value all requests and render the CSV (one row per request, same order).
pub fn run(d: &Data, p: &Panel, requests: &[Request], st: &mut Stats) -> String {
    run_timed(d, p, requests, st).0
}

/// `run`, also returning the time spent rendering the CSV (after valuation).
pub fn run_timed(d: &Data, p: &Panel, requests: &[Request], st: &mut Stats) -> (String, Duration) {
    let mut targets: Vec<Target> = Vec::new();
    let plans: Vec<Plan> = requests
        .iter()
        .map(|r| {
            let (Some(date), true) = (r.date, r.isin_ok) else {
                return Plan::Empty("OUT_OF_SCOPE");
            };
            let id = d.isins.get(&r.isin);
            let s = id.and_then(|i| d.static_for(i));
            let (Some(isin), Some(s), None) = (id, s, isin_out_of_scope(&r.isin, s)) else {
                return Plan::Empty("OUT_OF_SCOPE");
            };
            let Some(b) = bond_of(s) else {
                return Plan::Empty("OUT_OF_SCOPE");
            };
            if b.maturity <= date {
                return Plan::Empty("MATURED");
            }
            // Before the known issue date the bond did not exist: no coupons to price.
            if s.issue_date.is_some_and(|issued| date < issued) {
                st.add("requests: valuation date before issue date", 1);
                return Plan::Empty("OUT_OF_SCOPE");
            }
            // Curve of day t, else the latest earlier one; never a later one.
            let Some(curve) = d.curves.at_or_before(date) else {
                st.add("requests: no curve on or before valuation date", 1);
                return Plan::Empty("OUT_OF_SCOPE");
            };
            let tau_y = year_fraction(date, b.maturity);
            let zero_pct = d.curves.zero(curve, tau_y);
            targets.push(Target {
                zero_pct,
                date,
                isin,
                static_idx: d.static_of[isin as usize],
                tau_y,
            });
            Plan::Value {
                t: targets.len() - 1,
                curve,
            }
        })
        .collect();
    let values = model::value(d, p, &targets);
    let rendering = Instant::now();

    let mut out = String::with_capacity(64 + requests.len() * 220);
    out.push_str(HEADER);
    out.push('\n');
    let mut flows = Flows::default();
    for (r, plan) in requests.iter().zip(&plans) {
        let _ = write!(out, "{},{}", r.date_text, r.isin);
        match *plan {
            Plan::Empty(status) => empty_row(&mut out, status),
            Plan::Value { t, curve } => {
                let (tg, v) = (&targets[t], &values[t]);
                let s = &d.statics[tg.static_idx as usize];
                match bond_of(s) {
                    Some(b) if flows.build(&b, tg.date) => {
                        value_row(&mut out, tg, v, d.curves.zero(curve, tg.tau_y), &flows);
                    }
                    _ => empty_row(&mut out, "OUT_OF_SCOPE"),
                }
            }
        }
        out.push('\n');
    }
    (out, rendering.elapsed())
}

fn empty_row(out: &mut String, status: &str) {
    out.push(',');
    out.push_str(status);
    // 15 empty cells: 12 numerics, days_since_trade, liquidity_bucket, credit_tier.
    for _ in 0..15 {
        out.push(',');
    }
}

/// Highest yield allowed for this bond: accrued interest can exceed the present value at extreme
/// yields, which would make the clean price negative (I5).
fn max_ytm(flows: &Flows) -> f64 {
    const MIN_PRICE: f64 = 1e-3;
    let (mut lo, mut hi) = YTM_RANGE;
    if flows.price(hi).0 >= MIN_PRICE {
        return hi;
    }
    for _ in 0..60 {
        let mid = 0.5 * (lo + hi);
        if flows.price(mid).0 >= MIN_PRICE {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    lo
}

fn value_row(out: &mut String, tg: &Target, v: &Valuation, zero_pct: f64, flows: &Flows) {
    let status = if tg.tau_y <= MIN_TAU_Y {
        "NEAR_MATURITY"
    } else if v.days_since.is_none() {
        "COLD_START"
    } else if v.unbounded {
        "UNBOUNDED"
    } else {
        "OK"
    };
    let top = max_ytm(flows);
    let clamp = |y: f64| y.clamp(YTM_RANGE.0, top);
    let ytm = clamp(zero_pct + v.spread_bp / 100.0);
    // Keep ytm = zero + spread/100 exact even if the point had to be clamped.
    let spread = (ytm - zero_pct) * 100.0;
    let bound = |k: f64| (clamp(zero_pct + (spread + k * v.sigma_bp) / 100.0) - zero_pct) * 100.0;
    let (lo90, hi90) = (bound(-v.q[0]).min(spread), bound(v.q[0]).max(spread));
    let (lo95, hi95) = (bound(-v.q[1]).min(lo90), bound(v.q[1]).max(hi90));
    let price = |s: f64| flows.price(zero_pct + s / 100.0).0;
    out.push(',');
    out.push_str(status);
    // Price falls as yield rises: price bounds are the image of the opposite spread bounds.
    for x in [
        flows.price(ytm).0,
        ytm,
        spread,
        v.sigma_bp,
        lo90,
        hi90,
        lo95,
        hi95,
        price(hi90),
        price(lo90),
        price(hi95),
        price(lo95),
    ] {
        cell(out, x);
    }
    match v.days_since {
        Some(n) => {
            let _ = write!(out, ",{n}");
        }
        None => out.push(','),
    }
    let _ = write!(out, ",{},{}", BUCKETS[v.bucket], v.tier);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_request_line_is_kept_and_quotes_are_read() {
        let mut st = Stats::default();
        let r = parse_requests(
            b"isin,valuation_date\r\nine001a07ab1 ,2026-01-05\n\"INE001A07AB1\",\"2026-01-05\"\nX,not,a date\n\n,2026-01-05\n",
            &mut st,
        )
        .unwrap();
        assert_eq!(r.len(), 4);
        assert_eq!(r[0], r[1]);
        assert_eq!(r[0].isin, "INE001A07AB1");
        assert_eq!((r[2].date, r[2].date_text.as_str()), (None, "not"));
        assert_eq!(r[3].isin, "");
        let junk = parse_requests(
            b"valuation_date,isin\n2026-01-05,\"INE001,A07AA1\"\n",
            &mut st,
        )
        .unwrap();
        assert!(!junk[0].isin_ok);
        assert_eq!(st.get("requests: bad row (reported OUT_OF_SCOPE)"), 3);
        assert!(parse_requests(b"a,b\n", &mut st).is_err());
        assert!(parse_requests(b"", &mut st).is_err());
    }

    #[test]
    fn extreme_yield_keeps_price_positive() {
        let b = crate::schedule::Bond {
            coupon_pct: 12.0,
            freq: 1,
            maturity: date::ymd(2030, 6, 15).unwrap(),
            issue: None,
        };
        let mut f = Flows::default();
        assert!(f.build(&b, date::ymd(2026, 3, 1).unwrap()));
        let top = max_ytm(&f);
        assert!(top <= YTM_RANGE.1 && f.price(top).0 > 0.0);
    }

    #[test]
    fn empty_row_has_all_columns() {
        let mut s = String::from("d,i");
        empty_row(&mut s, "MATURED");
        assert_eq!(s.split(',').count(), HEADER.split(',').count());
    }
}
