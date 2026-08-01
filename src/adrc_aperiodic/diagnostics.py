"""Per-night diagnostics: the figures and the self-contained HTML QC report.

The point of this module is that a human can look at ONE page per night and know
whether to trust the numbers - what the sleep architecture looked like, which epochs
were thrown away and why, whether each stage's 1/f fit actually fits, and how the
exponent moved across the night - without opening a single CSV.
"""
from __future__ import annotations

import html
import os
from typing import Any, Dict, List, Optional, Sequence

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

# Conventional hypnogram layout: wake at the top, deepest sleep at the bottom.
STAGE_LEVEL = {"W": 4, "R": 3, "N1": 2, "N2": 1, "N3": 0, "ALL": 2}
STAGE_COLORS = {"W": "#8d99ae", "R": "#e07a5f", "N1": "#90be6d",
                "N2": "#2a6f97", "N3": "#5c3d99", "ALL": "#333333"}
DEFAULT_ORDER = ["W", "N1", "N2", "N3", "R"]


def stage_color(stage: str) -> str:
    return STAGE_COLORS.get(str(stage).upper(), "#7f8c8d")


def _order(stages: Sequence[str], order: Optional[Sequence[str]] = None) -> List[str]:
    ref = [str(s).upper() for s in (order or DEFAULT_ORDER)]
    return sorted(set(stages), key=lambda s: (ref.index(s) if s in ref else 99, s))


# ---------------------------------------------------------------------------
# 1. night overview: hypnogram + what survived + exponent across the night
# ---------------------------------------------------------------------------
def save_night_overview(subject_id: str, out_dir: str, hypnogram_df: pd.DataFrame,
                        results_df: pd.DataFrame, order: Optional[Sequence[str]] = None
                        ) -> Optional[str]:
    """Three stacked panels sharing an x-axis of hours into the recording:

    1. the hypnogram (sleep architecture as scored);
    2. which epochs survived artifact rejection (so data loss can be read against
       sleep architecture - losing wake is fine, losing all of N3 is not);
    3. the aperiodic exponent of each night-sweep block, per stage.
    """
    if hypnogram_df is None or hypnogram_df.empty:
        return None
    df = hypnogram_df.copy()
    df["hours"] = df["onset_min"].astype(float) / 60.0
    df["stage"] = df["stage"].astype(str).str.upper()

    fig, axes = plt.subplots(3, 1, figsize=(13, 9), sharex=True,
                             gridspec_kw=dict(height_ratios=[2.0, 0.9, 2.2]))
    fig.suptitle(f"Night overview  |  {subject_id}", fontsize=13, fontweight="bold")

    # -- panel 1: hypnogram --
    ax = axes[0]
    levels = df["stage"].map(lambda s: STAGE_LEVEL.get(s, np.nan)).to_numpy(dtype=float)
    ax.step(df["hours"], levels, where="post", color="#22333b", linewidth=1.0)
    for stage in _order(df["stage"].unique(), order):
        m = df["stage"] == stage
        if m.any() and stage in STAGE_LEVEL:
            ax.scatter(df.loc[m, "hours"], levels[m.to_numpy()], s=6,
                       color=stage_color(stage), zorder=3, label=stage)
    level_name = {4: "W", 3: "R", 2: "N1", 1: "N2", 0: "N3"}
    present_levels = sorted({STAGE_LEVEL[s] for s in df["stage"].unique()
                             if s in STAGE_LEVEL})
    ax.set_yticks(present_levels)
    ax.set_yticklabels([level_name.get(lvl, str(lvl)) for lvl in present_levels])
    ax.set_ylabel("Sleep stage")
    ax.set_title("Hypnogram (as scored)", fontsize=10, loc="left")
    ax.grid(True, alpha=0.25)
    ax.legend(fontsize=8, ncol=6, loc="upper right")

    # -- panel 2: kept vs rejected --
    ax = axes[1]
    kept = df[df["kept"]]
    drop = df[~df["kept"]]
    ax.scatter(kept["hours"], np.full(len(kept), 1.0), s=5, color="#2a9d8f", label="kept")
    ax.scatter(drop["hours"], np.full(len(drop), 0.0), s=5, color="#e63946", label="rejected")
    ax.set_yticks([0, 1])
    ax.set_yticklabels(["rejected", "kept"], fontsize=8)
    ax.set_ylim(-0.6, 1.6)
    ax.set_title(f"Epoch QC across the night ({int(df['kept'].sum())}/{len(df)} kept)",
                 fontsize=10, loc="left")
    ax.grid(True, alpha=0.2, axis="x")

    # -- panel 3: exponent across the night --
    ax = axes[2]
    plotted = False
    if results_df is not None and not results_df.empty and "segment" in results_df.columns:
        sweep = results_df[results_df["segment"].astype(str).str.startswith("sweep_")].copy()
        sweep = sweep.dropna(subset=["aperiodic_exponent"]) if "aperiodic_exponent" in sweep else sweep
        for stage in _order(sweep["stage"].astype(str).unique(), order) if not sweep.empty else []:
            s = sweep[sweep["stage"] == stage].copy()
            s["h"] = pd.to_numeric(s["segment_mid_hours"], errors="coerce")
            s = s.dropna(subset=["h"]).sort_values("h")
            if len(s) < 2:
                continue
            ax.plot(s["h"], pd.to_numeric(s["aperiodic_exponent"], errors="coerce"),
                    "o-", color=stage_color(stage), linewidth=2, markersize=6, label=stage)
            plotted = True
        full = results_df[(results_df["segment"] == "full")]
        for _, r in full.iterrows():
            v = pd.to_numeric(pd.Series([r.get("aperiodic_exponent")]), errors="coerce").iloc[0]
            if pd.notna(v):
                ax.axhline(float(v), color=stage_color(str(r["stage"])), linestyle="--",
                           alpha=0.4, linewidth=1)
    if not plotted:
        ax.text(0.5, 0.5, "Not enough clean data per stage for a night sweep",
                transform=ax.transAxes, ha="center", va="center", color="#8a94a6")
    ax.set_ylabel("Aperiodic exponent")
    ax.set_xlabel("Time into the recording (hours)")
    ax.set_title("Aperiodic exponent across the night (dashed = that stage's whole-night value)",
                 fontsize=10, loc="left")
    ax.grid(True, alpha=0.25)
    if plotted:
        ax.legend(fontsize=8, ncol=6)

    fig.tight_layout()
    path = os.path.join(out_dir, f"night_overview_{subject_id}.png")
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# 2. spectra + fits per stage
# ---------------------------------------------------------------------------
def save_stage_spectra(subject_id: str, out_dir: str, freqs: np.ndarray,
                       psd_by_stage: Dict[str, np.ndarray],
                       stage_metrics: Dict[str, Dict[str, Any]],
                       primary_band: Sequence[float],
                       order: Optional[Sequence[str]] = None) -> Optional[str]:
    """Left: each stage's PSD with its fitted 1/f line. Right: exponent per stage."""
    if not psd_by_stage:
        return None
    stages = _order(list(psd_by_stage), order)
    fig, axes = plt.subplots(1, 2, figsize=(15, 5.5),
                             gridspec_kw=dict(width_ratios=[1.6, 1.0]))
    fig.suptitle(f"Aperiodic fit by sleep stage  |  {subject_id}",
                 fontsize=13, fontweight="bold")

    ax = axes[0]
    lo, hi = float(primary_band[0]), float(primary_band[1])
    for stage in stages:
        psd = np.asarray(psd_by_stage[stage], dtype=float)
        good = np.isfinite(psd) & (psd > 0)
        ax.loglog(freqs[good], psd[good] * 1e12, linewidth=1.4,
                  color=stage_color(stage), label=stage, alpha=0.95)
        m = stage_metrics.get(stage, {})
        if "aperiodic_exponent" in m and "aperiodic_offset" in m:
            band = (freqs >= m.get("fooof_freq_low_hz", lo)) & \
                   (freqs <= m.get("fooof_freq_high_hz", hi))
            if band.any():
                f = freqs[band]
                fit = np.power(10.0, m["aperiodic_offset"]
                               - m["aperiodic_exponent"] * np.log10(f)) * 1e12
                ax.loglog(f, fit, "--", color=stage_color(stage), linewidth=2, alpha=0.85)
    ax.axvspan(lo, hi, color="#f4a261", alpha=0.12,
               label=f"fit band {lo:g}-{hi:g} Hz")
    ax.set_xlabel("Frequency (Hz)")
    ax.set_ylabel("Power (uV^2/Hz)")
    ax.set_title("Power spectrum per stage (dashed = fitted aperiodic component)",
                 fontsize=10, loc="left")
    ax.grid(True, which="both", alpha=0.25)
    ax.legend(fontsize=8, ncol=2)

    ax = axes[1]
    exps = [stage_metrics.get(s, {}).get("aperiodic_exponent", np.nan) for s in stages]
    bars = ax.bar(stages, exps, color=[stage_color(s) for s in stages],
                  edgecolor="white", linewidth=1.2)
    for b, s in zip(bars, stages):
        r2 = stage_metrics.get(s, {}).get("r_squared", np.nan)
        if np.isfinite(b.get_height()):
            ax.text(b.get_x() + b.get_width() / 2, b.get_height(),
                    f"{b.get_height():.2f}\nr²={r2:.2f}" if np.isfinite(r2)
                    else f"{b.get_height():.2f}",
                    ha="center", va="bottom", fontsize=8)
    ax.set_ylabel("Aperiodic exponent")
    ax.set_xlabel("Sleep stage")
    ax.set_title("Exponent per stage (whole night)", fontsize=10, loc="left")
    ax.grid(True, alpha=0.25, axis="y")

    fig.tight_layout()
    path = os.path.join(out_dir, f"stage_spectra_{subject_id}.png")
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# 3. epoch QC by stage
# ---------------------------------------------------------------------------
def save_qc_by_stage(subject_id: str, out_dir: str, qc_stats: Dict[str, Any],
                     order: Optional[Sequence[str]] = None) -> Optional[str]:
    """Left: kept vs rejected per stage. Right: which test did the rejecting."""
    per_stage = (qc_stats or {}).get("per_stage") or {}
    if not per_stage:
        return None
    stages = _order(list(per_stage), order)
    fig, axes = plt.subplots(1, 2, figsize=(13, 4.6))
    fig.suptitle(f"Epoch quality control  |  {subject_id}", fontsize=12, fontweight="bold")

    ax = axes[0]
    kept = [per_stage[s].get("kept", 0) for s in stages]
    lost = [per_stage[s].get("epochs", 0) - per_stage[s].get("kept", 0) for s in stages]
    ax.bar(stages, kept, color="#2a9d8f", label="kept", edgecolor="white")
    ax.bar(stages, lost, bottom=kept, color="#e63946", label="rejected", edgecolor="white")
    for i, s in enumerate(stages):
        ax.text(i, kept[i] + lost[i], f"{per_stage[s].get('pct_kept', 0):.0f}% kept",
                ha="center", va="bottom", fontsize=8)
    ax.set_ylabel("Epochs")
    ax.set_xlabel("Sleep stage")
    ax.set_title("Data yield by stage", fontsize=10, loc="left")
    ax.legend(fontsize=8)
    ax.grid(True, alpha=0.25, axis="y")

    ax = axes[1]
    tests = ["amplitude", "flat", "gradient", "variance", "muscle"]
    colors = ["#e76f51", "#adb5bd", "#f4a261", "#457b9d", "#9d4edd"]
    bottom = np.zeros(len(stages))
    for test, colour in zip(tests, colors):
        vals = np.array([per_stage[s].get(test, 0) for s in stages], dtype=float)
        if vals.sum() == 0:
            continue
        ax.bar(stages, vals, bottom=bottom, label=test, color=colour, edgecolor="white")
        bottom += vals
    ax.set_ylabel("Epochs flagged")
    ax.set_xlabel("Sleep stage")
    ax.set_title("Which test flagged them (an epoch can trip several)",
                 fontsize=10, loc="left")
    ax.legend(fontsize=8)
    ax.grid(True, alpha=0.25, axis="y")

    fig.tight_layout()
    path = os.path.join(out_dir, f"epoch_qc_{subject_id}.png")
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# 4. dose curve + dose blocks
# ---------------------------------------------------------------------------
def save_dose_plot(subject_id: str, out_dir: str, duration_df: pd.DataFrame,
                   results_df: pd.DataFrame, stabilize_min: Optional[float] = None,
                   converge_min: Optional[float] = None) -> Optional[str]:
    """Left: the exponent as clean sleep accumulates (all / odd / even).
    Right: fixed-size dose blocks taken 'first' vs 'spread' across the night."""
    have_curve = duration_df is not None and not duration_df.empty
    dose = pd.DataFrame()
    if results_df is not None and not results_df.empty and "segment" in results_df.columns:
        dose = results_df[results_df["segment"].astype(str).str.startswith("dose_")].copy()
    if not have_curve and dose.empty:
        return None

    n_panels = int(have_curve) + int(not dose.empty)
    fig, axes = plt.subplots(1, n_panels, figsize=(7.0 * n_panels, 5), squeeze=False)
    axes = axes[0]
    stage = (duration_df["stage"].iloc[0] if have_curve and "stage" in duration_df
             else (dose["stage"].iloc[0] if not dose.empty else "sleep"))
    fig.suptitle(f"How much {stage} is enough?  |  {subject_id}",
                 fontsize=12, fontweight="bold")
    i = 0

    if have_curve:
        ax = axes[i]; i += 1
        ax.plot(duration_df["clean_minutes"], duration_df["exponent_all"], "o-",
                color="#264653", label="all epochs")
        if duration_df["exponent_odd"].notna().any():
            ax.plot(duration_df["clean_minutes"], duration_df["exponent_odd"], "--",
                    alpha=0.65, color="#2a9d8f", label="odd epochs")
            ax.plot(duration_df["clean_minutes"], duration_df["exponent_even"], "--",
                    alpha=0.65, color="#e76f51", label="even epochs")
        vals = duration_df["exponent_all"].dropna()
        if len(vals):
            ax.axhline(float(vals.iloc[-1]), linestyle=":", color="gray",
                       label=f"full-night = {float(vals.iloc[-1]):.3f}")
        if stabilize_min is not None:
            ax.axvline(float(stabilize_min), color="green", alpha=0.55, linewidth=2,
                       label=f"halves agree by {float(stabilize_min):.0f} min")
        if converge_min is not None:
            ax.axvline(float(converge_min), color="purple", linestyle="-.", alpha=0.6,
                       linewidth=2, label=f"reaches full value by {float(converge_min):.0f} min")
        ax.set_xlabel(f"Clean {stage} used (minutes)")
        ax.set_ylabel("Aperiodic exponent")
        ax.set_title("Exponent vs amount of clean sleep", fontsize=10, loc="left")
        ax.grid(True, alpha=0.25)
        ax.legend(fontsize=8)

    if not dose.empty:
        ax = axes[i]
        style = {"first": ("#2a6f97", "o-", "first (early-night block)"),
                 "spread": ("#43aa8b", "s--", "spread (across the whole night)")}
        for samp, (colour, marker, label) in style.items():
            d = dose[dose["block_sampling"] == samp].copy()
            if d.empty:
                continue
            d["m"] = pd.to_numeric(d["dose_minutes"], errors="coerce")
            d = d.dropna(subset=["m"]).sort_values("m")
            ax.plot(d["m"], pd.to_numeric(d["aperiodic_exponent"], errors="coerce"),
                    marker, color=colour, linewidth=2, markersize=7, label=label)
        if results_df is not None and not results_df.empty:
            full = results_df[(results_df["segment"] == "full") &
                              (results_df["stage"].astype(str) == str(stage))]
            if len(full):
                v = pd.to_numeric(full["aperiodic_exponent"], errors="coerce").iloc[0]
                if pd.notna(v):
                    ax.axhline(float(v), color="black", linestyle="--", alpha=0.7,
                               label="whole-night value")
        ax.set_xlabel(f"{stage} used (minutes)")
        ax.set_ylabel("Aperiodic exponent")
        ax.set_title("Fixed-size blocks: does WHEN the sleep came from matter?",
                     fontsize=10, loc="left")
        ax.grid(True, alpha=0.25)
        ax.legend(fontsize=8)

    fig.tight_layout()
    path = os.path.join(out_dir, f"dose_{subject_id}.png")
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return path


def build_all(subject_id: str, out_dir: str, freqs: np.ndarray,
              psd_by_stage: Dict[str, np.ndarray], fm_by_stage: Dict[str, Any],
              stage_metrics: Dict[str, Dict[str, Any]], results_df: pd.DataFrame,
              qc_df: pd.DataFrame, hypnogram_df: pd.DataFrame, duration_df: pd.DataFrame,
              primary_band: Sequence[float], stage_order: Optional[Sequence[str]] = None,
              stabilize_min: Optional[float] = None, converge_min: Optional[float] = None,
              qc_stats: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """Produce every per-night figure; returns the ones that were made."""
    if qc_stats is None:
        qc_stats = _qc_stats_from_df(qc_df)
    figs = {
        "night_overview": save_night_overview(subject_id, out_dir, hypnogram_df,
                                              results_df, stage_order),
        "stage_spectra": save_stage_spectra(subject_id, out_dir, freqs, psd_by_stage,
                                            stage_metrics, primary_band, stage_order),
        "epoch_qc": save_qc_by_stage(subject_id, out_dir, qc_stats, stage_order),
        "dose": save_dose_plot(subject_id, out_dir, duration_df, results_df,
                               stabilize_min, converge_min),
    }
    return {k: v for k, v in figs.items() if v}


def _qc_stats_from_df(qc_df: pd.DataFrame) -> Dict[str, Any]:
    """Rebuild the per-stage yield table from the epoch QC dataframe."""
    if qc_df is None or qc_df.empty:
        return {}
    per_stage: Dict[str, Dict[str, Any]] = {}
    for stage, g in qc_df.groupby(qc_df["stage"].astype(str)):
        reasons = g["rejection_reason"].astype(str)
        n, kept = len(g), int(g["kept"].sum())
        per_stage[stage] = dict(
            epochs=n, kept=kept,
            pct_kept=round(100.0 * kept / n, 1) if n else 0.0,
            amplitude=int(reasons.str.contains("AMPLITUDE").sum()),
            flat=int(reasons.str.contains("FLAT").sum()),
            gradient=int(reasons.str.contains("GRADIENT").sum()),
            variance=int(reasons.str.contains("VARIANCE").sum()),
            muscle=int(reasons.str.contains("MUSCLE").sum()))
    return {"per_stage": per_stage}


# ---------------------------------------------------------------------------
# HTML QC report
# ---------------------------------------------------------------------------
def _row(label: str, value: Any) -> str:
    return (f"<tr><td class='k'>{html.escape(str(label))}</td>"
            f"<td>{html.escape('' if value is None else str(value))}</td></tr>")


def _img(path: Optional[str]) -> str:
    if path and os.path.exists(path):
        return (f"<img src='{html.escape(os.path.basename(path))}' "
                "style='max-width:100%;border:1px solid #ddd;border-radius:6px;margin:8px 0'>")
    return "<p class='muted'>Not produced for this recording.</p>"


def write_qc_report(subject_id: str, meta, master_record: Dict[str, Any],
                    qc_stats: Dict[str, Any], stage_info, stage_metrics: Dict[str, Dict[str, Any]],
                    drift_by_stage: Dict[str, Dict[str, Any]], out_dir: str,
                    figures: Dict[str, str], min_r2: float = 0.90) -> str:
    """One self-contained HTML page summarising this night's run and its quality."""
    m = master_record
    per_stage = (qc_stats or {}).get("per_stage") or {}

    # -- verdict --
    flags: List[str] = []
    pct_rej = float(m.get("pct_epochs_rejected", 0) or 0)
    if pct_rej >= 50:
        flags.append(f"High rejection ({pct_rej:.0f}% of epochs dropped) - see the QC panel.")
    if not getattr(stage_info, "alignment_ok", True):
        flags.append("Sleep-scoring alignment failed a sanity check - stage labels may be "
                     "shifted. Fix this before using any number on this page.")
    poor = [s for s, mm in stage_metrics.items()
            if isinstance(mm.get("r_squared"), (int, float)) and mm["r_squared"] < min_r2]
    if poor:
        flags.append(f"Fit r² below {min_r2:.2f} for {', '.join(sorted(poor))} - "
                     "interpret those stages cautiously.")
    if str(m.get("stages_skipped_too_few_epochs", "")):
        flags.append(f"Stages with too little clean data to fit: "
                     f"{m.get('stages_skipped_too_few_epochs')}.")
    if m.get("auto_annotation_disabled_reason") and m.get("auto_annotation_enabled") is False:
        flags.append(f"Raw-level artifact scan disabled: {m['auto_annotation_disabled_reason']}.")
    verdict = "Looks clean." if not flags else " ".join(flags)
    verdict_color = "#2a9d8f" if not flags else "#e76f51"

    ident = "".join(_row(k, v) for k, v in [
        ("Participant", meta.participant or "-"), ("Night", meta.night or "-"),
        ("Subject id", subject_id), ("Source file", os.path.basename(m.get("input_file", ""))),
        ("Analysis channel", m.get("analysis_channel", "")),
        ("Recording start (clock)", m.get("recording_start_clock", "")),
        ("Recording length (h)", m.get("original_duration_h", "")),
        ("Sampling rate (Hz)", f"{m.get('original_sfreq_hz','')} -> "
                               f"{m.get('analysis_sfreq_hz','')} after resampling"),
    ])

    hyp = "".join(_row(k, v) for k, v in [
        ("Stage source", m.get("hypnogram_source", "")),
        ("Scoring file", m.get("hypnogram_file", "") or "-"),
        ("Rows read / attached", f"{m.get('hypnogram_rows_read','')} / "
                                 f"{m.get('hypnogram_epochs_attached','')}"),
        ("Rows outside the recording", m.get("hypnogram_rows_outside_recording", "")),
        ("Median spacing between scored epochs (s)", m.get("hypnogram_median_step_sec", "")),
        ("Alignment sanity check", "PASSED" if m.get("hypnogram_alignment_ok") else "FAILED"),
        ("Scoring covers", f"{m.get('hypnogram_coverage_pct','')}% of the recording"),
        ("First / last scored epoch", f"{m.get('hypnogram_first_epoch_clock','')} - "
                                      f"{m.get('hypnogram_last_epoch_clock','')}"),
        ("Unrecognised labels", m.get("hypnogram_unknown_labels", "") or "none"),
        ("Warnings", m.get("hypnogram_warnings", "") or "none"),
    ])

    stage_rows = ""
    for stage in sorted(set(list(stage_metrics) + list(per_stage))):
        mm = stage_metrics.get(stage, {})
        ps = per_stage.get(stage, {})
        drift = drift_by_stage.get(stage, {})
        stage_rows += ("<tr>"
                       f"<td class='k'>{html.escape(stage)}</td>"
                       f"<td>{ps.get('epochs','')}</td>"
                       f"<td>{ps.get('kept','')}</td>"
                       f"<td>{ps.get('pct_kept','')}%</td>"
                       f"<td>{round(ps.get('kept',0)*float(m.get('epoch_length_sec',30))/60.0,1) if ps else ''}</td>"
                       f"<td><b>{mm.get('aperiodic_exponent','-')}</b></td>"
                       f"<td>{mm.get('aperiodic_offset','-')}</td>"
                       f"<td>{mm.get('r_squared','-')}</td>"
                       f"<td>{mm.get('n_peaks_detected','-')}</td>"
                       f"<td>{mm.get('alt_aperiodic_exponent','-')}</td>"
                       f"<td>{drift.get('slope_per_hour','-')}</td>"
                       f"<td>{drift.get('p_value','-')}</td>"
                       "</tr>")

    qc_tbl = "".join(_row(k, m.get(k, "")) for k in [
        "epochs_before_qc", "epochs_dropped_amplitude", "epochs_dropped_flat",
        "epochs_dropped_gradient", "epochs_dropped_variance", "epochs_dropped_muscle",
        "epochs_final_clean", "pct_epochs_kept", "pct_epochs_rejected"])
    auto_tbl = "".join(_row(k, m.get(k, "")) for k in [
        "auto_annotation_enabled", "auto_bad_spans", "auto_bad_seconds",
        "auto_bad_pct_of_night", "auto_bad_amp_spans", "auto_bad_flat_spans",
        "auto_bad_muscle_spans", "auto_annotation_disabled_reason"])
    steps = "".join(_row(k, m.get(v, "")) for k, v in [
        ("High-pass (Hz)", "high_pass_hz"), ("Low-pass (Hz)", "low_pass_hz"),
        ("Notch (Hz)", "notch_freq_hz"), ("Resampled to (Hz)", "resample_hz"),
        ("Epoch length (s)", "epoch_length_sec"),
        ("Amplitude reject (uV)", "amplitude_threshold_uv"),
        ("Flat reject (uV)", "flat_threshold_uv"),
        ("Gradient reject (uV/ms)", "gradient_threshold_uv_per_ms"),
        ("Variance z", "variance_zscore_threshold"), ("Muscle z", "muscle_zscore_threshold"),
        ("Muscle band from (Hz)", "muscle_hf_hz"),
        ("z-scores computed within stage", "zscore_within_stage"),
        ("Aperiodic mode", "aperiodic_mode"),
    ])
    bands = _row("Primary fit band (Hz)",
                 f"{m.get('fooof_freq_lo','')}-{m.get('fooof_freq_hi','')}") + \
            _row("Sensitivity fit band (Hz)",
                 f"{m.get('alt_fooof_freq_lo','')}-{m.get('alt_fooof_freq_hi','')}"
                 if m.get("alt_fooof_freq_lo") != "" else "not computed")
    dose_tbl = "".join(_row(k, v) for k, v in [
        ("Dose stage", m.get("dose_stage", "")),
        ("Minutes until the two halves agree", m.get("minutes_to_stabilize", "") or "not reached"),
        ("Minutes until it reaches the full-night value",
         m.get("minutes_to_converge", "") or "not reached"),
    ])

    doc = f"""<!DOCTYPE html><html><head><meta charset='utf-8'>
<title>QC report - {html.escape(subject_id)}</title>
<style>
body{{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;margin:2rem auto;max-width:1050px;color:#1d3557;padding:0 1rem;line-height:1.5}}
h1{{font-size:1.5rem}} h2{{font-size:1.1rem;margin-top:1.8rem;border-bottom:2px solid #eee;padding-bottom:4px}}
table{{border-collapse:collapse;width:100%;margin:6px 0;font-size:.88rem}}
td{{border:1px solid #e6e6e6;padding:5px 8px}} td.k{{background:#f7f9fb;font-weight:600;width:34%}}
th{{background:#f0f4f8;border:1px solid #e6e6e6;padding:5px 8px;text-align:left;font-size:.82rem}}
.verdict{{padding:10px 14px;border-radius:8px;color:#fff;font-weight:600;background:{verdict_color}}}
.muted{{color:#8a94a6;font-style:italic}} .small{{color:#6b7c93;font-size:.82rem}}
@media print {{ body{{max-width:none;margin:0.4in}} img,table{{page-break-inside:avoid}} }}
</style></head><body>
<h1>ADRC sleep aperiodic - QC report</h1>
<p class='small'>Recording <b>{html.escape(subject_id)}</b> &middot; auto-generated.
Everything below comes from this one overnight file.</p>
<p class='verdict'>{html.escape(verdict)}</p>

<h2>Identity &amp; recording</h2><table>{ident}</table>

<h2>Sleep-stage scoring &amp; alignment</h2>
<p class='small'>The scoring file speaks in clock time and the EEG in elapsed seconds;
these are the checks that the two were lined up correctly. If the alignment check FAILED,
every stage label below is suspect.</p>
<table>{hyp}</table>

<h2>Night overview</h2>{_img(figures.get('night_overview'))}

<h2>Result by sleep stage</h2>
<table><tr><th>stage</th><th>epochs scored</th><th>clean</th><th>% kept</th>
<th>clean min</th><th>exponent</th><th>offset</th><th>r²</th><th>peaks</th>
<th>alt-band exponent</th><th>drift/hour</th><th>drift p</th></tr>{stage_rows}</table>
<p class='small'>"alt-band exponent" is the same data fitted over the sensitivity band -
if it tells a different story, the conclusion depends on the band and should say so.
"drift/hour" is the least-squares slope of the exponent across the night sweep blocks;
positive = the 1/f slope steepens as the night goes on.</p>
{_img(figures.get('stage_spectra'))}

<h2>How much sleep is enough?</h2><table>{dose_tbl}</table>
{_img(figures.get('dose'))}
<p class='small'>Two different questions. "Halves agree" means the estimate is
<i>repeatable</i> - usually reached quickly. "Reaches the full-night value" means it is
<i>unbiased</i> - often much later, because a short block can give a precise but
systematically shifted exponent.</p>

<h2>Epoch quality control</h2>{_img(figures.get('epoch_qc'))}
<table>{qc_tbl}</table>

<h2>Raw-level artifact scan</h2>
<p class='small'>Short bad spans marked in the continuous signal <i>before</i> epoching, so a
one-second pop doesn't cost a whole 30-second epoch.</p>
<table>{auto_tbl}</table>

<h2>Preprocessing decisions</h2><table>{steps}{bands}</table>

<p class='small'>Methods: aperiodic fit via FOOOF/specparam (Donoghue et al. 2020,
<i>Nat Neurosci</i>); preprocessing in MNE-Python; AASM scoring conventions for stages and
30-second epochs. Adaptive artifact z-scores are computed within sleep stage, because stages
differ in normal power. Full details in docs/1_METHODS_AND_LITERATURE.md.</p>
</body></html>"""

    path = os.path.join(out_dir, f"qc_report_{subject_id}.html")
    with open(path, "w") as fh:
        fh.write(doc)
    return path
