"""Does the aperiodic exponent track Alzheimer's pathology? (Ranasinghe et al. 2025)

The reference for this project is:

    Ranasinghe KG, Kudo K, Syed F, et al. (2025). *Distinct manifestations of
    excitatory-inhibitory imbalance associated with amyloid-β and tau in patients with
    Alzheimer's disease.* **Nature Communications** 16:7957.

They measured the **aperiodic spectral slope over 15-50 Hz** from source-localised MEG in
82 biomarker-positive early-stage AD patients (CDR 0.5-1) and 40 controls, and called it
*neural excitability*. What they found is **monotone**, in one direction throughout:

===========================  ===========================================================
Higher amyloid (PiB)         higher neural excitability (flatter slope)
Higher tau (flortaucipir)    higher neural excitability
Greater hypometabolism       higher neural excitability
Lower MMSE                   higher neural excitability
AD vs controls               higher neural excitability
===========================  ===========================================================

There is **no U-shape in that paper**, and there could not be: every patient was in the
early biological stage, so only the first limb of any two-phase model is sampled.

---

**THE SIGN CONVENTION. Read this before interpreting anything.**

Two conventions describe the same number and they run in opposite directions:

============  ==================================  ==========================================
              This pipeline (FOOOF ``exponent``)  Ranasinghe et al. (regression ``slope``)
============  ==================================  ==========================================
Sign          always **non-negative** (e.g. 1.35)  **negative** (e.g. −1.35)
Relationship  ``exponent = −slope = |slope|``      ``slope = −exponent``
Flatter       **lower** exponent                   *higher* (less negative) slope
Steeper       **higher** exponent                  *lower* (more negative) slope
More excitable  **lower** exponent                 *higher* slope
============  ==================================  ==========================================

So the paper's *"higher amyloid → higher neural excitability"* becomes, in this
pipeline's numbers, **"higher amyloid → LOWER exponent"**. Every marker below therefore
carries an explicit ``expect_exponent`` sign, and the report states whether the observed
direction matched the prediction — so nobody has to negate anything mentally. Both
``exponent`` and ``slope`` columns are written out.

---

**Two tiers of analysis, deliberately separated.**

*Primary* is a replication: the directional predictions above, one per (sleep stage ×
marker), adjusted for age, sex and education, corrected across the family. Plus the
group comparison and the MMSE-quartile analysis the paper reports.

*Exploratory* is the **biphasic** question — the idea that the exponent flattens early in
the disease and steepens again later. This pipeline can ask it, but two caveats are built
in rather than left to the reader:

1. It is tested on an **ordered disease-STAGE axis**, not on amyloid level. Amyloid rises
   early and then plateaus, so it does not order people along the disease course: a
   high-amyloid participant may be preclinical or demented. Regressing on amyloid and
   finding a U would not be evidence for a two-phase trajectory.
2. A ``coverage`` check reports how many participants fall in each stage and states
   plainly when the cohort is too early-stage to contain a second limb at all — which,
   for an ADRC sleep cohort, is the likely case.

A U shape is only reported when the two-lines test (Simonsohn 2018) finds two
individually significant slopes of opposite sign AND the turning point sits inside the
data with a bootstrap CI narrower than half its range. A significant quadratic term on
its own is not sufficient: it is routine for monotone data that merely flattens off.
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

# The paper's predictions, expressed in THIS pipeline's units (exponent, non-negative).
# "-" means: as this marker goes up, the exponent should go DOWN (flatter = more excitable).
DEFAULT_MARKERS: List[Dict[str, str]] = [
    {"column": "z_pib", "label": "Amyloid (PiB)", "expect_exponent": "-"},
    {"column": "z_tau", "label": "Tau (flortaucipir)", "expect_exponent": "-"},
    {"column": "FDG", "label": "FDG metabolism (lower = more hypometabolic)",
     "expect_exponent": "+"},
    {"column": "MMSE", "label": "MMSE (lower = worse)", "expect_exponent": "+"},
    {"column": "PACC", "label": "PACC cognition (lower = worse)", "expect_exponent": "+"},
    {"column": "cdrglob", "label": "CDR global (higher = worse)", "expect_exponent": "-"},
]


# ---------------------------------------------------------------------------
# regression helpers (numpy least squares + scipy t; no statsmodels dependency)
# ---------------------------------------------------------------------------
def _ols(X: np.ndarray, y: np.ndarray) -> Dict[str, Any]:
    """Least squares with per-coefficient t tests. ``X`` must include an intercept."""
    n, k = X.shape
    if n <= k:
        return {}
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    dof = n - k
    try:
        xtx_inv = np.linalg.inv(X.T @ X)
    except np.linalg.LinAlgError:
        return {}
    se = np.sqrt(np.diag(xtx_inv) * (float(resid @ resid) / dof))
    with np.errstate(divide="ignore", invalid="ignore"):
        t = np.where(se > 0, beta / se, np.nan)
    p = (2 * (1 - _sps.t.cdf(np.abs(t), dof)) if _sps is not None
         else np.full_like(t, np.nan, dtype=float))
    ss_tot = float(((y - y.mean()) ** 2).sum())
    rss = float(resid @ resid)
    return dict(beta=beta, se=se, t=t, p=p, dof=dof, n=n, rss=rss,
                r2=(1.0 - rss / ss_tot if ss_tot > 0 else np.nan),
                aic=(n * np.log(rss / n) + 2 * k if rss > 0 else -np.inf))


def _design(df: pd.DataFrame, marker: str, covariates: Sequence[str],
            outcome: str = "exponent",
            quadratic: bool = False) -> Tuple[np.ndarray, np.ndarray, List[str]]:
    """Build ``(X, y, names)``. Categorical covariates become dummies; NaN rows drop."""
    use = [marker] + [c for c in covariates if c in df.columns and c != marker]
    d = df[[outcome] + use].copy()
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
    y = pd.to_numeric(d[outcome], errors="coerce").to_numpy(dtype=float)
    if quadratic:
        i = names.index(marker)
        X = np.hstack([X, (X[:, i] ** 2)[:, None]])
        names = names + [f"{marker}^2"]
    ok = np.isfinite(y) & np.isfinite(X).all(axis=1)
    X, y = X[ok], y[ok]
    if len(y) == 0:
        return np.empty((0, 0)), np.empty(0), []
    return np.hstack([np.ones((len(y), 1)), X]), y, ["intercept"] + names


def _slope_p(x: np.ndarray, y: np.ndarray) -> Tuple[float, float]:
    if len(x) < 3 or float(np.std(x)) == 0 or _sps is None:
        return float("nan"), float("nan")
    res = _sps.linregress(x, y)
    return float(res.slope), float(res.pvalue)


def one_row_per_participant(df: pd.DataFrame, sleep_stage: str,
                            columns: Sequence[str]) -> pd.DataFrame:
    """Collapse to one row per participant for one sleep stage.

    A participant may contribute several nights *and* several visits; treating those as
    independent observations is the fastest way to a p-value that means nothing.
    """
    d = df[df["stage"].astype(str) == str(sleep_stage)].copy()
    if d.empty or "mapid" not in d.columns:
        return d
    numeric = [c for c in columns if c in d.columns and pd.api.types.is_numeric_dtype(d[c])]
    other = [c for c in columns if c in d.columns and c not in numeric]
    agg = d.groupby("mapid", as_index=False)[numeric].mean() if numeric else \
        d[["mapid"]].drop_duplicates()
    if other:
        first = d.groupby("mapid", as_index=False)[other].first()
        agg = agg.merge(first, on="mapid", how="left")
    return agg


# ---------------------------------------------------------------------------
# PRIMARY: the paper's directional predictions
# ---------------------------------------------------------------------------
def test_marker(df: pd.DataFrame, sleep_stage: str, marker: Dict[str, str],
                covariates: Sequence[str], min_n: int = 20) -> Dict[str, Any]:
    """One sleep stage against one pathology marker, with a PRE-SPECIFIED direction.

    The prediction is stated before the test and the result records whether the observed
    direction matched it. That distinction matters: "significant" and "significant in the
    predicted direction" are different claims, and only the second replicates the paper.
    """
    col, label = marker["column"], marker.get("label", marker["column"])
    expect = str(marker.get("expect_exponent", "")).strip()
    cols = [col, "exponent", "slope"] + list(covariates)
    d = one_row_per_participant(df, sleep_stage, cols)
    if col not in d.columns:
        return dict(sleep_stage=sleep_stage, marker=col, label=label,
                    note=f"{col} is not a column in the ADRC cohort table")
    d = d[pd.to_numeric(d[col], errors="coerce").notna()
          & pd.to_numeric(d.get("exponent"), errors="coerce").notna()]
    n = len(d)
    out: Dict[str, Any] = dict(sleep_stage=sleep_stage, marker=col, label=label,
                               predicted_exponent_direction=expect, n_participants=n)
    if n < min_n:
        out["note"] = f"need >= {min_n} participants (have {n})"
        return out

    x = pd.to_numeric(d[col], errors="coerce").to_numpy(dtype=float)
    y = pd.to_numeric(d["exponent"], errors="coerce").to_numpy(dtype=float)
    if _sps is not None and np.std(x) > 0:
        r, p = _sps.pearsonr(x, y)
        rho, prho = _sps.spearmanr(x, y)
        out.update(pearson_r=round(float(r), 4), pearson_p=round(float(p), 5),
                   spearman_rho=round(float(rho), 4), spearman_p=round(float(prho), 5))

    X, yy, names = _design(d, col, covariates)
    fit = _ols(X, yy) if len(yy) else {}
    if fit:
        i = names.index(col)
        beta = float(fit["beta"][i])
        out.update(adjusted_beta_exponent=round(beta, 5),
                   adjusted_beta_slope=round(-beta, 5),   # the paper's units
                   adjusted_p=round(float(fit["p"][i]), 5),
                   model_r2=round(float(fit["r2"]), 4),
                   n_in_model=int(fit["n"]),
                   covariates=", ".join(c for c in covariates if c in d.columns))
        observed = "-" if beta < 0 else "+"
        out["observed_exponent_direction"] = observed
        out["direction_matches_prediction"] = bool(expect and observed == expect)
        out["interpretation"] = _interpret(label, beta, expect)
    return out


def _interpret(label: str, beta: float, expect: str) -> str:
    """Plain English, in both conventions, so the direction cannot be misread."""
    if beta == 0 or not np.isfinite(beta):
        return "no association"
    flatter = beta < 0
    excit = "MORE excitable (flatter slope)" if flatter else "LESS excitable (steeper slope)"
    exp_dir = "lower exponent" if flatter else "higher exponent"
    matched = ""
    if expect:
        matched = (" - matches the predicted direction"
                   if (("-" if flatter else "+") == expect)
                   else " - OPPOSITE to the predicted direction")
    return f"higher {label} goes with a {exp_dir}, i.e. {excit}{matched}"


def group_comparison(df: pd.DataFrame, sleep_stage: str, column: str,
                     covariates: Sequence[str], min_per_group: int = 5) -> Dict[str, Any]:
    """Impaired vs unimpaired (the paper's AD-vs-controls contrast, Fig 2I)."""
    cols = [column, "exponent", "slope"] + list(covariates)
    d = one_row_per_participant(df, sleep_stage, cols)
    if column not in d.columns:
        return dict(sleep_stage=sleep_stage, note=f"{column} not in the cohort table")
    d = d[pd.to_numeric(d[column], errors="coerce").notna()]
    groups = {str(k): g["exponent"].astype(float).values
              for k, g in d.groupby(d[column].astype(float) > 0)}
    named = {("impaired (CDR > 0)" if k == "True" else "unimpaired (CDR 0)"): v
             for k, v in groups.items()}
    named = {k: v for k, v in named.items() if len(v) >= min_per_group}
    out: Dict[str, Any] = dict(sleep_stage=sleep_stage, column=column,
                               group_n={k: int(len(v)) for k, v in named.items()},
                               group_mean_exponent={k: round(float(np.mean(v)), 4)
                                                    for k, v in named.items()},
                               group_mean_slope={k: round(-float(np.mean(v)), 4)
                                                 for k, v in named.items()})
    if len(named) < 2 or _sps is None:
        out["note"] = f"need two groups with >= {min_per_group} participants each"
        return out
    a, b = list(named.values())
    try:
        u, p = _sps.mannwhitneyu(a, b, alternative="two-sided")
        out.update(test="Mann-Whitney U", statistic=round(float(u), 3),
                   p_value=round(float(p), 5))
    except Exception:
        pass
    keys = list(named)
    diff = float(np.mean(named[keys[0]]) - np.mean(named[keys[1]]))
    out["mean_difference_exponent"] = round(diff, 4)
    out["interpretation"] = (
        f"{keys[0]} have a {'lower' if diff < 0 else 'higher'} exponent than {keys[1]} "
        f"- i.e. {'more' if diff < 0 else 'less'} excitable. The paper found AD patients "
        "MORE excitable than controls.")
    return out


def mmse_quartiles(df: pd.DataFrame, sleep_stage: str, column: str = "MMSE",
                   min_per_group: int = 4) -> Dict[str, Any]:
    """Exponent across quartiles of cognition (the paper's Fig 2J/K).

    They found the worst quartile (Q1) significantly more excitable than Q2 and Q4.
    """
    d = one_row_per_participant(df, sleep_stage, [column, "exponent"])
    if column not in d.columns:
        return dict(sleep_stage=sleep_stage, note=f"{column} not in the cohort table")
    d = d[pd.to_numeric(d[column], errors="coerce").notna()].copy()
    if len(d) < 4 * min_per_group:
        return dict(sleep_stage=sleep_stage,
                    note=f"need >= {4 * min_per_group} participants with {column} "
                         f"(have {len(d)})")
    # MMSE is heavily ceiling-clustered in an ADRC cohort - a third of participants can
    # share the value 30 - so cutting on the raw values throws "bin edges are not unique".
    # Cutting on the RANK spreads ties across bins instead of collapsing the split, and
    # if it still cannot make four bins the analysis says so rather than dying.
    vals = pd.to_numeric(d[column], errors="coerce")
    labels4 = ["Q1 (worst)", "Q2", "Q3", "Q4 (best)"]
    try:
        d["q"] = pd.qcut(vals.rank(method="first"), 4, labels=labels4)
    except ValueError:
        return dict(sleep_stage=sleep_stage, column=column,
                    note=f"{column} has too few distinct values to split into quartiles")
    groups = {str(k): g["exponent"].astype(float).values for k, g in d.groupby("q", observed=True)}
    groups = {k: v for k, v in groups.items() if len(v) >= min_per_group}
    if len(groups) < 3:
        return dict(sleep_stage=sleep_stage, column=column,
                    note=f"fewer than 3 quartiles reached {min_per_group} participants")
    tied_frac = float(vals.duplicated(keep=False).mean())
    out: Dict[str, Any] = dict(
        sleep_stage=sleep_stage, column=column,
        group_n={k: int(len(v)) for k, v in groups.items()},
        group_mean_exponent={k: round(float(np.mean(v)), 4) for k, v in groups.items()},
        group_sem={k: round(float(np.std(v, ddof=1) / np.sqrt(len(v))), 4)
                   if len(v) > 1 else 0.0 for k, v in groups.items()},
        tied_fraction=round(tied_frac, 3))
    if tied_frac > 0.5:
        out["caveat"] = (f"{round(tied_frac * 100)}% of {column} values are tied, so these "
                         "quartiles are rank splits through a ceiling-bound score rather "
                         "than clean cuts - read them as ordered groups, not as quartiles "
                         "of a continuous scale.")
    if len(groups) >= 3 and _sps is not None:
        try:
            h, p = _sps.kruskal(*groups.values())
            out.update(kruskal_h=round(float(h), 4), kruskal_p=round(float(p), 5))
        except Exception:
            pass
    return out


# ---------------------------------------------------------------------------
# EXPLORATORY: the biphasic question
# ---------------------------------------------------------------------------
def two_lines_test(x: np.ndarray, y: np.ndarray, min_per_side: int = 10) -> Dict[str, Any]:
    """Test a reversal by fitting a line either side of a break point.

    "This relationship reverses" is only supported when **both** segments have an
    individually significant slope and those slopes have **opposite signs**. A
    significant quadratic term does not establish that - it is routine for monotone data
    that merely flattens off at one end (Simonsohn 2018, AMPPS 1:538-555).

    The break is placed by the Robin Hood procedure: start where a quadratic fit turns
    over, then move the break toward the segment with the weaker evidence so the flatter
    side gets the observations it needs to be tested fairly.
    """
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    ok = np.isfinite(x) & np.isfinite(y)
    x, y = x[ok], y[ok]
    n = len(x)
    if n < 2 * min_per_side or float(np.std(x)) == 0 or _sps is None:
        return dict(note=f"need >= {2 * min_per_side} observations with variation in the "
                         f"stage variable (have {n})", n=n)
    order = np.argsort(x)
    x, y = x[order], y[order]
    lo, hi = min_per_side, n - min_per_side
    if hi <= lo:
        return dict(note="too few observations to split", n=n)

    def evaluate(cut: int) -> Dict[str, Any]:
        s1, p1 = _slope_p(x[:cut], y[:cut])
        s2, p2 = _slope_p(x[cut:], y[cut:])
        return dict(cut=cut, breakpoint=float(x[cut]), slope_low=s1, p_low=p1,
                    n_low=int(cut), slope_high=s2, p_high=p2, n_high=int(n - cut))

    start = (lo + hi) // 2
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")     # few distinct x values -> ill-conditioned
            c2, c1, _ = np.polyfit(x, y, 2)
        if c2 != 0:
            cand = int(np.searchsorted(x, -c1 / (2 * c2)))
            if lo <= cand < hi:
                start = cand
    except Exception:
        pass

    best = evaluate(start)
    for _ in range(60):
        p_low = best["p_low"] if np.isfinite(best["p_low"]) else 1.0
        p_high = best["p_high"] if np.isfinite(best["p_high"]) else 1.0
        new_cut = best["cut"] + (1 if p_low > p_high else -1)
        if not (lo <= new_cut < hi):
            break
        cand = evaluate(new_cut)
        weak_new = max(cand["p_low"] if np.isfinite(cand["p_low"]) else 1.0,
                       cand["p_high"] if np.isfinite(cand["p_high"]) else 1.0)
        if weak_new >= max(p_low, p_high):
            break
        best = cand

    s1, s2, p1, p2 = best["slope_low"], best["slope_high"], best["p_low"], best["p_high"]
    both_sig = bool(np.isfinite(p1) and np.isfinite(p2) and p1 < 0.05 and p2 < 0.05)
    opposite = bool(np.isfinite(s1) and np.isfinite(s2) and s1 != 0 and s2 != 0
                    and np.sign(s1) != np.sign(s2))
    shape = "none"
    if both_sig and opposite:
        # On the EXPONENT: down-then-up = flatter early, steeper later = the biphasic
        # prediction. (On the paper's slope axis the same data is an inverted U.)
        shape = ("U on the exponent: flatter early, steeper later" if s1 < 0 < s2
                 else "inverted-U on the exponent: steeper early, flatter later")
    out = dict(best)
    out.pop("cut", None)
    out.update(n=n, both_slopes_significant=both_sig, slopes_opposite_sign=opposite,
               supports_biphasic=bool(both_sig and opposite), shape=shape,
               slope_low=round(s1, 5) if np.isfinite(s1) else "",
               slope_high=round(s2, 5) if np.isfinite(s2) else "",
               p_low=round(p1, 5) if np.isfinite(p1) else "",
               p_high=round(p2, 5) if np.isfinite(p2) else "",
               breakpoint=round(best["breakpoint"], 4))
    return out


def bootstrap_turning_point(x: np.ndarray, y: np.ndarray, n_boot: int = 1000,
                            seed: int = 0) -> Dict[str, Any]:
    """Where the curve turns, with a bootstrap CI. A turning point whose CI spans most of
    the observed range has not been located by the data, whatever the p-values say."""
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
            return float(-b / (2 * a)) if a != 0 else None
        except Exception:
            return None

    point = turn(x, y)
    vals = [t for t in (turn(x[i], y[i]) for i in
                        (rng.integers(0, n, n) for _ in range(int(n_boot))))
            if t is not None and lo <= t <= hi]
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


def clinical_stage(df: pd.DataFrame, cfg_stage: Dict[str, Any]) -> pd.Series:
    """Order participants along the Alzheimer's continuum.

    ``CN amyloid-`` → ``Preclinical (CN amyloid+)`` → ``MCI (CDR 0.5)`` →
    ``Dementia (CDR 1+)``. Amyloid positivity splits the cognitively normal group,
    because "early in the disease" means biomarker-positive but still unimpaired - a
    group a CDR alone cannot identify.
    """
    labels = list(cfg_stage.get("labels") or
                  ["CN amyloid-", "Preclinical (CN amyloid+)", "MCI (CDR 0.5)",
                   "Dementia (CDR 1+)"])
    cdr = pd.to_numeric(df.get(str(cfg_stage.get("cdr_column", "cdrglob"))), errors="coerce")
    amy = pd.to_numeric(df.get(str(cfg_stage.get("amyloid_column", "z_pib"))), errors="coerce")
    thresh = float(cfg_stage.get("amyloid_positive_z", 1.0))
    out = pd.Series(pd.NA, index=df.index, dtype="object")
    if cdr is None or cdr.isna().all():
        return out
    if amy is not None and amy.notna().any():
        out[(cdr == 0) & amy.notna() & (amy < thresh)] = labels[0]
        out[(cdr == 0) & amy.notna() & (amy >= thresh)] = labels[1]
    else:
        out[cdr == 0] = labels[0]
    out[(cdr > 0) & (cdr <= 0.5)] = labels[2]
    out[cdr > 0.5] = labels[3]
    return pd.Categorical(out, categories=labels, ordered=True)


def stage_coverage(df: pd.DataFrame, labels: Sequence[str],
                   min_per_group: int = 5) -> Dict[str, Any]:
    """Can this cohort even address a two-phase model?

    A biphasic trajectory needs participants at BOTH ends of the disease course. An ADRC
    sleep cohort is usually dominated by cognitively normal and early MCI participants -
    in which case only the first limb is sampled, exactly as in Ranasinghe et al., and a
    U-shape simply cannot be observed. This says so up front instead of letting a null
    result be read as evidence against the hypothesis.
    """
    if "clinical_stage" not in df.columns:
        return dict(note="clinical staging unavailable")
    per = df.drop_duplicates(subset=["mapid"]) if "mapid" in df.columns else df
    counts = {str(k): int(v) for k, v in
              per["clinical_stage"].value_counts(dropna=True).items()}
    ordered = {lab: counts.get(lab, 0) for lab in labels}
    late = sum(v for k, v in ordered.items() if k in list(labels)[2:])
    early = sum(v for k, v in ordered.items() if k in list(labels)[:2])
    n_populated = sum(1 for v in ordered.values() if v >= min_per_group)
    out = dict(counts=ordered, n_participants=int(sum(ordered.values())),
               n_stages_populated=n_populated, n_early=early, n_late=late)
    if n_populated < 3:
        out["verdict"] = "cannot address a two-phase model"
        out["reason"] = (
            f"only {n_populated} disease stage(s) have >= {min_per_group} participants. "
            "A biphasic trajectory needs people at both ends of the disease course; with "
            "this cohort only one limb is sampled, so a null result here is NOT evidence "
            "against the hypothesis.")
    elif late < min_per_group * 2:
        out["verdict"] = "weak for a two-phase model"
        out["reason"] = (
            f"only {late} participant(s) are at MCI or dementia stage. Like the reference "
            "cohort (Ranasinghe et al., CDR 0.5-1 only), this is largely the EARLY limb, "
            "so a monotone relationship is what would be expected.")
    else:
        out["verdict"] = "can address a two-phase model"
        out["reason"] = (f"{early} early and {late} later-stage participant(s) - both "
                         "limbs are represented.")
    return out


def biphasic_on_stage(df: pd.DataFrame, sleep_stage: str, labels: Sequence[str],
                      min_n: int = 20, n_boot: int = 1000) -> Dict[str, Any]:
    """The exploratory biphasic test, on the ORDERED disease-stage axis."""
    d = one_row_per_participant(df, sleep_stage, ["exponent", "clinical_stage"])
    if "clinical_stage" not in d.columns:
        return dict(sleep_stage=sleep_stage, note="clinical staging unavailable")
    d = d[d["clinical_stage"].notna()]
    order = {lab: i for i, lab in enumerate(labels)}
    d = d.assign(stage_rank=d["clinical_stage"].astype(str).map(order))
    d = d[d["stage_rank"].notna()]
    n = len(d)
    out: Dict[str, Any] = dict(sleep_stage=sleep_stage, n_participants=n,
                               axis="clinical stage (ordered)")
    if n < min_n:
        out["note"] = f"need >= {min_n} participants (have {n})"
        return out
    x = d["stage_rank"].to_numpy(dtype=float)
    y = pd.to_numeric(d["exponent"], errors="coerce").to_numpy(dtype=float)

    if _sps is not None:
        rho, prho = _sps.spearmanr(x, y)
        out.update(monotone_trend_rho=round(float(rho), 4),
                   monotone_trend_p=round(float(prho), 5))
    out["two_lines"] = two_lines_test(x, y, min_per_side=max(5, min_n // 4))
    out["turning_point"] = bootstrap_turning_point(x, y, n_boot=n_boot)
    tl, tp = out["two_lines"], out["turning_point"]
    out["supports_biphasic"] = bool(tl.get("supports_biphasic")
                                    and tp.get("in_range")
                                    and tp.get("well_located", False))
    return out


# ---------------------------------------------------------------------------
# orchestrator
# ---------------------------------------------------------------------------
def compute_trajectory(analysis_df: pd.DataFrame, cfg_traj: Dict[str, Any],
                       stage_order: Sequence[str], correct_fn=None) -> Dict[str, Any]:
    """Everything: the paper replication first, the exploratory biphasic test second."""
    out: Dict[str, Any] = dict(enabled=bool(cfg_traj.get("enabled", True)))
    if analysis_df is None or analysis_df.empty:
        out["note"] = ("no linked participant data - the biomarker join produced no rows "
                       "(see the linkage report)")
        return out
    if not out["enabled"]:
        out["note"] = "trajectory analysis disabled in config"
        return out

    df = analysis_df.copy()
    if "slope" not in df.columns and "exponent" in df.columns:
        df["slope"] = -pd.to_numeric(df["exponent"], errors="coerce")

    cs_cfg = dict(cfg_traj.get("clinical_stage") or {})
    labels = list(cs_cfg.get("labels") or [])
    if cs_cfg.get("enabled", True) and labels:
        df["clinical_stage"] = clinical_stage(df, cs_cfg)
    else:
        df["clinical_stage"] = pd.NA

    sleep_stages = [s for s in stage_order if (df["stage"].astype(str) == s).any()]
    covariates = [c for c in (cfg_traj.get("covariates") or []) if c in df.columns]
    min_n = int(cfg_traj.get("min_n", 20))
    n_boot = int(cfg_traj.get("bootstrap_n", 1000))
    markers = list(cfg_traj.get("markers") or DEFAULT_MARKERS)
    markers = [m for m in markers if str(m.get("column")) in df.columns]

    out.update(sleep_stages_tested=sleep_stages, covariates=covariates,
               markers_tested=[m["column"] for m in markers])
    if not markers:
        out["note"] = ("none of the configured trajectory.markers are columns in the ADRC "
                       "cohort table - check the names in ADRC_eeg.csv")

    # ---- PRIMARY: directional marker tests --------------------------------------
    results = [test_marker(df, s, m, covariates, min_n)
               for s in sleep_stages for m in markers]
    out["per_marker"] = results
    rows, pvals = [], []
    for r in results:
        if r.get("note"):
            continue
        rows.append(dict(
            sleep_stage=r["sleep_stage"], marker=r["marker"], label=r["label"],
            n=r["n_participants"],
            predicted=r.get("predicted_exponent_direction", ""),
            observed=r.get("observed_exponent_direction", ""),
            matches_prediction=r.get("direction_matches_prediction", False),
            spearman_rho=r.get("spearman_rho", ""),
            adjusted_beta_exponent=r.get("adjusted_beta_exponent", ""),
            adjusted_beta_slope=r.get("adjusted_beta_slope", ""),
            adjusted_p_raw=r.get("adjusted_p", ""),
            interpretation=r.get("interpretation", "")))
        pvals.append(r.get("adjusted_p") if isinstance(r.get("adjusted_p"), (int, float))
                     else 1.0)
    table = pd.DataFrame(rows)
    if len(table) and correct_fn is not None:
        adj = correct_fn(pvals, cfg_traj.get("correction", "holm"))
        table["adjusted_p_corrected"] = [round(float(a), 5) for a in adj]
        table["significant_and_predicted"] = [
            bool(a < 0.05 and m) for a, m in zip(adj, table["matches_prediction"])]
        # write the corrected p back onto the per-marker records, so the figure annotates
        # panels with the p a reader should actually be judging - not the raw one
        for r, a in zip((r for r in results if not r.get("note")), adj):
            r["p_adjusted"] = round(float(a), 5)
    out["table"] = table
    out["replicated_in"] = ([f"{r['sleep_stage']} vs {r['marker']}"
                             for _, r in table.iterrows()
                             if r.get("significant_and_predicted")]
                            if "significant_and_predicted" in table.columns else [])

    # ---- PRIMARY: group and quartile analyses ------------------------------------
    gc_cfg = dict(cfg_traj.get("group_comparison") or {})
    if gc_cfg.get("enabled", True):
        col = str(gc_cfg.get("column", "cdr_bin"))
        out["group_comparison"] = [group_comparison(df, s, col, covariates)
                                   for s in sleep_stages]
    mq_cfg = dict(cfg_traj.get("cognition_quartiles") or {})
    if mq_cfg.get("enabled", True):
        col = str(mq_cfg.get("column", "MMSE"))
        out["cognition_quartiles"] = [mmse_quartiles(df, s, col) for s in sleep_stages]

    # ---- EXPLORATORY: biphasic ---------------------------------------------------
    bp_cfg = dict(cfg_traj.get("biphasic") or {})
    if bp_cfg.get("enabled", True) and labels:
        out["coverage"] = stage_coverage(df, labels)
        bp = [biphasic_on_stage(df, s, labels, min_n, n_boot) for s in sleep_stages]
        out["biphasic"] = bp
        out["biphasic_table"] = pd.DataFrame([
            dict(sleep_stage=b["sleep_stage"], n=b.get("n_participants", 0),
                 monotone_rho=b.get("monotone_trend_rho", ""),
                 monotone_p=b.get("monotone_trend_p", ""),
                 shape=(b.get("two_lines") or {}).get("shape", ""),
                 p_low=(b.get("two_lines") or {}).get("p_low", ""),
                 p_high=(b.get("two_lines") or {}).get("p_high", ""),
                 # a turning point outside the data is not an estimate of anything -
                 # printing the number invites someone to quote it
                 turning_point=((b.get("turning_point") or {}).get("turning_point", "")
                                if (b.get("turning_point") or {}).get("in_range")
                                else ""),
                 turning_point_in_data=bool((b.get("turning_point") or {}).get("in_range")),
                 supports_biphasic=b.get("supports_biphasic", False),
                 note=b.get("note", ""))
            for b in bp])
        out["biphasic_supported_in"] = [b["sleep_stage"] for b in bp
                                        if b.get("supports_biphasic")]
    out["analysis_df"] = df
    return out
