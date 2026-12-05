//! Dates as i32 days since 1970-01-01 (no chrono). Algorithms from H. Hinnant.

pub type Day = i32;

/// Days since 1970-01-01 for a proleptic Gregorian date. Caller validates ranges.
pub fn days_from_civil(y: i32, m: u32, d: u32) -> Day {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = (y - era * 400) as u32; // [0, 399]
    let mp = (m + 9) % 12; // March = 0
    let doy = (153 * mp + 2) / 5 + d - 1; // [0, 365]
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy; // [0, 146096]
    era * 146_097 + doe as i32 - 719_468
}

/// Inverse of [`days_from_civil`].
pub fn civil_from_days(z: Day) -> (i32, u32, u32) {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u32;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe as i32 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    (if m <= 2 { y + 1 } else { y }, m, d)
}

pub fn is_leap(y: i32) -> bool {
    (y % 4 == 0 && y % 100 != 0) || y % 400 == 0
}

pub fn days_in_month(y: i32, m: u32) -> u32 {
    match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if is_leap(y) => 29,
        2 => 28,
        _ => 0,
    }
}

/// Checked constructor: None for impossible dates or years outside 1900..=2200.
pub fn ymd(y: i32, m: u32, d: u32) -> Option<Day> {
    if !(1900..=2200).contains(&y) || !(1..=12).contains(&m) || d == 0 || d > days_in_month(y, m) {
        return None;
    }
    Some(days_from_civil(y, m, d))
}

/// 0 = Monday .. 6 = Sunday.
pub fn weekday(d: Day) -> u32 {
    (d + 3).rem_euclid(7) as u32
}

fn month_from_abbr(b: &[u8]) -> Option<u32> {
    const M: [&[u8; 3]; 12] = [
        b"jan", b"feb", b"mar", b"apr", b"may", b"jun", b"jul", b"aug", b"sep", b"oct", b"nov",
        b"dec",
    ];
    if b.len() != 3 {
        return None;
    }
    let l = [
        b[0].to_ascii_lowercase(),
        b[1].to_ascii_lowercase(),
        b[2].to_ascii_lowercase(),
    ];
    M.iter().position(|m| **m == l).map(|i| i as u32 + 1)
}

fn num(b: &[u8]) -> Option<u32> {
    if b.is_empty() || b.len() > 4 || !b.iter().all(u8::is_ascii_digit) {
        return None;
    }
    Some(b.iter().fold(0u32, |a, &c| a * 10 + (c - b'0') as u32))
}

/// Parse `04-Dec-2026` (NSE) or `2026-12-04` (ISO, CCIL). Surrounding spaces allowed.
pub fn parse(s: &[u8]) -> Option<Day> {
    let s = s.trim_ascii();
    let mut parts = s.splitn(3, |&c| c == b'-');
    let (a, b, c) = (parts.next()?, parts.next()?, parts.next()?);
    if a.len() == 4 {
        ymd(num(a)? as i32, num(b)?, num(c)?)
    } else {
        ymd(num(c)? as i32, month_from_abbr(b)?, num(a)?)
    }
}

/// ISO `YYYY-MM-DD`.
pub fn format(d: Day) -> String {
    let (y, m, dd) = civil_from_days(d);
    format!("{y:04}-{m:02}-{dd:02}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn epoch_and_roundtrip() {
        assert_eq!(days_from_civil(1970, 1, 1), 0);
        assert_eq!(days_from_civil(2000, 3, 1), 11_017);
        for z in -800_000..800_000 {
            let (y, m, d) = civil_from_days(z);
            assert_eq!(days_from_civil(y, m, d), z);
        }
    }

    #[test]
    fn parse_formats() {
        let d = ymd(2026, 12, 4).unwrap();
        assert_eq!(parse(b"04-Dec-2026"), Some(d));
        assert_eq!(parse(b" 2026-12-04 "), Some(d));
        assert_eq!(parse(b"04-DEC-2026"), Some(d));
        assert_eq!(format(d), "2026-12-04");
        assert_eq!(weekday(d), 4); // Friday
        assert_eq!(parse(b"29-Feb-2023"), None);
        assert_eq!(parse(b"29-Feb-2024"), ymd(2024, 2, 29));
        assert_eq!(parse(b"-"), None);
        assert_eq!(parse(b""), None);
        assert_eq!(parse(b"32-Jan-2024"), None);
    }
}
