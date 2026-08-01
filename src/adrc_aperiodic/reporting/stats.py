"""Cohort statistics chosen for THIS study's questions.

1. Does the exponent differ **by sleep stage**?  -> participant-level repeated-measures
   comparison across stages (Friedman + Holm-corrected pairwise Wilcoxon).
2. Does it **drift across the night**?           -> per-night slope of the sweep blocks,
   tested against zero; plus an early/middle/late thirds contrast.
3. **How much sleep is enough?**                 -> split-half reliability and adjacent-
   duration ICC as a function of accumulated clean sleep, plus per-night settling points.
4. Is it **reliable across nights**?             -> ICC(2,1) across a participant's nights.
5. Does it track **Alzheimer's biomarkers and cognition**? -> join to the participant
   table and test the exponent against every biomarker / group variable, per stage.
6. Does the answer depend on the **fit band**?   -> primary vs sensitivity-band agreement.

Everything degrades gracefully on small or incomplete cohorts: an analysis that cannot
be run returns a note explaining what was missing rather than crashing the batch.

THE STATISTICAL RULE OF THIS CODEBASE: every group-level test aggregates to **one value
per participant first**. A participant may contribute several nights; treating those as
independent subjects inflates significance.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

try:
    from scipy import stats as _sps
except Exception:                       # pragma: no cover
    _sps = None


# ---------------------------------------------------------------------------
# shared helpers
# ---------------------------------------------------------------------------
def _num(series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce")


def _ok(master: pd.DataFrame) -> pd.DataFrame:
    """Only successfully-processed nights."""
    if master is None or master.empty:
        return pd.DataFrame()
    d = master.copy()
    if "status" in d.columns:
        d = d[d["status"].astype(str) != "error"]
    return d


def _describe(values) -> Dict[str, Any]:
    v = np.asarray(values, dtype=float)
    v = v[np.isfinite(v)]
    if len(v) == 0:
        return dict(n=0, mean="", sd="", median="", iqr="", min="", max="")
    q1, q3 = np.percentile(v, [25, 75])
    return dict(n=int(len(v)), mean=round(float(np.mean(v)), 4),
                sd=round(float(np.std(v, ddof=1)) if len(v) > 1 else 0.0, 4),
                median=round(float(np.median(v)), 4), iqr=round(float(q3 - q1), 4),
                min=round(float(np.min(v)), 4), max=round(float(np.max(v)), 4))


def _holm(pvals: Sequence[float]) -> List[float]:
    p = [float(x) if np.isfinite(x) else 1.0 for x in pvals]
    k = len(p)
    order = np.argsort(p)
    out = [1.0] * k
    for rank, idx in enumerate(order):
        out[idx] = min(1.0, p[idx] * (k - rank))
    for i in range(1, k):
        if out[order[i]] < out[order[i - 1]]:
            out[order[i]] = out[order[i - 1]]
    return out


def _fdr(pvals: Sequence[float]) -> List[float]:
    """Benjamini-Hochberg adjusted p-values."""
    p = np.array([float(x) if np.isfinite(x) else 1.0 for x in pvals])
    k = len(p)
    order = np.argsort(p)
    adj = np.empty(k)
    prev = 1.0
    for rank in range(k - 1, -1, -1):
        idx = order[rank]
        prev = min(prev, p[idx] * k / (rank + 1))
        adj[idx] = min(1.0, prev)
    return list(adj)


def correct(pvals: Sequence[float], method: Optional[str]) -> List[float]:
    if not pvals:
        return []
    m = str(method or "none").lower()
    if m == "holm":
        return _holm(pvals)
    if m == "fdr":
        return _fdr(pvals)
    return [float(p) for p in pvals]


def _icc_2_1(matrix: np.ndarray) -> Optional[float]:
    """ICC(2,1): two-way random effects, single measurement, absolute agreement.
    ``matrix`` = subjects x raters, complete (no NaN)."""
    matrix = np.asarray(matrix, dtype=float)
    if matrix.ndim != 2:
        return None
    n, k = matrix.shape
    if n < 2 or k < 2:
        return None
    grand = matrix.mean()
    ss_total = ((matrix - grand) ** 2).sum()
    ss_row = k * ((matrix.mean(axis=1) - grand) ** 2).sum()
    ss_col = n * ((matrix.mean(axis=0) - grand) ** 2).sum()
    ss_err = ss_total - ss_row - ss_col
    df_row, df_col, df_err = n - 1, k - 1, (n - 1) * (k - 1)
    if df_err <= 0:
        return None
    msr, msc, mse = ss_row / df_row, ss_col / df_col, ss_err / df_err
    denom = msr + (k - 1) * mse + (k / n) * (msc - mse)
    if denom == 0:
        return None
    return float((msr - mse) / denom)


def _icc_ci(mat: np.ndarray, n_boot: int = 2000, seed: int = 0) -> Tuple[Any, Any]:
    """Bootstrap 95% CI for ICC by resampling subjects with replacement."""
    rng = np.random.default_rng(seed)
    n = mat.shape[0]
    if n < 3:
        return ("", "")
    vals = []
    for _ in range(n_boot):
        v = _icc_2_1(mat[rng.integers(0, n, n)])
        if v is not None and np.isfinite(v):
            vals.append(v)
    if len(vals) < 20:
        return ("", "")
    lo, hi = np.percentile(vals, [2.5, 97.5])
    return (round(float(lo), 3), round(float(hi), 3))


def _icc_label(icc: Optional[float]) -> str:
    if icc is None:
        return ""
    if icc < 0.5:
        return "poor reliability"
    if icc < 0.75:
        return "moderate reliability"
    if icc < 0.9:
        return "good reliability"
    return "excellent reliability"


# ---------------------------------------------------------------------------
# the long stage table - the backbone of every stage analysis
# ---------------------------------------------------------------------------
def long_stage_table(master: pd.DataFrame, stage_order: Sequence[str],
                     min_clean_minutes: float = 0.0) -> pd.DataFrame:
    """Turn the wide master CSV into one row per (night, stage).

    Also applies the inclusion rule: a (night, stage) cell with less than
    ``min_clean_minutes`` of clean data is dropped, because an exponent fitted on two
    minutes of N3 is not the same measurement as one fitted on forty.
    """
    d = _ok(master)
    if d.empty:
        return pd.DataFrame()
    stages = [str(s).upper() for s in stage_order] or ["W", "N1", "N2", "N3", "R"]
    # Include any stage column present but not listed in stage_order, so a scorer label
    # we didn't anticipate is never silently lost. The underscore filter keeps this from
    # picking up the derived columns (N2_alt_exponent, W_early_exponent, ...) as if they
    # were stages of their own.
    extra = sorted({c[:-len("_exponent")] for c in d.columns
                    if c.endswith("_exponent")
                    and "_" not in c[:-len("_exponent")]
                    and c[:-len("_exponent")] not in {"AVERAGE", "PRIMARY"}}
                   - set(stages))
    rows = []
    for _, rec in d.iterrows():
        for stage in list(stages) + extra:
            exp = rec.get(f"{stage}_exponent", None)
            if exp is None or str(exp) == "" or pd.isna(exp):
                continue
            rows.append(dict(
                subject_id=rec.get("subject_id", ""), participant=rec.get("participant", ""),
                night=str(rec.get("night", "")), stage=stage,
                exponent=float(exp),
                # -exponent: the literature's convention, so a result can be read
                # against Ranasinghe et al. without mentally negating it.
                slope=-float(exp),
                offset=pd.to_numeric(rec.get(f"{stage}_offset"), errors="coerce"),
                r_squared=pd.to_numeric(rec.get(f"{stage}_r2"), errors="coerce"),
                alt_exponent=pd.to_numeric(rec.get(f"{stage}_alt_exponent"), errors="coerce"),
                clean_minutes=pd.to_numeric(rec.get(f"{stage}_clean_minutes"), errors="coerce"),
                pct_epochs_kept=pd.to_numeric(rec.get(f"{stage}_pct_epochs_kept"), errors="coerce"),
                drift_per_hour=pd.to_numeric(rec.get(f"{stage}_drift_per_hour"), errors="coerce"),
                drift_p=pd.to_numeric(rec.get(f"{stage}_drift_p"), errors="coerce"),
                early_exponent=pd.to_numeric(rec.get(f"{stage}_early_exponent"), errors="coerce"),
                middle_exponent=pd.to_numeric(rec.get(f"{stage}_middle_exponent"), errors="coerce"),
                late_exponent=pd.to_numeric(rec.get(f"{stage}_late_exponent"), errors="coerce"),
            ))
    long = pd.DataFrame(rows)
    if long.empty:
        return long
    n_before = len(long)
    if min_clean_minutes and min_clean_minutes > 0:
        keep = long["clean_minutes"].isna() | (long["clean_minutes"] >= float(min_clean_minutes))
        long = long[keep].reset_index(drop=True)
    long.attrs["n_cells_before_inclusion"] = n_before
    long.attrs["n_cells_after_inclusion"] = len(long)
    return long


def participant_stage_matrix(long: pd.DataFrame, stages: Sequence[str],
                             value: str = "exponent") -> pd.DataFrame:
    """One row per PARTICIPANT, one column per stage (their nights averaged).

    Listwise-complete, because the repeated-measures tests below need every
    participant to have every stage.
    """
    if long is None or long.empty:
        return pd.DataFrame()
    stages = [s for s in stages if s in set(long["stage"])]
    if not stages:
        return pd.DataFrame()
    sub = long[long["stage"].isin(stages)]
    piv = sub.pivot_table(index="participant", columns="stage", values=value, aggfunc="mean")
    piv = piv.reindex(columns=stages)
    return piv.dropna(axis=0, how="any")


# ---------------------------------------------------------------------------
# 1. quality / yield
# ---------------------------------------------------------------------------
def quality_summary(master: pd.DataFrame, long: pd.DataFrame) -> pd.DataFrame:
    rows = []
    d = _ok(master)
    if not d.empty:
        for col, label in [("pct_epochs_kept", "% epochs kept (whole night)"),
                           ("auto_bad_pct_of_night", "% of night marked bad by the raw scan"),
                           ("original_duration_h", "recording length (h)"),
                           ("hypnogram_coverage_pct", "% of recording that was scored")]:
            if col in d.columns:
                rows.append(dict(group="all nights", metric=label, **_describe(_num(d[col]))))
    if long is not None and not long.empty:
        for stage, g in long.groupby("stage"):
            for col, label in [("exponent", "aperiodic exponent"),
                               ("r_squared", "fit r^2"),
                               ("clean_minutes", "clean minutes"),
                               ("pct_epochs_kept", "% epochs kept")]:
                rows.append(dict(group=stage, metric=label, **_describe(g[col])))
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# 2. exponent by sleep stage  (the headline analysis)
# ---------------------------------------------------------------------------
def stage_comparison(long: pd.DataFrame, compare_stages: Sequence[str],
                     correction: Optional[str] = "holm") -> Dict[str, Any]:
    """Participant-level repeated-measures comparison of the exponent across stages."""
    if _sps is None:
        return dict(note="scipy is unavailable, so no statistical tests were run")
    stages = [str(s).upper() for s in compare_stages]
    pp = participant_stage_matrix(long, stages)
    if len(pp) < 3 or pp.shape[1] < 2:
        return dict(note=f"need >= 3 participants with all of {stages} "
                         f"(have {len(pp)} complete participant(s))",
                    matrix=pp)
    names = list(pp.columns)
    out: Dict[str, Any] = dict(
        stages=names, n_participants=int(len(pp)), matrix=pp,
        stage_means={s: round(float(pp[s].mean()), 4) for s in names},
        stage_sems={s: round(float(pp[s].std(ddof=1) / np.sqrt(len(pp))), 4) for s in names})

    if len(names) >= 3:
        try:
            stat, p = _sps.friedmanchisquare(*[pp[s].values for s in names])
            out.update(test="Friedman (participant-level, repeated measures)",
                       statistic=round(float(stat), 4), p_value=round(float(p), 5))
        except Exception as exc:
            out["note"] = f"Friedman failed: {exc}"
    else:
        try:
            w = _sps.wilcoxon(pp[names[0]].values, pp[names[1]].values)
            out.update(test="Wilcoxon signed-rank (two stages)",
                       statistic=round(float(w.statistic), 4),
                       p_value=round(float(w.pvalue), 5))
        except Exception as exc:
            out["note"] = f"Wilcoxon failed: {exc}"

    pairs = [(names[i], names[j]) for i in range(len(names)) for j in range(i + 1, len(names))]
    raw = []
    for a, b in pairs:
        diff = pp[a].values - pp[b].values
        try:
            w = _sps.wilcoxon(pp[a].values, pp[b].values)
            pv = float(w.pvalue)
        except Exception:
            pv = float("nan")
        sd = float(np.std(diff, ddof=1)) if len(diff) > 1 else 0.0
        raw.append(dict(pair=f"{a} vs {b}", mean_diff=round(float(np.mean(diff)), 4),
                        cohen_dz=round(float(np.mean(diff) / sd), 3) if sd > 0 else "",
                        p_raw=round(pv, 5) if np.isfinite(pv) else ""))
    adj = correct([r["p_raw"] if r["p_raw"] != "" else 1.0 for r in raw], correction)
    for r, a in zip(raw, adj):
        r["p_adjusted"] = round(float(a), 5)
        r["significant"] = bool(a < 0.05)
    out["posthoc"] = raw
    out["correction"] = str(correction or "none")
    return out


# ---------------------------------------------------------------------------
# 3. drift across the night
# ---------------------------------------------------------------------------
def night_drift(long: pd.DataFrame, correction: Optional[str] = "holm") -> Dict[str, Any]:
    """Is the per-night drift slope reliably different from zero, per stage?

    Each night contributes one slope (exponent units per hour) from its sweep blocks;
    those slopes are averaged within participant and then tested against zero.
    """
    if long is None or long.empty or "drift_per_hour" not in long.columns:
        return dict(note="no night-sweep slopes were computed (too little clean data per stage)")
    d = long.dropna(subset=["drift_per_hour"])
    if d.empty:
        return dict(note="no night-sweep slopes were computed (too little clean data per stage)")
    rows, pvals = [], []
    for stage, g in d.groupby("stage"):
        per_part = g.groupby("participant")["drift_per_hour"].mean().dropna()
        row = dict(stage=stage, n_participants=int(len(per_part)),
                   mean_slope_per_hour=round(float(per_part.mean()), 5),
                   sd=round(float(per_part.std(ddof=1)), 5) if len(per_part) > 1 else 0.0)
        p = float("nan")
        if _sps is not None and len(per_part) >= 3 and float(per_part.std(ddof=1)) > 0:
            try:
                w = _sps.wilcoxon(per_part.values)
                p = float(w.pvalue)
            except Exception:
                p = float("nan")
            row["test"] = "Wilcoxon signed-rank vs 0"
        row["p_raw"] = round(p, 5) if np.isfinite(p) else ""
        rows.append(row)
        pvals.append(p if np.isfinite(p) else 1.0)
    adj = correct(pvals, correction)
    for r, a in zip(rows, adj):
        r["p_adjusted"] = round(float(a), 5)
        r["significant"] = bool(a < 0.05)
    return dict(table=pd.DataFrame(rows), correction=str(correction or "none"))


def thirds_of_night(long: pd.DataFrame, stage: str) -> Dict[str, Any]:
    """Early / middle / late exponent for one stage, at the participant level."""
    if long is None or long.empty:
        return dict(note="no data")
    cols = ["early_exponent", "middle_exponent", "late_exponent"]
    g = long[long["stage"] == str(stage).upper()].dropna(subset=cols)
    if g.empty:
        return dict(note=f"no early/middle/late fits available for {stage} "
                         "(each third needs enough clean epochs)")
    pp = g.groupby("participant")[cols].mean().dropna()
    if len(pp) < 3:
        return dict(note=f"need >= 3 participants with all three thirds of {stage} "
                         f"(have {len(pp)})", matrix=pp)
    out = dict(stage=stage, n_participants=int(len(pp)), matrix=pp,
               means={c.replace("_exponent", ""): round(float(pp[c].mean()), 4) for c in cols},
               sems={c.replace("_exponent", ""): round(float(pp[c].std(ddof=1) /
                                                            np.sqrt(len(pp))), 4) for c in cols})
    if _sps is not None:
        try:
            stat, p = _sps.friedmanchisquare(*[pp[c].values for c in cols])
            out.update(test="Friedman (early vs middle vs late)",
                       statistic=round(float(stat), 4), p_value=round(float(p), 5))
        except Exception as exc:
            out["note"] = f"Friedman failed: {exc}"
    return out


# ---------------------------------------------------------------------------
# 4. reliability across nights
# ---------------------------------------------------------------------------
def night_retest(long: pd.DataFrame) -> pd.DataFrame:
    """ICC(2,1) across a participant's repeat NIGHTS, per stage.

    Many ADRC participants have a single night; in that case this returns a note
    rather than an ICC, and the cohort report says so plainly instead of implying a
    reliability estimate exists.
    """
    if long is None or long.empty:
        return pd.DataFrame()
    rows = []
    for stage, g in long.groupby("stage"):
        piv = g.pivot_table(index="participant", columns="night", values="exponent",
                            aggfunc="mean").dropna(axis=0, how="any")
        n_sub, k = piv.shape
        row = dict(stage=stage, n_participants_complete=int(n_sub), n_nights=int(k))
        if n_sub >= 2 and k >= 2:
            mat = piv.values.astype(float)
            icc = _icc_2_1(mat)
            row["ICC(2,1)"] = round(icc, 4) if icc is not None else ""
            lo, hi = _icc_ci(mat)
            row["ICC_95CI_low"], row["ICC_95CI_high"] = lo, hi
            a, b = piv.iloc[:, 0].values, piv.iloc[:, 1].values
            if _sps is not None and len(a) >= 3 and np.std(a) > 0 and np.std(b) > 0:
                r, p = _sps.pearsonr(a, b)
                row["pearson_r"], row["pearson_p"] = round(float(r), 4), round(float(p), 4)
            row["mean_abs_night_diff"] = round(float(np.mean(np.abs(a - b))), 4)
            row["note"] = _icc_label(icc)
        else:
            row["ICC(2,1)"] = ""
            row["note"] = "needs >= 2 participants with >= 2 scored nights"
        rows.append(row)
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# 5. how much sleep is enough
# ---------------------------------------------------------------------------
def _spearman_brown(r: float) -> float:
    if r <= -1:
        return -1.0
    return float(2.0 * r / (1.0 + r))


def _dose_curves(results: List[Any]) -> List[Dict[str, Any]]:
    curves = []
    for res in results:
        d = getattr(res, "duration_df", None)
        if d is None or getattr(d, "empty", True):
            continue
        meta = getattr(res, "metadata", None)
        curves.append(dict(participant=getattr(meta, "participant", ""),
                           night=getattr(meta, "night", ""),
                           df=d.sort_values("clean_minutes")))
    return curves


def reliability_by_duration(results: List[Any], split_half_target: float = 0.90,
                            icc_target: float = 0.75, grid_step_min: float = 1.0,
                            min_recordings: int = 4, min_n: int = 5) -> Dict[str, Any]:
    """Reliability of the exponent as a function of how much clean sleep is used.

    Two grounded curves, both against duration L:
      * split-half (odd vs even epochs) internal consistency, Spearman-Brown corrected;
      * between-night test-retest ICC(2,1) where a participant has more than one night;
    plus the shortest L at which each target is met. This is the rigorous answer to
    "could a short recording replace a full night?".
    """
    curves = _dose_curves(results)
    if len(curves) < min_recordings:
        return dict(note=f"need >= {min_recordings} recordings with a dose curve "
                         f"(have {len(curves)})", curve=pd.DataFrame())

    max_minutes = max(float(c["df"]["clean_minutes"].max()) for c in curves)
    grid = np.arange(grid_step_min, max_minutes + 1e-6, grid_step_min)

    def _at(df: pd.DataFrame, col: str, L: float) -> Optional[float]:
        x = df["clean_minutes"].values.astype(float)
        if L > x.max() + 1e-6 or L < x.min() - 1e-6:
            return None
        y = pd.to_numeric(df[col], errors="coerce").values
        ok = np.isfinite(y)
        if ok.sum() < 2:
            return None
        return float(np.interp(L, x[ok], y[ok]))

    rows = []
    for L in grid:
        odd, even, by_participant, errs = [], [], {}, []
        for c in curves:
            df = c["df"]
            eo, ee = _at(df, "exponent_odd", L), _at(df, "exponent_even", L)
            ea = _at(df, "exponent_all", L)
            if eo is not None and ee is not None:
                odd.append(eo)
                even.append(ee)
            if ea is not None:
                by_participant.setdefault(str(c["participant"]), {})[str(c["night"])] = ea
                full = _at(df, "exponent_all", float(df["clean_minutes"].max()))
                if full is not None:
                    errs.append(abs(ea - full))
        sh = ""
        if len(odd) >= min_recordings and np.std(odd) > 0 and np.std(even) > 0 and _sps is not None:
            sh = round(_spearman_brown(float(_sps.pearsonr(odd, even)[0])), 4)
        two = [list(v.values())[:2] for v in by_participant.values() if len(v) >= 2]
        icc, n_icc = "", len(two)
        if n_icc >= min_recordings:
            v = _icc_2_1(np.array(two, dtype=float))
            icc = round(v, 4) if v is not None else ""
        rows.append(dict(minutes=round(float(L), 2),
                         split_half_reliability=sh, n_split_half=len(odd),
                         test_retest_icc=icc, n_icc=n_icc,
                         mean_abs_error_to_full=round(float(np.mean(errs)), 4) if errs else ""))
    curve = pd.DataFrame(rows)

    def _first_at_least(col: str, ncol: str, target: float) -> Any:
        sub = curve[pd.to_numeric(curve[ncol], errors="coerce") >= min_n]
        sub = sub[pd.to_numeric(sub[col], errors="coerce") >= target]
        return float(sub["minutes"].iloc[0]) if len(sub) else ""

    def _max(col: str, ncol: str) -> Any:
        sub = pd.to_numeric(curve[pd.to_numeric(curve[ncol], errors="coerce") >= min_n][col],
                            errors="coerce").dropna()
        return round(float(sub.max()), 4) if len(sub) else ""

    return dict(
        curve=curve, split_half_target=split_half_target, icc_target=icc_target, min_n=min_n,
        minutes_for_split_half=_first_at_least("split_half_reliability", "n_split_half",
                                               split_half_target),
        minutes_for_good_icc=_first_at_least("test_retest_icc", "n_icc", icc_target),
        max_split_half=_max("split_half_reliability", "n_split_half"),
        max_icc=_max("test_retest_icc", "n_icc"),
        n_recordings=len(curves))


def _duration_matrix(results: List[Any], step_min: float = 1.0):
    """Interpolate every dose curve onto a common minute grid."""
    curves, max_min = [], 0.0
    for res in results:
        d = getattr(res, "duration_df", None)
        meta = getattr(res, "metadata", None)
        if d is None or getattr(d, "empty", True) or "exponent_all" not in d.columns:
            continue
        d = d.dropna(subset=["exponent_all"]).sort_values("clean_minutes")
        if len(d) < 2:
            continue
        x = d["clean_minutes"].values.astype(float)
        y = pd.to_numeric(d["exponent_all"], errors="coerce").values.astype(float)
        curves.append((meta, x, y))
        max_min = max(max_min, float(x.max()))
    if not curves or max_min < step_min:
        return None
    grid = np.arange(step_min, max_min + 1e-9, step_min)
    rows = []
    for meta, x, y in curves:
        vals = np.full(len(grid), np.nan)
        ok = np.isfinite(y)
        for i, L in enumerate(grid):
            if x.min() - 1e-9 <= L <= x.max() + 1e-9 and ok.sum() >= 2:
                vals[i] = float(np.interp(L, x[ok], y[ok]))
        rows.append(dict(participant=getattr(meta, "participant", ""),
                         night=getattr(meta, "night", ""), values=vals))
    return grid, rows


def adjacent_duration_icc(results: List[Any], step_min: float = 1.0,
                          icc_target: float = 0.75, min_n: int = 5) -> Dict[str, Any]:
    """ICC between adjacent cumulative durations (1 vs 2 min, 2 vs 3 min, ...).

    As the estimate stops changing, this approaches 1. Note carefully what it means:
    it measures whether recordings keep the same RANK ORDER as data accumulates, not
    whether each individual value has stopped moving.
    """
    dm = _duration_matrix(results, step_min)
    if dm is None:
        return dict(note="no dose curves available", curve=pd.DataFrame())
    grid, rows = dm
    M = np.array([r["values"] for r in rows])
    out_rows = []
    for i in range(len(grid) - 1):
        a, b = M[:, i], M[:, i + 1]
        mask = np.isfinite(a) & np.isfinite(b)
        if mask.sum() >= min_n:
            icc = _icc_2_1(np.column_stack([a[mask], b[mask]]))
            out_rows.append(dict(minutes=round(float(grid[i + 1]), 2),
                                 icc=round(icc, 4) if icc is not None else np.nan,
                                 n=int(mask.sum())))
    curve = pd.DataFrame(out_rows)
    minutes_to_stable = ""
    if not curve.empty:
        vals = pd.to_numeric(curve["icc"], errors="coerce").values
        mins = curve["minutes"].values
        for i in range(len(vals)):
            if np.all(vals[i:] >= icc_target):
                minutes_to_stable = float(mins[i])
                break
    return dict(curve=curve, icc_target=icc_target,
                minutes_to_stable_icc=minutes_to_stable, step_min=step_min)


def group_exponent_by_duration(results: List[Any], step_min: float = 1.0) -> Dict[str, Any]:
    """Group-mean exponent (+- SEM) at each cumulative duration."""
    dm = _duration_matrix(results, step_min)
    if dm is None:
        return dict(note="no dose curves available")
    grid, rows = dm
    M = np.array([r["values"] for r in rows])
    out = []
    for i, L in enumerate(grid):
        col = M[:, i]
        col = col[np.isfinite(col)]
        if len(col):
            out.append(dict(minutes=round(float(L), 2), mean=round(float(col.mean()), 4),
                            sem=round(float(col.std(ddof=1) / np.sqrt(len(col))), 4)
                            if len(col) > 1 else 0.0, n=int(len(col))))
    return dict(overall=pd.DataFrame(out))


def settling_sensitivity(results: List[Any], tolerances=(0.05, 0.03, 0.02)) -> Dict[str, Any]:
    """Minutes needed to settle within various tolerances of the full-night value.

    Reported across tolerances rather than at one threshold, because "settled" is a
    judgment call and a loose tolerance declares victory almost immediately while the
    curve is still visibly climbing.
    """
    curves = [getattr(r, "duration_df", None) for r in results]
    curves = [c for c in curves if c is not None and not getattr(c, "empty", True)
              and "exponent_all" in c.columns]
    if not curves:
        return dict(note="no dose curves available")

    def _settle(df, tol):
        df = df.dropna(subset=["exponent_all"]).sort_values("clean_minutes")
        if len(df) < 2:
            return None
        vals = df["exponent_all"].values.astype(float)
        mins = df["clean_minutes"].values.astype(float)
        within = np.abs(vals - float(vals[-1])) <= float(tol)
        for i in range(len(within)):
            if np.all(within[i:]):
                return float(mins[i])
        return None

    rows = []
    for tol in tolerances:
        got = [v for v in (_settle(c, tol) for c in curves) if v is not None]
        rows.append(dict(tolerance=tol,
                         median_minutes=round(float(np.median(got)), 1) if got else "",
                         iqr_minutes=round(float(np.percentile(got, 75)
                                                 - np.percentile(got, 25)), 1) if len(got) > 1 else "",
                         n_settled=len(got), n_never=len(curves) - len(got)))
    return dict(table=pd.DataFrame(rows), n_recordings=len(curves))


def stabilization_summary(master: pd.DataFrame) -> Dict[str, Any]:
    d = _ok(master)
    if d.empty or "minutes_to_stabilize" not in d.columns:
        return dict(note="per-recording settling points were not computed")
    vals = _num(d["minutes_to_stabilize"]).dropna().values
    n_tot = int(len(d))
    out = dict(n_recordings=n_tot, n_stabilized=int(len(vals)),
               pct_stabilized=round(100.0 * len(vals) / n_tot, 1) if n_tot else 0.0)
    if len(vals):
        desc = _describe(vals)
        out.update({f"precise_minutes_{k}": v for k, v in desc.items()
                    if k in ("median", "iqr", "min", "max")})
    if "minutes_to_converge" in d.columns:
        cvals = _num(d["minutes_to_converge"]).dropna().values
        if len(cvals):
            cdesc = _describe(cvals)
            out.update({f"reach_full_value_minutes_{k}": v for k, v in cdesc.items()
                        if k in ("median", "iqr", "min", "max")})
    return out


# ---------------------------------------------------------------------------
# 6. biomarker / cognition linkage  -  where the study is headed
# ---------------------------------------------------------------------------
def _split_columns(df: pd.DataFrame, id_col: str,
                   biomarker_cols: Optional[Sequence[str]],
                   group_cols: Optional[Sequence[str]]) -> Tuple[List[str], List[str]]:
    """Decide which participant columns are continuous and which are grouping."""
    candidates = [c for c in df.columns if c != id_col]
    if biomarker_cols is not None or group_cols is not None:
        bio = [c for c in (biomarker_cols or []) if c in df.columns]
        grp = [c for c in (group_cols or []) if c in df.columns]
        return bio, grp
    bio, grp = [], []
    for c in candidates:
        vals = pd.to_numeric(df[c], errors="coerce")
        n_num = int(vals.notna().sum())
        n_uniq = int(df[c].astype(str).str.strip().replace("", np.nan).dropna().nunique())
        if n_num >= max(3, 0.7 * len(df)) and n_uniq > 4:
            bio.append(c)
        elif 2 <= n_uniq <= 6:
            grp.append(c)
    return bio, grp


def biomarker_analysis(long: pd.DataFrame, participants_csv: Optional[str],
                       id_col: str = "participant",
                       biomarker_cols: Optional[Sequence[str]] = None,
                       group_cols: Optional[Sequence[str]] = None,
                       correction: Optional[str] = "holm",
                       stages: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Join the participant table and test the exponent against every variable.

    One value per participant per stage (their nights averaged) - never one row per
    night, which would count the same person twice.

    Continuous variables get Pearson **and** Spearman (Spearman is the honest one at
    ADRC sample sizes and with skewed biomarkers like centiloid). Categorical variables
    get Mann-Whitney (2 groups) or Kruskal-Wallis (3+). Every p-value is adjusted
    across the whole family of tests, because "the exponent correlates with something"
    is exactly the claim multiplicity inflates.
    """
    if not participants_csv:
        return dict(note="no participant table provided - set stats.participants_csv to a "
                         "CSV of participant-level biomarker / cognition variables")
    try:
        demo = pd.read_csv(participants_csv, dtype=str, comment="#")
    except Exception as exc:
        return dict(note=f"could not read the participant table ({exc})")
    demo.columns = [str(c).strip() for c in demo.columns]
    id_col = str(id_col)
    match = {c.lower(): c for c in demo.columns}
    if id_col.lower() not in match:
        return dict(note=f"the participant table has no {id_col!r} column "
                         f"(found: {list(demo.columns)})")
    demo = demo.rename(columns={match[id_col.lower()]: "participant"})
    demo["participant"] = demo["participant"].astype(str).str.strip().str.upper()

    if long is None or long.empty:
        return dict(note="no exponents to link")
    ex = long.copy()
    ex["participant"] = ex["participant"].astype(str).str.strip().str.upper()
    if stages:
        ex = ex[ex["stage"].isin([str(s).upper() for s in stages])]
    per_part = ex.groupby(["participant", "stage"])["exponent"].mean().reset_index()

    merged = per_part.merge(demo, on="participant", how="inner")
    matched = sorted(set(merged["participant"]))
    unmatched_exp = sorted(set(per_part["participant"]) - set(demo["participant"]))
    unmatched_demo = sorted(set(demo["participant"]) - set(per_part["participant"]))
    if merged.empty:
        return dict(note="no participant id in the table matched any recording",
                    unmatched_recordings=unmatched_exp,
                    unmatched_table_rows=unmatched_demo)

    bio, grp = _split_columns(demo, "participant", biomarker_cols, group_cols)
    results: List[Dict[str, Any]] = []

    for stage, g in merged.groupby("stage"):
        for col in bio:
            d = g[["exponent", col]].copy()
            d[col] = pd.to_numeric(d[col], errors="coerce")
            d = d.dropna()
            if len(d) < 4 or float(d[col].std()) == 0 or _sps is None:
                continue
            r, p = _sps.pearsonr(d[col].values, d["exponent"].values)
            rho, prho = _sps.spearmanr(d[col].values, d["exponent"].values)
            results.append(dict(stage=stage, variable=col, kind="continuous", n=int(len(d)),
                                pearson_r=round(float(r), 4), pearson_p_raw=round(float(p), 5),
                                spearman_rho=round(float(rho), 4),
                                p_raw=round(float(prho), 5)))
        for col in grp:
            d = g[["exponent", col]].copy()
            d[col] = d[col].astype(str).str.strip()
            d = d[d[col] != ""]
            groups = [v["exponent"].values.astype(float) for _, v in d.groupby(col)
                      if len(v) >= 2]
            labels = [str(k) for k, v in d.groupby(col) if len(v) >= 2]
            if len(groups) < 2 or _sps is None:
                continue
            try:
                if len(groups) == 2:
                    stat, p = _sps.mannwhitneyu(groups[0], groups[1], alternative="two-sided")
                    test = "Mann-Whitney U"
                else:
                    stat, p = _sps.kruskal(*groups)
                    test = "Kruskal-Wallis"
            except Exception:
                continue
            results.append(dict(
                stage=stage, variable=col, kind="group", test=test,
                n=int(sum(len(x) for x in groups)),
                groups="; ".join(f"{lab}: n={len(x)}, mean={np.mean(x):.3f}"
                                 for lab, x in zip(labels, groups)),
                statistic=round(float(stat), 4), p_raw=round(float(p), 5)))

    if not results:
        return dict(note="the participant table matched, but no variable had enough "
                         "complete data to test",
                    n_matched=len(matched), matched=matched,
                    unmatched_recordings=unmatched_exp, unmatched_table_rows=unmatched_demo)

    adj = correct([r["p_raw"] for r in results], correction)
    for r, a in zip(results, adj):
        r["p_adjusted"] = round(float(a), 5)
        r["significant"] = bool(a < 0.05)
    table = pd.DataFrame(results).sort_values(["stage", "p_adjusted"])
    return dict(table=table, merged=merged, biomarker_columns=bio, group_columns=grp,
                n_matched=len(matched), matched=matched,
                unmatched_recordings=unmatched_exp, unmatched_table_rows=unmatched_demo,
                correction=str(correction or "none"), n_tests=len(results))


# ---------------------------------------------------------------------------
# 7. does the answer depend on the fit band?
# ---------------------------------------------------------------------------
def band_sensitivity(long: pd.DataFrame) -> Dict[str, Any]:
    """Agreement between the primary and sensitivity fit bands, per stage.

    A high correlation with a constant offset means the band changes the *number* but
    not the *ranking* - so any between-group conclusion survives the choice. A low
    correlation means the band choice is doing real work and must be pre-registered.
    """
    if long is None or long.empty or "alt_exponent" not in long.columns:
        return dict(note="no sensitivity band was configured (fooof.secondary_freq_range)")
    d = long.dropna(subset=["exponent", "alt_exponent"])
    if d.empty:
        return dict(note="no recording produced both fits")
    rows = []
    for stage, g in d.groupby("stage"):
        row = dict(stage=stage, n=int(len(g)),
                   primary_mean=round(float(g["exponent"].mean()), 4),
                   alt_mean=round(float(g["alt_exponent"].mean()), 4),
                   mean_difference=round(float((g["exponent"] - g["alt_exponent"]).mean()), 4))
        if _sps is not None and len(g) >= 4 and g["exponent"].std() > 0 and g["alt_exponent"].std() > 0:
            r, p = _sps.pearsonr(g["exponent"].values, g["alt_exponent"].values)
            row["pearson_r"] = round(float(r), 4)
            row["pearson_p"] = round(float(p), 5)
        rows.append(row)
    return dict(table=pd.DataFrame(rows))


# ---------------------------------------------------------------------------
# assemble
# ---------------------------------------------------------------------------
def compute_all(master: pd.DataFrame, results: List[Any], cfg_stats: Dict[str, Any],
                participants_csv: Optional[str] = None) -> Dict[str, Any]:
    stage_order = cfg_stats.get("stage_order") or ["W", "N1", "N2", "N3", "R"]
    compare = cfg_stats.get("compare_stages") or ["N2", "N3", "R"]
    primary_stage = str(cfg_stats.get("primary_stage", "N2")).upper()
    min_clean = float(cfg_stats.get("min_clean_minutes", 0.0) or 0.0)
    correction = cfg_stats.get("multiple_comparison_correction", "holm")
    icc_target = float(cfg_stats.get("reliability_icc_target", 0.75))
    sh_target = float(cfg_stats.get("reliability_split_half_target", 0.90))
    min_n = int(cfg_stats.get("reliability_min_n", 5))

    long = long_stage_table(master, stage_order, min_clean)
    inclusion = dict(
        min_clean_minutes=min_clean,
        n_stage_cells_before=long.attrs.get("n_cells_before_inclusion", 0) if not long.empty else 0,
        n_stage_cells_after=len(long),
        n_nights=int(len(_ok(master))),
        n_participants=int(long["participant"].nunique()) if not long.empty else 0)

    return dict(
        long=long,
        inclusion=inclusion,
        quality=quality_summary(master, long),
        stage_comparison=stage_comparison(long, compare, correction),
        stage_matrix=participant_stage_matrix(long, [s for s in stage_order
                                                     if s in set(long["stage"])] if not long.empty else []),
        night_drift=night_drift(long, correction),
        thirds=thirds_of_night(long, primary_stage),
        night_retest=night_retest(long),
        duration_reliability=reliability_by_duration(results, sh_target, icc_target, min_n=min_n),
        adjacent_icc=adjacent_duration_icc(results, 1.0, icc_target, min_n=min_n),
        group_exponent_duration=group_exponent_by_duration(results, 1.0),
        settling_sensitivity=settling_sensitivity(results),
        stabilization=stabilization_summary(master),
        biomarkers=biomarker_analysis(long, participants_csv,
                                      cfg_stats.get("participant_id_column", "participant"),
                                      cfg_stats.get("biomarker_columns"),
                                      cfg_stats.get("group_columns"), correction,
                                      stages=stage_order),
        band_sensitivity=band_sensitivity(long),
        primary_stage=primary_stage,
        stage_order=stage_order,
        compare_stages=compare,
    )
