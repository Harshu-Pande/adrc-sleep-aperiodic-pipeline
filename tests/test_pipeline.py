"""End-to-end and unit tests. All synthetic - safe to run anywhere, no patient data.

The important one is ``test_exponent_recovery_by_stage``: it builds a night whose
per-stage aperiodic exponents are KNOWN and asserts the pipeline gets them back. If you
change anything in ``spectral.py`` or the artifact layers, that test is the safety net.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from generate_synthetic_data import (STAGE_EXPONENTS, make_hypnogram, make_recording,
                                     write_hypnogram)
from adrc_aperiodic import io_edf
from adrc_aperiodic.batch import find_recordings, order_master_columns, run_batch
from adrc_aperiodic.config import Config
from adrc_aperiodic.hypnogram import (_time_of_day_seconds, _unwrap_clock, attach_stages,
                                      find_hypnogram_file, read_scoring_table)
from adrc_aperiodic.metadata import MetadataResolver
from adrc_aperiodic.pipeline import run_pipeline


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------
def test_config_defaults():
    cfg = Config.from_dict({})
    assert cfg.get("fooof", "freq_range") == [1, 40]
    assert cfg.get("epoch", "length_sec") == 30.0
    assert cfg.get("artifacts", "zscore_within_stage") is True
    assert cfg.canonical_stage("Stage 2") == "STAGE2"      # unknown label kept, visible
    assert cfg.canonical_stage("n2") == "N2"
    assert cfg.canonical_stage("REM") == "R"
    assert cfg.canonical_stage("") == "UNSCORED"


def test_config_rejects_bad_values():
    with pytest.raises(ValueError):
        Config.from_dict({"fooof": {"freq_range": [40, 1]}})
    with pytest.raises(ValueError):
        Config.from_dict({"hypnogram": {"source": "banana"}})
    with pytest.raises(ValueError):
        Config.from_dict({"analysis": {"dose_sampling": "sideways"}})
    with pytest.raises(ValueError):
        # resampling below twice the top of the fit band would put the band above Nyquist
        Config.from_dict({"performance": {"resample_hz": 60.0}})


# ---------------------------------------------------------------------------
# EDF round-trip
# ---------------------------------------------------------------------------
def test_edf_roundtrip(one_night):
    raw, channel = io_edf.load_edf_as_raw(str(one_night["edf"]))
    assert raw.info["sfreq"] == 128.0
    assert channel == "C3-A2"
    assert raw.times[-1] > 3600          # ~2 hours
    start = io_edf.measurement_start_seconds(raw)
    assert start is not None
    assert io_edf.format_clock(start) == "22:15:00"


def test_non_eeg_channels_are_retyped():
    import mne
    info = mne.create_info(["C3-A2", "Chin EMG", "SpO2", "ECG"], 100.0, ch_types="eeg")
    raw = mne.io.RawArray(np.zeros((4, 500)), info, verbose=False)
    raw = io_edf.retype_non_eeg_channels(raw, Config.from_dict({}).get("edf", "non_eeg_keywords"))
    types = dict(zip(raw.ch_names, raw.get_channel_types()))
    assert types["C3-A2"] == "eeg"
    assert types["Chin EMG"] == "emg"
    assert types["ECG"] == "ecg"
    assert types["SpO2"] == "misc"


# ---------------------------------------------------------------------------
# metadata
# ---------------------------------------------------------------------------
def test_metadata_from_filename(base_cfg, tmp_path):
    m = MetadataResolver(base_cfg).resolve(tmp_path / "SP012_N2.edf")
    assert m.participant == "SP012"
    assert m.night == "2"
    assert m.subject_id == "SP012_N2"


def test_metadata_manifest_override(base_cfg, tmp_path):
    (tmp_path / "manifest.csv").write_text(
        "file,participant,night,hypnogram\nweird_export,ADRC99,3,scores.csv\n")
    base_cfg.data["metadata"]["manifest"] = str(tmp_path / "manifest.csv")
    base_cfg.project_root = str(tmp_path)
    m = MetadataResolver(base_cfg).resolve(tmp_path / "weird_export.edf")
    assert m.participant == "ADRC99" and m.night == "3"
    assert m.hypnogram_path == "scores.csv"


# ---------------------------------------------------------------------------
# hypnogram: parsing, midnight, alignment
# ---------------------------------------------------------------------------
def test_clock_parsing():
    assert _time_of_day_seconds("22:15:30") == 22 * 3600 + 15 * 60 + 30
    assert _time_of_day_seconds("00:00:00") == 0
    assert _time_of_day_seconds(0.5) == 12 * 3600          # Excel time serial
    assert _time_of_day_seconds("not a time") is None
    assert _time_of_day_seconds("") is None


def test_midnight_unwrap():
    # 23:59:00, 23:59:30, 00:00:00, 00:00:30 -> strictly increasing
    raw = np.array([86340.0, 86370.0, 0.0, 30.0])
    out = _unwrap_clock(raw)
    assert np.all(np.diff(out) > 0)
    assert out[2] == 86400.0


def test_hypnogram_finds_and_aligns(base_cfg, one_night):
    path = find_hypnogram_file(one_night["edf"], "SP001", base_cfg)
    assert path is not None and path.suffix == ".xlsx"
    stages, times, n = read_scoring_table(path, base_cfg)
    assert n == len(one_night["stages"])

    raw, _ = io_edf.load_edf_as_raw(str(one_night["edf"]))
    raw, info = attach_stages(raw, base_cfg, one_night["edf"], participant="SP001")
    assert info.source == "sidecar"
    assert info.alignment_ok
    assert info.median_step_sec == pytest.approx(30.0, abs=0.5)
    assert info.coverage_pct > 95
    # every stage the generator wrote should have come back with the right count
    from collections import Counter
    truth = Counter(one_night["stages"])
    for stage, n_true in truth.items():
        assert info.stage_counts.get(stage, 0) == n_true


def test_hypnogram_alias_mapping(base_cfg, tmp_path):
    """A scorer writing 'Stage2'/'REM'/'Wake' must land on the same canonical stages."""
    stages = ["W"] * 4 + ["N2"] * 4 + ["R"] * 4
    p = tmp_path / "verbose.csv"
    write_hypnogram(p, stages, datetime(2026, 3, 14, 23, 0, 0), 30.0, label_style="verbose")
    base_cfg.data["hypnogram"]["stage_aliases"].update(
        {"wake": "W", "stage1": "N1", "stage2": "N2", "stage3": "N3", "rem": "R"})
    labels, _, n = read_scoring_table(p, base_cfg)
    canon = [base_cfg.canonical_stage(x) for x in labels]
    assert n == 12
    assert canon.count("W") == 4 and canon.count("N2") == 4 and canon.count("R") == 4


def test_hypnogram_mismatched_file_raises(base_cfg, one_night, tmp_path):
    """A scoring file from a different night must fail loudly, not mis-stage silently."""
    stages = make_hypnogram(40, np.random.default_rng(0))
    bad = tmp_path / "wrong_night.csv"
    write_hypnogram(bad, stages, datetime(2026, 3, 14, 9, 0, 0), 30.0)   # 9am, not 22:15
    raw, _ = io_edf.load_edf_as_raw(str(one_night["edf"]))
    base_cfg.data["hypnogram"]["source"] = "sidecar"
    with pytest.raises(ValueError, match="line up"):
        attach_stages(raw, base_cfg, one_night["edf"], participant="SP001",
                      explicit_path=str(bad))


# ---------------------------------------------------------------------------
# artifact rejection
# ---------------------------------------------------------------------------
def test_within_stage_zscores_protect_slow_wave_sleep():
    """A whole-night z-score would reject high-power N3 wholesale; a within-stage one
    must not. This is the sleep-specific behaviour the pipeline depends on."""
    from adrc_aperiodic.artifacts import _grouped_zscores
    rng = np.random.default_rng(0)
    # A realistic night: mostly REM-like low power, a minority of genuinely high-power
    # N3 (normal physiology), and ONE truly noisy REM epoch (a real artifact) whose
    # power is still well below normal N3.
    rem = rng.normal(2.0, 0.2, 60)
    n3 = rng.normal(10.0, 0.3, 20)
    rem[0] = 3.6                                        # the real artifact
    values = np.concatenate([n3, rem])
    stages = ["N3"] * 20 + ["R"] * 60
    n3_slice, artifact = slice(0, 20), 20               # index 20 = rem[0]

    global_z = _grouped_zscores(values, None)
    within_z = _grouped_zscores(values, stages)

    # Whole-night z-scoring gets it exactly backwards: ordinary N3 looks more extreme
    # than the genuinely contaminated REM epoch, purely for being N3.
    assert global_z[n3_slice].min() > global_z[artifact]
    # Within-stage z-scoring gets it right: the artifact is the outlier, N3 is not.
    assert within_z[artifact] > 3.0
    assert np.abs(within_z[n3_slice]).max() < 3.0


def test_rejection_flags_injected_artifacts(base_cfg, one_night):
    result = run_pipeline(str(one_night["edf"]), cfg=base_cfg)
    qc = pd.read_csv(result.output_paths["epoch_qc"])
    assert qc["kept"].sum() > 0
    assert (~qc["kept"]).sum() > 0                  # the injected artifacts were caught
    m = result.master_record
    assert m["epochs_before_qc"] == len(qc)
    assert m["epochs_final_clean"] == int(qc["kept"].sum())
    assert 0 < m["pct_epochs_kept"] <= 100


# ---------------------------------------------------------------------------
# the core scientific validation
# ---------------------------------------------------------------------------
def test_exponent_recovery_by_stage(base_cfg, one_night):
    """The pipeline must recover the exponent each stage was generated with, and must
    preserve the ordering N3 > N2 > R > W."""
    result = run_pipeline(str(one_night["edf"]), cfg=base_cfg)
    df = result.results_df
    full = df[df["segment"] == "full"].set_index("stage")
    assert len(full) >= 3, "at least three stages should have had enough clean data"

    for stage, row in full.iterrows():
        truth = STAGE_EXPONENTS[stage]
        assert abs(float(row["aperiodic_exponent"]) - truth) < 0.35, (
            f"{stage}: recovered {row['aperiodic_exponent']} vs known {truth}")
        assert float(row["r_squared"]) > 0.85

    got = {s: float(r["aperiodic_exponent"]) for s, r in full.iterrows()}
    if {"N3", "N2"} <= set(got):
        assert got["N3"] > got["N2"]
    if {"N2", "W"} <= set(got):
        assert got["N2"] > got["W"]


def test_single_night_outputs(base_cfg, one_night):
    result = run_pipeline(str(one_night["edf"]), cfg=base_cfg)
    for key in ("results", "peaks", "epoch_qc", "qc_report"):
        assert key in result.output_paths and Path(result.output_paths[key]).exists()
    assert Path(result.output_paths["fig_night_overview"]).exists()
    assert Path(result.output_paths["fig_stage_spectra"]).exists()
    m = result.master_record
    assert m["status"] == "ok"
    assert m["participant"] == "SP001" and m["night"] == "1"
    assert m["hypnogram_source"] == "sidecar"
    assert m["hypnogram_alignment_ok"] is True
    assert m["N2_exponent"] != ""


def test_secondary_band_is_reported(full_cfg, one_night):
    full_cfg.data["analysis"]["dose_test"] = False
    full_cfg.data["analysis"]["reliability_analysis"] = False
    result = run_pipeline(str(one_night["edf"]), cfg=full_cfg)
    row = result.results_df[(result.results_df["segment"] == "full") &
                            (result.results_df["stage"] == "N2")].iloc[0]
    assert "alt_aperiodic_exponent" in row.index
    assert pd.notna(row["alt_aperiodic_exponent"])


def test_dose_curve_and_settling(full_cfg, one_night):
    result = run_pipeline(str(one_night["edf"]), cfg=full_cfg)
    assert not result.duration_df.empty
    assert {"exponent_all", "exponent_odd", "exponent_even"}.issubset(result.duration_df.columns)
    dose = result.results_df[result.results_df["segment"].str.startswith("dose_")]
    assert not dose.empty
    assert set(dose["block_sampling"]) == {"first", "spread"}


# ---------------------------------------------------------------------------
# batch + cohort statistics
# ---------------------------------------------------------------------------
def test_batch_and_cohort_report(full_cfg, cohort_dir):
    full_cfg.data["io"]["input_dir"] = str(cohort_dir)
    full_cfg.data["stats"]["participants_csv"] = str(Path(cohort_dir) / "participants.csv")
    full_cfg.data["analysis"]["dose_minutes"] = [5]
    outputs = run_batch(cfg=full_cfg)

    for key in ("master_csv", "cohort_report", "gallery"):
        assert key in outputs and Path(outputs[key]).exists()
    master = outputs["master_df"]
    assert (master["status"] == "ok").all()
    assert set(master["participant"]) == {"SP001", "SP002", "SP003"}
    assert master["hypnogram_alignment_ok"].all()

    long = pd.read_csv(outputs["stats_by_stage_long"])
    assert {"participant", "stage", "exponent"}.issubset(long.columns)
    assert long["stage"].nunique() >= 3

    report = Path(outputs["cohort_report"]).read_text()
    assert "Does the exponent differ by sleep stage?" in report
    assert "Alzheimer" in report


def test_find_recordings(cohort_dir):
    files = find_recordings(cohort_dir, "*.edf", recursive=True)
    assert len(files) == 3
    assert all(f.suffix == ".edf" for f in files)
    # the scoring spreadsheets must never be mistaken for recordings
    assert not any(f.suffix in {".xlsx", ".csv"} for f in files)


def test_biomarker_join_reports_unmatched(cohort_dir, tmp_path):
    """A participant id that doesn't match must be reported, not silently dropped."""
    from adrc_aperiodic.reporting.stats import biomarker_analysis
    long = pd.DataFrame([
        dict(participant="SP001", stage="N2", exponent=1.4),
        dict(participant="SP002", stage="N2", exponent=1.5),
    ])
    csv = tmp_path / "p.csv"
    csv.write_text("participant,age\nSP001,70\nSP999,80\n")
    out = biomarker_analysis(long, str(csv), "participant")
    assert "SP002" in out.get("unmatched_recordings", []) or out.get("note")
    assert "SP999" in out.get("unmatched_table_rows", []) or out.get("note")


def test_master_column_ordering():
    df = pd.DataFrame([{"zzz": 1, "participant": "SP001", "subject_id": "SP001_N1"}])
    out = order_master_columns(df)
    assert list(out.columns)[:2] == ["subject_id", "participant"]
