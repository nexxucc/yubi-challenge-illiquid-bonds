//! Residual corrector (model_spec §9): evaluates a LightGBM `dump_model()` tree ensemble with
//! numerical `<=` splits. The model file is compiled into the binary.

const MODEL_JSON: &str = include_str!("artifacts/c4_model.json");
/// Number of input features (§9.2).
pub const N_FEATURES: usize = 19;
const MAX_DEPTH: usize = 64;

#[derive(Debug, Clone, Copy)]
enum Node {
    Leaf(f64),
    Split {
        feature: usize,
        threshold: f64,
        /// Missing values keep their meaning (go the default way) instead of reading as 0.
        nan_missing: bool,
        default_left: bool,
        left: u32,
        right: u32,
    },
}

#[derive(Debug, Default)]
pub struct Ensemble {
    nodes: Vec<Node>,
    roots: Vec<u32>,
}

impl Ensemble {
    /// The compiled-in model; `None` if it cannot be parsed.
    pub fn embedded() -> Option<Self> {
        Self::parse(MODEL_JSON)
    }

    pub fn parse(text: &str) -> Option<Self> {
        let mut p = Parser {
            s: text.as_bytes(),
            i: 0,
        };
        let doc = p.value(0)?;
        let mut e = Ensemble::default();
        for tree in doc.get("tree_info")?.array()? {
            let root = e.add(tree.get("tree_structure")?, 0)?;
            e.roots.push(root);
        }
        Some(e)
    }

    fn add(&mut self, v: &Json, depth: usize) -> Option<u32> {
        if depth > MAX_DEPTH {
            return None;
        }
        let at = self.nodes.len();
        if let Some(leaf) = v.get("leaf_value") {
            self.nodes.push(Node::Leaf(leaf.number()?));
            return Some(at as u32);
        }
        if v.get("decision_type")?.string()? != "<=" {
            return None;
        }
        let feature = v.get("split_feature")?.number()? as usize;
        if feature >= N_FEATURES {
            return None;
        }
        let nan_missing = match v.get("missing_type")?.string()? {
            "NaN" => true,
            "None" => false,
            _ => return None,
        };
        self.nodes.push(Node::Leaf(0.0)); // placeholder
        let left = self.add(v.get("left_child")?, depth + 1)?;
        let right = self.add(v.get("right_child")?, depth + 1)?;
        self.nodes[at] = Node::Split {
            feature,
            threshold: v.get("threshold")?.number()?,
            nan_missing,
            default_left: v.get("default_left")?.boolean()?,
            left,
            right,
        };
        Some(at as u32)
    }

    pub fn trees(&self) -> usize {
        self.roots.len()
    }

    /// Sum of the leaf values reached by `x`.
    pub fn predict(&self, x: &[f64; N_FEATURES]) -> f64 {
        let mut sum = 0.0;
        for &root in &self.roots {
            let mut at = root as usize;
            loop {
                match self.nodes[at] {
                    Node::Leaf(v) => {
                        sum += v;
                        break;
                    }
                    Node::Split {
                        feature,
                        threshold,
                        nan_missing,
                        default_left,
                        left,
                        right,
                    } => {
                        let mut v = x[feature];
                        let go_left = if v.is_nan() && nan_missing {
                            default_left
                        } else {
                            if v.is_nan() {
                                v = 0.0;
                            }
                            v <= threshold
                        };
                        at = if go_left { left } else { right } as usize;
                    }
                }
            }
        }
        sum
    }
}

enum Json {
    Null,
    Bool(bool),
    Num(f64),
    Str(String),
    Arr(Vec<Json>),
    Obj(Vec<(String, Json)>),
}

impl Json {
    fn get(&self, key: &str) -> Option<&Json> {
        match self {
            Json::Obj(m) => m.iter().find(|(k, _)| k == key).map(|(_, v)| v),
            _ => None,
        }
    }
    fn array(&self) -> Option<&[Json]> {
        match self {
            Json::Arr(a) => Some(a),
            _ => None,
        }
    }
    fn number(&self) -> Option<f64> {
        match self {
            Json::Num(x) => Some(*x),
            _ => None,
        }
    }
    fn string(&self) -> Option<&str> {
        match self {
            Json::Str(s) => Some(s),
            _ => None,
        }
    }
    fn boolean(&self) -> Option<bool> {
        match self {
            Json::Bool(b) => Some(*b),
            _ => None,
        }
    }
}

/// Just enough JSON for the model dump (no string escapes beyond skipping them).
struct Parser<'a> {
    s: &'a [u8],
    i: usize,
}

impl Parser<'_> {
    fn peek(&mut self) -> Option<u8> {
        while self.s.get(self.i).is_some_and(u8::is_ascii_whitespace) {
            self.i += 1;
        }
        self.s.get(self.i).copied()
    }

    fn eat(&mut self, c: u8) -> bool {
        let hit = self.peek() == Some(c);
        self.i += usize::from(hit);
        hit
    }

    fn string(&mut self) -> Option<String> {
        if !self.eat(b'"') {
            return None;
        }
        let start = self.i;
        loop {
            match self.s.get(self.i)? {
                b'"' => break,
                b'\\' => self.i += 2,
                _ => self.i += 1,
            }
        }
        let out = String::from_utf8_lossy(&self.s[start..self.i]).into_owned();
        self.i += 1;
        Some(out)
    }

    fn value(&mut self, depth: usize) -> Option<Json> {
        if depth > 4 * MAX_DEPTH {
            return None;
        }
        match self.peek()? {
            b'{' => {
                self.i += 1;
                let mut m = Vec::new();
                while !self.eat(b'}') {
                    let k = self.string()?;
                    if !self.eat(b':') {
                        return None;
                    }
                    m.push((k, self.value(depth + 1)?));
                    self.eat(b',');
                }
                Some(Json::Obj(m))
            }
            b'[' => {
                self.i += 1;
                let mut a = Vec::new();
                while !self.eat(b']') {
                    a.push(self.value(depth + 1)?);
                    self.eat(b',');
                }
                Some(Json::Arr(a))
            }
            b'"' => self.string().map(Json::Str),
            _ => {
                let start = self.i;
                while self
                    .s
                    .get(self.i)
                    .is_some_and(|c| !b",]} \t\r\n".contains(c))
                {
                    self.i += 1;
                }
                match &self.s[start..self.i] {
                    b"true" => Some(Json::Bool(true)),
                    b"false" => Some(Json::Bool(false)),
                    b"null" => Some(Json::Null),
                    t => std::str::from_utf8(t).ok()?.parse().ok().map(Json::Num),
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn embedded_model_loads() {
        let e = Ensemble::embedded().unwrap();
        assert_eq!(e.trees(), 256);
        assert!(e.predict(&[f64::NAN; N_FEATURES]).is_finite());
        assert!(Ensemble::parse("{\"tree_info\":[{").is_none());
    }

    #[test]
    fn split_rules() {
        let m = |missing: &str| {
            format!(
                "{{\"tree_info\":[{{\"tree_structure\":{{\"split_feature\":0,\"threshold\":-1.0,\"decision_type\":\"<=\",\"default_left\":true,\"missing_type\":\"{missing}\",\"left_child\":{{\"leaf_value\":1}},\"right_child\":{{\"leaf_value\":2}}}}}}]}}"
            )
        };
        let mut x = [0.0; N_FEATURES];
        let nan = Ensemble::parse(&m("NaN")).unwrap();
        let none = Ensemble::parse(&m("None")).unwrap();
        x[0] = -1.0;
        assert_eq!(nan.predict(&x), 1.0);
        x[0] = f64::NAN;
        assert_eq!((nan.predict(&x), none.predict(&x)), (1.0, 2.0));
    }
}
