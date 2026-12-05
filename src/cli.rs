//! Hand-rolled argument parsing (no clap: keeps the cold build fast).

use std::path::PathBuf;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Command {
    Run {
        input: PathBuf,
        out: PathBuf,
        model: Option<PathBuf>,
        requests: Option<PathBuf>,
    },
    Eval {
        input: PathBuf,
    },
    Version,
    Help,
}

pub const USAGE: &str =
    "usage: engine run --in <data_dir> --out <out_dir> [--requests <csv>] [--model <model.bin>]
       engine eval --in <data_dir>
       engine version
env:   ENGINE_THREADS=<n>  worker threads (default: cores, max 8); output does not depend on it
       ENGINE_TIMINGS=1    per-stage seconds on stderr";

/// Parse arguments (without argv[0]). Returns a message on bad input; never panics.
pub fn parse<I: IntoIterator<Item = String>>(args: I) -> Result<Command, String> {
    let mut it = args.into_iter();
    let sub = match it.next() {
        None => return Ok(Command::Help),
        Some(s) => s,
    };
    match sub.as_str() {
        "-h" | "--help" | "help" => Ok(Command::Help),
        "-V" | "--version" | "version" => Ok(Command::Version),
        "run" | "eval" => {
            let run = sub == "run";
            let (mut input, mut out, mut model, mut requests) = (None, None, None, None);
            while let Some(flag) = it.next() {
                let val = it
                    .next()
                    .ok_or_else(|| format!("missing value for {flag}"))?;
                match flag.as_str() {
                    "--in" => input = Some(PathBuf::from(val)),
                    "--out" if run => out = Some(PathBuf::from(val)),
                    "--model" if run => model = Some(PathBuf::from(val)),
                    "--requests" if run => requests = Some(PathBuf::from(val)),
                    _ => return Err(format!("unknown flag {flag}")),
                }
            }
            let input = input.ok_or("--in is required")?;
            if !run {
                return Ok(Command::Eval { input });
            }
            Ok(Command::Run {
                input,
                out: out.ok_or("--out is required")?,
                model,
                requests,
            })
        }
        other => Err(format!("unknown command {other}")),
    }
}
