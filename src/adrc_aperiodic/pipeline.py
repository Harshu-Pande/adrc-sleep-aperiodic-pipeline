"""Run the full pipeline on ONE night.

The orchestrator. For a single overnight recording it:

    load .edf -> pick the analysis channel -> attach sleep stages -> crop
      -> filter -> resample -> annotate bad spans -> epoch on the scoring
      -> reject artifacts (z-scores computed within stage)
      -> for EVERY sleep stage: fit the exponent, sweep it across the night,
         summarise it by thirds of the night
      -> for the dose stage: dose blocks (first vs spread) and a dose/reliability curve
      -> write per-night CSVs, figures and a self-contained QC report

Everything below is per-recording. Cohort statistics live in ``reporting/``.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from . import diagnostics
from .artifacts import annotate_raw_artifacts, reject_artifacts
from .config import Config, load_config
from .epoching import make_stage_epochs
from .hypnogram import StageInfo, attach_stages
from .io_edf import (format_clock, load_edf_as_raw, measurement_date,
                     measurement_start_seconds, safe_name)
from .logging_utils import step, substep, info, warn
from .metadata import FileMetadata, MetadataResolver
from .preprocess import apply_filter, crop_recording, pick_analysis_channel, resample
from .spectral import (compute_dose_curve, duration_convergence_to_full,
                       duration_stabilization, extract_peak_table, fit_both_bands,
                       per_epoch_psd, select_block)


@dataclass
class PipelineResult:
    """Everything one night produced (returned to the batch layer)."""
    subject_id: str
    metadata: FileMetadata
    results_df: pd.DataFrame                       # long: one row per stage x segment
    master_record: Dict[str, Any]                  # wide: one row for this night
    stage_info: StageInfo = field(default_factory=StageInfo)
    duration_df: pd.DataFrame = field(default_factory=pd.DataFrame)
    hypnogram_df: pd.DataFrame = field(default_factory=pd.DataFrame)
    output_paths: Dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _linear_drift(hours: Sequence[float], values: Sequence[float]) -> Dict[str, Any]:
    """Least-squares slope of exponent vs time of night, with a p-value if scipy is
    available. Positive slope = the 1/f slope steepens as the night goes on."""
    x = np.asarray(hours, dtype=float)
    y = np.asarray(values, dtype=float)
    ok = np.isfinite(x) & np.isfinite(y)
    x, y = x[ok], y[ok]
    if len(x) < 3 or float(np.std(x)) == 0:
        return dict(slope_per_hour="", p_value="", n_blocks=int(len(x)))
    try:
        from scipy import stats as sps
        res = sps.linregress(x, y)
        return dict(slope_per_hour=round(float(res.slope), 5),
                    p_value=round(float(res.pvalue), 5),
                    r_value=round(float(res.rvalue), 4), n_blocks=int(len(x)))
    except Exception:
        slope = float(np.polyfit(x, y, 1)[0])
        return dict(slope_per_hour=round(slope, 5), p_value="", n_blocks=int(len(x)))


def _base_row(subject_id: str, stage: str, segment: str, sampling: str,
              n_epochs: int, epoch_len: float, onsets_min: Sequence[float]) -> Dict[str, Any]:
    onsets = np.asarray(onsets_min, dtype=float)
    return dict(
        subject_id=subject_id, stage=stage, segment=segment, block_sampling=sampling,
        n_epochs_used=int(n_epochs),
        clean_minutes=round(n_epochs * epoch_len / 60.0, 3),
        segment_start_min=round(float(onsets.min()), 2) if len(onsets) else "",
        segment_mid_min=round(float(onsets.mean()), 2) if len(onsets) else "",
        segment_end_min=round(float(onsets.max()), 2) if len(onsets) else "",
        segment_mid_hours=round(float(onsets.mean()) / 60.0, 3) if len(onsets) else "",
    )


def _fit_subset(freqs: np.ndarray, per_epoch: np.ndarray, idx: Sequence[int],
                primary, secondary, fooof_settings) -> Tuple[Any, Dict[str, Any]]:
    psd = per_epoch[np.asarray(idx, dtype=int)].mean(axis=0)
    return fit_both_bands(freqs, psd, primary, secondary, fooof_settings, verbose=False)


# ---------------------------------------------------------------------------
# the pipeline
# ---------------------------------------------------------------------------
def run_pipeline(input_edf: str, cfg: Optional[Config] = None,
                 metadata: Optional[FileMetadata] = None) -> PipelineResult:
    """Process one overnight .edf end-to-end and write its per-night outputs."""
    cfg = cfg or load_config()
    if metadata is None:
        metadata = MetadataResolver(cfg).resolve(input_edf)
    meta = metadata
    subject_id = meta.subject_id or safe_name(input_edf)

    A = cfg.section("artifacts")
    F = cfg.section("fooof")
    AN = cfg.section("analysis")
    out_dir = str(cfg.output_dir)
    per_dir = os.path.join(out_dir, "per_recording")
    os.makedirs(per_dir, exist_ok=True)

    epoch_len = float(cfg.get("epoch", "length_sec", 30.0))
    epoch_overlap = float(cfg.get("epoch", "overlap_sec", 0.0))
    primary_band = list(F.get("freq_range", [1, 40]))
    secondary_band = F.get("secondary_freq_range")
    fooof_settings = cfg.fooof_settings
    welch_sec = float(F.get("welch_window_sec", 4.0))
    min_r2 = float(F.get("min_r_squared", 0.90))

    # ---------------- load & prepare ----------------
    raw, analysis_channel = load_edf_as_raw(
        input_edf, channel=cfg.get("edf", "channel"),
        channel_preference=cfg.get("edf", "channel_preference"),
        non_eeg_keywords=cfg.get("edf", "non_eeg_keywords"),
        unit_rescale=cfg.get("edf", "unit_rescale"))
    original_duration_h = float(raw.times[-1]) / 3600.0
    original_sfreq = float(raw.info["sfreq"])
    start_clock = format_clock(measurement_start_seconds(raw))
    start_date = measurement_date(raw)

    raw = pick_analysis_channel(raw, analysis_channel)
    raw, stage_info = attach_stages(raw, cfg, input_edf, participant=meta.participant,
                                    explicit_path=meta.hypnogram_path or None,
                                    night=meta.night, visit=meta.visit,
                                    night_known=("night_missing" not in meta.flags))
    raw = crop_recording(raw, cfg.get("crop", "start_sec"), cfg.get("crop", "stop_sec"))

    expected = cfg.get("crop", "expected_duration_min")
    if expected is not None and abs(raw.times[-1] / 60.0 - float(expected)) > 30.0:
        warn(f"Recording is {raw.times[-1] / 60.0:.0f} min, far from the expected "
             f"{float(expected):.0f} min.")

    raw = apply_filter(raw, cfg.get("filter", "high_pass_hz"),
                       cfg.get("filter", "notch_freq_hz"),
                       cfg.get("filter", "low_pass_hz"))
    raw = resample(raw, cfg.get("performance", "resample_hz"),
                   fit_high_hz=max(float(primary_band[1]),
                                   float(secondary_band[1]) if secondary_band else 0.0))

    # ---------------- raw-level bad-span annotation ----------------
    RA = cfg.section("raw_annotation")
    auto_summary: Dict[str, Any] = dict(
        auto_annotation_enabled=False, auto_bad_spans=0, auto_bad_seconds=0.0,
        auto_bad_pct_of_night=0.0, auto_bad_amp_spans=0, auto_bad_flat_spans=0,
        auto_bad_muscle_spans=0, auto_annotation_disabled_reason="disabled in config")
    annotation_df = pd.DataFrame(columns=["onset", "duration", "description"])
    if RA.get("enabled", True):
        raw, auto_summary, annotation_df = annotate_raw_artifacts(
            raw, analysis_channel, RA, float(A["amplitude_threshold_uv"]),
            float(A["flat_threshold_uv"]))
        if not annotation_df.empty:
            annotation_df.to_csv(
                os.path.join(per_dir, f"auto_annotations_{subject_id}.csv"), index=False)

    # ---------------- epoch & reject ----------------
    wanted_stages = cfg.stages_to_analyze
    epochs, stage_labels = make_stage_epochs(raw, epoch_len, epoch_overlap, wanted_stages)
    clean, qc_df, qc_stats = reject_artifacts(
        epochs, stage_labels,
        float(A["amplitude_threshold_uv"]), float(A["flat_threshold_uv"]),
        A.get("gradient_threshold_uv_per_ms"), A.get("variance_zscore_threshold"),
        A.get("muscle_zscore_threshold"), float(A.get("muscle_hf_hz", 30.0)),
        bool(A.get("zscore_within_stage", True)))
    qc_df.to_csv(os.path.join(per_dir, f"epoch_qc_{subject_id}.csv"), index=False)

    kept = qc_df[qc_df["kept"]].reset_index(drop=True)
    clean_stages = kept["stage"].astype(str).tolist()
    clean_onsets_min = kept["onset_min"].astype(float).to_numpy()

    # per-epoch spectra for the whole night, computed once and reused everywhere
    step("STEP 5: Per-epoch spectra")
    freqs, per_epoch = per_epoch_psd(clean, epoch_len, welch_sec)
    info(f"  {per_epoch.shape[0]} clean epochs x {per_epoch.shape[1]} frequency bins "
         f"({freqs[0]:.2f}-{freqs[-1]:.2f} Hz)")

    # ---------------- per-stage fits ----------------
    min_clean_epochs = int(cfg.get("hypnogram", "min_clean_epochs", 10))
    present = sorted(set(clean_stages))
    order = [str(s).upper() for s in (cfg.get("stats", "stage_order", []) or [])]
    present = sorted(present, key=lambda s: (order.index(s) if s in order else 99, s))

    rows: List[Dict[str, Any]] = []
    peak_frames: List[pd.DataFrame] = []
    psd_by_stage: Dict[str, np.ndarray] = {}
    fm_by_stage: Dict[str, Any] = {}
    stage_metrics: Dict[str, Dict[str, Any]] = {}
    drift_by_stage: Dict[str, Dict[str, Any]] = {}
    skipped_stages: List[str] = []

    step("STEP 6: Fit the aperiodic exponent for every sleep stage")
    for stage in present:
        idx = np.array([i for i, s in enumerate(clean_stages) if s == stage], dtype=int)
        if len(idx) < min_clean_epochs:
            skipped_stages.append(f"{stage}({len(idx)})")
            info(f"  {stage}: only {len(idx)} clean epoch(s) - below "
                 f"hypnogram.min_clean_epochs ({min_clean_epochs}); not fitted.")
            continue
        substep(f"Stage {stage}  |  {len(idx)} clean epochs "
                f"({len(idx) * epoch_len / 60.0:.1f} min)")
        try:
            fm, metrics = _fit_subset(freqs, per_epoch, idx, primary_band,
                                      secondary_band, fooof_settings)
        except Exception as exc:
            row = _base_row(subject_id, stage, "full", "all", len(idx), epoch_len,
                            clean_onsets_min[idx])
            row["error"] = str(exc)
            rows.append(row)
            warn(f"{stage}: fit failed ({exc}).")
            continue
        psd_by_stage[stage] = per_epoch[idx].mean(axis=0)
        fm_by_stage[stage] = fm
        stage_metrics[stage] = metrics
        row = _base_row(subject_id, stage, "full", "all", len(idx), epoch_len,
                        clean_onsets_min[idx])
        row.update(metrics)
        rows.append(row)
        info(f"  {stage}: exponent {metrics['aperiodic_exponent']:.4f}  "
             f"(offset {metrics['aperiodic_offset']:.3f}, r^2 {metrics['r_squared']:.3f}, "
             f"{metrics['n_peaks_detected']} peaks)")
        if metrics["r_squared"] < min_r2:
            warn(f"{stage}: fit r^2 = {metrics['r_squared']:.3f} is below "
                 f"{min_r2:.2f}; interpret this stage's exponent cautiously.")

        # ---- night sweep: consecutive blocks of this stage across the night ----
        if AN.get("night_sweep", True):
            block_min = float(AN.get("sweep_block_min", 15.0))
            n_keep = max(1, int(round(block_min * 60.0 / epoch_len)))
            n_blocks = len(idx) // n_keep
            if n_blocks >= int(AN.get("sweep_min_blocks", 2)):
                sweep_hours, sweep_exps = [], []
                for b in range(n_blocks):
                    sel = idx[select_block(len(idx), n_keep, "sequential", b)]
                    try:
                        _, m = _fit_subset(freqs, per_epoch, sel, primary_band,
                                           secondary_band, fooof_settings)
                    except Exception as exc:
                        continue
                    r = _base_row(subject_id, stage, f"sweep_{int(block_min)}min_block{b + 1:02d}",
                                  "sequential", len(sel), epoch_len, clean_onsets_min[sel])
                    r.update(m)
                    r["block_index"] = b + 1
                    rows.append(r)
                    sweep_hours.append(r["segment_mid_hours"])
                    sweep_exps.append(m["aperiodic_exponent"])
                drift = _linear_drift(sweep_hours, sweep_exps)
                drift_by_stage[stage] = drift
                info(f"  {stage}: night sweep = {n_blocks} x {block_min:.0f}-min blocks; "
                     f"drift {drift.get('slope_per_hour')} exponent/hour "
                     f"(p={drift.get('p_value')})")
            else:
                info(f"  {stage}: night sweep skipped - only {n_blocks} full "
                     f"{block_min:.0f}-min block(s) of clean {stage}.")

        # ---- thirds of the night ----
        if AN.get("thirds_of_night", True) and len(idx) >= 3 * min_clean_epochs:
            cuts = np.array_split(np.arange(len(idx)), 3)
            for name, part in zip(["early", "middle", "late"], cuts):
                sel = idx[part]
                try:
                    _, m = _fit_subset(freqs, per_epoch, sel, primary_band,
                                       secondary_band, fooof_settings)
                except Exception:
                    continue
                r = _base_row(subject_id, stage, f"third_{name}", "third", len(sel),
                              epoch_len, clean_onsets_min[sel])
                r.update(m)
                rows.append(r)

        peak_frames.append(extract_peak_table(fm, subject_id, stage, "full"))

    # ---------------- dose test + dose/reliability curve ----------------
    dose_stage = str(AN.get("dose_stage", "N2")).upper()
    if dose_stage not in stage_metrics and stage_metrics:
        fallback = str(cfg.get("stats", "primary_stage", "N2")).upper()
        dose_stage = fallback if fallback in stage_metrics else list(stage_metrics)[0]
        info(f"\n  Dose analyses use {dose_stage} (the configured dose stage was not "
             "available in this night).")
    dose_idx = np.array([i for i, s in enumerate(clean_stages) if s == dose_stage], dtype=int)

    duration_df = pd.DataFrame()
    stabilize_min = converge_min = None
    if len(dose_idx) >= min_clean_epochs:
        if AN.get("dose_test", True):
            step(f"STEP 7: Dose test - how much {dose_stage} is enough?")
            samplings = (["first", "spread"] if str(AN.get("dose_sampling", "both")) == "both"
                         else [str(AN.get("dose_sampling", "first"))])
            full_min = len(dose_idx) * epoch_len / 60.0
            for minutes in AN.get("dose_minutes", []) or []:
                n_keep = int(round(float(minutes) * 60.0 / epoch_len))
                if n_keep > len(dose_idx):
                    info(f"  {minutes} min: skipped - the night only has "
                         f"{full_min:.1f} min of clean {dose_stage}.")
                    continue
                for samp in samplings:
                    sel = dose_idx[select_block(len(dose_idx), n_keep, samp)]
                    try:
                        _, m = _fit_subset(freqs, per_epoch, sel, primary_band,
                                           secondary_band, fooof_settings)
                    except Exception as exc:
                        continue
                    r = _base_row(subject_id, dose_stage, f"dose_{int(minutes)}min_{samp}",
                                  samp, len(sel), epoch_len, clean_onsets_min[sel])
                    r.update(m)
                    r["dose_minutes"] = float(minutes)
                    rows.append(r)
                    info(f"  {minutes:>3} min ({samp:<6}): exponent "
                         f"{m['aperiodic_exponent']:.4f}  r^2 {m['r_squared']:.3f}")

        if AN.get("reliability_analysis", True):
            step(f"STEP 8: Dose curve - exponent vs accumulated clean {dose_stage} "
                 "(all / odd / even)")
            duration_df = compute_dose_curve(
                clean[dose_idx], epoch_len, primary_band, fooof_settings,
                welch_window_sec=welch_sec,
                step_min=float(AN.get("reliability_step_min", 2.0)),
                max_points=int(AN.get("reliability_max_points", 25)))
            if not duration_df.empty:
                duration_df.insert(0, "stage", dose_stage)
                duration_df.to_csv(
                    os.path.join(per_dir, f"dosecurve_{subject_id}.csv"), index=False)
                tol = float(AN.get("stabilization_tolerance", 0.02))
                stabilize_min = duration_stabilization(duration_df, tol)
                converge_min = duration_convergence_to_full(duration_df, tol)
                info(f"  {len(duration_df)} points up to "
                     f"{duration_df['clean_minutes'].max():.1f} min of clean {dose_stage}; "
                     f"precise (halves agree) by {stabilize_min} min; reaches its "
                     f"full-night value by {converge_min} min")
    else:
        info(f"\n  Dose analyses skipped - only {len(dose_idx)} clean {dose_stage} epoch(s).")

    # ---------------- write per-night outputs ----------------
    settings_cols = dict(
        input_file=str(input_edf), analysis_channel=analysis_channel,
        original_duration_h=round(original_duration_h, 3),
        original_sfreq_hz=original_sfreq,
        analysis_sfreq_hz=float(clean.info["sfreq"]),
        recording_start_clock=start_clock,
        recording_start_date=start_date,
        epoch_length_sec=epoch_len, epoch_overlap_sec=epoch_overlap,
        high_pass_hz=cfg.get("filter", "high_pass_hz"),
        notch_freq_hz=cfg.get("filter", "notch_freq_hz"),
        low_pass_hz=cfg.get("filter", "low_pass_hz"),
        resample_hz=cfg.get("performance", "resample_hz"),
        fooof_freq_lo=primary_band[0], fooof_freq_hi=primary_band[1],
        alt_fooof_freq_lo=(secondary_band[0] if secondary_band else ""),
        alt_fooof_freq_hi=(secondary_band[1] if secondary_band else ""),
        aperiodic_mode=fooof_settings.get("aperiodic_mode", "fixed"),
        amplitude_threshold_uv=A["amplitude_threshold_uv"],
        flat_threshold_uv=A["flat_threshold_uv"],
        gradient_threshold_uv_per_ms=A.get("gradient_threshold_uv_per_ms")
        if A.get("gradient_threshold_uv_per_ms") is not None else "",
        variance_zscore_threshold=A.get("variance_zscore_threshold"),
        muscle_zscore_threshold=A.get("muscle_zscore_threshold"),
        muscle_hf_hz=A.get("muscle_hf_hz"),
        zscore_within_stage=bool(A.get("zscore_within_stage", True)),
        raw_annotation_enabled=bool(RA.get("enabled", True)),
        dose_stage=dose_stage,
        stages_fitted=";".join(sorted(stage_metrics)),
        stages_skipped_too_few_epochs=";".join(skipped_stages),
    )
    for row in rows:
        row.update(settings_cols)

    results_df = pd.DataFrame(rows)
    results_path = os.path.join(per_dir, f"aperiodic_results_{subject_id}.csv")
    results_df.to_csv(results_path, index=False)
    peaks_df = pd.concat(peak_frames, ignore_index=True) if peak_frames else pd.DataFrame()
    peaks_path = os.path.join(per_dir, f"peak_table_{subject_id}.csv")
    peaks_df.to_csv(peaks_path, index=False)

    hypnogram_df = pd.DataFrame(dict(
        onset_min=qc_df["onset_min"].astype(float),
        stage=qc_df["stage"].astype(str),
        kept=qc_df["kept"].astype(bool)))

    # ---------------- master record ----------------
    master_record = _build_master_record(
        meta, subject_id, settings_cols, stage_info, auto_summary, qc_stats,
        stage_metrics, drift_by_stage, results_df, cfg, epoch_len,
        stabilize_min, converge_min, dose_stage)

    # ---------------- figures + QC report ----------------
    figures = diagnostics.build_all(
        subject_id=subject_id, out_dir=per_dir, freqs=freqs,
        psd_by_stage=psd_by_stage, fm_by_stage=fm_by_stage,
        stage_metrics=stage_metrics, results_df=results_df, qc_df=qc_df,
        hypnogram_df=hypnogram_df, duration_df=duration_df,
        primary_band=primary_band, stage_order=order,
        stabilize_min=stabilize_min, converge_min=converge_min, qc_stats=qc_stats)
    qc_report_path = diagnostics.write_qc_report(
        subject_id, meta, master_record, qc_stats, stage_info, stage_metrics,
        drift_by_stage, per_dir, figures, min_r2=min_r2)

    step("DONE (this recording)")
    info(f"  Stages fitted: {sorted(stage_metrics) or 'none'}")
    for stage, m in stage_metrics.items():
        info(f"    {stage:<10} exponent {m['aperiodic_exponent']:.4f}  "
             f"r^2 {m['r_squared']:.3f}")

    output_paths = dict(results=results_path, peaks=peaks_path,
                        epoch_qc=os.path.join(per_dir, f"epoch_qc_{subject_id}.csv"),
                        qc_report=qc_report_path)
    output_paths.update({f"fig_{k}": v for k, v in figures.items() if v})
    return PipelineResult(subject_id=subject_id, metadata=meta, results_df=results_df,
                          master_record=master_record, stage_info=stage_info,
                          duration_df=duration_df, hypnogram_df=hypnogram_df,
                          output_paths=output_paths)


# ---------------------------------------------------------------------------
def _build_master_record(meta: FileMetadata, subject_id: str, settings_cols: Dict[str, Any],
                         stage_info: StageInfo, auto_summary: Dict[str, Any],
                         qc_stats: Dict[str, Any], stage_metrics: Dict[str, Dict[str, Any]],
                         drift_by_stage: Dict[str, Dict[str, Any]], results_df: pd.DataFrame,
                         cfg: Config, epoch_len: float, stabilize_min: Optional[float],
                         converge_min: Optional[float], dose_stage: str) -> Dict[str, Any]:
    """Flatten EVERYTHING about one night into a single wide row (the master CSV)."""
    qc = dict(qc_stats)
    per_stage = qc.pop("per_stage", {}) or {}

    record: Dict[str, Any] = dict(
        subject_id=subject_id, file_stem=Path(meta.path).stem,
        participant=meta.participant, visit=meta.visit, night=meta.night,
        identity_flags=";".join(meta.flags),
        status="ok", error_message="")
    record.update(settings_cols)
    record.update(stage_info.flat_record())
    record.update(auto_summary)
    record.update(qc)

    primary_stage = str(cfg.get("stats", "primary_stage", "N2")).upper()
    pm = stage_metrics.get(primary_stage, {})
    record.update(dict(
        primary_stage=primary_stage,
        PRIMARY_exponent=pm.get("aperiodic_exponent", ""),
        PRIMARY_slope=pm.get("aperiodic_slope", ""),
        PRIMARY_offset=pm.get("aperiodic_offset", ""),
        PRIMARY_r_squared=pm.get("r_squared", ""),
        PRIMARY_clean_minutes=(round(per_stage.get(primary_stage, {}).get("kept", 0)
                                     * epoch_len / 60.0, 2) if per_stage else ""),
    ))

    for stage, m in stage_metrics.items():
        record[f"{stage}_exponent"] = m.get("aperiodic_exponent", "")
        record[f"{stage}_slope"] = m.get("aperiodic_slope", "")
        record[f"{stage}_offset"] = m.get("aperiodic_offset", "")
        record[f"{stage}_r2"] = m.get("r_squared", "")
        record[f"{stage}_fit_error"] = m.get("fit_error", "")
        record[f"{stage}_n_peaks"] = m.get("n_peaks_detected", "")
        record[f"{stage}_alt_exponent"] = m.get("alt_aperiodic_exponent", "")
        record[f"{stage}_alt_r2"] = m.get("alt_r_squared", "")
    for stage, d in per_stage.items():
        record[f"{stage}_epochs_scored"] = d.get("epochs", 0)
        record[f"{stage}_epochs_clean"] = d.get("kept", 0)
        record[f"{stage}_clean_minutes"] = round(d.get("kept", 0) * epoch_len / 60.0, 2)
        record[f"{stage}_pct_epochs_kept"] = d.get("pct_kept", 0.0)
        record[f"{stage}_rej_amplitude"] = d.get("amplitude", 0)
        record[f"{stage}_rej_flat"] = d.get("flat", 0)
        record[f"{stage}_rej_gradient"] = d.get("gradient", 0)
        record[f"{stage}_rej_variance"] = d.get("variance", 0)
        record[f"{stage}_rej_muscle"] = d.get("muscle", 0)
    for stage, d in drift_by_stage.items():
        record[f"{stage}_drift_per_hour"] = d.get("slope_per_hour", "")
        record[f"{stage}_drift_p"] = d.get("p_value", "")
        record[f"{stage}_drift_n_blocks"] = d.get("n_blocks", "")

    # thirds of the night, straight out of the long table
    if not results_df.empty and "segment" in results_df.columns:
        thirds = results_df[results_df["segment"].astype(str).str.startswith("third_")]
        for _, r in thirds.iterrows():
            name = str(r["segment"]).replace("third_", "")
            record[f"{r['stage']}_{name}_exponent"] = r.get("aperiodic_exponent", "")

    # which stage lost the most data - the sleep analogue of "worst channel"
    if per_stage:
        worst = max(per_stage.items(), key=lambda kv: kv[1].get("epochs", 0)
                    - kv[1].get("kept", 0))
        lost = worst[1].get("epochs", 0) - worst[1].get("kept", 0)
        record["worst_reject_stage"] = worst[0] if lost > 0 else ""
        record["worst_reject_stage_epochs_lost"] = int(lost)

    record["minutes_to_stabilize"] = stabilize_min if stabilize_min is not None else ""
    record["minutes_to_converge"] = converge_min if converge_min is not None else ""
    record["dose_stage"] = dose_stage
    return record
