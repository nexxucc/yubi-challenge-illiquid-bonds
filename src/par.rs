//! Scoped-thread helpers (std only). Results never depend on the number of threads.

use std::sync::atomic::{AtomicUsize, Ordering};

/// Worker count: `ENGINE_THREADS` if set to a positive integer (capped at 64), else the available
/// cores (capped at 8).
pub fn threads() -> usize {
    std::env::var("ENGINE_THREADS")
        .ok()
        .and_then(|v| v.parse::<usize>().ok())
        .filter(|&n| n > 0)
        .unwrap_or_else(|| std::thread::available_parallelism().map_or(1, |n| n.get().min(8)))
        .min(64)
}

/// Map `f` over `items` on up to `threads` threads; output keeps input order. Workers take the
/// next unclaimed item, so items of very different cost still balance.
pub fn map<T: Sync, R: Send>(items: &[T], threads: usize, f: impl Fn(&T) -> R + Sync) -> Vec<R> {
    let n = threads.min(items.len());
    if n <= 1 {
        return items.iter().map(&f).collect();
    }
    let next = AtomicUsize::new(0);
    let (f, next) = (&f, &next);
    let mut done: Vec<(usize, R)> = std::thread::scope(|s| {
        let hs: Vec<_> = (0..n)
            .map(|_| {
                s.spawn(move || {
                    let mut part = Vec::new();
                    loop {
                        let i = next.fetch_add(1, Ordering::Relaxed);
                        let Some(item) = items.get(i) else {
                            return part;
                        };
                        part.push((i, f(item)));
                    }
                })
            })
            .collect();
        // A worker's panic is passed on (unwinding builds), never turned into missing results.
        hs.into_iter()
            .flat_map(|h| h.join().unwrap_or_else(|e| std::panic::resume_unwind(e)))
            .collect()
    });
    done.sort_unstable_by_key(|x| x.0);
    done.into_iter().map(|x| x.1).collect()
}

#[cfg(test)]
mod tests {
    #[test]
    fn keeps_order_for_any_thread_count() {
        let items: Vec<u64> = (0..1000).collect();
        let want: Vec<u64> = items.iter().map(|x| x * 3).collect();
        for n in [0, 1, 2, 7] {
            assert_eq!(super::map(&items, n, |x| x * 3), want);
        }
        assert!(super::map(&[] as &[u64], 4, |x| *x).is_empty());
        // More threads than items.
        assert_eq!(super::map(&[1u64, 2, 3], 16, |x| x * 3), [3, 6, 9]);
    }

    #[test]
    #[should_panic(expected = "boom")]
    fn worker_panic_is_passed_on() {
        super::map(&[1, 2, 3], 2, |&x| assert!(x != 2, "boom"));
    }
}
