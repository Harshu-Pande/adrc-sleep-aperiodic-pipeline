"""Load a Knight ADRC overnight .edf recording into an MNE Raw object.

The loader is deliberately forgiving: it picks the analysis EEG channel (trivially,
when the file has only one), re-types the non-brain PSG signals that EDF headers
routinely leave untyped, and reports the recording's start clock time - which the
hypnogram loader needs in order to line the sleep scoring up with the EEG.

MNE converts EDF signals to Volts using the header's physical dimension, so unlike
the .xdf path there is normally no unit guessing to do here.
"""
from __future__ import annotations

import os
import re
from datetime import timezone
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

import mne
import numpy as np

from .logging_utils import step, info, warn


def safe_name(text: str) -> str:
    """Make a file-safe subject/night label from a path or string."""
    text = Path(str(text)).stem
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("_") or "recording"


def measurement_start_seconds(raw: mne.io.BaseRaw) -> Optional[float]:
    """Recording start time expressed as seconds since midnight, or None.

    This is the anchor the hypnogram is aligned to: the scoring file gives clock
    times, the EEG gives elapsed seconds, and this value converts between them.
    MNE stores ``meas_date`` in UTC; PSG scoring is written in the local clock the
    EDF header was written in, and because MNE reads EDF start times as naive local
    times tagged UTC, using the UTC fields here is the correct (and lossless) choice.
    """
    md = raw.info.get("meas_date", None)
    if md is None:
        return None
    try:
        if md.tzinfo is not None:
            md = md.astimezone(timezone.utc)
        return md.hour * 3600 + md.minute * 60 + md.second + md.microsecond / 1e6
    except Exception:
        return None


def measurement_date(raw: mne.io.BaseRaw) -> str:
    """The recording's calendar date as ``YYYY-MM-DD``, or "" if the header has none.

    This is what lets a sleep night be date-matched to the nearest ADRC imaging visit
    without anyone maintaining a separate list of study dates: the recording already
    knows when it happened.
    """
    md = raw.info.get("meas_date", None)
    if md is None:
        return ""
    try:
        if md.tzinfo is not None:
            md = md.astimezone(timezone.utc)
        return md.date().isoformat()
    except Exception:
        return ""


def format_clock(seconds_since_midnight: Optional[float]) -> str:
    if seconds_since_midnight is None:
        return "unknown"
    s = float(seconds_since_midnight) % (24 * 3600)
    return f"{int(s // 3600):02d}:{int(s % 3600 // 60):02d}:{int(s % 60):02d}"


def retype_non_eeg_channels(raw: mne.io.BaseRaw, keywords: Sequence[str]) -> mne.io.BaseRaw:
    """Re-type the non-brain PSG signals so they can never drive EEG decisions.

    A polysomnograph records chin EMG, leg EMG, ECG, EOG, airflow, thermistors,
    snore mics, body position, SpO2 and more. EDF headers usually do not encode a
    channel type, so MNE calls every one of them "eeg". Those signals live on wildly
    different scales, so leaving them typed as EEG makes the amplitude / flat /
    z-score tests fail *every* epoch - the single most common way this kind of
    pipeline silently rejects 100% of a night.
    """
    type_map: Dict[str, str] = {}
    kw = [str(k).upper() for k in (keywords or [])]
    for ch in raw.ch_names:
        cu = ch.upper()
        if "ECG" in cu or "EKG" in cu:
            type_map[ch] = "ecg"
        elif "EOG" in cu or "VEOG" in cu or "HEOG" in cu or re.search(r"\b[LR]OC\b", cu):
            type_map[ch] = "eog"
        elif "EMG" in cu or "CHIN" in cu or "LEG" in cu or "TIB" in cu:
            type_map[ch] = "emg"
        elif any(k in cu for k in kw):
            type_map[ch] = "misc"
    if type_map:
        raw.set_channel_types(type_map, verbose=False)
        info(f"  Non-EEG channels re-typed and excluded: {sorted(type_map)}")
    return raw


def resolve_channel(inst, channel: Optional[str] = None,
                    preference: Optional[Sequence[str]] = None) -> str:
    """Decide which channel to analyse, for anything with ``.ch_names``.

    ``channel=None`` -> auto-select:
        * exactly one channel in the file  -> use it (the ADRC single-channel case);
        * several                          -> first name matching ``preference``,
                                              else the first EEG-typed channel.
    ``channel="C3"`` -> case-insensitive exact match; raises with the available
    names if it isn't there, so a typo is obvious instead of mysterious.
    """
    names = list(inst.ch_names)
    if not names:
        raise ValueError("The recording has no channels.")

    if channel is not None and str(channel).strip() != "":
        upper = [n.upper() for n in names]
        target = str(channel).strip().upper()
        if target not in upper:
            raise ValueError(
                f"Channel {channel!r} not found.\nAvailable channels: {names}\n"
                "Set edf.channel to one of the names above, or to null to auto-pick "
                "(which is what you want for single-channel ADRC files).")
        return names[upper.index(target)]

    if len(names) == 1:
        return names[0]

    try:
        types = list(inst.get_channel_types())
    except Exception:
        types = ["eeg"] * len(names)
    eeg_names = [n for n, t in zip(names, types) if t == "eeg"]
    pool = eeg_names or names

    for want in (preference or []):
        w = str(want).strip().upper()
        for n in pool:
            if n.upper() == w:
                info(f"  Auto-selected analysis channel {n!r} (matched preference list).")
                return n
    # looser containment match, e.g. preference "C3" vs channel "EEG C3-A2"
    for want in (preference or []):
        w = str(want).strip().upper()
        for n in pool:
            if w in n.upper():
                info(f"  Auto-selected analysis channel {n!r} (contains {want!r}).")
                return n

    chosen = pool[0]
    warn(f"No preferred channel found among {names}; using {chosen!r}. "
         "Set edf.channel explicitly if that is the wrong one.")
    return chosen


def describe_edf(path: str) -> Dict[str, Any]:
    """Read only the header-level facts about a recording (fast, no preload).

    Used by the ``inspect`` command so a user can see channel names, duration,
    start time and any embedded stage labels before committing to a full run.
    """
    raw = mne.io.read_raw_edf(path, preload=False, verbose=False)
    labels: Dict[str, int] = {}
    for d in raw.annotations.description:
        labels[str(d)] = labels.get(str(d), 0) + 1
    return dict(
        path=str(path),
        sfreq=float(raw.info["sfreq"]),
        n_channels=len(raw.ch_names),
        channels=list(raw.ch_names),
        duration_sec=float(raw.times[-1]) if len(raw.times) else 0.0,
        start_clock=format_clock(measurement_start_seconds(raw)),
        annotation_labels=labels,
    )


def load_edf_as_raw(path: str, channel: Optional[str] = None,
                    channel_preference: Optional[Sequence[str]] = None,
                    non_eeg_keywords: Optional[Sequence[str]] = None,
                    unit_rescale: Optional[float] = None
                    ) -> Tuple[mne.io.BaseRaw, str]:
    """Load an overnight EDF and return ``(raw, analysis_channel_name)``."""
    step("STEP 1: Load overnight .edf recording")
    info(f"  File: {path}")
    if not os.path.exists(path):
        raise FileNotFoundError(f"Could not find EDF file: {path}")

    raw = mne.io.read_raw_edf(path, preload=True, verbose=False)

    sfreq = float(raw.info["sfreq"])
    duration_sec = float(raw.times[-1]) if len(raw.times) else 0.0
    start_sec = measurement_start_seconds(raw)

    info(f"  Sampling rate : {sfreq:.1f} Hz")
    info(f"  Duration      : {duration_sec / 3600.0:.2f} h ({duration_sec / 60.0:.1f} min)")
    info(f"  Recording start (clock): {format_clock(start_sec)}")
    info(f"  Channels ({len(raw.ch_names)}): {raw.ch_names}")
    if start_sec is None:
        warn("This EDF has no start time in its header. Hypnogram rows that carry clock "
             "times cannot be anchored to the EEG, so the loader will fall back to "
             "assuming the scoring starts at t=0 and its rows are contiguous. Check the "
             "alignment report before trusting stage assignments.")

    raw = retype_non_eeg_channels(raw, non_eeg_keywords or [])
    analysis_channel = resolve_channel(raw, channel, channel_preference)
    info(f"  Analysis channel: {analysis_channel!r}")

    if unit_rescale is not None:
        raw.apply_function(lambda x: x * float(unit_rescale), picks="all", verbose=False)
        info(f"  Applied edf.unit_rescale = {unit_rescale} to every channel.")

    # A quick amplitude sanity read, printed so a units problem is visible in the log
    # BEFORE artifact rejection throws the whole night away.
    try:
        data = raw.get_data(picks=[analysis_channel])[0]
        p2p_uv = float(np.percentile(np.abs(data), 99.9) * 2e6)
        info(f"  Typical peak-to-peak on {analysis_channel}: ~{p2p_uv:.0f} uV "
             "(a plausible sleep EEG is roughly 20-300 uV)")
        if p2p_uv > 5000 or (p2p_uv < 2 and p2p_uv > 0):
            warn(f"That amplitude looks wrong by orders of magnitude. If every epoch gets "
                 f"rejected, set edf.unit_rescale (e.g. 1e-3 or 1e3) and re-run.")
    except Exception:
        pass

    if len(raw.annotations):
        labels = sorted({str(d) for d in raw.annotations.description})
        info(f"  Embedded EDF annotations: {len(raw.annotations)} "
             f"across {len(labels)} label(s): {labels[:12]}"
             f"{' ...' if len(labels) > 12 else ''}")
    else:
        info("  No annotations embedded in the EDF (stages will come from a scoring file).")

    return raw, analysis_channel
