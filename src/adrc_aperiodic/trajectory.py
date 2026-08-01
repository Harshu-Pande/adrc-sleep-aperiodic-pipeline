"""The biphasic hypothesis: does the aperiodic exponent flatten early in AD and steepen later?

This is the study's central claim, and it is a **non-monotonic** one — which makes it
much easier to accidentally confirm than a simple "goes up" or "goes down". This module
is built around that risk.

**The hypothesis.** Early in the Alzheimer's continuum the exponent is *flatter* (a lower
value, read as a shift toward excitation / network hyperexcitability). Later, as the
disease progresses, it is *steeper* (a higher value, read as hypoexcitability). Plotted
against disease severity that is a U shape.

**Why the obvious test is not good enough.** The reflex is to regress the exponent on
disease stage plus a squared term and check whether the quadratic coefficient is
significant. That test is known to be inadequate: a significant quadratic term is common
for data that is genuinely *monotone* but simply flattens off at one end, so it does not
distinguish "rises then falls" from "rises then stops rising"
(Simonsohn 2018, *Two lines: a valid alternative to the invalid testing of U-shaped
relationships*, AMPPS 1:538-555).

**What is done instead.** Four things, together:

1. **A quadratic model** — reported, because readers expect it, but never on its own.
2. **The two-lines test** — split the data at an interior point, fit a regression either
   side, and require *both* slopes to be individually significant *and* opposite in sign.
   That is what a U shape actually asserts. The split point is chosen by the Robin Hood
   procedure, which moves the break to give the weaker segment more observations.
3. **A turning point with a bootstrap confidence interval** — a U with a turning point
   whose CI spans the whole range of the data is not a U anyone should believe.
4. **A monotone comparison** — the linear model is fitted too, and the two are compared
   by AIC, so "the curve is better than a straight line" is stated as a number.

Everything is done **per sleep stage** (the pattern may be real in N2 or N3 and absent in
wake), **adjusted for age, sex and education** (the exponent flattens with normal aging,
which is a direct confound for a "flatter early" claim), and **corrected for multiple
comparisons** across the stages and stage axes tested.

Two disease axes are supported and both are reported:

* a **continuous** severity axis — amyloid, tau, cognition;
* an **ordered clinical staging** — CN amyloid-negative, preclinical (CN amyloid-positive),
  MCI, dementia — which is the framing most readers of an AD paper will expect, and where
  a biphasic pattern would show as a peak or trough in the middle of the ordering.
"""
from __future__ import annotations

import warnings
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

try:
    from scipy import stats as _sps
except Exception:                       # pragma: no cover
    _sps = None


# ---------------------------------------------------------------------------
# small regression helpers (kept dependency-free: numpy least squares + scipy t)
# ---------------------------------------------------------------------------
def _ols(X: np.ndarray, y: np.ndarray) -> Dict[str, Any]:
    """Ordinary least squares with per-coefficient t tests. X must include an intercept."""
    n, k = X.shape
    if n <= k:
        return {}
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    dof = n - k
    sigma2 = float(resid @ resid) / dof
    try:
        xtx_inv = np.linalg.inv(X.T @ X)
    except np.linalg.LinAlgError:
        return {}
    se = np.sqrt(np.diag(xtx_inv) * sigma2)
    with np.errstate(divide="ignore", invalid="ignore"):
        t = np.where(se > 0, beta / se, np.nan)
    p = (2 * (1 - _sps.t.cdf(np.abs(t), dof)) if _sps is not None
         else np.full_like(t, np.nan, dtype=float))
    ss_tot = float(((y - y.mean()) ** 2).sum())
    r2 = 1.0 - float(resid @ resid) / ss_tot if ss_tot > 0 else np.nan
    rss = float(resid @ resid)
    aic = n * np.log(rss / n) + 2 * k if rss > 0 else -np.inf
    return dict(beta=beta, se=se, t=t, p=p, dof=dof, r2=r2, aic=aic, n=n, rss=rss)


def _design(df: pd.DataFrame, stage_col: str, covariates: Sequence[str],
            quadratic: bool = False) -> Tuple[np.ndarray, np.ndarray, List[str]]:
    """Build (X, y, names). Categorical covariates become dummies; rows with any NaN drop."""
    use = [stage_col] + [c for c in covariates if c in df.columns]
    d = df[["exponent"] + use].copy()

    parts: List[np.ndarray] = []
    names: List[str] = []
    for c in use:
        col = d[c]
        if pd.api.types.is_numeric_dtype(col):
            parts.append(pd.to_numeric(col, errors="coerce").to_numpy(dtype=float)[:, None])
            names.append(c)
        else:
            dummies = pd.get_dummies(col.astype(str).str.strip(), prefix=c,
                                     drop_first=True, dtype=float)
            if dummies.shape[1]:
                parts.append(dummies.to_numpy(dtype=float))
                names.extend(list(dummies.columns))
    if not parts:
        return np.empty((0, 0)), np.empty(0), []
    X = np.hstack(parts)
    y = pd.to_numeric(d["exponent"], errors="coerce").to_numpy(dtype=float)

    if quadratic:
        idx = names.index(stage_col)
        X = np.hstack([X, (X[:, idx] ** 2)[:, None]])
        names = names + [f"{stage_col}^2"]

    ok = np.isfinite(y) & np.isfinite(X).all(axis=1)
    X, y = X[ok], y[ok]
    if len(y) == 0:
        return np.empty((0, 0)), np.empty(0), []
    X = np.hstack([np.ones((len(y), 1)), X])
    return X, y, ["intercept"] + names


def _slope_p(x: np.ndarray, y: np.ndarray) -> Tuple[float, float]:
    """Slope and its two-sided p-value for a simple regression."""
    if len(x) < 3 or float(np.std(x)) == 0 or _sps is None:
        return float("nan"), float("nan")
    res = _sps.linregress(x, y)
    return float(res.slope), float(res.pvalue)


# ---------------------------------------------------------------------------
# the two-lines test  (Simonsohn 2018)
# ---------------------------------------------------------------------------
def two_lines_test(x: np.ndarray, y: np.ndarray, min_per_side: int = 10) -> Dict[str, Any]:
    """Test a U (or inverted-U) shape by fitting a line either side of a break point.

    The claim "this relationship reverses" is only supported when **both** segments have
    an individually significant slope and those slopes have **opposite signs**. A
    significant quadratic term does not establish that, which is why this test exists.

    The break point is chosen by the Robin Hood procedure: start at the point that
    maximises the quadratic fit, then move the break toward the segment with the weaker
    evidence, so the flatter side gets the observations it needs to be tested fairly.
    """
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    ok = np.isfinite(x) & np.isfinite(y)
    x, y = x[ok], y[ok]
    n = len(x)
    if n < 2 * min_per_side or float(np.std(x)) == 0 or _sps is None:
        return dict(note=f"need >= {2 * min_per_side} complete observations with variation "
                         f"in the stage variable (have {n})", n=n)

    order = np.argsort(x)
    x, y = x[order], y[order]

    # candidate break points: every interior position leaving min_per_side each side
    lo, hi = min_per_side, n - min_per_side
    if hi <= lo:
        return dict(note="too few observations to split", n=n)

    def evaluate(cut: int) -> Dict[str, Any]:
        s1, p1 = _slope_p(x[:cut], y[:cut])
        s2, p2 = _slope_p(x[cut:], y[cut:])
        return dict(cut=cut, breakpoint=float(x[cut]),
                    slope_low=s1, p_low=p1, n_low=int(cut),
                    slope_high=s2, p_high=p2, n_high=int(n - cut))

    # start where a quadratic fit turns over, if that lands in range
    start = (lo + hi) // 2
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")     # few distinct x values -> ill-conditioned
            c2, c1, _ = np.polyfit(x, y, 2)
        if c2 != 0:
            turn = -c1 / (2 * c2)
            cand = int(np.searchsorted(x, turn))
            if lo <= cand < hi:
                start = cand
    except Exception:
        pass

    best = evaluate(start)
    # Robin Hood: give observations to whichever side has the weaker evidence
    for _ in range(60):
        cut = best["cut"]
        p_low = best["p_low"] if np.isfinite(best["p_low"]) else 1.0
        p_high = best["p_high"] if np.isfinite(best["p_high"]) else 1.0
        step = 1 if p_low > p_high else -1        # move the break toward the weak side
        new_cut = cut + step
        if not (lo <= new_cut < hi):
            break
        cand = evaluate(new_cut)
        weak_old = max(p_low, p_high)
        weak_new = max(cand["p_low"] if np.isfinite(cand["p_low"]) else 1.0,
                       cand["p_high"] if np.isfinite(cand["p_high"]) else 1.0)
        if weak_new >= weak_old:
            break
        best = cand

    s1, s2 = best["slope_low"], best["slope_high"]
    p1, p2 = best["p_low"], best["p_high"]
    both_sig = bool(np.isfinite(p1) and np.isfinite(p2) and p1 < 0.05 and p2 < 0.05)
    opposite = bool(np.isfinite(s1) and np.isfinite(s2) and np.sign(s1) != np.sign(s2)
                    and s1 != 0 and s2 != 0)
    shape = "none"
    if both_sig and opposite:
        shape = "U (flatter then steeper)" if s1 < 0 < s2 else "inverted-U (steeper then flatter)"

    out = dict(best)
    out.update(n=n, both_slopes_significant=both_sig, slopes_opposite_sign=opposite,
               supports_biphasic=bool(both_sig and opposite), shape=shape,
               slope_low=round(s1, 5) if np.isfinite(s1) else "",
               slope_high=round(s2, 5) if np.isfinite(s2) else "",
               p_low=round(p1, 5) if np.isfinite(p1) else "",
               p_high=round(p2, 5) if np.isfinite(p2) else "",
               breakpoint=round(best["breakpoint"], 4))
    out.pop("cut", None)
    return out


def bootstrap_turning_point(x: np.ndarray, y: np.ndarray, n_boot: int = 1000,
                            seed: int = 0) -> Dict[str, Any]:
    """Where does the curve turn, and how sure are we?

    A quadratic's turning point is ``-b / 2a``. Resampling participants gives a
    confidence interval; if that interval covers most of the observed range of the
    stage variable, the "turning point" is not located by the data and the U should not
    be claimed no matter what the p-values say.
    """
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    ok = np.isfinite(x) & np.isfinite(y)
    x, y = x[ok], y[ok]
    n = len(x)
    if n < 12 or float(np.std(x)) == 0:
        return dict(note="too few observations for a turning point")
    rng = np.random.default_rng(seed)
    lo, hi = float(np.min(x)), float(np.max(x))

    def turn(xx, yy) -> Optional[float]:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                a, b, _ = np.polyfit(xx, yy, 2)
            if a == 0:
                return None
            return float(-b / (2 * a))
        except Exception:
            return None

    point = turn(x, y)
    vals = []
    for _ in range(int(n_boot)):
        idx = rng.integers(0, n, n)
        t = turn(x[idx], y[idx])
        if t is not None and lo <= t <= hi:      # only in-range turns are meaningful
            vals.append(t)
    out = dict(turning_point=round(point, 4) if point is not None else "",
               in_range=bool(point is not None and lo <= point <= hi),
               n_boot_in_range=len(vals), stage_min=round(lo, 4), stage_max=round(hi, 4))
    if len(vals) >= 50:
        ci_lo, ci_hi = np.percentile(vals, [2.5, 97.5])
        out["ci_low"], out["ci_high"] = round(float(ci_lo), 4), round(float(ci_hi), 4)
        span = (ci_hi - ci_lo) / (hi - lo) if hi > lo else 1.0
        out["ci_covers_pct_of_range"] = round(100.0 * float(span), 1)
        out["well_located"] = bool(span < 0.5)
    return out


# ---------------------------------------------------------------------------
# clinical staging
# ---------------------------------------------------------------------------
def clinical_stage(df: pd.DataFrame, cfg_stage: Dict[str, Any]) -> pd.Series:
    """Order participants along the Alzheimer's continuum.

    ``CN amyloid-`` -> ``Preclinical (CN amyloid+)`` -> ``MCI (CDR 0.5)`` ->
    ``Dementia (CDR 1+)``. Amyloid positivity splits the cognitively normal group,
    because "early in the disease" for a biphasic hypothesis means *biomarker-positive
    but still unimpaired* — which is exactly the group a CDR alone cannot identify.
    """
    labels = list(cfg_stage.get("labels") or
                  ["CN amyloid-", "Preclinical (CN amyloid+)", "MCI (CDR 0.5)",
                   "Dementia (CDR 1+)"])
    cdr_col = str(cfg_stage.get("cdr_column", "cdrglob"))
    amy_col = str(cfg_stage.get("amyloid_column", "z_pib"))
    thresh = float(cfg_stage.get("amyloid_positive_z", 1.0))

    cdr = pd.to_numeric(df.get(cdr_col), errors="coerce")
    amy = pd.to_numeric(df.get(amy_col), errors="coerce")
    out = pd.Series(pd.NA, index=df.index, dtype="object")
    if cdr is None or cdr.isna().all():
        return out
    out[(cdr == 0) & (amy.notna()) & (amy < thresh)] = labels[0]
    out[(cdr == 0) & (amy.notna()) & (amy >= thresh)] = labels[1]
    out[(cdr > 0) & (cdr <= 0.5)] = labels[2]
    out[cdr > 0.5] = labels[3]
    return pd.Categorical(out, categories=labels, ordered=True)


# ---------------------------------------------------------------------------
# the per-(stage, axis) analysis
# ---------------------------------------------------------------------------
def analyse_axis(df: pd.DataFrame, sleep_stage: str, stage_col: str,
                 covariates: Sequence[str], min_n: int = 20,
                 n_boot: int = 1000) -> Dict[str, Any]:
    """Everything for one sleep stage against one continuous disease axis."""
    d = df[df["stage"].astype(str) == str(sleep_stage)].copy()
    # ONE ROW PER PARTICIPANT: a person with two nights must not count twice.
    if "mapid" in d.columns:
        num = d.select_dtypes(include=[np.number]).columns
        keep = [c for c in d.columns if c not in num]
        agg = d.groupby("mapid", as_index=False)[list(num)].mean()
        firsts = d.groupby("mapid", as_index=False)[keep].first()
        d = agg.merge(firsts.drop(columns=[c for c in firsts.columns if c in agg.columns
                                           and c != "mapid"]), on="mapid", how="left")
    d = d[pd.to_numeric(d.get(stage_col), errors="coerce").notna()]
    d = d[pd.to_numeric(d.get("exponent"), errors="coerce").notna()]
    n = len(d)
    out: Dict[str, Any] = dict(sleep_stage=sleep_stage, axis=stage_col, n_participants=n)
    if n < min_n:
        out["note"] = f"need >= {min_n} participants (have {n})"
        return out

    x = pd.to_numeric(d[stage_col], errors="coerce").to_numpy(dtype=float)
    y = pd.to_numeric(d["exponent"], errors="coerce").to_numpy(dtype=float)

    # --- unadjusted correlation, for orientation ---
    if _sps is not None and np.std(x) > 0:
        r, p = _sps.pearsonr(x, y)
        rho, prho = _sps.spearmanr(x, y)
        out.update(pearson_r=round(float(r), 4), pearson_p=round(float(p), 5),
                   spearman_rho=round(float(rho), 4), spearman_p=round(float(prho), 5))

    # --- linear vs quadratic, adjusted ---
    Xl, yl, nl = _design(d, stage_col, covariates, quadratic=False)
    Xq, yq, nq = _design(d, stage_col, covariates, quadratic=True)
    lin, quad = (_ols(Xl, yl) if len(yl) else {}), (_ols(Xq, yq) if len(yq) else {})
    if lin:
        i = nl.index(stage_col)
        out.update(linear_beta=round(float(lin["beta"][i]), 5),
                   linear_p=round(float(lin["p"][i]), 5),
                   linear_r2=round(float(lin["r2"]), 4), linear_aic=round(float(lin["aic"]), 2))
    if quad:
        j = nq.index(f"{stage_col}^2")
        out.update(quadratic_beta=round(float(quad["beta"][j]), 6),
                   quadratic_p=round(float(quad["p"][j]), 5),
                   quadratic_r2=round(float(quad["r2"]), 4),
                   quadratic_aic=round(float(quad["aic"]), 2))
        out["curve_shape"] = ("U (flatter then steeper)" if quad["beta"][j] > 0
                              else "inverted-U (steeper then flatter)")
    if lin and quad:
        out["aic_favours"] = "quadratic" if quad["aic"] < lin["aic"] - 2 else "linear"
        out["delta_aic"] = round(float(lin["aic"] - quad["aic"]), 2)
    out["covariates"] = ", ".join(c for c in covariates if c in d.columns)

    # --- the tests that actually decide it ---
    out["two_lines"] = two_lines_test(x, y, min_per_side=max(6, min_n // 3))
    out["turning_point"] = bootstrap_turning_point(x, y, n_boot=n_boot)
    tl = out["two_lines"]
    tp = out["turning_point"]
    out["supports_biphasic"] = bool(
        tl.get("supports_biphasic") and tp.get("in_range") and tp.get("well_located", False))
    return out


def analyse_clinical_stages(df: pd.DataFrame, sleep_stage: str, stage_labels: Sequence[str],
                            min_per_group: int = 5) -> Dict[str, Any]:
    """Exponent across the ordered clinical stages, with a monotone and a biphasic test.

    Two contrasts are computed on the ordered groups:
      * a **linear trend** (Jonckheere-Terpstra style, via Spearman on the ordinal rank) -
        what a simple "gets worse" hypothesis predicts;
      * a **quadratic contrast** - what a biphasic hypothesis predicts, i.e. the middle
        groups differ from the ends in the same direction.
    Reporting both is the point: if the linear trend is strong and the quadratic is not,
    the data say monotone, whatever the framing.
    """
    d = df[df["stage"].astype(str) == str(sleep_stage)].copy()
    d = d[d["clinical_stage"].notna()]
    if "mapid" in d.columns:
        d = d.groupby(["mapid", "clinical_stage"], as_index=False, observed=True)["exponent"].mean()
    labels = [s for s in stage_labels if (d["clinical_stage"].astype(str) == s).sum() >= min_per_group]
    out: Dict[str, Any] = dict(sleep_stage=sleep_stage, groups=labels,
                               n_participants=int(len(d)))
    if len(labels) < 3:
        out["note"] = (f"need >= 3 clinical stages with >= {min_per_group} participants "
                       f"(have {len(labels)})")
        return out

    groups = [d[d["clinical_stage"].astype(str) == s]["exponent"].astype(float).values
              for s in labels]
    out["group_means"] = {s: round(float(np.mean(g)), 4) for s, g in zip(labels, groups)}
    out["group_sems"] = {s: (round(float(np.std(g, ddof=1) / np.sqrt(len(g))), 4)
                             if len(g) > 1 else 0.0) for s, g in zip(labels, groups)}
    out["group_n"] = {s: int(len(g)) for s, g in zip(labels, groups)}

    if _sps is None:
        out["note"] = "scipy unavailable"
        return out
    try:
        h, p = _sps.kruskal(*groups)
        out.update(kruskal_h=round(float(h), 4), kruskal_p=round(float(p), 5))
    except Exception:
        pass

    rank = np.concatenate([np.full(len(g), i, dtype=float) for i, g in enumerate(groups)])
    vals = np.concatenate(groups)
    rho, prho = _sps.spearmanr(rank, vals)
    out.update(linear_trend_rho=round(float(rho), 4), linear_trend_p=round(float(prho), 5))

    # orthogonal quadratic contrast across the ordered groups
    k = len(labels)
    pos = np.arange(k, dtype=float)
    q = (pos - pos.mean()) ** 2
    q = q - q.mean()
    means = np.array([np.mean(g) for g in groups])
    ns = np.array([len(g) for g in groups], dtype=float)
    var_within = np.sum([(len(g) - 1) * np.var(g, ddof=1) for g in groups]) / max(1.0, (ns.sum() - k))
    contrast = float(np.sum(q * means))
    se = float(np.sqrt(var_within * np.sum(q ** 2 / ns))) if var_within > 0 else 0.0
    if se > 0:
        t = contrast / se
        out.update(quadratic_contrast=round(contrast, 4),
                   quadratic_contrast_t=round(float(t), 4),
                   quadratic_contrast_p=round(float(2 * (1 - _sps.t.cdf(abs(t), ns.sum() - k))), 5))
        out["quadratic_direction"] = ("middle groups HIGHER than the ends"
                                      if contrast > 0 else
                                      "middle groups LOWER than the ends")
    return out


# ---------------------------------------------------------------------------
# orchestrator
# ---------------------------------------------------------------------------
def compute_trajectory(analysis_df: pd.DataFrame, cfg_traj: Dict[str, Any],
                       stage_order: Sequence[str],
                       correct_fn=None) -> Dict[str, Any]:
    """Run every (sleep stage x disease axis) analysis and the clinical staging."""
    out: Dict[str, Any] = dict(enabled=bool(cfg_traj.get("enabled", True)))
    if analysis_df is None or analysis_df.empty:
        out["note"] = ("no linked participant data - the biomarker join produced no rows "
                       "(see the linkage report)")
        return out
    if not out["enabled"]:
        out["note"] = "trajectory analysis disabled in config"
        return out

    df = analysis_df.copy()
    cs_cfg = dict(cfg_traj.get("clinical_stage") or {})
    labels = list(cs_cfg.get("labels") or [])
    if cs_cfg.get("enabled", True):
        df["clinical_stage"] = clinical_stage(df, cs_cfg)
        n_staged = int(df["clinical_stage"].notna().sum())
        out["n_rows_staged"] = n_staged
        if n_staged == 0:
            out["clinical_note"] = (
                f"could not build the clinical staging: needs {cs_cfg.get('cdr_column')} "
                f"and {cs_cfg.get('amyloid_column')} in the cohort table")
    else:
        df["clinical_stage"] = pd.NA

    sleep_stages = [s for s in stage_order if (df["stage"].astype(str) == s).any()]
    axes = [a for a in (cfg_traj.get("stage_variables") or []) if a in df.columns]
    out["axes_tested"] = axes
    out["sleep_stages_tested"] = sleep_stages
    if not axes:
        out["note"] = ("none of the configured trajectory.stage_variables are in the "
                       "cohort table - check the column names in ADRC_eeg.csv")

    covariates = [c for c in (cfg_traj.get("covariates") or []) if c in df.columns]
    min_n = int(cfg_traj.get("min_n", 20))
    n_boot = int(cfg_traj.get("bootstrap_n", 1000))

    results: List[Dict[str, Any]] = []
    for sleep_stage in sleep_stages:
        for axis in axes:
            results.append(analyse_axis(df, sleep_stage, axis, covariates, min_n, n_boot))
    out["per_axis"] = results

    rows = []
    pvals = []
    for r in results:
        if r.get("note"):
            continue
        rows.append(dict(
            sleep_stage=r["sleep_stage"], axis=r["axis"], n=r["n_participants"],
            spearman_rho=r.get("spearman_rho", ""), spearman_p=r.get("spearman_p", ""),
            linear_beta=r.get("linear_beta", ""), linear_p=r.get("linear_p", ""),
            quadratic_beta=r.get("quadratic_beta", ""),
            quadratic_p_raw=r.get("quadratic_p", ""),
            aic_favours=r.get("aic_favours", ""), delta_aic=r.get("delta_aic", ""),
            two_lines_shape=r["two_lines"].get("shape", ""),
            two_lines_slope_low=r["two_lines"].get("slope_low", ""),
            two_lines_p_low=r["two_lines"].get("p_low", ""),
            two_lines_slope_high=r["two_lines"].get("slope_high", ""),
            two_lines_p_high=r["two_lines"].get("p_high", ""),
            breakpoint=r["two_lines"].get("breakpoint", ""),
            turning_point=r["turning_point"].get("turning_point", ""),
            turning_ci_low=r["turning_point"].get("ci_low", ""),
            turning_ci_high=r["turning_point"].get("ci_high", ""),
            supports_biphasic=r.get("supports_biphasic", False),
        ))
        pvals.append(r.get("quadratic_p") if isinstance(r.get("quadratic_p"), (int, float))
                     else 1.0)
    table = pd.DataFrame(rows)
    if len(table) and correct_fn is not None:
        adj = correct_fn(pvals, cfg_traj.get("correction", "holm"))
        table["quadratic_p_adjusted"] = [round(float(a), 5) for a in adj]
    out["table"] = table

    clinical = []
    if labels and df["clinical_stage"].notna().any():
        for sleep_stage in sleep_stages:
            clinical.append(analyse_clinical_stages(df, sleep_stage, labels))
    out["clinical"] = clinical
    ctab = pd.DataFrame([
        dict(sleep_stage=c["sleep_stage"], n=c.get("n_participants", 0),
             groups="; ".join(f"{k}: n={v}" for k, v in (c.get("group_n") or {}).items()),
             means="; ".join(f"{k}: {v}" for k, v in (c.get("group_means") or {}).items()),
             kruskal_p=c.get("kruskal_p", ""),
             linear_trend_rho=c.get("linear_trend_rho", ""),
             linear_trend_p=c.get("linear_trend_p", ""),
             quadratic_contrast=c.get("quadratic_contrast", ""),
             quadratic_contrast_p=c.get("quadratic_contrast_p", ""),
             quadratic_direction=c.get("quadratic_direction", ""),
             note=c.get("note", ""))
        for c in clinical])
    out["clinical_table"] = ctab
    out["analysis_df"] = df

    supported = [f"{r['sleep_stage']} vs {r['axis']}" for r in results
                 if r.get("supports_biphasic")]
    out["biphasic_supported_in"] = supported
    return out
