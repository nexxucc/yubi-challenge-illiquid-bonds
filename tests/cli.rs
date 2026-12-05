use engine::cli::{parse, Command};

fn args(s: &str) -> Vec<String> {
    s.split_whitespace().map(String::from).collect()
}

#[test]
fn run_requires_in_and_out() {
    assert!(parse(args("run --in /d")).is_err());
    assert!(parse(args("run --in")).is_err());
    assert!(parse(args("bogus")).is_err());
    assert_eq!(parse(args("")).unwrap(), Command::Help);
    match parse(args("run --in /d --out /o")).unwrap() {
        Command::Run {
            input,
            out,
            model,
            requests,
        } => {
            assert!(requests.is_none());
            assert_eq!(input.to_str(), Some("/d"));
            assert_eq!(out.to_str(), Some("/o"));
            assert!(model.is_none());
        }
        c => panic!("unexpected {c:?}"),
    }
}

#[test]
fn binary_runs() {
    let exe = env!("CARGO_BIN_EXE_engine");
    let o = std::process::Command::new(exe)
        .arg("version")
        .output()
        .unwrap();
    assert!(o.status.success());
    let o = std::process::Command::new(exe)
        .arg("nope")
        .output()
        .unwrap();
    assert_eq!(o.status.code(), Some(2));
}
