"""Assemble cohort statistics + figures into CSVs and a single HTML report a
researcher can read top-to-bottom (or hand to a mentor) and understand the study.
"""
from __future__ import annotations

import html
import os
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd

from ..config import Config
from ..logging_utils import banner, info, warn
from . import figures as F
from . import gallery as G
from . import stats as S


def _df_html(df) -> str:
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return "<p class='muted'>Not enough data for this analysis yet.</p>"
    return df.to_html(index=False, border=0, classes="tbl", na_rep="")


def _dict_html(d: Dict[str, Any]) -> str:
    if not d:
        return "<p class='muted'>Not available.</p>"
    rows = "".join(
        f"<tr><td class='k'>{html.escape(str(k))}</td><td>{html.escape(str(v))}</td></tr>"
        for k, v in d.items()
        if not isinstance(v, (pd.DataFrame, pd.Series, list, dict)))
    return f"<table class='tbl'>{rows}</table>"


def _img(path: str, out_dir: Path) -> str:
    if not path:
        return ""
    rel = os.path.relpath(path, out_dir)
    return (f"<figure><img src='{html.escape(rel)}' "
            "style='max-width:100%;border:1px solid #e6e6e6;border-radius:6px'></figure>")


def _note_or(block: Dict[str, Any], render) -> str:
    if not block:
        return "<p class='muted'>Not available.</p>"
    if block.get("note") and not any(isinstance(v, pd.DataFrame) and not v.empty
                                     for v in block.values()):
        return f"<p class='muted'>{html.escape(str(block['note']))}</p>"
    return render(block)


def _stage_comparison_html(comp: Dict[str, Any]) -> str:
    if not comp or comp.get("note"):
        return f"<p class='muted'>{html.escape(str((comp or {}).get('note', 'unavailable')))}</p>"
    means = comp.get("stage_means", {})
    head = (f"<p><b>{html.escape(str(comp.get('test','omnibus')))}</b> across "
            f"{', '.join(comp.get('stages', []))} "
            f"(n={comp.get('n_participants')} participants): "
            f"statistic={comp.get('statistic')}, <b>p={comp.get('p_value')}</b>.<br>"
            "Mean exponent: " + ", ".join(f"{k} = {v}" for k, v in means.items()) + ".</p>")
    rows = "".join(
        f"<tr><td>{html.escape(ph['pair'])}</td><td>{ph['mean_diff']:+}</td>"
        f"<td>{ph.get('cohen_dz','')}</td><td>{ph.get('p_raw','')}</td>"
        f"<td>{ph.get('p_adjusted','')}</td>"
        f"<td>{'significant' if ph.get('significant') else 'ns'}</td></tr>"
        for ph in comp.get("posthoc", []))
    tbl = (f"<table class='tbl'><tr><th>pair</th><th>mean difference</th><th>Cohen's d<sub>z</sub></th>"
           f"<th>p (raw)</th><th>p ({html.escape(comp.get('correction','holm'))})</th><th></th></tr>"
           f"{rows}</table>") if rows else ""
    return head + tbl


def _biomarker_html(bio: Dict[str, Any]) -> str:
    if not bio:
        return "<p class='muted'>Not available.</p>"
    if bio.get("note"):
        extra = ""
        if bio.get("unmatched_recordings") or bio.get("unmatched_table_rows"):
            extra = (f"<p class='small'>Recording ids with no table row: "
                     f"{html.escape(str(bio.get('unmatched_recordings'))[:400])}<br>"
                     f"Table rows with no recording: "
                     f"{html.escape(str(bio.get('unmatched_table_rows'))[:400])}</p>")
        return (f"<p class='muted'>{html.escape(str(bio['note']))}</p>" + extra +
                "<p class='small'>To enable this section, set <code>stats.participants_csv</code> "
                "to a CSV with one row per participant and a <code>participant</code> column "
                "matching the ids parsed from your filenames (see "
                "<code>config/participants_example.csv</code>).</p>")
    head = (f"<p>Matched <b>{bio.get('n_matched')}</b> participant(s). Continuous variables "
            f"tested: {', '.join(bio.get('biomarker_columns', [])) or 'none'}. Group variables: "
            f"{', '.join(bio.get('group_columns', [])) or 'none'}. "
            f"{bio.get('n_tests')} tests, corrected with "
            f"<b>{html.escape(str(bio.get('correction')))}</b>.</p>")
    if bio.get("unmatched_recordings"):
        head += (f"<p class='warn'>{len(bio['unmatched_recordings'])} recording participant id(s) "
                 f"had no row in the table: {html.escape(str(bio['unmatched_recordings'])[:300])}. "
                 "Fix <code>metadata.patterns.participant</code> or the table's ids - these "
                 "participants are silently excluded from everything below.</p>")
    return head + _df_html(bio.get("table"))


def _linkage_html(meta: Dict[str, Any]) -> str:
    if not meta:
        return "<p class='muted'>Not attempted.</p>"
    if not meta.get("linked"):
        return (f"<p class='warn'>{html.escape(str(meta.get('note', 'not linked')))}."
                + (f" Strategy tried: <code>{html.escape(str(meta.get('strategy')))}</code>, "
                   f"match rate {meta.get('match_rate')}%."
                   if meta.get("strategy") else "")
                + " Run <code>adrc-pipeline link</code> to see which linkage strategy fits "
                  "your filenames.</p>")
    out = (f"<p>Linked with strategy <b>{html.escape(str(meta.get('strategy')))}</b> "
           f"({html.escape(str(meta.get('linkage_note', '')))}) &mdash; "
           f"<b>{meta.get('match_rate')}%</b> of EEG participant codes matched an ADRC id. "
           f"{meta.get('n_nights')} night(s) from {meta.get('n_participants')} "
           f"participant(s) carry participant data.</p>")
    unmatched = meta.get("unmatched_codes") or []
    if unmatched:
        out += (f"<p class='warn'>{len(unmatched)} EEG code(s) did not link and are absent "
                f"from everything below: {html.escape(str(unmatched[:12]))}"
                f"{' …' if len(unmatched) > 12 else ''}.</p>")
    return out


def _marker_html(traj: Dict[str, Any]) -> str:
    """The primary result: did we replicate the paper's directional predictions?"""
    if not traj or traj.get("note"):
        return (f"<p class='muted'>{html.escape(str((traj or {}).get('note', 'not run')))}."
                "</p>")
    bits: List[str] = []
    rep = traj.get("replicated_in") or []
    if rep:
        bits.append(f"<p class='warn'><b>Replicated in the predicted direction: "
                    f"{html.escape(', '.join(rep))}.</b> Significant after correction "
                    "<i>and</i> in the direction the paper predicts &mdash; both are "
                    "required, because a significant effect the wrong way round is not a "
                    "replication.</p>")
    else:
        bits.append("<p>No sleep-stage × marker combination was both significant after "
                    "correction and in the predicted direction. At an ADRC sleep cohort's "
                    "sample size that is an expected outcome, not a refutation &mdash; "
                    "read the effect sizes and the direction column.</p>")
    bits.append(_df_html(traj.get("table")))
    return "".join(bits)


def _coverage_html(cov: Dict[str, Any]) -> str:
    """Can this cohort even see two phases? Stated before any biphasic result."""
    if not cov or cov.get("note"):
        return f"<p class='muted'>{html.escape(str((cov or {}).get('note', 'unavailable')))}</p>"
    counts = cov.get("counts", {})
    tbl = "".join(f"<tr><td class='k'>{html.escape(str(k))}</td><td>{v}</td></tr>"
                  for k, v in counts.items())
    verdict = str(cov.get("verdict", ""))
    css = "warn" if verdict != "can address a two-phase model" else "small"
    return (f"<table class='tbl'>{tbl}</table>"
            f"<p class='{css}'><b>{html.escape(verdict)}</b> &mdash; "
            f"{html.escape(str(cov.get('reason', '')))}</p>")


def _biphasic_html(traj: Dict[str, Any]) -> str:
    if not traj or "biphasic_table" not in traj:
        return "<p class='muted'>Not run.</p>"
    supported = traj.get("biphasic_supported_in") or []
    head = (f"<p class='warn'><b>A reversal met all three criteria in: "
            f"{html.escape(', '.join(supported))}.</b> Read the coverage table above "
            "before believing it.</p>" if supported else
            "<p>No sleep stage showed a reversal meeting all three criteria (two "
            "significant opposite-signed slopes, plus a turning point located inside the "
            "data).</p>")
    return head + _df_html(traj.get("biphasic_table"))


def _takeaways(st: Dict[str, Any]) -> str:
    bullets: List[str] = []
    comp = st.get("stage_comparison") or {}
    if comp.get("p_value") is not None and not comp.get("note"):
        means = comp.get("stage_means", {})
        if means:
            hi = max(means, key=means.get)
            lo = min(means, key=means.get)
            bullets.append(
                f"<b>Sleep stage matters.</b> Across {comp.get('n_participants')} participants the "
                f"exponent is highest in <b>{hi}</b> ({means[hi]}) and lowest in <b>{lo}</b> "
                f"({means[lo]}); {comp.get('test')} p = {comp.get('p_value')}.")
    drift = (st.get("night_drift") or {}).get("table")
    if isinstance(drift, pd.DataFrame) and not drift.empty:
        sig = drift[drift.get("significant", False) == True]  # noqa: E712
        if len(sig):
            parts = ", ".join(f"{r['stage']} {r['mean_slope_per_hour']:+}/h "
                              f"(p={r.get('p_adjusted')})" for _, r in sig.iterrows())
            bullets.append(f"<b>The exponent drifts across the night</b> in {parts}.")
        else:
            bullets.append("<b>No reliable across-night drift</b> was detected in any stage "
                           "(so a single block of sleep is not obviously biased by when in the "
                           "night it was taken).")
    rel = st.get("duration_reliability") or {}
    m_sh, m_icc = rel.get("minutes_for_split_half", ""), rel.get("minutes_for_good_icc", "")
    parts = []
    if m_sh not in ("", None):
        parts.append(f"split-half internal consistency reached {rel.get('split_half_target')} "
                     f"by <b>{m_sh} min</b>")
    if m_icc not in ("", None):
        parts.append(f"between-night reliability reached 'good' (ICC {rel.get('icc_target')}) "
                     f"by <b>{m_icc} min</b>")
    if parts:
        bullets.append("<b>How much sleep is enough:</b> " + "; ".join(parts) +
                       " of clean data — read this together with the warning in section 5.")
    stab = st.get("stabilization") or {}
    if stab.get("precise_minutes_median") not in (None, ""):
        bullets.append(
            f"Per night, the estimate became <b>precise</b> (its two independent halves agree) "
            f"after a median of <b>{stab.get('precise_minutes_median')} min</b>, and reached its "
            f"<b>full-night value</b> after a median of "
            f"<b>{stab.get('reach_full_value_minutes_median', '—')} min</b>. These are different "
            "properties &mdash; precision and freedom from bias &mdash; and either can be the "
            "later of the two.")
    bio = st.get("biomarkers") or {}
    if isinstance(bio.get("table"), pd.DataFrame) and not bio["table"].empty:
        sig = bio["table"][bio["table"]["significant"] == True]  # noqa: E712
        if len(sig):
            parts = ", ".join(f"{r['stage']} vs {r['variable']} (p={r['p_adjusted']})"
                              for _, r in sig.head(6).iterrows())
            bullets.append(f"<b>Biomarker associations surviving correction:</b> {parts}.")
        else:
            bullets.append("<b>No biomarker association survived multiple-comparison "
                           "correction</b> at this sample size — read the effect sizes and "
                           "treat this as inconclusive rather than null.")
    traj = st.get("trajectory") or {}
    rep = traj.get("replicated_in") or []
    if rep:
        bullets.append(
            "<b>Replicated Ranasinghe et&nbsp;al. in "
            f"{html.escape(', '.join(rep))}</b> — significant after correction and in the "
            "predicted direction (flatter slope with more pathology).")
    elif isinstance(traj.get("table"), pd.DataFrame) and not traj["table"].empty:
        bullets.append(
            "<b>No pathology marker was both significant after correction and in the "
            "predicted direction.</b> At this sample size that is an expected outcome "
            "rather than a refutation — read the effect sizes in section 8.")
    elif traj.get("note"):
        bullets.append(f"Pathology analysis not run: {html.escape(str(traj['note']))}.")
    cov = traj.get("coverage") or {}
    if cov.get("verdict") and cov["verdict"] != "can address a two-phase model":
        bullets.append(
            f"<b>On the biphasic question: this cohort {html.escape(cov['verdict'])}.</b> "
            f"{html.escape(str(cov.get('reason', '')))}")
    elif traj.get("biphasic_supported_in"):
        bullets.append(
            "<b>A reversal across disease stage was detected in "
            f"{html.escape(', '.join(traj['biphasic_supported_in']))}</b> — see section 8 "
            "for what that does and does not establish.")

    if not bullets:
        return ("<p class='muted'>Takeaways will populate once a few complete nights have been "
                "processed.</p>")
    return "<ul>" + "".join(f"<li>{b}</li>" for b in bullets) + "</ul>"


def build_cohort_outputs(cfg: Config, master_df: pd.DataFrame, results: List[Any],
                         out_dir: Path) -> Dict[str, str]:
    banner("COHORT STATISTICS & REPORT")
    out_dir = Path(out_dir)
    cfg_stats = cfg.section("stats")
    participants_csv = cfg_stats.get("participants_csv")
    participants_path = str(cfg.resolve_path(participants_csv)) if participants_csv else None

    st = S.compute_all(master_df, results, cfg_stats, participants_path)

    # ---- participant characteristics: link, join, and the biphasic trajectory -------
    # The ADRC cohort table is built by the adrceeg R package and changes rarely, so it
    # is read here rather than rebuilt. This step links each night to a participant,
    # date-matches an imaging visit, and runs the disease-trajectory analyses.
    from .. import cohort as C
    from .. import trajectory as T
    analysis_df, link_meta = C.build_analysis_table(master_df, st.get("long"), cfg)
    st["cohort_link"] = link_meta
    st["trajectory"] = T.compute_trajectory(
        analysis_df, cfg.section("trajectory"), st.get("stage_order", []),
        correct_fn=S.correct)

    fig_dir = out_dir / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)
    stats_dir = out_dir / "statistics"
    stats_dir.mkdir(parents=True, exist_ok=True)
    paths: Dict[str, str] = {}

    # ---- statistics CSVs ----
    def _save(name: str, df) -> None:
        if isinstance(df, pd.DataFrame) and not df.empty:
            p = stats_dir / f"stats_{name}.csv"
            df.to_csv(p, index=(name in {"stage_matrix"}))
            paths[f"stats_{name}"] = str(p)

    _save("by_stage_long", st.get("long"))
    _save("quality", st.get("quality"))
    _save("stage_matrix", st.get("stage_matrix"))
    _save("night_drift", (st.get("night_drift") or {}).get("table"))
    _save("night_retest", st.get("night_retest"))
    _save("reliability_by_duration", (st.get("duration_reliability") or {}).get("curve"))
    _save("adjacent_icc", (st.get("adjacent_icc") or {}).get("curve"))
    _save("settling_sensitivity", (st.get("settling_sensitivity") or {}).get("table"))
    _save("band_sensitivity", (st.get("band_sensitivity") or {}).get("table"))
    _save("biomarkers", (st.get("biomarkers") or {}).get("table"))
    _save("pathology_markers", (st.get("trajectory") or {}).get("table"))
    _save("biphasic_exploratory", (st.get("trajectory") or {}).get("biphasic_table"))
    adf = (st.get("trajectory") or {}).get("analysis_df")
    if isinstance(adf, pd.DataFrame) and not adf.empty:
        p = out_dir / "analysis_table_with_participant_data.csv"
        adf.to_csv(p, index=False)
        paths["analysis_table"] = str(p)
        info(f"Analysis-ready table (exponent + participant variables): {p}")
    posthoc = (st.get("stage_comparison") or {}).get("posthoc")
    if posthoc:
        _save("stage_comparison_posthoc", pd.DataFrame(posthoc))

    scalar: Dict[str, Any] = {}
    for prefix, block in [("stage_comparison", st.get("stage_comparison")),
                          ("thirds", st.get("thirds")),
                          ("duration_reliability", st.get("duration_reliability")),
                          ("adjacent_icc", st.get("adjacent_icc")),
                          ("stabilization", st.get("stabilization")),
                          ("inclusion", st.get("inclusion"))]:
        for k, v in (block or {}).items():
            if isinstance(v, (pd.DataFrame, pd.Series, list, dict)):
                continue
            scalar[f"{prefix}.{k}"] = v
    if scalar:
        p = stats_dir / "stats_summary.csv"
        pd.DataFrame([scalar]).to_csv(p, index=False)
        paths["stats_summary"] = str(p)

    # ---- figures ----
    figs = F.build_all(st, results, str(fig_dir))
    paths.update({f"fig_{k}": v for k, v in figs.items()})

    try:
        paths["gallery"] = G.build_gallery(out_dir, master_df)
        info(f"Diagnostics gallery: {paths['gallery']}")
    except Exception as exc:
        warn(f"Gallery skipped ({exc}).")

    # ---- the report ----
    n_ok = int((master_df.get("status", pd.Series(dtype=str)).astype(str) != "error").sum()) \
        if not master_df.empty else 0
    inc = st.get("inclusion", {})
    primary = st.get("primary_stage", "N2")
    sh_target = (st.get("duration_reliability") or {}).get("split_half_target", 0.90)

    doc = f"""<!DOCTYPE html><html><head><meta charset='utf-8'>
<title>ADRC sleep aperiodic — cohort report</title>
<style>
body{{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;max-width:1080px;margin:2rem auto;color:#22333b;padding:0 1rem;line-height:1.55}}
h1{{font-size:1.7rem}} h2{{font-size:1.2rem;margin-top:2.2rem;border-bottom:2px solid #eee;padding-bottom:6px}}
h3{{font-size:1.02rem;margin-top:1.4rem}}
.tbl{{border-collapse:collapse;width:100%;font-size:.85rem;margin:8px 0}}
.tbl td,.tbl th{{border:1px solid #e6e6e6;padding:5px 8px;text-align:left}}
.tbl th{{background:#f0f4f8}} td.k{{background:#f7f9fb;font-weight:600}}
.muted{{color:#8a94a6;font-style:italic}} figure{{margin:10px 0}}
.small{{font-size:.85rem;color:#5a6b7b}}
.lead{{background:#eef4f8;border-left:4px solid #2a6f97;padding:10px 14px;border-radius:4px}}
.warn{{background:#fff8e6;border-left:4px solid #e9a23b;padding:8px 12px;border-radius:4px;font-size:.9rem}}
@media print {{ body{{max-width:none;margin:0.4in}} figure,table,ul{{page-break-inside:avoid}}
  h2{{page-break-after:avoid}} a[href]:after{{content:""}} }}
</style></head><body>
<h1>ADRC sleep aperiodic pipeline &mdash; cohort report</h1>
<p class='lead'>Nights processed: <b>{n_ok}</b> from <b>{inc.get('n_participants', 0)}</b>
participant(s). This report measures the <b>aperiodic (1/f) exponent</b> of overnight
single-channel EEG, separately for every sleep stage, and asks four things: does it differ
<b>by stage</b>, does it <b>drift across the night</b>, <b>how much sleep</b> is needed to
measure it, and does it track <b>Alzheimer's biomarkers and cognition</b>. The exponent is a
<i>putative</i> marker of excitation/inhibition balance &mdash; a lower (flatter) exponent is
read as a shift toward excitation. That interpretation is a modelling inference, not a direct
measurement; see Limitations.</p>

<p style='margin:14px 0'><a href='gallery.html' style='display:inline-block;background:#2a6f97;
color:#fff;text-decoration:none;padding:10px 18px;border-radius:8px;font-weight:600'>
&#128444; Open the diagnostics gallery &mdash; every night on one page &rarr;</a></p>

<h2>Key takeaways</h2>
{_takeaways(st)}

<h2>0. What went in</h2>
<p>Each (night, stage) cell needs at least <b>{inc.get('min_clean_minutes')} minutes</b> of clean
data to enter the statistics &mdash; an exponent fitted on two minutes of N3 is not the same
measurement as one fitted on forty.</p>
{_dict_html(inc)}
{_img(figs.get('stage_yield', ''), out_dir)}
<p class='small'>Stage yield is the practical constraint on everything else in this report: N1
and wake are usually sparse and noisy, N2 is plentiful, and N3 and REM sit in between and vary
a lot between people.</p>

<h2>1. Does the exponent differ by sleep stage?</h2>
<p>The headline analysis. Values are at the <b>participant level</b> &mdash; one value per person
per stage, averaging their nights &mdash; so nobody is counted twice. Omnibus test across
{', '.join(st.get('compare_stages', []))} with pairwise post-hoc tests, corrected for multiple
comparisons.</p>
{_img(figs.get('exponent_by_stage', ''), out_dir)}
{_stage_comparison_html(st.get('stage_comparison') or {})}
<p class='small'>Grey lines in the figure are individual participants. Reading them matters:
a consistent stage ordering <i>within</i> people is stronger evidence than a difference in group
means, and the two can disagree.</p>

<h2>2. Does the exponent drift across the night?</h2>
<p>Each night's clean epochs of a stage are tiled into consecutive blocks and fitted separately;
the slope of exponent against time-of-night is one number per night, averaged within participant
and tested against zero.</p>
{_img(figs.get('night_drift', ''), out_dir)}
{_df_html((st.get('night_drift') or {}).get('table'))}
<h3>Thirds of the night ({html.escape(str(primary))})</h3>
{_img(figs.get('thirds_of_night', ''), out_dir)}
{_dict_html(st.get('thirds') or {})}
<p class='small'>Why this matters beyond curiosity: if the exponent drifts, then <i>when</i> a
short recording is taken changes its value, and any protocol using less than a full night has
to control for time of night. If it does not drift, short recordings are far more defensible.</p>

<h2>3. Data quality</h2>
{_img(figs.get('quality', ''), out_dir)}
{_df_html(st.get('quality'))}

<h2>4. Reliability across nights</h2>
<p>ICC(2,1) between a participant's repeat nights, per stage. Many ADRC participants have a
single night; where that is the case this table says so rather than implying an estimate.</p>
{_df_html(st.get('night_retest'))}

<h2>5. How much sleep is enough?</h2>
<p>We refit the exponent using increasing amounts of clean sleep and ask two <i>different</i>
questions that are easy to confuse.</p>
<p><b>(a) How does the value itself behave?</b></p>
{_img(figs.get('group_exponent_by_duration', ''), out_dir)}
{_img(figs.get('dose_overlay', ''), out_dir)}
<p><b>(b) How reliable is it?</b> Split-half internal consistency (odd vs even epochs; target
&ge; {sh_target}) and the adjacent-duration ICC.</p>
{_img(figs.get('reliability_by_duration', ''), out_dir)}
<p class='warn'><b>Read this before quoting a number.</b> The adjacent-duration ICC is high
early because it measures whether nights keep the same <i>relative order</i> as data accumulates
&mdash; and they do, almost immediately. It does <b>not</b> mean each person's exponent has
stopped moving. How long the <i>value</i> takes to settle depends on how close you require it to
be to the full-night value, which is a judgment call, so we report it across tolerances rather
than picking one:</p>
{_df_html((st.get('settling_sensitivity') or {}).get('table'))}
{_dict_html(st.get('stabilization') or {})}
<p class='small'>The practical summary: a short block of sleep is usually enough to <b>rank</b>
people, and considerably more is needed for an <b>absolute individual value</b>. For a
biomarker-association study the first is often what you actually need.</p>

<h2>6. Alzheimer's biomarkers &amp; cognition</h2>
<p>The exponent (one value per participant per stage) joined to the participant table on the
participant id parsed from the filename, then tested against every variable in that table.</p>
{_biomarker_html(st.get('biomarkers') or {})}
{_img(figs.get('biomarkers', ''), out_dir)}
<p class='small'>Continuous variables get both Pearson and Spearman; Spearman is the one to lean
on at these sample sizes and with skewed biomarkers. Group variables get Mann&ndash;Whitney or
Kruskal&ndash;Wallis. Every p-value is adjusted across the whole family of tests run here.</p>

<h2>7. Does the answer depend on the fit band?</h2>
<p>Every spectrum is fitted twice &mdash; over the primary band and a sensitivity band &mdash; so
you can see directly whether a conclusion is a property of the brain or of the band.</p>
{_img(figs.get('band_sensitivity', ''), out_dir)}
{_df_html((st.get('band_sensitivity') or {}).get('table'))}
<p class='small'>A high correlation with a constant offset means the band changes the number but
not the ranking, so between-group conclusions survive. A low correlation means the band choice
is doing real work and should be pre-registered.</p>

<h2>8. Does the exponent track Alzheimer's pathology?</h2>
<p>The reference for this study is <b>Ranasinghe et&nbsp;al. 2025</b> (<i>Nature
Communications</i> 16:7957), which measured the aperiodic slope from MEG in 82
biomarker-positive early-stage AD patients and found a <b>monotone</b> pattern: higher
amyloid, higher tau, greater hypometabolism and worse cognition all went with a
<b>flatter</b> slope &mdash; more neural excitability. There is no U-shape in that paper,
and there could not be: every patient was early-stage, so only the first limb of any
two-phase model was sampled.</p>

<p style='background:#eef4f8;border-left:4px solid #2a6f97;padding:10px 14px;border-radius:4px;font-size:.9rem'>
<b>Sign convention &mdash; read this before interpreting any number below.</b><br>
This pipeline reports the FOOOF <b>exponent</b>, which is always <b>non-negative</b>:
<b>higher = steeper, lower = flatter</b>. The paper reports the regression <b>slope</b>,
which is negative (slope = &minus;exponent), so in <i>their</i> units a "higher value"
means flatter. Same quantity, opposite direction of reading. Concretely, the paper's
"higher amyloid &rarr; higher excitability" is, in this table,
<b>"higher amyloid &rarr; LOWER exponent"</b>. Every marker carries an explicit predicted
direction and the table says whether the observed direction matched it. Both
<code>exponent</code> and <code>slope</code> columns are written to the CSVs.</p>

<h3>Linking the EEG to the ADRC participant table</h3>
<p class='small'>Participant characteristics come from the <b>adrceeg</b> R package. Each
night is linked to a participant, and the imaging visit <b>nearest the recording date</b>
is attached, with the gap recorded.</p>
{_linkage_html(st.get('cohort_link') or {})}

<h3>Primary: the paper's directional predictions</h3>
{_marker_html(st.get('trajectory') or {})}
{_img(figs.get('markers', ''), out_dir)}
<p class='small'>Every model uses <b>one value per participant</b> (a person's nights and
visits are averaged, never counted twice) and adjusts for age, sex and education. Age
matters most: the exponent flattens with normal aging, and AD severity rises with age, so
without that adjustment part of any "flatter with pathology" result is an age effect.
p-values are corrected across all sleep-stage × marker combinations tested.</p>

<h3>Impaired vs unimpaired, and by cognitive quartile</h3>
<p class='small'>The paper's group contrast (AD vs controls) and its MMSE-quartile
analysis, which found the worst quartile the most excitable.</p>
{_img(figs.get('groups', ''), out_dir)}

<h3>Exploratory: is the relationship biphasic?</h3>
<p>Beyond the paper: the idea that the exponent flattens <i>early</i> in the disease and
steepens again <i>later</i>. Two things are done differently here from the naive version
of that test.</p>
<p><b>First, can this cohort even see two phases?</b> A biphasic trajectory needs people
at both ends of the disease course. If the cohort is mostly cognitively normal and early
MCI &mdash; as an ADRC sleep cohort usually is, and as the reference cohort was &mdash;
only one limb exists in the data and a null result says nothing about the hypothesis.</p>
{_coverage_html((st.get('trajectory') or {}).get('coverage') or {})}

<p><b>Second, it is tested against disease STAGE, not amyloid level.</b> Amyloid rises
early and then plateaus, so it does not order people along the disease course: a
high-amyloid participant may be preclinical or demented. A U-shape in amyloid would not be
evidence for a two-phase trajectory.</p>
{_biphasic_html(st.get('trajectory') or {})}
{_img(figs.get('clinical_stage', ''), out_dir)}

<p style='background:#fff8e6;border-left:4px solid #e9a23b;padding:8px 12px;border-radius:4px;font-size:.9rem'>
<b>Why a significant quadratic term is not enough.</b> The reflex test for a U shape is to
add a squared term and check its p-value. That test is invalid: it is frequently
significant for data that is genuinely <i>monotone</i> and merely flattens off at one end,
so it cannot distinguish "rises then falls" from "rises then stops rising"
(Simonsohn 2018, <i>AMPPS</i> 1:538&ndash;555). A reversal is reported here only when the
two-lines test finds two individually significant slopes of <b>opposite sign</b> AND the
turning point sits inside the data with a bootstrap CI narrower than half its range.</p>

<h2>Limitations &amp; how to read this</h2>
<ul class='small'>
<li><b>One channel.</b> There is no spatial information, no ICA, no bad-channel interpolation
and no choice of reference. Everything rests on time-domain artifact rejection, so the QC
reports are not optional reading.</li>
<li><b>EMG is mitigated, not eliminated.</b> Muscle activity flattens the 1/f slope in the same
direction as the "more excitation" effect of interest. The muscle z-score, the notch and the fit
band all push against it, but wake and REM remain the most exposed stages.</li>
<li><b>Stage labels come from human scoring.</b> Inter-scorer agreement for N1 in particular is
modest, and any misalignment between the scoring file and the EEG propagates into every number
here &mdash; which is why alignment is checked per night and reported in the master CSV.</li>
<li><b>Independence.</b> Group tests aggregate to one value per participant. Pooled descriptive
tables mix nights and stages and must not be read as independent samples.</li>
<li><b>Multiplicity.</b> The biomarker section runs many tests. Adjusted p-values are reported,
but the honest protection is to name the variables you care about in
<code>stats.biomarker_columns</code> before you look.</li>
<li><b>Cross-sectional.</b> An association between the exponent and a biomarker is not evidence
that either causes the other, and sleep-stage-specific effects can reflect sleep architecture
differences rather than neural excitability. The biphasic hypothesis is a claim about a
<i>trajectory</i>, and a cross-sectional cohort can only ever approximate one by comparing
different people at different stages &mdash; which also carries survivor and referral bias.</li>
<li><b>The sleep study and the imaging are not the same day.</b> Each night is matched to
the nearest imaging visit within a window and the gap is recorded; a large gap weakens any
inference, especially for a fast-moving marker.</li>
<li><b>Fit model.</b> A fixed (no-knee) 1/f fit is the default; a knee-mode run is a sensible
robustness check on sleep data, where slow-wave power is high.</li>
</ul>

<h2>Methods &amp; references</h2>
<p class='small'>Spectral parameterization (aperiodic exponent &amp; offset) via the
FOOOF/specparam method: <b>Donoghue et&nbsp;al. 2020</b>, <i>Parameterizing neural power spectra
into periodic and aperiodic components</i>, Nature Neuroscience 23:1655&ndash;1665. Sleep staging
follows <b>AASM</b> conventions (30-second epochs; W/N1/N2/N3/R). Aperiodic activity varies
systematically with sleep stage and across the night &mdash; see <b>Lendner et&nbsp;al. 2020</b>
(<i>eLife</i>, aperiodic slope as an arousal marker across wake/NREM/REM) and
<b>Bódizs et&nbsp;al. 2021</b> on NREM spectral slope. Test&ndash;retest behaviour of SpecParam
estimates follows <b>McKeown et&nbsp;al. 2024</b>, <i>Cerebral Cortex</i> 34:bhad482. EMG
contamination of high-frequency EEG: <b>Whitham et&nbsp;al. 2007</b>;
<b>Muthukumaraswamy 2013</b>. Preprocessing implemented with <b>MNE-Python</b>
(Gramfort et&nbsp;al. 2013). Full details, and the reasoning behind every default, in
docs/1_METHODS_AND_LITERATURE.md.</p>
</body></html>"""

    report_path = out_dir / "cohort_report.html"
    with open(report_path, "w") as fh:
        fh.write(doc)
    paths["cohort_report"] = str(report_path)
    info(f"Cohort report: {report_path}")

    try:
        from . import export as EX
        paths.update(EX.export_all(out_dir))
        info("Share formats written: figures.pdf, *_standalone.html, and a results bundle .zip.")
    except Exception as exc:  # noqa: BLE001
        warn(f"Export step skipped ({exc}).")
    return paths
