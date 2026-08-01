"""Publication-quality cohort figures. Clean, labelled, colour-blind-friendly, 300 dpi.

Every function guards on data availability and returns a path or None, so a small or
incomplete cohort simply produces fewer figures instead of crashing the batch.
"""
from __future__ import annotations

import os
import warnings
from typing import Any, Dict, List, Optional, Sequence

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

plt.rcParams.update({
    "figure.dpi": 120, "savefig.dpi": 300, "font.size": 11,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.titlesize": 13, "axes.labelsize": 12, "axes.grid": True,
    "grid.alpha": 0.25, "legend.frameon": False,
})

STAGE_COLORS = {"W": "#8d99ae", "N1": "#90be6d", "N2": "#2a6f97",
                "N3": "#5c3d99", "R": "#e07a5f", "ALL": "#333333"}
DEFAULT_ORDER = ["W", "N1", "N2", "N3", "R"]


def _c(stage: str) -> str:
    return STAGE_COLORS.get(str(stage).upper(), "#7f8c8d")


def _order(stages: Sequence[str], order: Optional[Sequence[str]] = None) -> List[str]:
    ref = [str(s).upper() for s in (order or DEFAULT_ORDER)]
    return sorted(set(str(s).upper() for s in stages),
                  key=lambda s: (ref.index(s) if s in ref else 99, s))


def _num(s):
    return pd.to_numeric(s, errors="coerce")


# ---------------------------------------------------------------------------
def exponent_by_stage(long: pd.DataFrame, comp: Dict[str, Any], out_dir: str,
                      order: Optional[Sequence[str]] = None) -> Optional[str]:
    """The headline figure: exponent per sleep stage, with each participant's own
    profile drawn behind the group mean so within-person consistency is visible."""
    if long is None or long.empty:
        return None
    stages = _order(long["stage"].unique(), order)
    if len(stages) < 2:
        return None
    pp = comp.get("matrix")
    fig, ax = plt.subplots(figsize=(8.5, 5.6))
    x = list(range(len(stages)))

    # per-participant spaghetti (only for participants with the full profile)
    if isinstance(pp, pd.DataFrame) and not pp.empty:
        common = [s for s in stages if s in pp.columns]
        if len(common) >= 2:
            xi = [stages.index(s) for s in common]
            for _, row in pp[common].iterrows():
                ax.plot(xi, row.values.astype(float), "-", color="#b0b7c3",
                        alpha=0.55, linewidth=1.0, zorder=1)

    rng = np.random.default_rng(1)
    means, sems = [], []
    for i, stage in enumerate(stages):
        vals = _num(long[long["stage"] == stage]["exponent"]).dropna().values
        if len(vals):
            ax.scatter(rng.normal(i, 0.055, len(vals)), vals, s=26, alpha=0.5,
                       color=_c(stage), edgecolor="none", zorder=2)
        means.append(float(np.mean(vals)) if len(vals) else np.nan)
        sems.append(float(np.std(vals, ddof=1) / np.sqrt(len(vals))) if len(vals) > 1 else 0.0)
    ax.errorbar(x, means, yerr=sems, color="#22333b", marker="s", markersize=10,
                linewidth=2.5, capsize=5, zorder=4, label="group mean ± SEM")

    ax.set_xticks(x)
    ax.set_xticklabels(stages)
    for tick, s in zip(ax.get_xticklabels(), stages):
        tick.set_color(_c(s))
        tick.set_fontweight("bold")
    ax.set_xlabel("Sleep stage")
    ax.set_ylabel("Aperiodic exponent")
    ax.set_title("Aperiodic exponent by sleep stage")

    lines = []
    if comp.get("p_value") is not None and not comp.get("note"):
        lines.append(f"{comp.get('test','omnibus')}: stat={comp.get('statistic')}, "
                     f"p={comp.get('p_value')} (n={comp.get('n_participants')} participants)")
        sig = [ph["pair"] for ph in comp.get("posthoc", []) if ph.get("significant")]
        if sig:
            lines.append("significant pairs (" + comp.get("correction", "holm") + "): "
                         + ", ".join(sig))
    elif comp.get("note"):
        lines.append(str(comp["note"]))
    if lines:
        ax.text(0.02, 0.98, "\n".join(lines), transform=ax.transAxes, va="top", ha="left",
                fontsize=8.5,
                bbox=dict(boxstyle="round", facecolor="#fff8e6", edgecolor="#e9a23b"))
    ax.legend(loc="lower right", fontsize=9)
    fig.tight_layout()
    p = os.path.join(out_dir, "fig_exponent_by_stage.png")
    fig.savefig(p, bbox_inches="tight")
    plt.close(fig)
    return p


def night_drift_figure(long: pd.DataFrame, drift: Dict[str, Any], out_dir: str,
                       order: Optional[Sequence[str]] = None) -> Optional[str]:
    """Distribution of per-night drift slopes (exponent units per hour) by stage."""
    table = (drift or {}).get("table")
    if long is None or long.empty or "drift_per_hour" not in long.columns:
        return None
    d = long.dropna(subset=["drift_per_hour"])
    if d.empty:
        return None
    stages = _order(d["stage"].unique(), order)
    fig, ax = plt.subplots(figsize=(8.5, 5))
    rng = np.random.default_rng(2)
    for i, stage in enumerate(stages):
        vals = _num(d[d["stage"] == stage]["drift_per_hour"]).dropna().values
        if not len(vals):
            continue
        ax.scatter(rng.normal(i, 0.06, len(vals)), vals, s=40, alpha=0.7,
                   color=_c(stage), edgecolor="white", zorder=3)
        ax.errorbar([i], [np.mean(vals)],
                    yerr=[np.std(vals, ddof=1) / np.sqrt(len(vals))] if len(vals) > 1 else [0],
                    color="#22333b", marker="s", markersize=9, capsize=5, zorder=4)
    ax.axhline(0, color="#e63946", linestyle="--", alpha=0.8, label="no drift")
    ax.set_xticks(range(len(stages)))
    ax.set_xticklabels(stages)
    ax.set_xlabel("Sleep stage")
    ax.set_ylabel("Exponent change per hour of the night")
    ax.set_title("Does the exponent drift across the night?\n"
                 "(one dot per night; above 0 = the 1/f slope steepens as the night goes on)")
    if isinstance(table, pd.DataFrame) and not table.empty:
        txt = "\n".join(f"{r['stage']}: mean {r['mean_slope_per_hour']:+}/h, "
                        f"p={r.get('p_adjusted', r.get('p_raw', ''))} "
                        f"(n={r['n_participants']})" for _, r in table.iterrows())
        ax.text(0.02, 0.02, txt, transform=ax.transAxes, va="bottom", ha="left", fontsize=8.5,
                bbox=dict(boxstyle="round", facecolor="#eef4f8", edgecolor="#8fb3cc"))
    ax.legend(loc="upper right", fontsize=9)
    fig.tight_layout()
    p = os.path.join(out_dir, "fig_night_drift.png")
    fig.savefig(p, bbox_inches="tight")
    plt.close(fig)
    return p


def thirds_figure(thirds: Dict[str, Any], out_dir: str) -> Optional[str]:
    pp = (thirds or {}).get("matrix")
    if not isinstance(pp, pd.DataFrame) or pp.empty:
        return None
    cols = ["early_exponent", "middle_exponent", "late_exponent"]
    cols = [c for c in cols if c in pp.columns]
    if len(cols) < 2:
        return None
    fig, ax = plt.subplots(figsize=(7, 5))
    x = list(range(len(cols)))
    for _, row in pp[cols].iterrows():
        ax.plot(x, row.values.astype(float), "-o", color="#b0b7c3", alpha=0.6,
                markersize=4, linewidth=1)
    means = [float(pp[c].mean()) for c in cols]
    sems = [float(pp[c].std(ddof=1) / np.sqrt(len(pp))) if len(pp) > 1 else 0.0 for c in cols]
    ax.errorbar(x, means, yerr=sems, color="#2a6f97", marker="s", markersize=10,
                linewidth=2.5, capsize=5, zorder=4, label="group mean ± SEM")
    ax.set_xticks(x)
    ax.set_xticklabels([c.replace("_exponent", "") for c in cols])
    ax.set_xlabel("Third of the night")
    ax.set_ylabel("Aperiodic exponent")
    stage = thirds.get("stage", "")
    ax.set_title(f"{stage} exponent by third of the night")
    if thirds.get("p_value") is not None:
        ax.text(0.02, 0.98, f"{thirds.get('test','')}: p={thirds.get('p_value')} "
                            f"(n={thirds.get('n_participants')})",
                transform=ax.transAxes, va="top", fontsize=9,
                bbox=dict(boxstyle="round", facecolor="#fff8e6", edgecolor="#e9a23b"))
    ax.legend(fontsize=9)
    fig.tight_layout()
    p = os.path.join(out_dir, "fig_thirds_of_night.png")
    fig.savefig(p, bbox_inches="tight")
    plt.close(fig)
    return p


def dose_overlay(results: List[Any], out_dir: str) -> Optional[str]:
    """Every night's exponent-vs-clean-minutes curve, one colour per participant."""
    from matplotlib.lines import Line2D
    trajs = [(r.subject_id, r.duration_df, getattr(r.metadata, "participant", ""))
             for r in results
             if getattr(r, "duration_df", None) is not None and not r.duration_df.empty]
    if not trajs:
        return None
    participants = sorted({p for _, _, p in trajs if p})
    cmap = plt.get_cmap("tab20" if len(participants) > 10 else "tab10")
    pcolor = {p: cmap(i % cmap.N) for i, p in enumerate(participants)}
    fig, ax = plt.subplots(figsize=(9.5, 5.5))
    for sid, df, part in trajs:
        df = df.sort_values("clean_minutes")
        ax.plot(df["clean_minutes"], _num(df["exponent_all"]),
                color=pcolor.get(part, "#888888"), alpha=0.85, linewidth=1.4)
    handles = [Line2D([0], [0], color=pcolor[p], lw=2, label=p) for p in participants]
    ax.legend(handles=handles, title="participant", fontsize=7, ncol=2, loc="lower right")
    ax.set_xlabel("Clean sleep used (minutes)")
    ax.set_ylabel("Aperiodic exponent")
    ax.set_title("Exponent vs amount of clean sleep — one line per night")
    fig.tight_layout()
    p = os.path.join(out_dir, "fig_dose_overlay.png")
    fig.savefig(p, bbox_inches="tight")
    plt.close(fig)
    return p


def reliability_curve(reliab: Dict[str, Any], adj: Dict[str, Any],
                      out_dir: str) -> Optional[str]:
    curve = (reliab or {}).get("curve")
    adj_curve = (adj or {}).get("curve")
    have_sh = curve is not None and len(curve) > 0
    have_adj = adj_curve is not None and len(adj_curve) > 0
    if not have_sh and not have_adj:
        return None
    fig, ax = plt.subplots(figsize=(9, 5))
    if have_sh:
        min_n = int(reliab.get("min_n", 5))
        m = _num(curve["minutes"])
        sh = _num(curve["split_half_reliability"])
        n_sh = _num(curve["n_split_half"])
        ok = sh.notna() & (n_sh >= min_n)
        if ok.any():
            ax.plot(m[ok], sh[ok], marker="o", color="#2a6f97",
                    label="split-half (odd vs even epochs)")
            ax.axhline(reliab.get("split_half_target", 0.90), color="#2a6f97",
                       linestyle=":", alpha=0.6)
    if have_adj:
        am, ai = _num(adj_curve["minutes"]), _num(adj_curve["icc"])
        ok = ai.notna()
        if ok.any():
            ax.plot(am[ok], ai[ok], marker="s", color="#e07a5f",
                    label="adjacent-minute ICC (1v2, 2v3, …)")
        ax.axhline(adj.get("icc_target", 0.75), color="#e07a5f", linestyle=":", alpha=0.6)
        v = adj.get("minutes_to_stable_icc", "")
        if v not in ("", None):
            ax.axvline(float(v), color="#e07a5f", linestyle="--", alpha=0.6,
                       label=f"rank order stable by {float(v):.0f} min")
    ax.set_ylim(0, 1.02)
    ax.set_xlabel("Clean sleep used (minutes)")
    ax.set_ylabel("Reliability")
    ax.set_title("Reliability of the aperiodic exponent vs amount of clean sleep")
    ax.legend(loc="lower right")
    fig.tight_layout()
    p = os.path.join(out_dir, "fig_reliability_by_duration.png")
    fig.savefig(p, bbox_inches="tight")
    plt.close(fig)
    return p


def group_dose_curve(group_exp: Dict[str, Any], out_dir: str) -> Optional[str]:
    df = (group_exp or {}).get("overall")
    if df is None or len(df) == 0:
        return None
    fig, ax = plt.subplots(figsize=(9, 5))
    m, mean = _num(df["minutes"]), _num(df["mean"])
    sem = _num(df["sem"]).fillna(0)
    ax.plot(m, mean, color="#2a6f97", linewidth=2.4, label="group mean ± SEM")
    ax.fill_between(m, mean - sem, mean + sem, color="#2a6f97", alpha=0.18)
    ax.set_xlabel("Clean sleep used (minutes)")
    ax.set_ylabel("Aperiodic exponent (group mean)")
    ax.set_title("How the group exponent changes with the amount of sleep used")
    ax.legend(loc="lower right")
    fig.tight_layout()
    p = os.path.join(out_dir, "fig_group_exponent_by_duration.png")
    fig.savefig(p, bbox_inches="tight")
    plt.close(fig)
    return p


def quality_scatter(long: pd.DataFrame, out_dir: str,
                    order: Optional[Sequence[str]] = None) -> Optional[str]:
    if long is None or long.empty:
        return None
    d = long.dropna(subset=["r_squared"])
    if d.empty:
        return None
    fig, ax = plt.subplots(figsize=(8, 5))
    for stage in _order(d["stage"].unique(), order):
        g = d[d["stage"] == stage]
        ax.scatter(_num(g["clean_minutes"]), _num(g["r_squared"]), s=42, alpha=0.8,
                   color=_c(stage), edgecolor="white", label=stage)
    ax.axhline(0.9, linestyle="--", color="gray", label="r² = 0.90")
    ax.set_xlabel("Clean minutes of that stage")
    ax.set_ylabel("Fit r²")
    ax.set_title("Fit quality vs how much clean data the stage had")
    ax.legend(fontsize=9, ncol=3)
    fig.tight_layout()
    p = os.path.join(out_dir, "fig_quality.png")
    fig.savefig(p, bbox_inches="tight")
    plt.close(fig)
    return p


def stage_yield(long: pd.DataFrame, out_dir: str,
                order: Optional[Sequence[str]] = None) -> Optional[str]:
    """How much clean data each stage actually yields - the practical constraint on
    every stage-wise analysis in this study."""
    if long is None or long.empty:
        return None
    stages = _order(long["stage"].unique(), order)
    fig, axes = plt.subplots(1, 2, figsize=(13, 4.8))
    ax = axes[0]
    rng = np.random.default_rng(3)
    for i, stage in enumerate(stages):
        vals = _num(long[long["stage"] == stage]["clean_minutes"]).dropna().values
        if not len(vals):
            continue
        ax.scatter(rng.normal(i, 0.06, len(vals)), vals, s=36, alpha=0.7,
                   color=_c(stage), edgecolor="white")
        ax.plot([i - 0.25, i + 0.25], [np.median(vals)] * 2, color="#22333b", linewidth=2.5)
    ax.set_xticks(range(len(stages)))
    ax.set_xticklabels(stages)
    ax.set_ylabel("Clean minutes per night")
    ax.set_xlabel("Sleep stage")
    ax.set_title("Clean data yield by stage (bar = median)")

    ax = axes[1]
    for i, stage in enumerate(stages):
        vals = _num(long[long["stage"] == stage]["pct_epochs_kept"]).dropna().values
        if not len(vals):
            continue
        ax.scatter(rng.normal(i, 0.06, len(vals)), vals, s=36, alpha=0.7,
                   color=_c(stage), edgecolor="white")
        ax.plot([i - 0.25, i + 0.25], [np.median(vals)] * 2, color="#22333b", linewidth=2.5)
    ax.set_xticks(range(len(stages)))
    ax.set_xticklabels(stages)
    ax.set_ylim(0, 105)
    ax.set_ylabel("% of that stage's epochs kept")
    ax.set_xlabel("Sleep stage")
    ax.set_title("Artifact rejection by stage")
    fig.tight_layout()
    p = os.path.join(out_dir, "fig_stage_yield.png")
    fig.savefig(p, bbox_inches="tight")
    plt.close(fig)
    return p


def band_sensitivity_figure(band: Dict[str, Any], long: pd.DataFrame, out_dir: str,
                            order: Optional[Sequence[str]] = None) -> Optional[str]:
    if long is None or long.empty or "alt_exponent" not in long.columns:
        return None
    d = long.dropna(subset=["exponent", "alt_exponent"])
    if len(d) < 3:
        return None
    fig, ax = plt.subplots(figsize=(6.5, 6))
    for stage in _order(d["stage"].unique(), order):
        g = d[d["stage"] == stage]
        ax.scatter(g["exponent"], g["alt_exponent"], s=45, alpha=0.8, color=_c(stage),
                   edgecolor="white", label=stage)
    lo = float(min(d["exponent"].min(), d["alt_exponent"].min()))
    hi = float(max(d["exponent"].max(), d["alt_exponent"].max()))
    ax.plot([lo, hi], [lo, hi], "--", color="gray", label="identity")
    ax.set_xlabel("Exponent — primary fit band")
    ax.set_ylabel("Exponent — sensitivity fit band")
    ax.set_title("Does the conclusion depend on the fit band?")
    ax.legend(fontsize=9, ncol=2)
    fig.tight_layout()
    p = os.path.join(out_dir, "fig_band_sensitivity.png")
    fig.savefig(p, bbox_inches="tight")
    plt.close(fig)
    return p


def biomarker_figure(bio: Dict[str, Any], out_dir: str, primary_stage: str = "N2",
                     max_panels: int = 6) -> Optional[str]:
    """Scatter/box panels for the strongest biomarker associations in the primary stage."""
    table = (bio or {}).get("table")
    merged = (bio or {}).get("merged")
    if not isinstance(table, pd.DataFrame) or table.empty or merged is None:
        return None
    t = table[table["stage"].astype(str).str.upper() == str(primary_stage).upper()]
    if t.empty:
        t = table
    t = t.sort_values("p_adjusted").head(max_panels)
    if t.empty:
        return None
    m = merged[merged["stage"].astype(str).str.upper() == str(primary_stage).upper()]
    if m.empty:
        m = merged
    n = len(t)
    ncol = min(3, n)
    nrow = int(np.ceil(n / ncol))
    fig, axes = plt.subplots(nrow, ncol, figsize=(5.0 * ncol, 4.4 * nrow), squeeze=False)
    for ax, (_, r) in zip(axes.ravel(), t.iterrows()):
        var = str(r["variable"])
        if r["kind"] == "continuous":
            d = m[["exponent", var]].copy()
            d[var] = _num(d[var])
            d = d.dropna()
            ax.scatter(d[var], d["exponent"], s=55, color="#2a6f97", edgecolor="white", zorder=3)
            if len(d) >= 3 and float(d[var].std()) > 0:
                z = np.polyfit(d[var].values, d["exponent"].values, 1)
                xs = np.linspace(d[var].min(), d[var].max(), 50)
                ax.plot(xs, z[0] * xs + z[1], "--", color="#e07a5f")
            ax.set_xlabel(var)
            ax.set_title(f"{var}\nrho={r.get('spearman_rho')}, p(adj)={r.get('p_adjusted')}, "
                         f"n={r.get('n')}", fontsize=10)
        else:
            d = m[["exponent", var]].copy()
            d[var] = d[var].astype(str).str.strip()
            d = d[d[var] != ""]
            groups = [(k, g["exponent"].astype(float).values) for k, g in d.groupby(var)]
            rng = np.random.default_rng(0)
            for i, (k, vals) in enumerate(groups):
                ax.scatter(rng.normal(i, 0.05, len(vals)), vals, s=55, alpha=0.8,
                           color="#2a6f97", edgecolor="white", zorder=3)
                ax.plot([i - 0.22, i + 0.22], [np.mean(vals)] * 2, color="#22333b", linewidth=2.5)
            ax.set_xticks(range(len(groups)))
            ax.set_xticklabels([k for k, _ in groups])
            ax.set_xlabel(var)
            ax.set_title(f"{var}\n{r.get('test','')}, p(adj)={r.get('p_adjusted')}, "
                         f"n={r.get('n')}", fontsize=10)
        ax.set_ylabel(f"{primary_stage} aperiodic exponent")
    for ax in axes.ravel()[n:]:
        ax.axis("off")
    fig.suptitle(f"Aperiodic exponent vs participant variables ({primary_stage})",
                 fontsize=13)
    fig.tight_layout()
    p = os.path.join(out_dir, "fig_biomarkers.png")
    fig.savefig(p, bbox_inches="tight")
    plt.close(fig)
    return p


def clinical_stage_figure(traj: Dict[str, Any], out_dir: str,
                          order: Optional[Sequence[str]] = None) -> Optional[str]:
    """THE figure for the biphasic hypothesis: exponent across the AD continuum.

    One line per sleep stage across the ordered clinical stages. A biphasic pattern
    appears as a dip or a peak in the middle of the ordering rather than a straight
    climb or fall.
    """
    clinical = (traj or {}).get("clinical") or []
    usable = [c for c in clinical if c.get("group_means")]
    if not usable:
        return None
    labels: List[str] = []
    for c in usable:
        for g in c.get("groups", []):
            if g not in labels:
                labels.append(g)
    if len(labels) < 3:
        return None

    fig, ax = plt.subplots(figsize=(9.5, 5.8))
    x = list(range(len(labels)))
    for c in _order([u["sleep_stage"] for u in usable], order):
        rec = next((u for u in usable if u["sleep_stage"] == c), None)
        if rec is None:
            continue
        means = [rec["group_means"].get(g, np.nan) for g in labels]
        sems = [rec.get("group_sems", {}).get(g, 0.0) for g in labels]
        ax.errorbar(x, means, yerr=sems, marker="o", markersize=8, linewidth=2.4,
                    capsize=4, color=_c(c), label=c)
    ax.set_xticks(x)
    ax.set_xticklabels([l.replace(" (", "\n(") for l in labels], fontsize=9)
    ax.set_xlabel("Alzheimer's continuum stage")
    ax.set_ylabel("Aperiodic exponent")
    ax.set_title("Aperiodic exponent across the Alzheimer's continuum\n"
                 "(the biphasic hypothesis predicts a dip early and a rise later, "
                 "not a straight line)", fontsize=11)
    lines = []
    for rec in usable:
        if rec.get("quadratic_contrast_p") not in (None, ""):
            lines.append(f"{rec['sleep_stage']}: trend rho={rec.get('linear_trend_rho')} "
                         f"(p={rec.get('linear_trend_p')}), quadratic p="
                         f"{rec.get('quadratic_contrast_p')}")
    if lines:
        ax.text(0.02, 0.02, "\n".join(lines[:5]), transform=ax.transAxes, va="bottom",
                fontsize=8.5,
                bbox=dict(boxstyle="round", facecolor="#eef4f8", edgecolor="#8fb3cc"))
    ax.legend(fontsize=9, ncol=5, loc="upper right")
    fig.tight_layout()
    p = os.path.join(out_dir, "fig_clinical_stage.png")
    fig.savefig(p, bbox_inches="tight")
    plt.close(fig)
    return p


def trajectory_figure(traj: Dict[str, Any], out_dir: str, primary_stage: str = "N2",
                      max_panels: int = 6) -> Optional[str]:
    """Exponent vs each continuous disease axis, with the fitted curve and the split.

    Each panel draws the participants, a quadratic fit, and the **two fitted line
    segments** from the two-lines test with the break marked - so a reader can see
    whether the reversal the statistics claim is actually visible in the cloud of points.
    """
    df = (traj or {}).get("analysis_df")
    results = [r for r in ((traj or {}).get("per_axis") or []) if not r.get("note")]
    if df is None or getattr(df, "empty", True) or not results:
        return None
    prim = [r for r in results if str(r["sleep_stage"]).upper() == str(primary_stage).upper()]
    chosen = (prim or results)[:max_panels]
    if not chosen:
        return None

    n = len(chosen)
    ncol = min(3, n)
    nrow = int(np.ceil(n / ncol))
    fig, axes = plt.subplots(nrow, ncol, figsize=(5.2 * ncol, 4.4 * nrow), squeeze=False)
    for ax, r in zip(axes.ravel(), chosen):
        sleep_stage, axis = r["sleep_stage"], r["axis"]
        d = df[df["stage"].astype(str) == sleep_stage]
        if "mapid" in d.columns:
            d = d.groupby("mapid", as_index=False)[[axis, "exponent"]].mean()
        x = _num(d[axis]).to_numpy(dtype=float)
        y = _num(d["exponent"]).to_numpy(dtype=float)
        ok = np.isfinite(x) & np.isfinite(y)
        x, y = x[ok], y[ok]
        ax.scatter(x, y, s=42, alpha=0.75, color=_c(sleep_stage), edgecolor="white",
                   zorder=3)
        if len(x) >= 6 and np.std(x) > 0:
            xs = np.linspace(x.min(), x.max(), 100)
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    a, b, c0 = np.polyfit(x, y, 2)
                ax.plot(xs, a * xs ** 2 + b * xs + c0, "-", color="#22333b",
                        linewidth=2, label="quadratic fit", zorder=4)
            except Exception:
                pass
        tl = r.get("two_lines", {})
        bp = tl.get("breakpoint", "")
        if bp not in ("", None) and len(x) >= 8:
            bp = float(bp)
            ax.axvline(bp, color="#e07a5f", linestyle="--", alpha=0.8,
                       label=f"break at {bp:.2f}", zorder=2)
            for mask, lab in ((x <= bp, None), (x > bp, None)):
                if mask.sum() >= 3 and np.std(x[mask]) > 0:
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore")
                        z = np.polyfit(x[mask], y[mask], 1)
                    xr = np.linspace(x[mask].min(), x[mask].max(), 20)
                    ax.plot(xr, z[0] * xr + z[1], "-", color="#e07a5f", linewidth=2.4,
                            alpha=0.9, zorder=5, label=lab)
        verdict = "biphasic supported" if r.get("supports_biphasic") else "not biphasic"
        ax.set_title(f"{sleep_stage} vs {axis}  (n={r['n_participants']})\n"
                     f"{tl.get('shape') or 'no reversal'} — {verdict}", fontsize=10)
        ax.set_xlabel(axis)
        ax.set_ylabel("Aperiodic exponent")
        ax.legend(fontsize=8, loc="best")
    for ax in axes.ravel()[n:]:
        ax.axis("off")
    fig.suptitle("Aperiodic exponent vs disease severity — is the relationship biphasic?",
                 fontsize=13)
    fig.tight_layout()
    p = os.path.join(out_dir, "fig_trajectory.png")
    fig.savefig(p, bbox_inches="tight")
    plt.close(fig)
    return p


def build_all(st: Dict[str, Any], results: List[Any], out_dir: str) -> Dict[str, str]:
    long = st.get("long")
    order = st.get("stage_order")
    figs = {
        "exponent_by_stage": exponent_by_stage(long, st.get("stage_comparison") or {},
                                               out_dir, order),
        "stage_yield": stage_yield(long, out_dir, order),
        "night_drift": night_drift_figure(long, st.get("night_drift") or {}, out_dir, order),
        "thirds_of_night": thirds_figure(st.get("thirds") or {}, out_dir),
        "reliability_by_duration": reliability_curve(st.get("duration_reliability") or {},
                                                     st.get("adjacent_icc") or {}, out_dir),
        "group_exponent_by_duration": group_dose_curve(st.get("group_exponent_duration") or {},
                                                       out_dir),
        "dose_overlay": dose_overlay(results, out_dir),
        "quality": quality_scatter(long, out_dir, order),
        "band_sensitivity": band_sensitivity_figure(st.get("band_sensitivity") or {}, long,
                                                    out_dir, order),
        "biomarkers": biomarker_figure(st.get("biomarkers") or {}, out_dir,
                                       st.get("primary_stage", "N2")),
        "clinical_stage": clinical_stage_figure(st.get("trajectory") or {}, out_dir, order),
        "trajectory": trajectory_figure(st.get("trajectory") or {}, out_dir,
                                        st.get("primary_stage", "N2")),
    }
    return {k: v for k, v in figs.items() if v}
