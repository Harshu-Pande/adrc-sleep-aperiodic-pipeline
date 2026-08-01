"""ADRC Sleep Aperiodic Pipeline.

Turns Knight ADRC overnight single-channel .edf sleep recordings, plus their
sleep-stage scoring, into the aperiodic (1/f) exponent per sleep stage - with
transparent artifact rejection, per-night QC, publication figures, cohort
statistics, and a join to participant-level Alzheimer's biomarker data.
"""
from __future__ import annotations

__version__ = "1.0.0"
__all__ = ["__version__"]
