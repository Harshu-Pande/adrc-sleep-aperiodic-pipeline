"""Batch layer: find recordings, run each night through the pipeline, and assemble
the cohort-level outputs (combined long CSV, wide master CSV, statistics, and the
cohort HTML report with publication figures).
"""
from __future__ import annotations

import os
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import pandas as pd

from .config import Config, load_config
from .logging_utils import banner, info, warn, setup_logging
from .metadata import MetadataResolver
from .pipeline import PipelineResult, run_pipeline

# Extensions that are clearly not recordings, skipped when the pattern is broad ("*").
# The Persyst family is the important part here: 8-10 sidecar files travel alongside
# EVERY .edf in the raw ADRC folder (montages, scoring, event logs, oxygen channels),
# which is why those directories look so crowded. None of them are EEG.
_PERSYST_EXTS = {".pshsc", ".pspnt", ".psepc", ".psevlog", ".pspressevt", ".stp",
                 ".xmtg", ".sao2", ".tco2", ".etco2", ".reports", ".psrst", ".pslay"}
_NON_DATA_EXTS = {".csv", ".tsv", ".txt", ".md", ".html", ".htm", ".png", ".jpg", ".jpeg",
                  ".gif", ".pdf", ".json", ".yaml", ".yml", ".log", ".zip", ".gz", ".xlsx",
                  ".xls", ".docx", ".pptx", ".py", ".ipynb", ".ds_store"} | _PERSYST_EXTS


def output_has_results(output_dir: str | Path) -> bool:
    """True if this folder already holds a previous run's results."""
    d = Path(output_dir)
    return (d / "cohort_report.html").exists() or (d / "master_everything.csv").exists()


def timestamped_sibling(output_dir: str | Path) -> Path:
    """A fresh 'save a copy' folder next to the chosen one, e.g. outputs_20260801_143022."""
    d = Path(output_dir)
    return d.parent / f"{d.name}_{datetime.now():%Y%m%d_%H%M%S}"


def find_recordings(input_dir: str | Path, pattern: str = "*.edf",
                    recursive: bool = True) -> List[Path]:
    input_path = Path(input_dir)
    if not input_path.exists():
        raise FileNotFoundError(f"Input folder does not exist: {input_path}")
    if not input_path.is_dir():
        raise NotADirectoryError(f"io.input_dir must be a folder: {input_path}")
    files = sorted(input_path.rglob(pattern) if recursive else input_path.glob(pattern))
    files = [f for f in files if f.is_file() and not f.name.startswith(".")
             and f.suffix.lower() not in _NON_DATA_EXTS]
    if not files:
        raise FileNotFoundError(
            f"No recordings found in {input_path} matching {pattern!r}.\n"
            "If your files are not named *.edf, set io.file_glob (e.g. to '*').")
    return files


MASTER_LEAD_COLS = [
    "subject_id", "file_stem", "participant", "visit", "night", "identity_flags",
    "status", "error_message",
    "input_file", "analysis_channel", "original_duration_h",
    "recording_start_date", "recording_start_clock",
    "hypnogram_source", "hypnogram_file", "hypnogram_alignment_ok",
    "hypnogram_coverage_pct", "hypnogram_epochs_attached",
    "epochs_before_qc", "epochs_final_clean", "pct_epochs_kept", "pct_epochs_rejected",
    "epochs_dropped_amplitude", "epochs_dropped_flat", "epochs_dropped_gradient",
    "epochs_dropped_variance", "epochs_dropped_muscle",
    "auto_bad_spans", "auto_bad_pct_of_night",
    "primary_stage", "PRIMARY_exponent", "PRIMARY_offset", "PRIMARY_r_squared",
    "PRIMARY_clean_minutes",
    "W_exponent", "N1_exponent", "N2_exponent", "N3_exponent", "R_exponent",
    "W_clean_minutes", "N1_clean_minutes", "N2_clean_minutes", "N3_clean_minutes",
    "R_clean_minutes",
    "dose_stage", "minutes_to_stabilize", "minutes_to_converge",
    "stages_fitted", "stages_skipped_too_few_epochs",
    "worst_reject_stage", "worst_reject_stage_epochs_lost",
]


def order_master_columns(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    lead = [c for c in MASTER_LEAD_COLS if c in df.columns]
    rest = [c for c in df.columns if c not in lead]
    return df[lead + rest]


def _process_file(payload):
    """Top-level worker (must be picklable for parallel processing)."""
    fpath_str, cfg, meta = payload
    try:
        return ("ok", meta, run_pipeline(fpath_str, cfg=cfg, metadata=meta))
    except Exception as exc:  # noqa: BLE001
        return ("err", meta, f"{type(exc).__name__}: {exc}")


def _resolve_n_jobs(cfg: Config, n_files: int) -> int:
    setting = cfg.get("performance", "n_jobs", "auto")
    cap = int(cfg.get("performance", "max_workers", 3) or 3)
    cpu = os.cpu_count() or 2
    if isinstance(setting, int) or (isinstance(setting, str) and str(setting).isdigit()):
        n = int(setting)
    else:
        n = max(1, cpu - 1)         # "auto": leave one core free
    return max(1, min(n, cap, n_files))


def run_batch(cfg: Optional[Config] = None, input_files: Optional[Iterable[Path]] = None,
              run_stats: bool = True) -> Dict[str, Any]:
    """Run the whole cohort. Returns a dict of output paths and the master dataframe."""
    cfg = cfg or load_config()
    out_dir = Path(cfg.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    setup_logging(out_dir / "logs")

    if input_files is None:
        input_files = find_recordings(cfg.input_dir,
                                      pattern=cfg.get("io", "file_glob", "*.edf"),
                                      recursive=bool(cfg.get("io", "recursive", True)))
    files = list(input_files)
    resolver = MetadataResolver(cfg)
    metas = [resolver.resolve(f) for f in files]

    n_jobs = _resolve_n_jobs(cfg, len(files))
    banner(f"BATCH MODE: {len(files)} overnight recording(s), {n_jobs} parallel worker(s)")

    # ---- pre-flight: confirm every recording found its scoring file --------------
    # Processing a folder of overnight studies takes hours. Finding out at the end that
    # half of them were analysed unstaged - or paired to the wrong night - is the
    # expensive mistake, so the pairing is checked here first and (by default) an
    # unpaired recording stops the run before any of that time is spent.
    from .preflight import gate_batch
    pairing = gate_batch(cfg, files)
    if not pairing.empty:
        pairing.to_csv(out_dir / "preflight_pairing.csv", index=False)

    # Print the participant ids we derived. They are the join key to the biomarker
    # table, so a typo here quietly empties the whole biomarker section later.
    flagged = [m for m in metas if m.flags]
    info("\nIdentity parsed from each path - (participant, visit, night). The participant "
         "id is the join key to the ADRC table:")
    preview = metas if len(metas) <= 25 else metas[:25]
    for m in preview:
        flag = f"  [{';'.join(m.flags)}]" if m.flags else ""
        info(f"  {Path(m.path).name:<44} -> {m.subject_id}{flag}")
    if len(metas) > len(preview):
        info(f"  ... and {len(metas) - len(preview)} more "
             f"({len({m.participant for m in metas})} participant(s), "
             f"{len({(m.participant, m.visit) for m in metas})} visit(s), "
             f"{len(metas)} night(s))")
    if flagged:
        warn(f"{len(flagged)} recording(s) needed a fallback or are ambiguous - see the "
             "identity_flags column and the preflight report. None were dropped.")

    payloads = [(str(f), cfg, m) for f, m in zip(files, metas)]
    outcomes: List[Any] = [None] * len(files)
    if n_jobs <= 1:
        for i, pl in enumerate(payloads):
            info(f"\n[{i + 1}/{len(files)}] {metas[i].subject_id} ...")
            outcomes[i] = _process_file(pl)
    else:
        # keep each worker single-threaded so N workers don't oversubscribe the CPU
        for v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                  "NUMEXPR_NUM_THREADS"):
            os.environ.setdefault(v, "1")
        done = 0
        with ProcessPoolExecutor(max_workers=n_jobs) as ex:
            futs = {ex.submit(_process_file, pl): i for i, pl in enumerate(payloads)}
            for fut in as_completed(futs):
                i = futs[fut]
                outcomes[i] = fut.result()
                done += 1
                status, meta, _ = outcomes[i]
                info(f"  [{done}/{len(files)}] {meta.subject_id}: "
                     f"{'done' if status == 'ok' else 'ERROR'}")

    combined_rows: List[pd.DataFrame] = []
    master_records: List[Dict[str, Any]] = []
    results: List[PipelineResult] = []
    for (status, meta, payload) in outcomes:
        if status == "ok":
            combined_rows.append(payload.results_df)
            master_records.append(payload.master_record)
            results.append(payload)
        else:
            warn(f"ERROR processing {meta.path}: {payload}")
            combined_rows.append(pd.DataFrame([{
                "subject_id": meta.subject_id, "input_file": meta.path, "error": payload}]))
            master_records.append(dict(
                subject_id=meta.subject_id, input_file=meta.path,
                file_stem=Path(meta.path).stem, participant=meta.participant,
                visit=meta.visit, night=meta.night,
                identity_flags=";".join(meta.flags),
                status="error", error_message=payload))

    combined_df = pd.concat(combined_rows, ignore_index=True) if combined_rows else pd.DataFrame()
    combined_path = out_dir / "combined_aperiodic_results.csv"
    combined_df.to_csv(combined_path, index=False)

    master_df = order_master_columns(pd.DataFrame(master_records))
    master_path = out_dir / "master_everything.csv"
    master_df.to_csv(master_path, index=False)

    outputs: Dict[str, Any] = dict(combined_csv=str(combined_path), master_csv=str(master_path))

    banner("BATCH DONE")
    info(f"Combined results CSV (long, one row per stage x segment): {combined_path}")
    info(f"MASTER CSV (one wide row per night): {master_path}")
    n_err = sum(1 for m in master_records if m.get("status") == "error")
    if n_err:
        warn(f"{n_err}/{len(files)} recording(s) errored - see status=='error' rows in the "
             "master CSV for the reason. Everything else still completed.")
    bad_align = [m.get("subject_id") for m in master_records
                 if m.get("hypnogram_alignment_ok") is False]
    if bad_align:
        warn(f"Sleep-scoring alignment failed a sanity check for: {bad_align}. "
             "Their stage labels may be shifted - check those QC reports first.")

    # cohort statistics + report
    if run_stats and cfg.get("stats", "enabled", True):
        from . import reporting
        outputs.update(reporting.build_cohort_outputs(cfg, master_df, results, out_dir))

    outputs["master_df"] = master_df
    return outputs
