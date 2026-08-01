"""Spectrum and aperiodic fitting: Welch PSD -> FOOOF/specparam -> exponent.

Also the DOSE analysis: how the exponent estimate behaves as clean sleep
accumulates - the direct test of "how much of a night do we actually need?", which
is the question that decides whether this measure could ever move to a home or
single-night protocol.

Two things here differ from the awake-EEG version:

1. **A second fit band is computed for free.** Every PSD is fitted over the primary
   band and, if configured, a secondary one, so a reader can see immediately whether
   a conclusion depends on the band. That matters in sleep, where slow-wave and
   spindle power sit inside a 1-40 Hz window and a 15-50 Hz window avoids them.

2. **Dose blocks are measured in accumulated STAGE time, not wall-clock time.** N2
   is scattered across the night, so "15 minutes of N2" means the first (or evenly
   spread) 30 clean 30-second N2 epochs wherever they fall - never "whatever N2
   happened to land in the first 15 minutes of the recording".
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Sequence, Tuple

import mne
import numpy as np
import pandas as pd

from .logging_utils import step, info, warn

try:
    from fooof import FOOOF
except ImportError:                       # pragma: no cover
    try:
        from specparam import SpectralModel as FOOOF
    except ImportError as exc:
        raise ImportError("Needs FOOOF or specparam: pip install fooof") from exc


# ---------------------------------------------------------------------------
# PSD
# ---------------------------------------------------------------------------
def _welch_params(sfreq: float, epoch_length_sec: float, welch_window_sec: float
                  ) -> Tuple[int, int, float]:
    n_samples = int(round(epoch_length_sec * sfreq))
    n_fft = min(int(round(welch_window_sec * sfreq)), n_samples)
    n_overlap = n_fft // 2 if n_fft < n_samples else 0
    fmax = min(100.0, sfreq / 2.0 - 1.0)
    return n_fft, n_overlap, fmax


def per_epoch_psd(epochs: mne.Epochs, epoch_length_sec: float,
                  welch_window_sec: float = 4.0) -> Tuple[np.ndarray, np.ndarray]:
    """Welch PSD of EVERY epoch: returns ``(freqs, psd[n_epochs x n_freqs])``.

    Computed once and then averaged over subsets, which is what makes the dose curve
    cheap: an 8-hour night can produce hundreds of cumulative estimates without
    re-running Welch for each one.
    """
    sfreq = float(epochs.info["sfreq"])
    n_fft, n_overlap, fmax = _welch_params(sfreq, epoch_length_sec, welch_window_sec)
    if fmax <= 1.0:
        raise ValueError("Sampling rate is too low to compute a PSD above 1 Hz.")
    spec = epochs.compute_psd(method="welch", fmin=1.0, fmax=fmax, n_fft=n_fft,
                              n_overlap=n_overlap, verbose=False)
    freqs = np.asarray(spec.freqs, dtype=float)
    data = np.asarray(spec.get_data(), dtype=float)          # epochs x channels x freqs
    if data.ndim == 3:
        data = data.mean(axis=1)                             # single channel -> squeeze
    good = np.isfinite(freqs) & (freqs > 0)
    return freqs[good], data[:, good]


def compute_psd(epochs: mne.Epochs, epoch_length_sec: float,
                welch_window_sec: float = 4.0, verbose: bool = True
                ) -> Tuple[np.ndarray, np.ndarray]:
    """Average Welch PSD across clean epochs. Returns ``(freqs, psd)``."""
    if verbose:
        step("STEP 5: Compute average PSD (Welch)")
    sfreq = float(epochs.info["sfreq"])
    n_fft, _, fmax = _welch_params(sfreq, epoch_length_sec, welch_window_sec)
    freqs, per_epoch = per_epoch_psd(epochs, epoch_length_sec, welch_window_sec)
    psd = per_epoch.mean(axis=0)
    if verbose:
        info(f"  Clean epochs averaged : {len(epochs)}")
        info(f"  Welch window          : {n_fft / sfreq:.2f} s")
        info(f"  Frequency resolution  : {sfreq / n_fft:.3f} Hz")
        info(f"  PSD range             : {freqs[0]:.2f}-{freqs[-1]:.2f} Hz")
    return freqs, psd


# ---------------------------------------------------------------------------
# FOOOF
# ---------------------------------------------------------------------------
def fit_fooof(freqs: np.ndarray, psd: np.ndarray, freq_range: Sequence[float],
              fooof_settings: Dict[str, Any], verbose: bool = True, label: str = ""
              ) -> Tuple[Any, Dict[str, Any]]:
    """Fit one PSD over one band and return ``(model, metrics dict)``."""
    mask = np.isfinite(psd) & (psd > 0)
    if mask.sum() < 5:
        raise ValueError("Too few valid PSD points to fit.")
    f, p = np.asarray(freqs)[mask], np.asarray(psd)[mask]

    frange = [float(freq_range[0]), float(freq_range[1])]
    if frange[1] > float(np.max(f)):
        old = frange[1]
        frange[1] = float(np.max(f))
        if verbose:
            warn(f"Upper fit bound capped from {old:.1f} to {frange[1]:.1f} Hz "
                 "(the PSD does not reach that high at this sampling rate).")
    if frange[0] < float(np.min(f)):
        frange[0] = float(np.min(f))
    if frange[1] <= frange[0]:
        raise ValueError(f"Invalid fit range after adjustment: {frange}")

    fm = FOOOF(**fooof_settings, verbose=False)
    fm.fit(f, p, frange)
    exponent = fm.get_params("aperiodic_params", "exponent")
    offset = fm.get_params("aperiodic_params", "offset")
    r_squared = fm.get_params("r_squared")
    error = fm.get_params("error")
    n_peaks = len(fm.peak_params_) if fm.peak_params_ is not None else 0
    knee = None
    if str(fooof_settings.get("aperiodic_mode", "fixed")) == "knee":
        try:
            knee = float(fm.get_params("aperiodic_params", "knee"))
        except Exception:
            knee = None

    if verbose:
        tag = f" [{label}]" if label else ""
        info(f"  Fit band{tag:<14}: {frange[0]:.1f}-{frange[1]:.1f} Hz")
        info(f"  Aperiodic exponent   : {exponent:.4f}")
        info(f"  Aperiodic offset     : {offset:.4f}")
        info(f"  R-squared            : {r_squared:.4f}")
        info(f"  Fit error            : {error:.4f}")
        info(f"  Peaks detected       : {n_peaks}")

    metrics = dict(
        aperiodic_exponent=round(float(exponent), 6),
        # The SAME quantity in the convention the MEG/EEG excitability literature uses.
        # FOOOF reports a non-negative EXPONENT chi (power ~ 1/f^chi): higher = steeper.
        # Papers such as Ranasinghe et al. 2025 report the regression SLOPE on log-log
        # axes, which is negative (-chi): "a flatter slope, indexed by a higher numerical
        # value". Same number, opposite direction of reading - so both are written out
        # and nobody has to negate anything in their head.
        aperiodic_slope=round(-float(exponent), 6),
        aperiodic_offset=round(float(offset), 6),
        r_squared=round(float(r_squared), 6),
        fit_error=round(float(error), 6),
        n_peaks_detected=int(n_peaks),
        fooof_freq_low_hz=frange[0],
        fooof_freq_high_hz=frange[1],
    )
    if knee is not None:
        metrics["aperiodic_knee"] = round(knee, 6)
    return fm, metrics


def fit_both_bands(freqs: np.ndarray, psd: np.ndarray, primary: Sequence[float],
                   secondary: Optional[Sequence[float]], fooof_settings: Dict[str, Any],
                   verbose: bool = True) -> Tuple[Any, Dict[str, Any]]:
    """Fit the primary band, then (if configured) the secondary sensitivity band.

    Secondary-band results are prefixed ``alt_`` so they sit beside the primary ones
    in every CSV without ever being confused for them.
    """
    fm, metrics = fit_fooof(freqs, psd, primary, fooof_settings, verbose=verbose,
                            label="primary")
    if secondary:
        try:
            _, alt = fit_fooof(freqs, psd, secondary, fooof_settings, verbose=False,
                               label="secondary")
            metrics.update({f"alt_{k}": v for k, v in alt.items()})
            if verbose:
                info(f"  Sensitivity band     : {alt['fooof_freq_low_hz']:.0f}-"
                     f"{alt['fooof_freq_high_hz']:.0f} Hz -> exponent "
                     f"{alt['aperiodic_exponent']:.4f} (r^2 {alt['r_squared']:.3f})")
        except Exception as exc:
            metrics["alt_error"] = str(exc)
    return fm, metrics


def extract_peak_table(fm: Any, subject_id: str, stage: str, segment: str) -> pd.DataFrame:
    """Tidy table of the oscillatory peaks FOOOF fitted.

    Worth keeping for sleep specifically: it is how you confirm that spindle (~12-15
    Hz) and slow-wave activity were modelled as PEAKS rather than absorbed into the
    aperiodic slope, which is the main way a sleep exponent can go quietly wrong.
    """
    cols = ["subject_id", "stage", "segment", "peak_index",
            "center_frequency_hz", "peak_power", "bandwidth_hz"]
    if fm is None or fm.peak_params_ is None or len(fm.peak_params_) == 0:
        return pd.DataFrame(columns=cols)
    rows = []
    for i, (cf, pw, bw) in enumerate(fm.peak_params_, start=1):
        rows.append(dict(subject_id=subject_id, stage=stage, segment=segment, peak_index=i,
                         center_frequency_hz=round(float(cf), 6),
                         peak_power=round(float(pw), 6),
                         bandwidth_hz=round(float(bw), 6)))
    return pd.DataFrame(rows, columns=cols)


# ---------------------------------------------------------------------------
# selecting blocks of clean stage time
# ---------------------------------------------------------------------------
def select_block(n_total: int, n_keep: int, sampling: str = "first",
                 block_index: int = 0) -> np.ndarray:
    """Indices of the clean epochs that make up one block.

    * ``first``      - the earliest ``n_keep`` epochs: what a short early-night
      recording would actually give you, and therefore confounded with time of night.
    * ``spread``     - ``n_keep`` epochs evenly spaced across the whole night, so every
      sleep cycle contributes. Comparing ``spread`` against ``first`` separates
      *how much* sleep you used from *when in the night* it came from.
    * ``sequential`` - the ``block_index``-th consecutive tile, used by the night sweep.
    """
    n_keep = int(max(1, min(n_keep, n_total)))
    if sampling == "sequential":
        start = int(block_index) * n_keep
        return np.arange(start, min(start + n_keep, n_total), dtype=int)
    if sampling == "spread":
        return np.unique(np.linspace(0, n_total - 1, n_keep).round().astype(int))
    return np.arange(0, n_keep, dtype=int)


def _fit_mean_psd(freqs: np.ndarray, psd_mean: np.ndarray, freq_range: Sequence[float],
                  fooof_settings: Dict[str, Any]) -> Tuple[float, float]:
    try:
        _, m = fit_fooof(freqs, psd_mean, freq_range, fooof_settings, verbose=False)
        return float(m["aperiodic_exponent"]), float(m["r_squared"])
    except Exception:
        return float("nan"), float("nan")


def compute_dose_curve(epochs: mne.Epochs, epoch_length_sec: float,
                       freq_range: Sequence[float], fooof_settings: Dict[str, Any],
                       welch_window_sec: float = 4.0, step_min: float = 2.0,
                       max_points: int = 25) -> pd.DataFrame:
    """How the exponent behaves as clean sleep accumulates.

    For each cumulative amount of clean data (the first k epochs) the exponent is
    fitted three ways: all / odd / even epochs within those k. The odd-even split
    powers split-half reliability at every duration; the all-epochs series powers the
    cohort's test-retest and convergence analyses.

    FAST: the per-epoch Welch PSD is computed ONCE and each cumulative estimate is a
    mean over the first k spectra plus one FOOOF fit - not a fresh Welch per point,
    which is what would make this unusable on an 8-hour night.
    """
    n_total = len(epochs)
    if n_total < 6:
        return pd.DataFrame()
    try:
        freqs, per_epoch = per_epoch_psd(epochs, epoch_length_sec, welch_window_sec)
    except Exception:
        return pd.DataFrame()

    step_epochs = max(1, int(round(step_min * 60.0 / epoch_length_sec)))
    ks = list(range(2 * step_epochs, n_total + 1, step_epochs))
    if not ks or ks[-1] != n_total:
        ks.append(n_total)
    if len(ks) > max_points:
        idx = np.linspace(0, len(ks) - 1, max_points).round().astype(int)
        ks = sorted(set(ks[i] for i in idx))

    rows = []
    for k in ks:
        odd_i, even_i = list(range(0, k, 2)), list(range(1, k, 2))
        exp_all, r2_all = _fit_mean_psd(freqs, per_epoch[:k].mean(axis=0), freq_range, fooof_settings)
        exp_odd, _ = _fit_mean_psd(freqs, per_epoch[odd_i].mean(axis=0), freq_range, fooof_settings)
        exp_even, _ = _fit_mean_psd(freqs, per_epoch[even_i].mean(axis=0), freq_range, fooof_settings)
        rows.append(dict(clean_minutes=round(k * epoch_length_sec / 60.0, 3), clean_epochs=k,
                         exponent_all=round(exp_all, 6), exponent_odd=round(exp_odd, 6),
                         exponent_even=round(exp_even, 6), r2_all=round(r2_all, 6)))
    return pd.DataFrame(rows)


def duration_stabilization(dur_df: pd.DataFrame, tolerance: float = 0.02) -> Optional[float]:
    """'How much sleep does THIS person need for a repeatable estimate?'

    The first cumulative duration at which two INDEPENDENT halves (odd vs even
    epochs) agree within ``tolerance`` and stay within it for every longer duration.
    Because the halves are independent, this is a genuine precision signal rather
    than a circular comparison against the recording's own endpoint.
    """
    if dur_df is None or dur_df.empty or "exponent_odd" not in dur_df.columns:
        return None
    df = dur_df.dropna(subset=["exponent_odd", "exponent_even"]).sort_values("clean_minutes")
    if len(df) < 2:
        return None
    gap = (df["exponent_odd"] - df["exponent_even"]).abs().values
    minutes = df["clean_minutes"].values
    within = gap <= float(tolerance)
    for i in range(len(within)):
        if within[i:].all():
            return round(float(minutes[i]), 3)
    return None


def duration_convergence_to_full(dur_df: pd.DataFrame, tolerance: float = 0.02
                                 ) -> Optional[float]:
    """'How much sleep before the estimate reaches its full-night value?'

    The first duration at which the running all-epochs exponent comes within
    ``tolerance`` of the full-length value and stays there. This captures the BIAS a
    short recording can carry - a precise but systematically low estimate - which the
    odd/even precision metric cannot see. It is descriptive (the target is the
    recording's own endpoint), so it complements rather than replaces the cohort
    reliability analyses.
    """
    if dur_df is None or dur_df.empty or "exponent_all" not in dur_df.columns:
        return None
    df = dur_df.dropna(subset=["exponent_all"]).sort_values("clean_minutes")
    if len(df) < 2:
        return None
    vals = df["exponent_all"].values
    minutes = df["clean_minutes"].values
    within = np.abs(vals - float(vals[-1])) <= float(tolerance)
    for i in range(len(within)):
        if within[i:].all():
            return round(float(minutes[i]), 3)
    return None
