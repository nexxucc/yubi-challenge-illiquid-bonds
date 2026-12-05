//! Illiquid corporate bond pricer: library half (the binary is a thin CLI).
#![forbid(unsafe_code)]

pub mod artifacts;
pub mod cli;
pub mod conformal;
pub mod csv;
pub mod date;
pub mod dict;
pub mod eval;
pub mod features;
pub mod gbdt;
pub mod io;
pub mod json;
pub mod kalman;
pub mod model;
pub mod panel;
pub mod par;
pub mod predict;
pub mod schedule;
pub mod tiers;
pub mod timing;
