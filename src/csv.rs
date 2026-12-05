//! Minimal CSV helpers over raw bytes (RFC 4180 quotes, CRLF tolerant). Never panics.

/// Iterate lines without the trailing `\n` / `\r\n`.
pub fn lines(buf: &[u8]) -> impl Iterator<Item = &[u8]> {
    buf.split(|&c| c == b'\n')
        .map(|l| l.strip_suffix(b"\r").unwrap_or(l))
        .filter(|l| !l.is_empty())
}

/// Fast split for files without quotes (NSE trade files). Fields are trimmed.
pub fn split_plain<'a>(line: &'a [u8], out: &mut Vec<&'a [u8]>) {
    out.clear();
    out.extend(line.split(|&c| c == b',').map(<[u8]>::trim_ascii));
}

/// Quote-aware split into reusable buffers. Fields are unquoted (`""` → `"`) and trimmed.
/// Returns the field count; only `out[..n]` is valid (inner buffers are reused across calls).
pub fn split_quoted(line: &[u8], out: &mut Vec<Vec<u8>>) -> usize {
    let mut n = 0;
    let mut in_q = false;
    let mut i = 0;
    let field = |n: &mut usize, out: &mut Vec<Vec<u8>>| {
        if out.len() <= *n {
            out.push(Vec::new());
        }
        out[*n].clear();
    };
    field(&mut n, out);
    while i < line.len() {
        let c = line[i];
        if in_q {
            if c == b'"' {
                if line.get(i + 1) == Some(&b'"') {
                    out[n].push(b'"');
                    i += 1;
                } else {
                    in_q = false;
                }
            } else {
                out[n].push(c);
            }
        } else if c == b'"' {
            in_q = true;
        } else if c == b',' {
            n += 1;
            field(&mut n, out);
        } else {
            out[n].push(c);
        }
        i += 1;
    }
    for f in out.iter_mut().take(n + 1) {
        let t = f.trim_ascii();
        if t.len() != f.len() {
            *f = t.to_vec();
        }
    }
    n + 1
}

const POW10: [f64; 16] = [
    1e0, 1e1, 1e2, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8, 1e9, 1e10, 1e11, 1e12, 1e13, 1e14, 1e15,
];

/// Parse a finite f64; `None` for blank, `-`, junk, NaN or inf.
/// Fast path for plain decimals (`-123.4567`, ≤ 15 digits): mantissa and 10^k are both exact
/// in f64, so one IEEE division is correctly rounded and equals `str::parse`. Else falls back.
pub fn f64_field(b: &[u8]) -> Option<f64> {
    let b = b.trim_ascii();
    let (neg, digits) = match b.first() {
        Some(b'-') => (true, &b[1..]),
        Some(b'+') => (false, &b[1..]),
        _ => (false, b),
    };
    let (mut m, mut nd, mut frac, mut dot, mut ok) =
        (0u64, 0usize, 0usize, false, !digits.is_empty());
    for &c in digits {
        match c {
            b'0'..=b'9' => {
                m = m * 10 + (c - b'0') as u64;
                nd += 1;
                frac += dot as usize;
            }
            b'.' if !dot => dot = true,
            _ => {
                ok = false;
                break;
            }
        }
        if nd > 15 {
            ok = false;
            break;
        }
    }
    if ok && nd > 0 {
        let v = m as f64 / POW10[frac];
        return Some(if neg { -v } else { v });
    }
    let s = std::str::from_utf8(b).ok()?;
    s.parse::<f64>().ok().filter(|v| v.is_finite())
}

/// Map `f` over `items` on up to `available_parallelism` scoped threads; output keeps input order.
pub fn par_map<T: Sync, R: Send>(items: &[T], f: impl Fn(&T) -> R + Sync) -> Vec<R> {
    let n = std::thread::available_parallelism()
        .map_or(1, |n| n.get())
        .clamp(1, 8);
    if n == 1 || items.len() < 2 {
        return items.iter().map(&f).collect();
    }
    let chunk = items.len().div_ceil(n);
    let f = &f;
    std::thread::scope(|s| {
        let hs: Vec<_> = items
            .chunks(chunk)
            .map(|c| s.spawn(move || c.iter().map(f).collect::<Vec<R>>()))
            .collect();
        // A worker can only fail by panicking, which `panic = "abort"` turns into an abort anyway.
        hs.into_iter()
            .flat_map(|h| h.join().unwrap_or_default())
            .collect()
    })
}

/// Latin-1 bytes → String (every byte maps to the same code point).
pub fn latin1(b: &[u8]) -> String {
    b.iter().map(|&c| c as char).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quoted_split() {
        let mut v = Vec::new();
        split_quoted(br#"DB,"DPSC LTD,", x ,"a""b","#, &mut v);
        assert_eq!(
            v,
            vec![
                b"DB".to_vec(),
                b"DPSC LTD,".to_vec(),
                b"x".to_vec(),
                b"a\"b".to_vec(),
                vec![]
            ]
        );
        let mut p = Vec::new();
        split_plain(b"04-Dec-2026,INE583D07695 ,99.06", &mut p);
        assert_eq!(p[1], b"INE583D07695");
    }

    #[test]
    fn floats() {
        assert_eq!(f64_field(b" 4.00 "), Some(4.0));
        assert_eq!(f64_field(b"-"), None);
        assert_eq!(f64_field(b""), None);
        assert_eq!(f64_field(b"NaN"), None);
        assert_eq!(f64_field(b"inf"), None);
        assert_eq!(f64_field(b"\xff"), None);
        assert_eq!(f64_field(b"-"), None);
        assert_eq!(f64_field(b"."), None);
        assert_eq!(f64_field(b"1.2.3"), None);
        assert_eq!(f64_field(b"1e3"), Some(1000.0));
        assert_eq!(f64_field(b"-0.5"), Some(-0.5));
        assert_eq!(
            f64_field(b"12345678901234567890"),
            Some(12345678901234567890.0)
        );
    }

    #[test]
    fn fast_float_matches_std() {
        // Deterministic LCG over decimal strings with 0..=8 fraction digits.
        let mut x: u64 = 0x9E37_79B9_7F4A_7C15;
        for _ in 0..200_000 {
            x = x
                .wrapping_mul(6_364_136_223_846_793_005)
                .wrapping_add(1_442_695_040_888_963_407);
            let ip = (x >> 40) % 100_000;
            let fd = ((x >> 20) % 9) as usize;
            let fp = (x >> 8) % 10u64.pow(fd as u32);
            let s = if fd == 0 {
                format!("{ip}")
            } else {
                format!("{ip}.{fp:0fd$}")
            };
            assert_eq!(f64_field(s.as_bytes()), s.parse::<f64>().ok(), "{s}");
        }
    }

    #[test]
    fn crlf_lines() {
        let v: Vec<_> = lines(b"a\r\nb\n\nc").collect();
        assert_eq!(v, vec![&b"a"[..], b"b", b"c"]);
    }
}
