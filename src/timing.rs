//! Per-stage wall-clock lines on stderr, `timing: <stage>=<seconds>`, only when `ENGINE_TIMINGS=1`.
//! Stages: parse, panel, filter (forecasts, corrector included), calibration, render (pricing and
//! CSV text), write (file output).

use std::time::Instant;

pub fn report(stage: &str, seconds: f64) {
    if std::env::var_os("ENGINE_TIMINGS").is_some_and(|v| v == "1") {
        eprintln!("timing: {stage}={seconds:.6}");
    }
}

/// Report the time since `since` and return a new starting point.
pub fn lap(stage: &str, since: Instant) -> Instant {
    report(stage, since.elapsed().as_secs_f64());
    Instant::now()
}
