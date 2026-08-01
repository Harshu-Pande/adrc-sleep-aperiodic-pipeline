"""Tests for the participant-characteristics side: linkage, the cohort join, and the
disease-trajectory analyses.

The ones that matter most:

* ``test_directional_prediction_is_not_just_a_p_value`` - the primary claim of the study
  is a *replication of a direction*, not "we found a significant effect". A significant
  effect the wrong way round is evidence against the paper, and the code has to say so.
* ``test_two_lines_rejects_a_monotone_curve`` - the whole reason the two-lines test is
  implemented. A monotone-but-flattening relationship produces a wildly significant
  quadratic term; if that ever counted as biphasic, the exploratory hypothesis would be
  unfalsifiable.
* ``test_early_stage_cohort_cannot_address_two_phases`` - an ADRC sleep cohort is mostly
  cognitively normal and early MCI, exactly like the reference cohort. The pipeline must
  say up front that such a cohort cannot see a second limb, so that a null biphasic
  result is never read as evidence against the hypothesis.
* ``test_pipeline_recovers_the_planted_direction`` - end to end, on signals generated
  with a known monotone amyloid effect, the pipeline has to find it in the stage it was
  planted in, with the right sign, and not in the stage it wasn't.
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
# the sign convention, which is the easiest thing in this project to get wrong
# ---------------------------------------------------------------------------
def _frame(n=60, beta=-0.15, seed=0):
    """A cohort where more amyloid means a LOWER exponent - the paper's direction."""
    rng = np.random.default_rng(seed)
    pib = rng.uniform(-1, 4, n)
    return pd.DataFrame(dict(
        mapid=[f"m{i:03d}" for i in range(n)], stage="N2",
        z_pib=pib, exponent=1.6 + beta * pib + rng.normal(0, 0.12, n),
        slope=-(1.6 + beta * pib), visitage=rng.uniform(60, 90, n),
        SEX=rng.choice(["M", "F"], n), EDUC=rng.integers(10, 21, n)))


def test_slope_is_the_negative_of_the_exponent():
    """Ranasinghe reports slope, we report exponent. If these ever drift apart, every
    directional claim in the report silently inverts."""
    r = T.test_marker(_frame(), "N2",
                      {"column": "z_pib", "label": "Amyloid", "expect_exponent": "-"},
                      covariates=["visitage"], min_n=20)
    assert r["adjusted_beta_slope"] == pytest.approx(-r["adjusted_beta_exponent"], abs=1e-6)


def test_directional_prediction_is_not_just_a_p_value():
    """Same p-value, opposite sign: one replicates the paper and one refutes it."""
    marker = {"column": "z_pib", "label": "Amyloid", "expect_exponent": "-"}
    agrees = T.test_marker(_frame(beta=-0.15), "N2", marker, ["visitage"], min_n=20)
    opposes = T.test_marker(_frame(beta=+0.15), "N2", marker, ["visitage"], min_n=20)

    assert agrees["adjusted_p"] < 0.001 and opposes["adjusted_p"] < 0.001
    assert agrees["direction_matches_prediction"] is True
    assert opposes["direction_matches_prediction"] is False, (
        "a highly significant effect in the WRONG direction must not be reported as "
        "replicating the paper")
    assert "flatter" in agrees["interpretation"] or "excitab" in agrees["interpretation"]


def test_a_marker_missing_from_the_table_is_skipped_not_fabricated():
    r = T.test_marker(_frame(), "N2",
                      {"column": "FDG", "label": "FDG", "expect_exponent": "+"},
                      ["visitage"], min_n=20)
    assert "note" in r and "adjusted_beta_exponent" not in r


def test_too_few_participants_refuses_to_test():
    r = T.test_marker(_frame(n=8), "N2",
                      {"column": "z_pib", "label": "Amyloid", "expect_exponent": "-"},
                      ["visitage"], min_n=20)
    assert "note" in r and "adjusted_p" not in r


def test_one_row_per_participant_never_double_counts_a_person():
    """Two nights and two visits from one person is one data point, not four."""
    df = pd.DataFrame(dict(mapid=["a"] * 4 + ["b"] * 2, stage="N2",
                           exponent=[1.0, 2.0, 3.0, 4.0, 1.0, 3.0], z_pib=1.0))
    out = T.one_row_per_participant(df, "N2", ["z_pib", "exponent"])
    assert len(out) == 2
    assert float(out.loc[out.mapid == "a", "exponent"].iloc[0]) == 2.5


# ---------------------------------------------------------------------------
# the group analyses the paper ran
# ---------------------------------------------------------------------------
def test_group_comparison_reads_the_direction_out_loud():
    rng = np.random.default_rng(3)
    df = pd.DataFrame(dict(
        mapid=[f"m{i}" for i in range(40)], stage="N2",
        cdrglob=[0.0] * 20 + [0.5] * 20,
        exponent=np.r_[rng.normal(1.6, 0.1, 20), rng.normal(1.3, 0.1, 20)]))
    df["slope"] = -df["exponent"]
    r = T.group_comparison(df, "N2", "cdrglob", covariates=[])
    assert r["p_value"] < 0.01
    assert r["mean_difference_exponent"] > 0        # unimpaired steeper
    assert "excitable" in r["interpretation"]


def test_cognition_quartiles_orders_worst_to_best():
    rng = np.random.default_rng(4)
    mmse = np.r_[np.repeat([20, 24, 27, 30], 8)]
    df = pd.DataFrame(dict(mapid=[f"m{i}" for i in range(32)], stage="N2", MMSE=mmse,
                           exponent=1.0 + 0.02 * mmse + rng.normal(0, 0.05, 32)))
    r = T.mmse_quartiles(df, "N2", "MMSE")
    means = r["group_mean_exponent"]
    assert len(means) == 4
    assert means["Q1 (worst)"] < means["Q4 (best)"], (
        "the worst-cognition quartile was planted as the flattest")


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
# clinical staging and whether the cohort can even address two phases
# ---------------------------------------------------------------------------
LABELS = ["CN amyloid-", "Preclinical (CN amyloid+)", "MCI (CDR 0.5)", "Dementia (CDR 1+)"]
STAGE_CFG = dict(cdr_column="cdrglob", amyloid_column="z_pib", amyloid_positive_z=1.0,
                 labels=LABELS)


def test_clinical_stage_splits_cognitively_normal_by_amyloid():
    df = pd.DataFrame(dict(cdrglob=[0, 0, 0.5, 1.0], z_pib=[0.1, 2.0, 0.2, 3.0]))
    assert list(T.clinical_stage(df, STAGE_CFG)) == LABELS


def test_early_stage_cohort_cannot_address_two_phases():
    """The realistic case, and the one most likely to be misread. An ADRC sleep cohort
    with nobody at the late end has only one limb in it - the pipeline must say that
    plainly instead of returning a null that looks like a refutation."""
    df = pd.DataFrame(dict(mapid=[f"m{i}" for i in range(30)],
                           clinical_stage=[LABELS[0]] * 15 + [LABELS[1]] * 15))
    cov = T.stage_coverage(df, LABELS)
    assert cov["verdict"] == "cannot address a two-phase model"
    assert "not evidence" in cov["reason"].lower() or "NOT evidence" in cov["reason"]


def test_a_cohort_spanning_the_continuum_can_address_two_phases():
    df = pd.DataFrame(dict(mapid=[f"m{i}" for i in range(48)],
                           clinical_stage=sum(([l] * 12 for l in LABELS), [])))
    assert T.stage_coverage(df, LABELS)["verdict"] == "can address a two-phase model"


def test_a_mostly_early_cohort_is_called_weak_not_conclusive():
    df = pd.DataFrame(dict(
        mapid=[f"m{i}" for i in range(38)],
        clinical_stage=[LABELS[0]] * 15 + [LABELS[1]] * 15 + [LABELS[2]] * 6
                       + [LABELS[3]] * 2))
    assert T.stage_coverage(df, LABELS)["verdict"] == "weak for a two-phase model"


def test_biphasic_runs_on_stage_rank_not_on_amyloid():
    """Amyloid plateaus, so a U in amyloid is not evidence of a two-phase trajectory.
    The exploratory test must be reported against the ordered clinical stage."""
    rng = np.random.default_rng(7)
    ranks = np.repeat([0, 1, 2, 3], 15)
    df = pd.DataFrame(dict(
        mapid=[f"m{i}" for i in range(60)], stage="N2",
        clinical_stage=[LABELS[r] for r in ranks],
        exponent=1.5 + 0.25 * ((ranks - 1.5) ** 2 / 2.25 - 0.5) + rng.normal(0, 0.06, 60)))
    r = T.biphasic_on_stage(df, "N2", LABELS, min_n=20, n_boot=300)
    assert r["axis"].startswith("clinical stage")
    assert r["two_lines"]["shape"].startswith("U")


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
    master = pd.DataFrame([dict(subject_id="SP001_V1_N1", participant="SP001", night="1",
                                recording_start_date="2024-06-15", visit="1")])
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
    master = pd.DataFrame([dict(subject_id="SP001_V1_N1", participant="SP001", night="1",
                                recording_start_date="2024-06-15", visit="1")])
    adrc = pd.DataFrame([dict(mapid="90007", visit_date=pd.Timestamp("2015-01-01"),
                              z_pib=0.1)])
    link = LinkResult(strategy="sleep_id", mapping={"SP001": "90007"}, matched=["SP001"])
    assert match_visits(master, adrc, link, cfg).empty


# ---------------------------------------------------------------------------
# end to end: does the pipeline recover a relationship planted in the signals?
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def planted_cohort(tmp_path_factory):
    """A cohort spanning the continuum with a monotone amyloid effect planted in N2,
    in the paper's direction (more amyloid -> lower exponent -> flatter -> more
    excitable), plus enough late-stage participants for the coverage check to pass."""
    d = tmp_path_factory.mktemp("adrc")
    generate_adrc_cohort(d, n_participants=32, hours=1.0, seed=5,
                         marker_beta=-0.18, biphasic_amplitude=0.0,
                         late_stage_fraction=0.25, effect_stage="N2")
    return d


@pytest.fixture(scope="module")
def planted_outputs(planted_cohort):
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
    return run_batch(cfg=cfg)


def test_pipeline_recovers_the_planted_direction(planted_outputs):
    traj = pd.read_csv(planted_outputs["stats_pathology_markers"])
    n2 = traj[(traj.sleep_stage == "N2") & (traj.marker == "z_pib")]
    assert len(n2) == 1, "N2 vs amyloid should have been tested"
    row = n2.iloc[0]
    assert float(row["adjusted_beta_exponent"]) < 0, (
        "a NEGATIVE exponent beta was planted - more amyloid, flatter slope - and that "
        "is the direction the paper predicts")
    assert float(row["adjusted_beta_slope"]) > 0, "the slope column must be the mirror"
    assert row["predicted"] == "-" and row["observed"] == "-"
    assert bool(row["matches_prediction"])
    assert float(row["adjusted_p_raw"]) < 0.05
    assert bool(row["significant_and_predicted"]), (
        "significant AND in the predicted direction is the claim being made")


def test_no_relationship_is_invented_in_a_stage_without_one(planted_outputs):
    traj = pd.read_csv(planted_outputs["stats_pathology_markers"])
    w = traj[(traj.sleep_stage == "W") & (traj.marker == "z_pib")]
    if len(w) and pd.notna(w.iloc[0].get("adjusted_p_corrected")):
        assert float(w.iloc[0]["adjusted_p_corrected"]) > 0.05, (
            "nothing was planted in wake, so nothing should survive correction there")


def test_report_states_the_sign_convention_and_the_coverage(planted_cohort,
                                                            planted_outputs):
    out = planted_cohort / "out"
    adf = pd.read_csv(out / "analysis_table_with_participant_data.csv")
    assert {"mapid", "stage", "exponent", "slope", "z_pib", "visit_gap_years"} <= set(adf.columns)

    report = (out / "cohort_report.html").read_text()
    assert "Ranasinghe" in report
    assert "Sign convention" in report, (
        "the report must state which way round the exponent reads, or every directional "
        "claim in it is ambiguous")
    assert "Simonsohn" in report, "the report must say why a quadratic p-value isn't enough"
    assert ("cannot address a two-phase model" in report
            or "weak for a two-phase model" in report
            or "can address a two-phase model" in report), (
        "the biphasic section must be preceded by a statement of whether this cohort "
        "could see two phases at all")
