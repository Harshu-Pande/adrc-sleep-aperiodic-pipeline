"""Artifact handling, in two layers.

**Layer 1 - raw-level annotation** (``annotate_raw_artifacts``) scans the continuous
night in short windows and marks bad spans as ``BAD_auto_*`` annotations *before*
epoching, so MNE drops any 30-second epoch that overlaps one. This layer matters far
more for sleep than for short awake recordings: a 30-second epoch is a big thing to
throw away over a one-second electrode pop, and localising the pop tells you *where
in the night* the trouble was.

**Layer 2 - epoch-level rejection** (``reject_artifacts``) applies four tests to each
surviving epoch: amplitude/flat (peak-to-peak), gradient (sample-to-sample slope),
variance z-score, and muscle z-score (excess power above 30 Hz).

The sleep-specific decision in layer 2 is that **the two adaptive z-scores are
computed WITHIN EACH SLEEP STAGE**. Sleep stages differ enormously in normal power -
N3 is dominated by large slow waves, REM is low-amplitude and desynchronised - so a
whole-night z-score would flag most N3 epochs as "outliers" for the crime of being
N3, while letting genuinely noisy REM epochs sail through. Within-stage z-scoring
asks the only question that makes sense: *is this epoch unusual for this stage?*

Because there is only one channel, "which channel caused this rejection" is
meaningless; the analogous diagnostic here is **which stage and which test** caused
it, and that is what gets recorded and reported.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import mne
import numpy as np
import pandas as pd

from .logging_utils import step, info, warn

MIN_EPOCHS_FOR_Z = 5          # a z-score needs a distribution to be meaningful


# ---------------------------------------------------------------------------
# Layer 1: continuous-signal annotation
# ---------------------------------------------------------------------------
def _merge_intervals(starts: Sequence[float], durations: Sequence[float], label: str,
                     pad: float = 0.0, limit: Optional[float] = None) -> List[Dict[str, Any]]:
    """Merge overlapping/touching windows carrying the same label into spans."""
    intervals = sorted([(max(0.0, float(s) - pad), float(s) + float(d) + pad)
                        for s, d in zip(starts, durations)], key=lambda x: x[0])
    if not intervals:
        return []
    merged: List[Dict[str, Any]] = []
    cur_start, cur_end = intervals[0]
    for start, end in intervals[1:]:
        if start <= cur_end:
            cur_end = max(cur_end, end)
        else:
            merged.append(dict(onset=cur_start, duration=cur_end - cur_start,
                               description=label))
            cur_start, cur_end = start, end
    merged.append(dict(onset=cur_start, duration=cur_end - cur_start, description=label))
    if limit is not None:
        for m in merged:
            m["duration"] = max(0.0, min(m["duration"], limit - m["onset"]))
    return [m for m in merged if m["duration"] > 0]


def total_unique_seconds(rows: Sequence[Dict[str, Any]]) -> float:
    """Total wall-clock time covered by one or more spans (overlap counted once)."""
    intervals = sorted([(r["onset"], r["onset"] + r["duration"]) for r in rows],
                       key=lambda x: x[0])
    if not intervals:
        return 0.0
    total = 0.0
    cur_start, cur_end = intervals[0]
    for start, end in intervals[1:]:
        if start <= cur_end:
            cur_end = max(cur_end, end)
        else:
            total += cur_end - cur_start
            cur_start, cur_end = start, end
    return float(total + cur_end - cur_start)


def annotate_raw_artifacts(raw: mne.io.BaseRaw, channel: str, cfg_section: Dict[str, Any],
                           amplitude_thresh_uv: float, flat_thresh_uv: float
                           ) -> Tuple[mne.io.BaseRaw, Dict[str, Any], pd.DataFrame]:
    """Mark bad spans in the continuous signal. Returns (raw, summary, table)."""
    step("STEP 2c: Automatic raw-level artifact annotation")
    summary: Dict[str, Any] = dict(
        auto_annotation_enabled=True, auto_bad_spans=0, auto_bad_seconds=0.0,
        auto_bad_pct_of_night=0.0, auto_bad_amp_spans=0, auto_bad_flat_spans=0,
        auto_bad_muscle_spans=0, auto_annotation_disabled_reason="")
    empty = pd.DataFrame(columns=["onset", "duration", "description"])

    amp_thresh = cfg_section.get("amplitude_threshold_uv") or amplitude_thresh_uv
    flat_thresh = cfg_section.get("flat_threshold_uv") or flat_thresh_uv
    window_sec = float(cfg_section.get("window_sec", 2.0))
    step_sec = float(cfg_section.get("step_sec", 1.0))
    pad_sec = float(cfg_section.get("pad_sec", 0.0) or 0.0)
    muscle_z = cfg_section.get("muscle_zscore_threshold")
    muscle_lo = float(cfg_section.get("muscle_hf_hz", 30.0))
    muscle_hi = float(cfg_section.get("muscle_max_hz", 50.0))
    max_bad_fraction = float(cfg_section.get("max_bad_fraction", 0.5))

    raw_ch = raw.copy().pick([channel])
    sfreq = float(raw_ch.info["sfreq"])
    data = raw_ch.get_data()[0]
    n_times = len(data)
    rec_len = n_times / sfreq

    win = int(round(window_sec * sfreq))
    hop = max(1, int(round(step_sec * sfreq)))
    if win <= 0 or win > n_times:
        summary["auto_annotation_disabled_reason"] = "recording shorter than the scan window"
        warn("Recording is shorter than the annotation window - skipping raw annotation.")
        return raw, summary, empty

    starts = np.arange(0, n_times - win + 1, hop)
    starts_sec = starts / sfreq
    durations = np.full(len(starts), window_sec)

    # -- amplitude / flat, on a strided view (no Python loop over the whole night) --
    strided = np.lib.stride_tricks.sliding_window_view(data, win)[::hop]
    p2p_uv = (strided.max(axis=1) - strided.min(axis=1)) * 1e6
    flag_amp = p2p_uv > float(amp_thresh)
    flag_flat = p2p_uv < float(flat_thresh)

    rows: List[Dict[str, Any]] = []
    rows += _merge_intervals(starts_sec[flag_amp], durations[flag_amp],
                             "BAD_auto_amp", pad_sec, rec_len)
    rows += _merge_intervals(starts_sec[flag_flat], durations[flag_flat],
                             "BAD_auto_flat", pad_sec, rec_len)

    # -- high-frequency (muscle) bursts --
    nyquist = sfreq / 2.0
    hi = min(muscle_hi, nyquist - 1.0)
    if muscle_z is not None and muscle_lo < hi:
        hf = raw_ch.copy().filter(l_freq=muscle_lo, h_freq=hi, verbose=False).get_data()[0]
        hf_win = np.lib.stride_tricks.sliding_window_view(hf, win)[::hop]
        hf_var = hf_win.var(axis=1)
        # log-variance keeps the z-score from being dominated by a handful of huge
        # bursts (power is heavy-tailed; its log is close to normal)
        logvar = np.log(hf_var + 1e-30)
        sd = float(np.std(logvar))
        z = (logvar - float(np.mean(logvar))) / sd if sd > 0 else np.zeros_like(logvar)
        flag_muscle = z > float(muscle_z)
        rows += _merge_intervals(starts_sec[flag_muscle], durations[flag_muscle],
                                 "BAD_auto_muscle", pad_sec, rec_len)
    elif muscle_z is not None:
        warn(f"Muscle scan skipped: band {muscle_lo:.0f}-{hi:.0f} Hz is invalid at "
             f"{sfreq:.0f} Hz sampling.")

    bad_seconds = total_unique_seconds(rows)
    bad_fraction = bad_seconds / rec_len if rec_len else 0.0

    info(f"  Scan window           : {window_sec:.1f} s (step {step_sec:.1f} s, "
         f"pad {pad_sec:.2f} s)")
    info(f"  Amplitude spans       : {sum(r['description'] == 'BAD_auto_amp' for r in rows)}")
    info(f"  Flat spans            : {sum(r['description'] == 'BAD_auto_flat' for r in rows)}")
    info(f"  Muscle spans          : {sum(r['description'] == 'BAD_auto_muscle' for r in rows)}")
    info(f"  Total time marked bad : {bad_seconds / 60.0:.1f} min "
         f"({100.0 * bad_fraction:.1f}% of the night)")

    if bad_fraction > max_bad_fraction:
        summary["auto_annotation_disabled_reason"] = (
            f"would mark {100.0 * bad_fraction:.0f}% of the night bad "
            f"(> raw_annotation.max_bad_fraction = {100.0 * max_bad_fraction:.0f}%)")
        warn(f"The raw scan wants to mark {100.0 * bad_fraction:.0f}% of this night as bad. "
             "That is a mis-calibration, not a finding (usually wrong units or the wrong "
             "channel), so the annotations are NOT applied for this recording. Check the "
             "amplitude reported at load time, then adjust artifacts.amplitude_threshold_uv "
             "or edf.unit_rescale.")
        summary["auto_annotation_enabled"] = False
        return raw, summary, pd.DataFrame(rows, columns=["onset", "duration", "description"])

    if rows:
        auto_ann = mne.Annotations(
            onset=[r["onset"] for r in rows],
            duration=[r["duration"] for r in rows],
            description=[r["description"] for r in rows],
            orig_time=raw.annotations.orig_time)
        raw.set_annotations(raw.annotations + auto_ann, verbose=False)

    summary.update(
        auto_bad_spans=len(rows),
        auto_bad_seconds=round(bad_seconds, 2),
        auto_bad_pct_of_night=round(100.0 * bad_fraction, 2),
        auto_bad_amp_spans=int(sum(r["description"] == "BAD_auto_amp" for r in rows)),
        auto_bad_flat_spans=int(sum(r["description"] == "BAD_auto_flat" for r in rows)),
        auto_bad_muscle_spans=int(sum(r["description"] == "BAD_auto_muscle" for r in rows)))
    return raw, summary, pd.DataFrame(rows, columns=["onset", "duration", "description"])


# ---------------------------------------------------------------------------
# Layer 2: epoch-level rejection
# ---------------------------------------------------------------------------
def _grouped_zscores(values: np.ndarray, groups: Optional[Sequence[str]],
                     min_group: int = MIN_EPOCHS_FOR_Z) -> np.ndarray:
    """Z-score ``values`` within each group (sleep stage), falling back to a global
    z-score for any group too small to characterise on its own."""
    values = np.asarray(values, dtype=float)
    z = np.zeros_like(values)
    if groups is None:
        sd = float(np.std(values))
        return (values - float(np.mean(values))) / sd if sd > 0 else z
    groups = np.asarray([str(g) for g in groups])
    global_mean, global_sd = float(np.mean(values)), float(np.std(values))
    for g in np.unique(groups):
        mask = groups == g
        vals = values[mask]
        if len(vals) >= min_group and float(np.std(vals)) > 0:
            z[mask] = (vals - float(np.mean(vals))) / float(np.std(vals))
        elif global_sd > 0:
            z[mask] = (vals - global_mean) / global_sd
    return z


def reject_artifacts(epochs: mne.Epochs, stages: Sequence[str],
                     amplitude_thresh_uv: float, flat_thresh_uv: float,
                     gradient_thresh_uv_per_ms: Optional[float],
                     variance_zscore_thresh: Optional[float],
                     muscle_zscore_thresh: Optional[float], muscle_hf_hz: float,
                     zscore_within_stage: bool = True
                     ) -> Tuple[mne.Epochs, pd.DataFrame, Dict[str, Any]]:
    """Return ``(clean_epochs, per-epoch QC dataframe, qc_stats dict)``.

    ``stages`` must be one canonical stage label per epoch, in epoch order. Pass
    a constant label (e.g. all ``"ALL"``) for an unstaged recording.
    """
    step("STEP 4: Artifact rejection")
    n_before = len(epochs)
    if n_before == 0:
        raise RuntimeError(
            "No epochs were created. Either the scoring produced no usable windows, or "
            "the raw-level annotation marked everything bad. See the QC report.")
    stages = [str(s) for s in stages]
    if len(stages) != n_before:
        stages = ["ALL"] * n_before

    sfreq = float(epochs.info["sfreq"])
    onsets_sec = epochs.events[:, 0] / sfreq

    info(f"  Amplitude reject : > {amplitude_thresh_uv:.0f} uV peak-to-peak")
    info(f"  Flat reject      : < {flat_thresh_uv:.1f} uV peak-to-peak")
    if gradient_thresh_uv_per_ms is not None:
        info(f"  Gradient reject  : > {gradient_thresh_uv_per_ms:.1f} uV/ms")
    if variance_zscore_thresh is not None:
        info(f"  Variance z       : > {variance_zscore_thresh:.1f}"
             f"{'  (computed WITHIN each stage)' if zscore_within_stage else '  (whole night)'}")
    if muscle_zscore_thresh is not None:
        info(f"  Muscle z         : > {muscle_zscore_thresh:.1f} on power above "
             f"{muscle_hf_hz:.0f} Hz"
             f"{'  (computed WITHIN each stage)' if zscore_within_stage else '  (whole night)'}")

    data = epochs.get_data()                              # (n_ep, n_ch, n_times), Volts
    reasons: List[List[str]] = [[] for _ in range(n_before)]

    # -- Pass 1: fixed thresholds -------------------------------------------------
    ptp = (data.max(axis=2) - data.min(axis=2)).max(axis=1)          # per epoch, uV below
    ptp_uv = ptp * 1e6
    amp_hit = ptp_uv > float(amplitude_thresh_uv)
    flat_hit = ptp_uv < float(flat_thresh_uv)
    grad_hit = np.zeros(n_before, dtype=bool)
    if gradient_thresh_uv_per_ms is not None:
        dt_ms = 1000.0 / sfreq
        grad = (np.abs(np.diff(data, axis=2)) * 1e6 / dt_ms).max(axis=2).max(axis=1)
        grad_hit = grad > float(gradient_thresh_uv_per_ms)

    for i in range(n_before):
        if amp_hit[i]:
            reasons[i].append("AMPLITUDE")
        if flat_hit[i]:
            reasons[i].append("FLAT")
        if grad_hit[i]:
            reasons[i].append("GRADIENT")

    pass1_bad = amp_hit | flat_hit | grad_hit
    survivors = np.where(~pass1_bad)[0]
    info(f"\n  Pass 1 (amplitude/flat/gradient): {len(survivors)}/{n_before} epochs survive")

    # -- Pass 2: adaptive z-scores, on the pass-1 survivors ----------------------
    # Running pass 2 only on survivors matters: one enormous artifact would otherwise
    # inflate the SD so far that every moderate outlier looks normal.
    var_hit = np.zeros(n_before, dtype=bool)
    mus_hit = np.zeros(n_before, dtype=bool)
    do_var = variance_zscore_thresh is not None
    do_mus = muscle_zscore_thresh is not None and muscle_hf_hz < sfreq / 2.0
    if muscle_zscore_thresh is not None and not do_mus:
        warn(f"Muscle z-score skipped: {muscle_hf_hz:.0f} Hz is above Nyquist "
             f"({sfreq / 2.0:.0f} Hz).")

    if (do_var or do_mus) and len(survivors) >= MIN_EPOCHS_FOR_Z:
        groups = [stages[i] for i in survivors] if zscore_within_stage else None
        if do_var:
            logvar = np.log(data[survivors].var(axis=2).max(axis=1) + 1e-30)
            z = _grouped_zscores(logvar, groups)
            hits = z > float(variance_zscore_thresh)
            var_hit[survivors[hits]] = True
        if do_mus:
            hf = epochs.copy().filter(l_freq=muscle_hf_hz, h_freq=None,
                                      verbose=False).get_data()
            hf_logvar = np.log(hf[survivors].var(axis=2).max(axis=1) + 1e-30)
            z = _grouped_zscores(hf_logvar, groups)
            hits = z > float(muscle_zscore_thresh)
            mus_hit[survivors[hits]] = True
        for i in np.where(var_hit)[0]:
            reasons[i].append("VARIANCE")
        for i in np.where(mus_hit)[0]:
            reasons[i].append("MUSCLE")
        info(f"  Pass 2 variance outliers: {int(var_hit.sum())}")
        info(f"  Pass 2 muscle outliers  : {int(mus_hit.sum())}")
    elif do_var or do_mus:
        warn(f"Adaptive z-score QC skipped - only {len(survivors)} epochs survived pass 1 "
             f"(need >= {MIN_EPOCHS_FOR_Z}).")

    drop_idx = [i for i in range(n_before) if reasons[i]]
    kept_mask = np.ones(n_before, dtype=bool)
    kept_mask[drop_idx] = False

    qc_df = pd.DataFrame([
        dict(epoch_index=i, onset_sec=round(float(onsets_sec[i]), 2),
             onset_min=round(float(onsets_sec[i]) / 60.0, 3), stage=stages[i],
             peak_to_peak_uv=round(float(ptp_uv[i]), 2), kept=bool(kept_mask[i]),
             rejection_reason="+".join(reasons[i]))
        for i in range(n_before)])

    clean = epochs.copy()
    if drop_idx:
        clean.drop(drop_idx, reason=["+".join(reasons[i]) for i in drop_idx], verbose=False)

    n_after = len(clean)
    pct_kept = 100.0 * n_after / n_before if n_before else 0.0
    info(f"\n  Epochs before rejection : {n_before}")
    info(f"  Epochs kept             : {n_after} ({pct_kept:.1f}%)")

    qc_stats: Dict[str, Any] = dict(
        epochs_before_qc=int(n_before),
        epochs_dropped_amplitude=int(amp_hit.sum()),
        epochs_dropped_flat=int(flat_hit.sum()),
        epochs_dropped_gradient=int(grad_hit.sum()),
        epochs_dropped_variance=int(var_hit.sum()),
        epochs_dropped_muscle=int(mus_hit.sum()),
        epochs_final_clean=int(n_after),
        pct_epochs_kept=round(pct_kept, 2),
        pct_epochs_rejected=round(100.0 - pct_kept, 2),
        zscore_within_stage=bool(zscore_within_stage),
    )

    # Per-stage yield: the sleep analogue of the Xon pipeline's per-channel
    # attribution. It answers "is one stage being disproportionately thrown away?" -
    # which, if it is W or N1, is usually correct (those stages are the noisy ones),
    # and if it is N3 usually means the amplitude threshold is too tight for slow waves.
    per_stage: Dict[str, Dict[str, Any]] = {}
    for stg in sorted(set(stages)):
        m = np.array([s == stg for s in stages])
        n_stage = int(m.sum())
        n_kept_stage = int((m & kept_mask).sum())
        per_stage[stg] = dict(
            epochs=n_stage, kept=n_kept_stage,
            pct_kept=round(100.0 * n_kept_stage / n_stage, 1) if n_stage else 0.0,
            amplitude=int((m & amp_hit).sum()), flat=int((m & flat_hit).sum()),
            gradient=int((m & grad_hit).sum()), variance=int((m & var_hit).sum()),
            muscle=int((m & mus_hit).sum()))
    qc_stats["per_stage"] = per_stage

    if per_stage and len(per_stage) > 1:
        info("\n  Yield by stage (kept / total):")
        for stg, d in per_stage.items():
            info(f"    {stg:<10} {d['kept']:>5} / {d['epochs']:<5} ({d['pct_kept']:>5.1f}%)")

    if n_after == 0:
        raise RuntimeError(
            "Every epoch was rejected. In order of likelihood:\n"
            "  1. Units - check the amplitude printed at load time; set edf.unit_rescale.\n"
            "  2. The wrong channel was analysed (a non-EEG PSG signal) - set edf.channel.\n"
            "  3. artifacts.amplitude_threshold_uv is too tight for this montage "
            "(sleep slow waves are large; try 300).\n"
            "  4. Set artifacts.variance_zscore_threshold / muscle_zscore_threshold to null "
            "to isolate which test is responsible.")
    if pct_kept < 50.0:
        warn(f"Over half of this recording was rejected ({100.0 - pct_kept:.0f}%). "
             "Check the per-stage yield above and the QC report before using it.")
    return clean, qc_df, qc_stats
