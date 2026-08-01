"""Cut the night into analysis windows, one per scored sleep epoch.

Keeping ``epoch.length_sec`` equal to ``hypnogram.epoch_sec`` (both 30 s by default)
means every analysis window carries exactly ONE stage label - no window straddles a
stage transition, so a "N2 exponent" really is fitted on N2 and nothing else.

Epochs that overlap a ``BAD_auto_*`` span from the raw-level scan are dropped here
automatically by MNE (``reject_by_annotation``), before any epoch-level test runs.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

import mne
import numpy as np

from .logging_utils import step, info, warn

UNSTAGED = "ALL"


def _stage_events(raw: mne.io.BaseRaw, wanted: Optional[Sequence[str]]
                  ) -> Tuple[np.ndarray, Dict[str, int]]:
    """Build an MNE events array from the stage annotations."""
    sfreq = float(raw.info["sfreq"])
    wanted_set = {str(s).upper() for s in wanted} if wanted else None
    labels = sorted({str(d).upper() for d in raw.annotations.description
                     if not str(d).upper().startswith("BAD")
                     and (wanted_set is None or str(d).upper() in wanted_set)})
    event_id = {lab: i + 1 for i, lab in enumerate(labels)}
    rows = []
    for ann in raw.annotations:
        desc = str(ann["description"]).upper()
        if desc not in event_id:
            continue
        rows.append([int(round(ann["onset"] * sfreq)) + raw.first_samp, 0, event_id[desc]])
    events = np.array(rows, dtype=int) if rows else np.zeros((0, 3), dtype=int)
    if len(events):
        events = events[np.argsort(events[:, 0])]
    return events, event_id


def make_stage_epochs(raw: mne.io.BaseRaw, epoch_length_sec: float,
                      overlap_sec: float = 0.0,
                      stages: Optional[Sequence[str]] = None
                      ) -> Tuple[mne.Epochs, List[str]]:
    """Epoch the night, returning ``(epochs, stage_label_per_epoch)``.

    If the recording has stage annotations, one epoch is created at the onset of
    each scored epoch of a wanted stage. Otherwise the whole recording is chopped
    into back-to-back fixed-length windows all labelled ``"ALL"`` - useful as a
    pipeline smoke-test, but it mixes wake and every sleep stage together and is
    not a scientific analysis.
    """
    step("STEP 3: Epoching")
    sfreq = float(raw.info["sfreq"])
    events, event_id = _stage_events(raw, stages)

    if len(events) == 0:
        warn("No sleep-stage annotations to epoch on - falling back to fixed-length "
             "windows over the WHOLE recording. This mixes wake and every sleep stage "
             "together; treat any result as a pipeline test, not a finding.")
        overlap = float(overlap_sec) if overlap_sec else 0.0
        if overlap >= float(epoch_length_sec):
            overlap = 0.0
        epochs = mne.make_fixed_length_epochs(
            raw, duration=float(epoch_length_sec), overlap=overlap, preload=True,
            reject_by_annotation=True, verbose=False)
        info(f"  Mode        : fixed-length fallback ({epoch_length_sec:.0f} s windows)")
        info(f"  Total epochs: {len(epochs)}")
        return epochs, [UNSTAGED] * len(epochs)

    # tmax is one sample short of the full length so back-to-back scored epochs of
    # exactly epoch_length_sec never overlap by a sample.
    tmax = float(epoch_length_sec) - (1.0 / sfreq)
    epochs = mne.Epochs(raw, events, event_id=event_id, tmin=0.0, tmax=tmax,
                        baseline=None, preload=True, reject_by_annotation=True,
                        on_missing="ignore", verbose=False)

    code_to_stage = {v: k for k, v in event_id.items()}
    stage_labels = [code_to_stage.get(int(c), UNSTAGED) for c in epochs.events[:, 2]]

    requested = {lab: int((events[:, 2] == code).sum()) for lab, code in event_id.items()}
    kept = {lab: stage_labels.count(lab) for lab in event_id}
    info(f"  Mode         : stage-based ({epoch_length_sec:.0f} s per scored epoch)")
    info(f"  Scored epochs: {len(events)} across {len(event_id)} stage(s)")
    info("  Surviving the BAD-span filter (raw-level annotation):")
    for lab in event_id:
        dropped = requested[lab] - kept[lab]
        info(f"    {lab:<10} {kept[lab]:>5} / {requested[lab]:<5} "
             f"({dropped} dropped for overlapping a bad span)")
    info(f"  Total epochs : {len(epochs)}")
    if len(epochs) == 0:
        raise RuntimeError(
            "Every scored epoch overlapped a BAD_auto_* span, so nothing is left to "
            "analyse. The raw-level scan is almost certainly mis-calibrated - check the "
            "amplitude reported at load time, then raise artifacts.amplitude_threshold_uv "
            "or set raw_annotation.enabled to false to isolate the problem.")
    return epochs, stage_labels


def epoch_onsets_min(epochs: mne.Epochs, first_samp: int = 0) -> np.ndarray:
    """Each epoch's start time in minutes from the beginning of the recording."""
    sfreq = float(epochs.info["sfreq"])
    return (epochs.events[:, 0] - int(first_samp)) / sfreq / 60.0


def select_stage(epochs: mne.Epochs, stage_labels: Sequence[str], stage: str
                 ) -> Tuple[mne.Epochs, np.ndarray]:
    """Return the epochs of one stage plus their indices into the original set."""
    idx = np.array([i for i, s in enumerate(stage_labels) if str(s).upper() == str(stage).upper()],
                   dtype=int)
    if len(idx) == 0:
        return epochs[[]], idx
    return epochs[idx], idx
