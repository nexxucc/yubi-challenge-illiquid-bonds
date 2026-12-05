//! String interning: ISIN / issuer → dense u32 ids.

use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hasher};

/// FxHash (rustc's hasher): fast, deterministic, fine for trusted-size keys like ISINs.
#[derive(Default, Clone, Copy)]
pub struct Fx(u64);

impl Hasher for Fx {
    fn write(&mut self, bytes: &[u8]) {
        let mut c = bytes.chunks_exact(8);
        for w in &mut c {
            let mut a = [0u8; 8];
            a.copy_from_slice(w);
            self.add(u64::from_le_bytes(a));
        }
        for &b in c.remainder() {
            self.add(b as u64);
        }
    }
    fn write_u8(&mut self, i: u8) {
        self.add(i as u64);
    }
    fn write_usize(&mut self, i: usize) {
        self.add(i as u64);
    }
    fn finish(&self) -> u64 {
        self.0
    }
}

impl Fx {
    #[inline]
    fn add(&mut self, w: u64) {
        self.0 = (self.0.rotate_left(5) ^ w).wrapping_mul(0x51_7c_c1_b7_27_22_0a_95);
    }
}

pub type FxMap<K, V> = HashMap<K, V, BuildHasherDefault<Fx>>;

/// Pack a short key (≤ 16 bytes, e.g. a 12-char ISIN) into a u128; `None` if longer.
#[inline]
pub fn pack(b: &[u8]) -> Option<u128> {
    if b.len() > 16 {
        return None;
    }
    let mut a = [0u8; 16];
    a[..b.len()].copy_from_slice(b);
    // Length in the top byte keeps "A" and "A\0" distinct.
    Some(u128::from_le_bytes(a) ^ ((b.len() as u128) << 120))
}

/// String interning: dense u32 ids in first-seen order. Short keys use a packed u128 map.
#[derive(Debug, Default, Clone)]
pub struct Interner {
    short: FxMap<u128, u32>,
    long: FxMap<String, u32>,
    names: Vec<String>,
}

impl Interner {
    pub fn id(&mut self, s: &str) -> u32 {
        if let Some(i) = self.get(s) {
            return i;
        }
        let i = self.names.len() as u32;
        self.names.push(s.to_owned());
        match pack(s.as_bytes()) {
            Some(k) => self.short.insert(k, i),
            None => self.long.insert(s.to_owned(), i),
        };
        i
    }
    pub fn get(&self, s: &str) -> Option<u32> {
        match pack(s.as_bytes()) {
            Some(k) => self.short.get(&k).copied(),
            None => self.long.get(s).copied(),
        }
    }
    pub fn name(&self, i: u32) -> &str {
        self.names.get(i as usize).map_or("", String::as_str)
    }
    pub fn len(&self) -> usize {
        self.names.len()
    }
    pub fn is_empty(&self) -> bool {
        self.names.is_empty()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn interning() {
        let mut i = Interner::default();
        let long = "X".repeat(40);
        assert_eq!(i.id("INE001A07AB1"), 0);
        assert_eq!(i.id("A"), 1);
        assert_eq!(i.id("A\0"), 2);
        assert_eq!(i.id(&long), 3);
        assert_eq!(i.id("INE001A07AB1"), 0);
        assert_eq!(i.get(&long), Some(3));
        assert_eq!(i.name(2), "A\0");
        assert_eq!(i.name(99), "");
    }
}
