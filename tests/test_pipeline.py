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
                                      clear_pairing_cache, find_hypnogram_file,
                                      read_scoring_table)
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
    assert io_edf.format_clock(start) == "22:45:11"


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
    m = MetadataResolver(base_cfg).resolve(tmp_path / "SP012_V1_N2.edf")
    assert (m.participant, m.visit, m.night) == ("SP012", "1", "2")
    assert m.subject_id == "SP012_V1_N2"


def test_identity_is_a_triple_not_a_pair(base_cfg, tmp_path):
    """SP064, SP180 and SP262 came back for a SECOND visit. Keying on
    participant+night alone would merge two different studies of the same person."""
    r = MetadataResolver(base_cfg)
    a = r.resolve(tmp_path / "SP064_A1" / "SP064_V1_N1.edf")
    b = r.resolve(tmp_path / "SP064_A2" / "SP064_V2_N1.edf")
    assert a.subject_id == "SP064_V1_N1"
    assert b.subject_id == "SP064_V2_N1"
    assert a.subject_id != b.subject_id
    assert "duplicate_identity" not in a.flags + b.flags


@pytest.mark.parametrize("name,expect,flag", [
    ("SP064_V1_N1.edf", ("SP064", "1", "1"), None),          # the standard form
    ("SP029_N3.edf", ("SP029", "2", "3"), "visit_from_folder"),   # no V# -> folder
    ("sp110a_v2_n1.edf", ("SP110", "2", "1"), None),         # all lowercase
    ("SP037N3.edf", ("SP037", "2", "3"), None),              # no separators at all
    ("SP029_N2_N4.edf", ("SP029", "2", "2"), "night_ambiguous"),  # the known typo
])
def test_metadata_survives_the_real_naming_chaos(base_cfg, tmp_path, name, expect, flag):
    """Every variant the dataset's extraction guide documents. Nothing may be dropped."""
    path = tmp_path / "SP029_A2" / name       # folder supplies the A#/V# fallback
    m = MetadataResolver(base_cfg).resolve(path)
    if name.startswith("SP029"):
        assert (m.participant, m.visit, m.night) == expect, m.flags
    else:
        assert (m.participant, m.night) == (expect[0], expect[2]), m.flags
    if flag:
        assert any(f.startswith(flag) for f in m.flags), m.flags


def test_persyst_export_gets_its_identity_from_the_folder(base_cfg, tmp_path):
    """A raw Persyst export carries no id in its own filename - but it always sits
    inside an SP###_A# folder, so that is the fallback rather than a failure."""
    path = tmp_path / "SP262_A1" / "SP262_A1_EDF" / "x" / "20181129_091350_0001_Export.edf"
    m = MetadataResolver(base_cfg).resolve(path)
    assert m.participant == "SP262"
    assert "participant_from_folder" in m.flags
    assert "night_missing" in m.flags       # flagged for a human, never guessed


def test_persyst_sidecars_are_never_treated_as_recordings(tmp_path):
    """8-10 sidecar files travel with every .edf in the raw folder."""
    from adrc_aperiodic.batch import find_recordings
    (tmp_path / "SP001_V1_N1.edf").write_bytes(b"0" * 16)
    for ext in [".pshsc", ".pspnt", ".psepc", ".psevlog", ".stp", ".xmtg", ".sao2"]:
        (tmp_path / f"SP001_V1_N1{ext}").write_bytes(b"0" * 16)
    files = find_recordings(tmp_path, "*", recursive=True)
    assert [f.name for f in files] == ["SP001_V1_N1.edf"]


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
    """The real ADRC export: SP001_N1_EpochReport.xlsx, three unlabelled columns,
    mixed datetime.time / datetime cells, and a night that crosses midnight."""
    pair = find_hypnogram_file(one_night["edf"], "SP001", base_cfg)
    assert pair, pair.note
    assert pair.path.name == "SP001_V1_N1_EpochReport.xlsx"
    assert not pair.ambiguous
    stages, times, n = read_scoring_table(pair.path, base_cfg)
    assert n == len(one_night["stages"])
    # the awkward bit: one column, two Python types, because Excel rolls past midnight
    kinds = {type(v).__name__ for v in times}
    assert {"time", "datetime"} <= kinds, f"expected mixed time cell types, got {kinds}"

    raw, _ = io_edf.load_edf_as_raw(str(one_night["edf"]))
    raw, info = attach_stages(raw, base_cfg, one_night["edf"], participant="SP001")
    assert info.source == "sidecar"
    assert info.alignment_ok
    assert info.median_step_sec == pytest.approx(30.0, abs=0.5)
    assert info.coverage_pct > 95
    assert info.n_rows_unparsed == 0
    assert info.unknown_labels == []
    # every label the generator wrote should come back, mapped to its canonical name
    from collections import Counter
    canon = {"L": "LIGHTS", "M": "MOVEMENT"}
    truth = Counter(canon.get(s, s) for s in one_night["stages"])
    for stage, n_true in truth.items():
        assert info.stage_counts.get(stage, 0) == n_true, stage


def test_lights_and_movement_are_never_analysed(base_cfg, one_night):
    """`L` (lights-on setup) and `M` (movement) are counted but must never be fitted -
    they are the noisiest minutes of the night and are not scored sleep."""
    result = run_pipeline(str(one_night["edf"]), cfg=base_cfg)
    fitted = set(result.results_df["stage"].astype(str))
    assert not ({"L", "M", "LIGHTS", "MOVEMENT"} & fitted), fitted
    m = result.master_record
    # ...but they ARE reported, so a night that is mostly lights-on is visible
    assert float(m.get("scored_minutes_LIGHTS", 0)) > 0
    assert "LIGHTS_exponent" not in m


def test_scoring_never_paired_to_the_wrong_night(base_cfg, tmp_path):
    """The failure that would silently ruin a whole study: handing SP001_N2's scoring
    to SP001_N1. A candidate owned by a different recording must be rejected."""
    for stem in ["SP001_V1_N1", "SP001_V1_N2", "SP001_V2_N1"]:
        (tmp_path / f"{stem}.edf").write_bytes(b"0" * 16)
        (tmp_path / f"{stem}_EpochReport.xlsx").write_bytes(b"0" * 16)
    base_cfg.data["io"]["input_dir"] = str(tmp_path)
    clear_pairing_cache()

    for stem in ["SP001_V1_N1", "SP001_V1_N2", "SP001_V2_N1"]:
        pair = find_hypnogram_file(tmp_path / f"{stem}.edf", "SP001", base_cfg)
        assert pair.path.name == f"{stem}_EpochReport.xlsx", (stem, pair.note)
        assert not pair.ambiguous


def test_scoring_found_in_a_separate_folder(base_cfg, tmp_path):
    """The 'dump the EDFs in one folder and the spreadsheets in another' layout."""
    (tmp_path / "edf").mkdir()
    (tmp_path / "scoring").mkdir()
    (tmp_path / "edf" / "SP007_V1_N1.edf").write_bytes(b"0" * 16)
    target = tmp_path / "scoring" / "SP007_V1_N1_EpochReport.xlsx"
    target.write_bytes(b"0" * 16)
    base_cfg.data["io"]["input_dir"] = str(tmp_path)
    clear_pairing_cache()

    pair = find_hypnogram_file(tmp_path / "edf" / "SP007_V1_N1.edf", "SP007", base_cfg)
    assert pair.path == target, pair.note


def test_unpaired_recording_is_reported(base_cfg, tmp_path):
    (tmp_path / "SP009_V1_N1.edf").write_bytes(b"0" * 16)
    base_cfg.data["io"]["input_dir"] = str(tmp_path)
    clear_pairing_cache()
    pair = find_hypnogram_file(tmp_path / "SP009_V1_N1.edf", "SP009", base_cfg)
    assert not pair
    assert "matched" in pair.note or "nothing" in pair.note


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


# ---------------------------------------------------------------------------
# preflight — the check that runs before hours of processing
# ---------------------------------------------------------------------------
def test_preflight_passes_a_good_cohort(base_cfg, cohort_dir):
    from adrc_aperiodic.preflight import OK, preflight, summarise
    base_cfg.data["io"]["input_dir"] = str(cohort_dir)
    df = preflight(base_cfg)
    assert len(df) == 3
    assert (df["status"] == OK).all(), df[["recording", "problems"]].to_dict("records")
    assert df["scoring_file"].str.endswith("_EpochReport.xlsx").all()
    assert (df["scored_analysable_epochs"] > 0).all()
    assert (df["scoring_covers_pct"] > 90).all()
    assert summarise(df)["fail"] == 0


def test_preflight_flags_a_missing_scoring_file(base_cfg, cohort_dir, tmp_path):
    """A recording with no scoring must be FAIL, and must say so by name."""
    import shutil
    from adrc_aperiodic.preflight import FAIL, preflight
    work = tmp_path / "cohort"
    shutil.copytree(cohort_dir, work)
    (work / "SP002_V1_N1_EpochReport.xlsx").unlink()
    base_cfg.data["io"]["input_dir"] = str(work)

    df = preflight(base_cfg)
    row = df[df["recording"] == "SP002_V1_N1.edf"].iloc[0]
    assert row["status"] == FAIL
    assert row["scoring_file"] == ""
    assert "no scoring file" in row["problems"]


def test_batch_refuses_to_start_when_a_night_is_unpaired(full_cfg, cohort_dir, tmp_path):
    """Better to stop now than three hours into a run that was analysing nights unstaged."""
    import shutil
    work = tmp_path / "cohort"
    shutil.copytree(cohort_dir, work)
    (work / "SP003_V1_N1_EpochReport.xlsx").unlink()
    full_cfg.data["io"]["input_dir"] = str(work)
    assert full_cfg.get("hypnogram", "strict_pairing") is True
    with pytest.raises(FileNotFoundError, match="no sleep-scoring file"):
        run_batch(cfg=full_cfg)


def test_preflight_catches_a_scoring_file_from_the_wrong_night(base_cfg, one_night, tmp_path):
    """Overlapping-in-name but not in time: the check that stops a plausible, wrong run."""
    from datetime import datetime as _dt

    from adrc_aperiodic.preflight import FAIL, preflight
    work = tmp_path / "mismatch"
    work.mkdir()
    shutil_copy = __import__("shutil").copy
    shutil_copy(one_night["edf"], work / "SP001_N1.edf")
    # scoring for a daytime nap, nowhere near this night's 22:45 start
    write_hypnogram(work / "SP001_N1_EpochReport.xlsx",
                    make_hypnogram(60, np.random.default_rng(0)),
                    _dt(2026, 3, 14, 9, 0, 0), 30.0)
    base_cfg.data["io"]["input_dir"] = str(work)

    df = preflight(base_cfg)
    row = df.iloc[0]
    assert row["status"] == FAIL
    assert "does not overlap" in row["problems"]


def test_master_column_ordering():
    df = pd.DataFrame([{"zzz": 1, "participant": "SP001", "subject_id": "SP001_N1"}])
    out = order_master_columns(df)
    assert list(out.columns)[:2] == ["subject_id", "participant"]


# ---------------------------------------------------------------------------
# the GUI's four boxes, checked without a display
# ---------------------------------------------------------------------------
_SAID: list = []


def _stub_tk(monkeypatch):
    """Install a fake tkinter so the GUI can be built on a headless machine.

    The point is not to test tkinter; it is that the four Run-tab boxes must reach the
    right config keys. A typo there means the user drops a folder into the GUI and the
    pipeline silently ignores it - which no amount of testing the pipeline itself catches.
    """
    import sys, types
    from unittest.mock import MagicMock

    _SAID.clear()

    class W(MagicMock):
        def __init__(self, *a, **k):
            super().__init__()
            self._text = k.get("value", "")

        def pack(self, *a, **k): pass
        def grid(self, *a, **k): pass
        def pack_propagate(self, *a, **k): pass
        def bind(self, *a, **k): pass

        def config(self, *a, **k):
            # Remember what the GUI tried to display so a test can assert on the words.
            # Kept in a plain module-level list: MagicMock turns any attribute we set
            # into another Mock, which would silently swallow the text.
            if "text" in k:
                _SAID.append(str(k["text"]))

        def configure(self, *a, **k): pass
        def yview(self, *a, **k): pass
        def xview(self, *a, **k): pass
        def bbox(self, *a, **k): return (0, 0, 10, 10)
        def create_window(self, *a, **k): return 1
        def winfo_children(self, *a, **k): return []
        def get(self, *a, **k): return self._text
        def set(self, v, *a, **k): self._text = v
        def insert(self, *a, **k): self._text = str(a[-1]) if a else ""
        def delete(self, *a, **k): self._text = ""

    tk = types.ModuleType("tkinter")
    for name in ("Frame", "Label", "Button", "Entry", "Text", "Checkbutton", "StringVar",
                 "IntVar", "DoubleVar", "BooleanVar", "Tk", "Toplevel", "Scrollbar",
                 "Canvas", "LabelFrame"):
        setattr(tk, name, W)
    tk.END = "end"
    ttk = types.ModuleType("tkinter.ttk")
    for name in ("Notebook", "Frame", "Combobox", "Progressbar", "Style", "Treeview",
                 "Scrollbar", "LabelFrame", "Label", "Button", "Entry", "Checkbutton",
                 "Separator"):
        setattr(ttk, name, W)
    for mod, obj in (("tkinter", tk), ("tkinter.ttk", ttk),
                     ("tkinter.filedialog", MagicMock()),
                     ("tkinter.messagebox", MagicMock()),
                     ("tkinter.scrolledtext", MagicMock())):
        monkeypatch.setitem(sys.modules, mod, obj)
    return W


def _gui_app(monkeypatch, tmp_path):
    W = _stub_tk(monkeypatch)
    import importlib
    from adrc_aperiodic import gui as _gui
    gui = importlib.reload(_gui)
    root = W()
    root.tk = __import__("unittest.mock", fromlist=["MagicMock"]).MagicMock()
    # tkinterdnd2 hands the callback one space-separated string; the real Tk splitlist
    # parses it. Without a working stand-in, every dropped path silently becomes [].
    root.tk.splitlist = lambda data: str(data).split()
    return gui.App(root, None)


def test_gui_boxes_reach_the_config_keys_the_pipeline_reads(monkeypatch, tmp_path):
    """Each Run-tab box must land on the setting the pipeline actually consumes."""
    app = _gui_app(monkeypatch, tmp_path)
    adrc = tmp_path / "adrc"
    adrc.mkdir()
    (adrc / "sleep_IDs.csv").write_text("dem_sid,redcap_event_name,mapid\n1,b,90007\n")
    (adrc / "b4_cdr.csv").write_text("ID,TESTDATE,cdr\n90007,2024-01-01,0\n")

    app.input_dir = str(tmp_path / "eeg")
    app.scoring_entry.insert(0, f"{tmp_path / 'scoring'}; {tmp_path / 'more'}")
    app.output_entry.delete(0, "end")
    app.output_entry.insert(0, str(tmp_path / "out"))
    app.adrc_entry.insert(0, str(adrc))

    cfg = app._apply_settings()
    assert cfg.get("io", "input_dir") == str(tmp_path / "eeg")
    assert cfg.get("io", "output_dir") == str(tmp_path / "out")
    assert cfg.get("hypnogram", "search_dirs") == [str(tmp_path / "scoring"),
                                                   str(tmp_path / "more")]
    assert cfg.get("cohort", "adrc_table_csv") == str(adrc)
    # the crosswalk ships inside the ADRC export, so pointing at the folder is enough
    assert cfg.get("linkage", "sleep_ids_csv") == str(adrc)


def test_gui_reports_a_cleared_number_box_instead_of_crashing(monkeypatch, tmp_path):
    """A user who empties a numeric setting should get a sentence naming the field,
    not a Python traceback in a dialog."""
    app = _gui_app(monkeypatch, tmp_path)
    app.input_dir = str(tmp_path)
    key = next(k for k, (kind, _) in app.vars.items() if k.startswith("fooof.freq_range."))
    app.vars[key][1].set("")
    with pytest.raises(ValueError, match=key):
        app._apply_settings()


def test_gui_says_what_an_adrc_folder_is_missing(monkeypatch, tmp_path):
    """Selecting a partial ADRC export must name the missing files immediately, not
    six hours later at the end of a batch."""
    app = _gui_app(monkeypatch, tmp_path)
    adrc = tmp_path / "partial"
    adrc.mkdir()
    (adrc / "sleep_IDs.csv").write_text("dem_sid,redcap_event_name,mapid\n1,b,90007\n")
    (adrc / "b4_cdr.csv").write_text("ID,TESTDATE,cdr\n90007,2024-01-01,0\n")
    app._describe_adrc(str(adrc))
    said = " ".join(_SAID)
    assert "pib.csv" in said and "Missing" in said


def test_persyst_export_pairs_with_the_only_scoring_file_it_could_have(base_cfg, tmp_path):
    """A raw Persyst export is named for its timestamp, so its night is a guess - and
    every {night}-bearing search pattern is therefore looking for the WRONG night.

    If the participant has exactly one scoring file, pairing with it is the only sane
    reading. Dropping the recording instead (which is what happened before) silently
    loses a night for a naming reason that has nothing to do with the data.
    """
    from adrc_aperiodic.hypnogram import find_hypnogram_file
    folder = tmp_path / "SP124_A1"
    (folder / "SP124_A1_EDF" / "raw").mkdir(parents=True)
    edf = folder / "SP124_A1_EDF" / "raw" / "20231024_164924_0002_Export.edf"
    edf.write_bytes(b"0" * 16)
    (folder / "SP124_A1_Reports").mkdir()
    scoring = folder / "SP124_A1_Reports" / "SP124_N2_EpochReport.xlsx"   # night 2, not 1
    scoring.write_bytes(b"0" * 16)

    base_cfg.data["io"]["input_dir"] = str(tmp_path)
    pair = find_hypnogram_file(edf, "SP124", base_cfg, night="1", night_known=False)
    assert pair.path == scoring
    assert pair.assumed, "a pairing made on an assumption must say so"
    assert "ONLY scoring file" in pair.note

    # and with the night actually known, the wrong night must NOT be handed over
    strict = find_hypnogram_file(edf, "SP124", base_cfg, night="1", night_known=True)
    assert strict.path is None


def test_an_unnamed_export_refuses_to_guess_between_two_nights(base_cfg, tmp_path):
    """Two candidate nights and no night in the filename is not a puzzle to solve by
    sort order - handing a recording the wrong night's scoring is the worst failure
    this module has, because the result looks entirely plausible."""
    from adrc_aperiodic.hypnogram import find_hypnogram_file
    folder = tmp_path / "SP180_A1"
    (folder / "raw").mkdir(parents=True)
    edf = folder / "raw" / "20231024_164924_0002_Export.edf"
    edf.write_bytes(b"0" * 16)
    for n in (1, 2):
        (folder / f"SP180_N{n}_EpochReport.xlsx").write_bytes(b"0" * 16)

    base_cfg.data["io"]["input_dir"] = str(tmp_path)
    pair = find_hypnogram_file(edf, "SP180", base_cfg, night="1", night_known=False)
    assert pair.path is None
    assert pair.ambiguous and "Refusing to guess" in pair.note


class _DropEvent:
    """What tkinterdnd2 hands a <<Drop>> callback: one string of paths."""

    def __init__(self, *paths):
        self.data = " ".join(str(p) for p in paths)


def test_every_field_accepts_a_dragged_folder(monkeypatch, tmp_path):
    """Drag-and-drop must work on all four boxes, not just the recordings one.

    A field you can only fill with a file dialog is a field people fill wrong, and the
    recordings box already set the expectation that dragging works.
    """
    app = _gui_app(monkeypatch, tmp_path)
    eeg, sheets, out, adrc = (tmp_path / n for n in ("eeg", "sheets", "out", "adrc"))
    for d in (eeg, sheets, out, adrc):
        d.mkdir()
    (adrc / "sleep_IDs.csv").write_text("dem_sid,redcap_event_name,mapid\n1,b,90007\n")
    (adrc / "pib.csv").write_text("ID\n90007\n")

    app._on_drop_input(_DropEvent(eeg))
    app._on_drop_scoring(_DropEvent(sheets))
    app._on_drop_output(_DropEvent(out))
    app._on_drop_adrc(_DropEvent(adrc))

    assert app.input_dir == str(eeg)
    assert app.scoring_entry.get() == str(sheets)
    assert app.output_entry.get() == str(out)
    assert app.adrc_entry.get() == str(adrc)


def test_dragging_the_excel_sheets_themselves_uses_their_folder(monkeypatch, tmp_path):
    """Dropping the spreadsheets is the obvious thing to try, so it has to work - the
    pipeline searches folders, not file lists."""
    app = _gui_app(monkeypatch, tmp_path)
    sheets = tmp_path / "sheets"
    sheets.mkdir()
    files = []
    for n in (1, 2):
        f = sheets / f"SP00{n}_V1_N1_EpochReport.xlsx"
        f.write_bytes(b"0" * 16)
        files.append(f)

    app._on_drop_scoring(_DropEvent(*files))
    assert app.scoring_entry.get() == str(sheets), "the folder, not the files"


def test_dropping_extra_sheet_folders_adds_rather_than_replaces(monkeypatch, tmp_path):
    """These sheets are often split across exports. A second drop that silently threw
    away the first would lose half the cohort's stages without saying anything."""
    app = _gui_app(monkeypatch, tmp_path)
    a, b = tmp_path / "batch1", tmp_path / "batch2"
    a.mkdir(); b.mkdir()

    app._on_drop_scoring(_DropEvent(a))
    app._on_drop_scoring(_DropEvent(b))
    cfg = app._apply_settings()
    assert cfg.get("hypnogram", "search_dirs") == [str(a), str(b)]

    app._on_drop_scoring(_DropEvent(a))          # dropping the same one twice
    assert app.scoring_entry.get().count(str(a)) == 1, "no duplicates"


def test_dropping_several_raw_csvs_uses_the_export_folder(monkeypatch, tmp_path):
    """One .csv means the combined ADRC_eeg.csv; several means the raw exports, and
    what the pipeline actually wants then is the folder holding them."""
    app = _gui_app(monkeypatch, tmp_path)
    adrc = tmp_path / "exports"
    adrc.mkdir()
    csvs = []
    for name in ("sleep_IDs.csv", "b4_cdr.csv", "pib.csv"):
        f = adrc / name
        f.write_text("ID\n90007\n")
        csvs.append(f)

    app._on_drop_adrc(_DropEvent(*csvs))
    assert app.adrc_entry.get() == str(adrc)

    combined = tmp_path / "ADRC_eeg.csv"
    combined.write_text("ID,mri_date\n90007,2024-01-01\n")
    app._on_drop_adrc(_DropEvent(combined))
    assert app.adrc_entry.get() == str(combined), "a single CSV is used as-is"


# ---------------------------------------------------------------------------
# the crosswalk the mentor will hand over
# ---------------------------------------------------------------------------
@pytest.fixture
def sleep_ids_csv(tmp_path):
    p = tmp_path / "sleep_IDs.csv"
    rows = "\n".join(f"{i},baseline_arm_1,{90000 + i * 7:05d}" for i in range(1, 21))
    p.write_text("dem_sid,redcap_event_name,mapid\n" + rows + "\n")
    return p


def _cfg_with_crosswalk(path, sleep_ids):
    from adrc_aperiodic.config import load_config
    cfg = load_config()
    cfg.data["linkage"]["strategy"] = "crosswalk"
    cfg.data["linkage"]["crosswalk_csv"] = str(path)
    cfg.data["linkage"]["sleep_ids_csv"] = str(sleep_ids)
    return cfg


def test_crosswalk_accepts_an_excel_workbook(tmp_path, sleep_ids_csv):
    """The person producing this file is a researcher with a spreadsheet. Refusing
    .xlsx would mean a manual export step every time the mapping is revised."""
    from adrc_aperiodic.linkage import resolve_linkage
    xl = tmp_path / "eeg_crosswalk.xlsx"
    pd.DataFrame({"EEG Code": ["SP001", "SP002"], "Sleep ID": ["1", "2"]}).to_excel(
        xl, index=False)

    res = resolve_linkage(["SP001", "SP002"], _cfg_with_crosswalk(xl, sleep_ids_csv),
                          quiet=True)
    assert res.match_rate == 100.0
    assert res.mapping["SP001"] == "90007"


def test_crosswalk_chains_a_sleep_id_through_to_the_adrc_id(tmp_path, sleep_ids_csv):
    """'SP064 is sleep study 64' is the natural thing for a sleep researcher to write,
    and it is one hop short of the id the biomarker tables are keyed on."""
    from adrc_aperiodic.linkage import resolve_linkage
    cw = tmp_path / "cw.csv"
    cw.write_text("participant,dem_sid\nSP003,3\nSP004,4\n")

    res = resolve_linkage(["SP003", "SP004"], _cfg_with_crosswalk(cw, sleep_ids_csv),
                          quiet=True)
    assert res.mapping == {"SP003": "90021", "SP004": "90028"}
    assert res.sleep_id["SP003"] == "3"


def test_crosswalk_matches_when_the_column_holds_whole_filenames(tmp_path, sleep_ids_csv):
    """A file listing produced from the folder will hold filenames, not bare codes.
    Matching nothing here would look like 'your ids are wrong' rather than 'wrong shape'."""
    from adrc_aperiodic.linkage import resolve_linkage
    cw = tmp_path / "cw.csv"
    cw.write_text("filename,mapid\n"
                  "SP005_V1_N1.edf,90035\n"
                  "/data/raw/SP006_V2_N1.edf,90042\n")

    res = resolve_linkage(["SP005", "SP006"], _cfg_with_crosswalk(cw, sleep_ids_csv),
                          quiet=True)
    assert res.match_rate == 100.0
    assert res.mapping["SP006"] == "90042"


def test_crosswalk_with_unusable_columns_says_what_it_needed(tmp_path, sleep_ids_csv):
    """A silent 0% match reads like a data problem. It is a spreadsheet problem."""
    from adrc_aperiodic.linkage import resolve_linkage
    cw = tmp_path / "cw.csv"
    cw.write_text("notes,who\nsomething,someone\n")

    res = resolve_linkage(["SP001"], _cfg_with_crosswalk(cw, sleep_ids_csv), quiet=True)
    assert res.match_rate == 0.0
    assert "eeg_code" in res.note and "mapid" in res.note


def test_crosswalk_reports_sleep_ids_it_could_not_resolve(tmp_path, sleep_ids_csv):
    from adrc_aperiodic.linkage import resolve_linkage
    cw = tmp_path / "cw.csv"
    cw.write_text("participant,sleep_id\nSP001,1\nSP999,999\n")

    res = resolve_linkage(["SP001", "SP999"], _cfg_with_crosswalk(cw, sleep_ids_csv),
                          quiet=True)
    assert res.mapping == {"SP001": "90007"}
    assert res.unmatched == ["SP999"]
    assert any("999" in w for w in res.warnings)


def test_gui_crosswalk_box_selects_the_crosswalk_strategy(monkeypatch, tmp_path):
    """Handing over a crosswalk means the automatic guess was wrong or unverified, so
    the run must actually use the file rather than quietly keep guessing."""
    app = _gui_app(monkeypatch, tmp_path)
    cw = tmp_path / "cw.csv"
    cw.write_text("participant,mapid\nSP001,90007\n")
    app.input_dir = str(tmp_path)

    assert app._apply_settings().get("linkage", "strategy") == "auto"
    app._on_drop_crosswalk(_DropEvent(cw))
    cfg = app._apply_settings()
    assert cfg.get("linkage", "crosswalk_csv") == str(cw)
    assert cfg.get("linkage", "strategy") == "crosswalk"


def test_gui_reads_the_crosswalk_when_you_choose_it(monkeypatch, tmp_path):
    """Wrong column names must be reported while the file is still in front of you,
    not as a 0% match rate at the end of a run."""
    app = _gui_app(monkeypatch, tmp_path)
    good, bad = tmp_path / "good.csv", tmp_path / "bad.csv"
    good.write_text("participant,sleep_id\nSP001,1\n")
    bad.write_text("notes,who\nx,y\n")

    _SAID.clear()
    app._on_drop_crosswalk(_DropEvent(good))
    assert any("participant" in m and "sleep_id" in m for m in _SAID), _SAID

    _SAID.clear()
    app._on_drop_crosswalk(_DropEvent(bad))
    assert any("Columns found" in m for m in _SAID), _SAID
