//! Tiny JSON reader for CCIL files: a top-level array of flat objects whose values are
//! numbers, strings, booleans or null. Anything else is an error (file skipped and counted).

#[derive(Debug, Clone, PartialEq)]
pub enum Val {
    Num(f64),
    Str(String),
    Null,
}

pub type Obj = Vec<(String, Val)>;

struct P<'a> {
    b: &'a [u8],
    i: usize,
}

impl P<'_> {
    fn ws(&mut self) {
        while self.i < self.b.len() && self.b[self.i].is_ascii_whitespace() {
            self.i += 1;
        }
    }
    fn eat(&mut self, c: u8) -> Result<(), String> {
        self.ws();
        if self.b.get(self.i) == Some(&c) {
            self.i += 1;
            Ok(())
        } else {
            Err(format!("expected '{}' at byte {}", c as char, self.i))
        }
    }
    fn peek(&mut self) -> Option<u8> {
        self.ws();
        self.b.get(self.i).copied()
    }
    fn string(&mut self) -> Result<String, String> {
        self.eat(b'"')?;
        let mut s = Vec::new();
        loop {
            let c = *self.b.get(self.i).ok_or("unterminated string")?;
            self.i += 1;
            match c {
                b'"' => break,
                b'\\' => {
                    let e = *self.b.get(self.i).ok_or("bad escape")?;
                    self.i += 1;
                    match e {
                        b'"' | b'\\' | b'/' => s.push(e),
                        b'n' => s.push(b'\n'),
                        b't' => s.push(b'\t'),
                        b'r' => s.push(b'\r'),
                        b'b' | b'f' => {}
                        b'u' => {
                            // Keep it simple: \uXXXX → '?' (CCIL values never use it).
                            self.i = (self.i + 4).min(self.b.len());
                            s.push(b'?');
                        }
                        _ => return Err("bad escape".into()),
                    }
                }
                _ => s.push(c),
            }
        }
        Ok(String::from_utf8_lossy(&s).into_owned())
    }
    fn value(&mut self) -> Result<Val, String> {
        match self.peek().ok_or("unexpected end")? {
            b'"' => Ok(Val::Str(self.string()?)),
            b'n' => self.word(b"null", Val::Null),
            b't' => self.word(b"true", Val::Num(1.0)),
            b'f' => self.word(b"false", Val::Num(0.0)),
            _ => {
                let st = self.i;
                while self.i < self.b.len()
                    && matches!(
                        self.b[self.i],
                        b'0'..=b'9' | b'-' | b'+' | b'.' | b'e' | b'E'
                    )
                {
                    self.i += 1;
                }
                std::str::from_utf8(&self.b[st..self.i])
                    .ok()
                    .and_then(|s| s.parse::<f64>().ok())
                    .map(Val::Num)
                    .ok_or_else(|| format!("bad value at byte {st}"))
            }
        }
    }
    fn word(&mut self, w: &[u8], v: Val) -> Result<Val, String> {
        if self.b[self.i..].starts_with(w) {
            self.i += w.len();
            Ok(v)
        } else {
            Err(format!("bad literal at byte {}", self.i))
        }
    }
    fn object(&mut self) -> Result<Obj, String> {
        self.eat(b'{')?;
        let mut o = Vec::new();
        if self.peek() == Some(b'}') {
            self.i += 1;
            return Ok(o);
        }
        loop {
            let k = self.string()?;
            self.eat(b':')?;
            o.push((k, self.value()?));
            match self.peek() {
                Some(b',') => self.i += 1,
                Some(b'}') => {
                    self.i += 1;
                    return Ok(o);
                }
                _ => return Err(format!("bad object at byte {}", self.i)),
            }
        }
    }
}

/// Parse `[ {..}, {..} ]`.
pub fn parse_array_of_objects(b: &[u8]) -> Result<Vec<Obj>, String> {
    let mut p = P { b, i: 0 };
    p.eat(b'[')?;
    let mut out = Vec::new();
    if p.peek() == Some(b']') {
        return Ok(out);
    }
    loop {
        out.push(p.object()?);
        match p.peek() {
            Some(b',') => p.i += 1,
            Some(b']') => return Ok(out),
            _ => return Err(format!("bad array at byte {}", p.i)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_ccil_shape() {
        let s = br#"[{"id": 1, "date": "2026-12-04 00:00:00.0", "zerorate00": 5.52, "x": null, "e": -1.5e-2}]"#;
        let v = parse_array_of_objects(s).unwrap();
        assert_eq!(v[0][2], ("zerorate00".into(), Val::Num(5.52)));
        assert_eq!(v[0][3].1, Val::Null);
        assert_eq!(v[0][4].1, Val::Num(-0.015));
        assert!(parse_array_of_objects(b"[{\"a\": [1]}]").is_err());
        assert!(parse_array_of_objects(b"[{\"a\": 1").is_err());
        assert!(parse_array_of_objects(b"").is_err());
        assert_eq!(parse_array_of_objects(b" [ ] ").unwrap().len(), 0);
    }
}
