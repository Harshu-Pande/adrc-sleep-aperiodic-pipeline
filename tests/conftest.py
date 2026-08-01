"""Shared pytest fixtures. Everything runs on synthetic data - no patient files."""
from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

# make the package and the synthetic generator importable without installing
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "examples"))

from generate_synthetic_data import (  # noqa: E402
    STAGE_EXPONENTS, generate_cohort, make_recording)
from adrc_aperiodic.config import load_config  # noqa: E402

logging.getLogger("adrc_aperiodic").setLevel(logging.CRITICAL)


def _fast(cfg, tmp_path):
    """Trim the expensive optional analyses so the suite stays quick."""
    cfg.data["io"]["output_dir"] = str(tmp_path / "outputs")
    cfg.data["analysis"]["dose_test"] = False
    cfg.data["analysis"]["reliability_analysis"] = False
    cfg.data["analysis"]["night_sweep"] = False
    cfg.data["analysis"]["thirds_of_night"] = False
    cfg.data["fooof"]["secondary_freq_range"] = None
    cfg.data["performance"]["n_jobs"] = 1
    cfg.data["stats"]["min_clean_minutes"] = 0.0
    return cfg


@pytest.fixture
def base_cfg(tmp_path):
    return _fast(load_config(), tmp_path)


@pytest.fixture
def full_cfg(tmp_path):
    """Everything switched on - used by the end-to-end test."""
    cfg = load_config()
    cfg.data["io"]["output_dir"] = str(tmp_path / "outputs")
    cfg.data["performance"]["n_jobs"] = 1
    cfg.data["analysis"]["sweep_block_min"] = 5.0
    cfg.data["analysis"]["dose_minutes"] = [5, 10]
    cfg.data["analysis"]["reliability_step_min"] = 4.0
    cfg.data["analysis"]["reliability_max_points"] = 8
    cfg.data["stats"]["min_clean_minutes"] = 0.0
    return cfg


@pytest.fixture(scope="session")
def one_night(tmp_path_factory):
    """One synthetic night (.edf + .xlsx scoring) with known per-stage exponents."""
    d = tmp_path_factory.mktemp("night")
    edf, scoring, stages = make_recording(d, "SP001", 1, hours=2.0, seed=7)
    return dict(edf=edf, scoring=scoring, stages=stages, dir=d,
                truth=dict(STAGE_EXPONENTS))


@pytest.fixture(scope="session")
def cohort_dir(tmp_path_factory):
    """A small demo cohort: 3 participants x 1 night, plus participants.csv."""
    d = tmp_path_factory.mktemp("cohort")
    generate_cohort(d, n_participants=3, nights=1, hours=1.5, seed=3)
    return d
