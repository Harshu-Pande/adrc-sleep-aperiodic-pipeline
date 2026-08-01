"""Tests for the participant-characteristics side: linkage, the cohort join, and the
biphasic trajectory analysis.

The two that matter most:

* ``test_two_lines_rejects_a_monotone_curve`` - the whole reason the two-lines test is
  implemented. A monotone-but-flattening relationship produces a wildly significant
  quadratic term; if this test ever starts passing that as biphasic, the headline
  finding of the study becomes unfalsifiable.
* ``test_trajectory_recovers_a_planted_biphasic`` - end to end, on signals that were
  generated with a known U in amyloid, the pipeline has to find it in the stage it was
  planted in and NOT in the stage it wasn't.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from generate_synthetic_data import generate_adrc_cohort
from adrc_aperiodic import trajectory as T
from adrc_aperiodic.config import load_config
from adrc_aperiodic.linkage import explore_linkage, load_sleep_ids, resolve_linkage


# ---------------------------------------------------------------------------
# the two-lines test
# ---------------------------------------------------------------------------
def test_two_lines_finds_a_real_u():
    rng = np.random.default_rng(0)
    x = np.linspace(0, 10, 160)
    y = 0.06 * (x - 5) ** 2 + rng.normal(0, 0.25, len(x))
    r = T.two_lines_test(x, y)
    assert r["supports_biphasic"] is True
    assert r["shape"].startswith("U")
    assert 3.5 < float(r["breakpoint"]) < 6.5
    tp = T.bootstrap_turning_point(x, y, n_boot=300)
    assert tp["in_range"] and 4.0 < float(tp["turning_point"]) < 6.0


def test_two_lines_rejects_a_monotone_curve():
    """A log curve is monotone. Its quadratic term is hugely significant anyway - which
    is exactly why a quadratic p-value cannot be the test for a U shape."""
    from scipy import stats as sps
    rng = np.random.default_rng(1)
    x = np.linspace(0, 10, 200)
    y = np.log1p(x) + rng.normal(0, 0.12, len(x))

    X = np.column_stack([np.ones_like(x), x, x ** 2])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    se = np.sqrt(np.diag(np.linalg.inv(X.T @ X)) * (resid @ resid) / (len(y) - 3))
    quad_p = 2 * (1 - sps.t.cdf(abs(beta[2] / se[2]), len(y) - 3))
    assert quad_p < 0.01, "the quadratic term should look significant here"

    r = T.two_lines_test(x, y)
    assert r["supports_biphasic"] is False, (
        "a monotone relationship must not be reported as biphasic, however significant "
        "its quadratic term looks")


def test_two_lines_rejects_noise():
    rng = np.random.default_rng(2)
    x = np.linspace(0, 10, 160)
    assert T.two_lines_test(x, rng.normal(0, 1, 160))["supports_biphasic"] is False


def test_turning_point_flags_a_badly_located_curve():
    """If the turning point can't be pinned down, the U shouldn't be claimed."""
    rng = np.random.default_rng(3)
    x = np.linspace(0, 10, 60)
    y = 0.02 * x + rng.normal(0, 1.5, 60)          # basically flat, very noisy
    tp = T.bootstrap_turning_point(x, y, n_boot=300)
    assert tp.get("well_located", False) is False


# ---------------------------------------------------------------------------
# clinical staging
# ---------------------------------------------------------------------------
def test_clinical_stage_splits_cognitively_normal_by_amyloid():
    df = pd.DataFrame(dict(cdrglob=[0, 0, 0.5, 1.0], z_pib=[0.1, 2.0, 0.2, 3.0]))
    cfg = dict(cdr_column="cdrglob", amyloid_column="z_pib", amyloid_positive_z=1.0,
               labels=["CN amyloid-", "Preclinical (CN amyloid+)", "MCI (CDR 0.5)",
                       "Dementia (CDR 1+)"])
    stages = list(T.clinical_stage(df, cfg))
    assert stages == ["CN amyloid-", "Preclinical (CN amyloid+)", "MCI (CDR 0.5)",
                      "Dementia (CDR 1+)"]


# ---------------------------------------------------------------------------
# linkage
# ---------------------------------------------------------------------------
@pytest.fixture
def linked_cfg(tmp_path):
    sleep = pd.DataFrame([
        dict(dem_sid=i, redcap_event_name="baseline_arm_1", mapid=f"{90000 + i * 7:05d}")
        for i in range(1, 21)])
    p = tmp_path / "sleep_IDs.csv"
    sleep.to_csv(p, index=False)
    cfg = load_config()
    cfg.data["linkage"]["sleep_ids_csv"] = str(p)
    return cfg, sleep


def test_linkage_sp_code_maps_through_the_crosswalk(linked_cfg):
    cfg, sleep = linked_cfg
    codes = [f"SP{i:03d}" for i in range(1, 11)]
    res = resolve_linkage(codes, cfg, quiet=True)
    assert res.match_rate == 100.0
    assert res.mapping["SP001"] == sleep.loc[sleep.dem_sid == 1, "mapid"].iloc[0]
    assert len(set(res.mapping.values())) == len(codes), "no two codes may collide"


def test_linkage_handles_a_direct_mapid(linked_cfg):
    cfg, sleep = linked_cfg
    codes = list(sleep["mapid"].astype(str))[:8]
    res = resolve_linkage(codes, cfg, quiet=True)
    assert res.strategy == "direct_mapid"
    assert res.match_rate == 100.0


def test_linkage_explorer_ranks_the_right_strategy(linked_cfg):
    cfg, _ = linked_cfg
    df = explore_linkage([f"SP{i:03d}" for i in range(1, 11)], cfg)
    assert df.iloc[0]["strategy"] in {"sleep_id", "sleep_id_padded"}
    assert df.iloc[0]["match_pct"] == 100.0
    assert int(df.iloc[0]["collisions"]) == 0


def test_linkage_reports_a_scheme_it_cannot_resolve(linked_cfg):
    cfg, _ = linked_cfg
    res = resolve_linkage(["XQ-AA", "XQ-BB", "XQ-CC"], cfg, quiet=True)
    assert res.match_rate == 0.0
    assert res.warnings, "an unresolvable linkage must warn rather than pass silently"


def test_sleep_id_crosswalk_reads_a_bom_file(tmp_path):
    """The real ADRC exports carry a UTF-8 BOM, which renames the first column."""
    p = tmp_path / "sleep_IDs.csv"
    p.write_bytes("﻿dem_sid,redcap_event_name,mapid\n1,baseline_arm_1,95136\n"
                  .encode("utf-8"))
    out = load_sleep_ids(p)
    assert list(out.columns) == ["sleep_id", "mapid", "event"]
    assert out.iloc[0]["sleep_id"] == "1" and out.iloc[0]["mapid"] == "95136"


# ---------------------------------------------------------------------------
# the cohort join
# ---------------------------------------------------------------------------
def test_nearest_visit_is_chosen_and_the_gap_recorded(tmp_path):
    from adrc_aperiodic.cohort import match_visits
    from adrc_aperiodic.linkage import LinkResult
    cfg = load_config()
    master = pd.DataFrame([dict(subject_id="SP001_N1", participant="SP001", night="1",
                                recording_start_date="2024-06-15")])
    adrc = pd.DataFrame([
        dict(mapid="90007", visit_date=pd.Timestamp("2021-01-01"), z_pib=0.1),
        dict(mapid="90007", visit_date=pd.Timestamp("2024-08-01"), z_pib=2.5),
    ])
    link = LinkResult(strategy="sleep_id", mapping={"SP001": "90007"}, matched=["SP001"])
    out = match_visits(master, adrc, link, cfg)
    assert len(out) == 1
    assert out.iloc[0]["z_pib"] == 2.5, "the NEAREST visit must win, not the first"
    assert float(out.iloc[0]["visit_gap_years"]) < 0.2


def test_a_visit_outside_the_window_is_dropped(tmp_path):
    from adrc_aperiodic.cohort import match_visits
    from adrc_aperiodic.linkage import LinkResult
    cfg = load_config()
    cfg.data["cohort"]["match_window_years"] = 1.0
    master = pd.DataFrame([dict(subject_id="SP001_N1", participant="SP001", night="1",
                                recording_start_date="2024-06-15")])
    adrc = pd.DataFrame([dict(mapid="90007", visit_date=pd.Timestamp("2015-01-01"),
                              z_pib=0.1)])
    link = LinkResult(strategy="sleep_id", mapping={"SP001": "90007"}, matched=["SP001"])
    assert match_visits(master, adrc, link, cfg).empty


# ---------------------------------------------------------------------------
# end to end: does the pipeline find a biphasic pattern that was planted in the signals?
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def planted_cohort(tmp_path_factory):
    d = tmp_path_factory.mktemp("adrc")
    generate_adrc_cohort(d, n_participants=30, hours=1.0, seed=5, biphasic_amplitude=0.45)
    return d


def test_trajectory_recovers_a_planted_biphasic(planted_cohort):
    from adrc_aperiodic.batch import run_batch
    cfg = load_config()
    cfg.data["io"]["input_dir"] = str(planted_cohort)
    cfg.data["io"]["output_dir"] = str(planted_cohort / "out")
    cfg.data["linkage"]["sleep_ids_csv"] = str(planted_cohort / "sleep_IDs.csv")
    cfg.data["cohort"]["adrc_table_csv"] = str(planted_cohort / "ADRC_eeg.csv")
    cfg.data["performance"]["n_jobs"] = 2
    for k in ("dose_test", "reliability_analysis", "night_sweep", "thirds_of_night"):
        cfg.data["analysis"][k] = False
    cfg.data["fooof"]["secondary_freq_range"] = None
    cfg.data["stats"]["min_clean_minutes"] = 0.5
    cfg.data["trajectory"]["min_n"] = 12
    cfg.data["trajectory"]["bootstrap_n"] = 200

    outputs = run_batch(cfg=cfg)
    traj = pd.read_csv(outputs["stats_trajectory"])

    n2 = traj[(traj.sleep_stage == "N2") & (traj.axis == "z_pib")]
    assert len(n2) == 1, "N2 vs amyloid should have been tested"
    row = n2.iloc[0]
    assert bool(row["supports_biphasic"]), "the planted U in N2 was not recovered"
    assert str(row["two_lines_shape"]).startswith("U"), row["two_lines_shape"]
    # the U was planted with its minimum at z_pib = 1.5
    assert 0.7 < float(row["turning_point"]) < 2.4, row["turning_point"]

    w = traj[(traj.sleep_stage == "W") & (traj.axis == "z_pib")]
    if len(w):
        assert not bool(w.iloc[0]["supports_biphasic"]), (
            "no relationship was planted in wake, so none should be found")


def test_report_and_analysis_table_are_written(planted_cohort):
    out = planted_cohort / "out"
    assert (out / "analysis_table_with_participant_data.csv").exists()
    adf = pd.read_csv(out / "analysis_table_with_participant_data.csv")
    assert {"mapid", "stage", "exponent", "z_pib", "visit_gap_years"} <= set(adf.columns)
    report = (out / "cohort_report.html").read_text()
    assert "biphasic hypothesis" in report
    assert "Simonsohn" in report, "the report must say why a quadratic p-value isn't enough"
