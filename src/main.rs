use engine::cli::{self, Command};
use engine::io::{self, Data, Stats};
use engine::{eval, panel, predict, timing};
use std::path::Path;
use std::process::ExitCode;

fn load(input: &Path) -> Result<(Data, panel::Panel), String> {
    if !input.is_dir() {
        return Err(format!("input dir {} not found", input.display()));
    }
    let clock = std::time::Instant::now();
    let data = io::load(input);
    timing::lap("parse", clock);
    report(&data.stats);
    if data.trades.is_empty() {
        eprintln!("warning: no trades found under {}", input.display());
    }
    if data.trades.is_empty() || data.curves.is_empty() || data.statics.is_empty() {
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
            let (data, p) = load(&input)?;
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
            let (data, p) = load(&input)?;
            let mut st = Stats::default();
            let reqs = match requests {
                Some(path) => {
                    let buf = std::fs::read(&path)
                        .map_err(|e| format!("cannot read {}: {e}", path.display()))?;
                    predict::parse_requests(&buf, &mut st)?
                }
                None => predict::default_requests(&data, &p),
            };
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
