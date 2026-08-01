"""Preprocessing for a single-channel overnight recording.

Deliberately short, because with ONE channel most of the Xon pipeline's machinery
has nothing to work with:

  * **no ICA** - ICA needs more channels than sources; with one channel there is
    literally nothing to unmix.
  * **no bad-channel detection or interpolation** - there are no neighbours to
    rebuild a channel from, and no "other channels" to compare variance against.
  * **no re-referencing or montage** - the reference is whatever the PSG montage
    recorded (typically a contralateral mastoid) and cannot be changed after the
    fact from one derivation.

What is left - and what therefore does all the work - is filtering, resampling,
and time-domain artifact handling (see ``artifacts.py``).
"""
from __future__ import annotations

from typing import Optional

import mne
import numpy as np

from .logging_utils import step, info, warn


def crop_recording(raw: mne.io.BaseRaw, start_sec: Optional[float],
                   stop_sec: Optional[float]) -> mne.io.BaseRaw:
    """Trim the ends of the night. Annotations are cropped with the data by MNE."""
    if start_sec is None and stop_sec is None:
        return raw
    step("STEP 1c: Crop recording")
    info(f"  Crop start: {start_sec}")
    info(f"  Crop stop : {stop_sec}")
    tmax = None if stop_sec is None else min(float(stop_sec), float(raw.times[-1]))
    return raw.copy().crop(tmin=start_sec, tmax=tmax, include_tmax=False)


def apply_filter(raw: mne.io.BaseRaw, high_pass_hz: Optional[float],
                 notch_freq_hz: Optional[float],
                 low_pass_hz: Optional[float] = None) -> mne.io.BaseRaw:
    """Zero-phase high-pass (+ optional low-pass) and a mains notch with harmonics.

    Filtering happens on the CONTINUOUS recording, before epoching, so the filter
    never sees the artificial discontinuity at an epoch boundary (which would ring
    into the epoch and distort exactly the high-frequency end of the spectrum the
    exponent is measured from).
    """
    step("STEP 2: Filter")
    raw = raw.copy()
    if high_pass_hz is None and notch_freq_hz is None and low_pass_hz is None:
        info("  No filtering requested.")
        return raw

    if high_pass_hz is not None or low_pass_hz is not None:
        info(f"  Band-pass: {high_pass_hz if high_pass_hz is not None else 'DC'} - "
             f"{low_pass_hz if low_pass_hz is not None else 'Nyquist'} Hz")
        raw.filter(l_freq=high_pass_hz, h_freq=low_pass_hz, verbose=False)

    if notch_freq_hz is not None:
        nyquist = raw.info["sfreq"] / 2.0
        notch_freqs = np.arange(float(notch_freq_hz), nyquist, float(notch_freq_hz))
        if len(notch_freqs) > 0:
            info(f"  Notch frequencies: {list(np.round(notch_freqs, 2))} Hz")
            raw.notch_filter(freqs=notch_freqs, verbose=False)
        else:
            warn("Notch skipped: the sampling rate is too low for this line frequency.")
    return raw


def resample(raw: mne.io.BaseRaw, target_hz: Optional[float],
             fit_high_hz: float = 40.0) -> mne.io.BaseRaw:
    """Downsample after filtering, to keep an 8-hour night manageable.

    Nothing above the top of the FOOOF fit band is used, so an overnight file
    recorded at 256 or 512 Hz can be resampled to 128 Hz with no effect on the
    exponent and roughly a 2-4x saving in memory and runtime. The notch has already
    been applied at the original rate, so the mains peak cannot alias down.
    """
    if target_hz is None:
        return raw
    target_hz = float(target_hz)
    current = float(raw.info["sfreq"])
    if target_hz >= current:
        info(f"  Resample skipped: recording is already {current:.0f} Hz "
             f"(target {target_hz:.0f} Hz).")
        return raw
    if target_hz <= 2.0 * fit_high_hz:
        warn(f"Refusing to resample to {target_hz:.0f} Hz - that is at or below twice the "
             f"top of the fit band ({fit_high_hz:.0f} Hz). Keeping {current:.0f} Hz.")
        return raw
    step(f"STEP 2b: Resample {current:.0f} -> {target_hz:.0f} Hz")
    info("  (Everything above the fit band is unused, so this is lossless for the exponent.)")
    return raw.copy().resample(target_hz, npad="auto", verbose=False)


def pick_analysis_channel(raw: mne.io.BaseRaw, channel: str) -> mne.io.BaseRaw:
    """Reduce the recording to the single analysis channel.

    Done BEFORE any artifact test runs. A PSG file carries airflow, SpO2, position
    and other signals on completely different scales; if any of them is still typed
    as EEG, every amplitude and z-score test would fail on it and reject 100% of the
    night. Picking first makes the cleaning depend only on the signal we analyse.
    """
    if raw.ch_names == [channel]:
        return raw
    raw = raw.copy().pick([channel])
    info(f"  Reduced to the analysis channel only: {channel}")
    return raw
