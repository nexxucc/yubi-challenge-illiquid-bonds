use engine::cli::{self, Command};
use engine::io::{self, AsOf, Data, Stats};
use engine::{eval, panel, predict, timing};
use std::path::Path;
use std::process::ExitCode;

fn load(input: &Path, as_of: AsOf) -> Result<(Data, panel::Panel), String> {
    if !input.is_dir() {
        return Err(format!("input dir {} not found", input.display()));
    }
    let clock = std::time::Instant::now();
    let data = io::load_as_of(input, as_of);
    timing::lap("parse", clock);
    report(&data.stats);
    if data.trades.is_empty() {
        eprintln!("warning: no trades found under {}", input.display());
    }
    // Reports that exist but all postdate the valuation date are not a broken input: every row is
    // then out of scope. A report kept for the valuation date that yields no bonds still is.
    let kept = data.stats.get(io::REPORTS_READ) + data.stats.get(io::REPORTS_UNREADABLE);
    let all_later = kept == 0 && data.stats.get(io::REPORTS_AFTER) > 0;
    let no_statics = data.statics.is_empty() && !all_later;
    if data.trades.is_empty() || data.curves.is_empty() || no_statics {
        return Err("input needs nse_cbm_trades/, nse_bond_report/ and ccil_zero_rates/ with readable files".into());
    }
    let clock = std::time::Instant::now();
    let p = panel::build(&data);
    timing::lap("panel", clock);
    Ok((data, p))
}

fn report(st: &Stats) {
    for (k, v) in &st.counts {
        eprintln!("  {k}: {v}");
    }
}

/// Write next to `file` and rename, so a failed run never leaves a partial output.
fn write_atomic(file: &Path, bytes: &[u8]) -> std::io::Result<()> {
    let tmp = file.with_extension(format!("csv.tmp{}", std::process::id()));
    let done = std::fs::write(&tmp, bytes).and_then(|()| std::fs::rename(&tmp, file));
    if done.is_err() {
        let _ = std::fs::remove_file(&tmp);
    }
    done
}

fn execute(cmd: Command) -> Result<(), String> {
    match cmd {
        Command::Help => println!("{}", cli::USAGE),
        Command::Version => println!("engine {}", env!("CARGO_PKG_VERSION")),
        Command::Eval { input } => {
            let (data, p) = load(&input, AsOf::All)?;
            let s = eval::run(&data, &p);
            println!("n,rmse_bp,mae_bp,cov90,cov95,winkler90_bp");
            println!(
                "{},{:.3},{:.3},{:.4},{:.4},{:.3}",
                s.n, s.rmse_bp, s.mae_bp, s.cov90, s.cov95, s.winkler90
            );
        }
        Command::Run {
            input,
            out,
            model,
            requests,
        } => {
            let t0 = std::time::Instant::now();
            if model.is_some() {
                eprintln!("note: parameters are compiled in; --model is ignored");
            }
            let mut st = Stats::default();
            // Requests are read first: their latest date limits which bond reports are used.
            let given = match requests {
                Some(path) => {
                    let buf = std::fs::read(&path)
                        .map_err(|e| format!("cannot read {}: {e}", path.display()))?;
                    Some(predict::parse_requests(&buf, &mut st)?)
                }
                None => None,
            };
            let as_of = match &given {
                // With no readable date every row is out of scope whatever is loaded.
                Some(r) => r
                    .iter()
                    .filter_map(|r| r.date)
                    .max()
                    .map_or(AsOf::All, AsOf::Date),
                None => AsOf::LastTradeDate,
            };
            let (data, p) = load(&input, as_of)?;
            let reqs = given.unwrap_or_else(|| predict::default_requests(&data, &p));
            let (csv, rendering) = predict::run_timed(&data, &p, &reqs, &mut st);
            report(&st);
            timing::report("render", rendering.as_secs_f64());
            let clock = std::time::Instant::now();
            std::fs::create_dir_all(&out)
                .map_err(|e| format!("cannot create {}: {e}", out.display()))?;
            let file = out.join("predictions.csv");
            write_atomic(&file, csv.as_bytes())
                .map_err(|e| format!("cannot write {}: {e}", file.display()))?;
            timing::lap("write", clock);
            eprintln!(
                "engine: {} rows -> {} in {:.3} s",
                reqs.len(),
                file.display(),
                t0.elapsed().as_secs_f64()
            );
        }
    }
    Ok(())
}

fn main() -> ExitCode {
    let cmd = match cli::parse(std::env::args().skip(1)) {
        Ok(c) => c,
        Err(msg) => {
            eprintln!("error: {msg}\n{}", cli::USAGE);
            return ExitCode::from(2);
        }
    };
    match execute(cmd) {
        Ok(()) => ExitCode::SUCCESS,
        Err(msg) => {
            eprintln!("error: {msg}");
            ExitCode::from(2)
        }
    }
}
