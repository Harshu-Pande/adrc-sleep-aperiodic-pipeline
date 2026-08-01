# 4 — Outputs & analyses

*What every file contains, what every analysis answers, and how to read them. Includes the
complete `master_everything.csv` data dictionary.*

---

## 4.1 What a run produces

```
outputs/
├── cohort_report.html               ★ START HERE — the readable summary
├── gallery.html                     every night's overview figure, one page
├── master_everything.csv            ★ ONE WIDE ROW PER NIGHT
├── analysis_table_with_participant_data.csv   ★ exponent + ADRC variables, one row per night × stage
├── preflight_pairing.csv            which scoring file each night paired with, and why
├── combined_aperiodic_results.csv   long format: one row per stage × segment
├── figures/                         cohort figures (300 dpi PNG)
├── statistics/                      the numbers behind each figure
├── per_recording/                   granular per-night outputs
├── logs/                            full console log of the run
├── figures.pdf                      all cohort figures in one PDF
├── *_standalone.html                self-contained (images inlined) — emailable
└── adrc_sleep_results_bundle_*.zip  everything, zipped
```

**Two-file rule:** open `cohort_report.html` to *understand* the run; open
`master_everything.csv` to *analyse* it.

**Three-column rule:** before reading any result, check these three columns of the master
CSV — `hypnogram_alignment_ok`, `pct_epochs_kept`, and the `{STAGE}_clean_minutes` for the
stage you care about. They decide whether the rest of the row means anything.

**And before the run at all:** `adrc-pipeline preflight --input-dir ...` writes a
`preflight.csv` with one row per recording showing which scoring file it paired with,
whether the two overlap in time, and what stage labels the scoring contains. A batch also
writes `preflight_pairing.csv` from the automatic pre-run check.

---

## 4.2 `master_everything.csv` — data dictionary

One row per night. Grouped below.

### A. Identity
| Column | Meaning |
|---|---|
| `subject_id` | e.g. `SP001_N1` — unique key |
| `participant` | ★ the **join key to your biomarker table** |
| `night` | which overnight study |
| `file_stem`, `input_file` | source filename / full path |
| `status`, `error_message` | `ok` or `error` + reason (**failed nights still appear**) |

### B. Recording
| Column | Meaning |
|---|---|
| `analysis_channel` | which signal was actually analysed |
| `original_duration_h` | length of the recording |
| `recording_start_clock` | from the EDF header — the anchor for hypnogram alignment |
| `original_sfreq_hz`, `analysis_sfreq_hz` | before and after resampling |

### C. Sleep scoring & alignment — **read these first**
| Column | Meaning |
|---|---|
| `hypnogram_source` | `sidecar` / `embedded` / `none` |
| `hypnogram_file` | which scoring file was used |
| `hypnogram_rows_read`, `hypnogram_epochs_attached` | how many scored epochs were read vs actually landed inside the recording |
| `hypnogram_rows_outside_recording` | normal when scoring starts before the EEG does |
| `hypnogram_median_step_sec` | should be 30.0. Anything else means misalignment |
| `hypnogram_alignment_ok` | ★ **False ⇒ do not use this night until you know why** |
| `hypnogram_coverage_pct` | % of the recording covered by scored epochs |
| `hypnogram_first_epoch_clock`, `_last_epoch_clock` | sanity check against the recording start |
| `hypnogram_unknown_labels` | labels not in `stage_aliases` — add them and re-run |
| `hypnogram_warnings` | everything the loader was unhappy about |
| `scored_minutes_{STAGE}` | sleep architecture as scored, before any rejection. Includes `scored_minutes_LIGHTS` (the `L` lights-on setup period) and `scored_minutes_MOVEMENT` — **counted and reported, but never fitted**, because neither is scored sleep or scored wake |

### D. Artifact handling
| Column | Meaning |
|---|---|
| `auto_annotation_enabled` | did the raw-level scan apply? |
| `auto_bad_spans`, `auto_bad_seconds`, `auto_bad_pct_of_night` | how much of the night it marked |
| `auto_bad_amp_spans`, `_flat_spans`, `_muscle_spans` | by type |
| `auto_annotation_disabled_reason` | why the scan refused (a mis-calibration message, not a bad recording) |
| `epochs_before_qc`, `epochs_final_clean` | epoch counts |
| `epochs_dropped_amplitude` / `_flat` / `_gradient` / `_variance` / `_muscle` | which test did the rejecting |
| `pct_epochs_kept`, `pct_epochs_rejected` | ★ the headline QC number |
| `worst_reject_stage`, `worst_reject_stage_epochs_lost` | the sleep analogue of "worst channel" |

### E. The result, per stage
For each of `W N1 N2 N3 R`:

| Suffix | Meaning |
|---|---|
| `_exponent` | ★ **the main outcome** for that stage |
| `_offset` | aperiodic offset (overall power) |
| `_r2`, `_fit_error` | fit quality; **< 0.90 deserves a look** |
| `_n_peaks` | oscillatory peaks fitted (spindles, SWA, alpha …) |
| `_alt_exponent`, `_alt_r2` | the same data over the **sensitivity band** |
| `_epochs_scored`, `_epochs_clean`, `_clean_minutes`, `_pct_epochs_kept` | data yield |
| `_rej_amplitude` / `_rej_flat` / `_rej_gradient` / `_rej_variance` / `_rej_muscle` | which test rejected epochs of this stage |
| `_drift_per_hour`, `_drift_p`, `_drift_n_blocks` | slope of the exponent across the night for this stage |
| `_early_exponent`, `_middle_exponent`, `_late_exponent` | thirds of the night |

Plus the primary-stage shortcuts: `primary_stage`, `PRIMARY_exponent`, `PRIMARY_offset`,
`PRIMARY_r_squared`, `PRIMARY_clean_minutes`.

### F. How much sleep was enough
| Column | Meaning |
|---|---|
| `dose_stage` | which stage the dose analyses used |
| `minutes_to_stabilize` | odd/even halves agree → **precise**. Blank = never reached within this night |
| `minutes_to_converge` | running estimate reaches its full-night value → **unbiased** |

### G. Settings used for this run
`epoch_length_sec`, `high_pass_hz`, `low_pass_hz`, `notch_freq_hz`, `resample_hz`,
`fooof_freq_lo/hi`, `alt_fooof_freq_lo/hi`, `aperiodic_mode`, `amplitude_threshold_uv`,
`flat_threshold_uv`, `gradient_threshold_uv_per_ms`, `variance_zscore_threshold`,
`muscle_zscore_threshold`, `muscle_hf_hz`, `zscore_within_stage`, `raw_annotation_enabled`,
`stages_fitted`, `stages_skipped_too_few_epochs`.

> **Every row records the parameters that produced it.** To compare two runs, diff these
> columns — no lab notebook required.

---

## 4.3 Per-night outputs (`per_recording/`)

| File | Contents |
|---|---|
| `night_overview_<id>.png` | ★ hypnogram · which epochs survived · exponent across the night, on one time axis |
| `stage_spectra_<id>.png` | each stage's PSD with its fitted 1/f line, plus exponent per stage |
| `epoch_qc_<id>.png` | yield by stage, and which test flagged what |
| `dose_<id>.png` | the dose curve and the `first` vs `spread` comparison |
| `qc_report_<id>.html` | ★ self-contained human-readable page for that night, with a verdict banner |
| `epoch_qc_<id>.csv` | **every epoch**: index, onset, stage, peak-to-peak, kept?, rejection reason |
| `aperiodic_results_<id>.csv` | every stage × segment (full, sweep blocks, thirds, dose blocks) |
| `peak_table_<id>.csv` | oscillatory peaks: centre frequency, power, bandwidth — check spindles were fitted as peaks |
| `dosecurve_<id>.csv` | exponent vs cumulative clean minutes (all / odd / even) |
| `auto_annotations_<id>.csv` | every bad span the raw scan marked, with onset and duration |

---

## 4.4 The cohort analyses — what each answers

### Data yield → `fig_stage_yield.png`, `stats_quality.csv`
Clean minutes and % kept per stage. This is the practical constraint on everything else:
N1 and wake are usually sparse and noisy, N2 is plentiful, N3 and REM sit in between and
vary a lot between people. **If a stage has little data across the cohort, no analysis of
that stage will be trustworthy** — which is why `stats.compare_stages` defaults to N2/N3/R.

### Exponent by sleep stage → `fig_exponent_by_stage.png`, `stats_stage_matrix.csv`, `stats_stage_comparison_posthoc.csv`
**The headline analysis.** Participant-level Friedman omnibus plus Holm-corrected pairwise
Wilcoxon signed-rank.

Read the **grey per-participant lines**, not just the group mean: a consistent stage
ordering *within* people is stronger evidence than a difference in means, and the two can
disagree.

### Drift across the night → `fig_night_drift.png`, `stats_night_drift.csv`, `fig_thirds_of_night.png`
Each night contributes one slope (exponent units per hour) per stage; those are averaged
within participant and tested against zero. The thirds figure is the coarser, better
powered version.

**Why this matters beyond curiosity:** if the exponent drifts, then *when* a short recording
is taken changes its value, and any protocol using less than a full night must control for
time of night. If it does not drift, short protocols are far more defensible.

### Reliability across nights → `stats_night_retest.csv`
ICC(2,1) between a participant's repeat nights, per stage. Many ADRC participants have a
single night; where that is the case the table says so rather than implying an estimate
exists.

### How much sleep is enough → `fig_reliability_by_duration.png`, `fig_group_exponent_by_duration.png`, `fig_dose_overlay.png`, `stats_settling_sensitivity.csv`
| Curve | Answers |
|---|---|
| Split-half (odd vs even) | Is the estimate internally consistent at this duration? |
| Adjacent-duration ICC | Does the *rank order* of nights stop changing? |
| Group-mean exponent vs duration | Does the *value* plateau? |
| `minutes_to_stabilize` | Per-night precision |
| `minutes_to_converge` | Per-night bias |

> ⚠️ **The one sentence to remember:** rank-ordering is achieved almost immediately, but the
> absolute exponent keeps drifting for much longer. A short block of sleep can be **precise
> but biased**. Short segments → fine for comparing people, which is what a
> biomarker-association study needs. Absolute individual values → record longer.

`stats_settling_sensitivity.csv` reports the settling estimate across tolerances
(0.05 / 0.03 / 0.02) instead of committing to one, because "settled" is a judgment call.

**And the sleep-specific twist:** each night's `dose_*.png` compares blocks taken `first`
(early night) against blocks `spread` across the night. If `spread` matches the full-night
value but `first` does not, the difference was **when** the sleep came from, not **how
much** of it there was.

### Biomarkers & cognition → `fig_biomarkers.png`, `stats_biomarkers.csv`
The exponent (one value per participant per stage) joined to `stats.participants_csv` on the
participant id, then tested against every variable: Pearson **and** Spearman for continuous
variables, Mann–Whitney or Kruskal–Wallis for groups, all p-values adjusted across the whole
family.

**Where this study is headed.** The report prints the number of matched participants and
lists unmatched ids on both sides — a silent id mismatch is the difference between "no
association" and "no data".

### Pathology, cognition and the exponent → `fig_pathology_markers.png`, `fig_group_contrasts.png`, `stats_pathology_markers.csv`

**The study's primary question,** and a replication attempt of **Ranasinghe et al. 2025**
(*Nat Commun* 16:7957): does the aperiodic exponent track Alzheimer's pathology and
cognition the way it does in awake MEG?

> **Sign convention — read this first, or every number below is ambiguous.** This
> pipeline reports the FOOOF **exponent**, always non-negative: **higher = steeper**,
> **lower = flatter**. The paper reports the regression **slope** (= −exponent), which is
> negative, so in *their* units higher means flatter. The paper's *"more amyloid → more
> excitability"* is, in this CSV, **"more amyloid → LOWER exponent"**. Both columns are
> written out.

`stats_pathology_markers.csv` has one row per (sleep stage × marker):

| Column | Meaning |
|---|---|
| `marker`, `label` | the pathology or cognition variable, e.g. `z_pib` = amyloid |
| `n` | participants in the model — **one row per person**, nights and visits averaged first |
| `predicted` | the direction the paper predicts for the **exponent**: `-` = flatter with more pathology |
| `observed` | the direction actually found |
| `matches_prediction` | ★ did the two agree |
| `spearman_rho` | unadjusted monotone association, for orientation |
| `adjusted_beta_exponent` | covariate-adjusted slope of the exponent on the marker (age, sex, education) |
| `adjusted_beta_slope` | the same in the **paper's** units (the mirror image) |
| `adjusted_p_raw`, `adjusted_p_corrected` | before and after correction across every combination tested |
| `significant_and_predicted` | ★★ **the actual claim**: survived correction *and* went the predicted way |
| `interpretation` | the row in one plain-English sentence |

> A highly significant effect in the **wrong** direction is evidence *against* the paper,
> not for it. That is why `significant_and_predicted` exists as its own column, and why
> the report's headline is `replicated_in` rather than a count of small p-values.

`fig_group_contrasts.png` carries the paper's two group analyses: impaired vs unimpaired
(their Fig 2I), and exponent by cognition quartile (Fig 2J/K, where the worst quartile was
the most excitable). MMSE quartiles are cut on **rank**, because MMSE piles up at 30 and
cutting on raw values collapses the split; if more than half the values are tied the row
carries a `caveat` saying so.

### Exploratory: is it biphasic? → `fig_clinical_stage.png`, `stats_biphasic_exploratory.csv`

Beyond the paper: the idea that the exponent flattens *early* in the disease and steepens
again *later*. Two things are done differently here from the obvious version of that test.

**First, the cohort-coverage check runs before the result and gates how you read it.** A
two-phase trajectory needs participants at *both* ends of the disease course. An ADRC
sleep cohort — like the reference cohort, which was early-stage only — is usually mostly
cognitively normal and early MCI. The right panel of `fig_clinical_stage.png` shows the
count at each stage, and the report prints one of three verdicts:

| Verdict | What a null result then means |
|---|---|
| `cannot address a two-phase model` | **Nothing.** Only one limb is in the data. Not evidence against the hypothesis |
| `weak for a two-phase model` | Mostly the early limb — a monotone relationship is what you'd expect to see |
| `can address a two-phase model` | Both limbs represented; the test is informative either way |

**Second, it is tested against disease STAGE, not amyloid.** Amyloid rises early and then
plateaus, so it does not order people along the disease course: a high-amyloid participant
may be preclinical or demented. A U-shape in amyloid would not be evidence of a two-phase
trajectory, so the axis is the ordered continuum (CN amyloid− → preclinical → MCI →
dementia).

`stats_biphasic_exploratory.csv`, one row per sleep stage:

| Column | Meaning |
|---|---|
| `monotone_rho`, `monotone_p` | is it simply monotone across the continuum? |
| `shape` | `U (flatter then steeper)`, `inverted-U`, or blank |
| `p_low`, `p_high` | the two segments — **both must be significant, with opposite signs** |
| `turning_point` | where the curve turns, with a bootstrap CI |
| `supports_biphasic` | ★ True only if all three criteria hold |

> ⚠️ **A significant quadratic term means nothing here.** A monotone relationship that
> merely flattens off at one end produces a highly significant quadratic term, so that
> test cannot tell "rises then falls" from "rises then stops rising" (Simonsohn 2018,
> *AMPPS* 1:538–555). Read `supports_biphasic`, and look at the figure.

### The analysis table → `analysis_table_with_participant_data.csv`
One row per (night × sleep stage) with the exponent, its QC, and every ADRC participant
variable attached — plus `mapid`, `sleep_id`, `sleep_date`, `visit_date` and
`visit_gap_years`. This is the file to hand to a collaborator (or read into R) for any
analysis this pipeline doesn't do. **It contains participant identifiers**; every `.csv` is
git-ignored for that reason.

### Fit-band sensitivity → `fig_band_sensitivity.png`, `stats_band_sensitivity.csv`
Primary vs sensitivity band, per stage. A high correlation with a constant offset means the
band changes the *number* but not the *ranking*, so between-group conclusions survive the
choice. A low correlation means the band is doing real work and should be pre-registered.

---

## 4.5 Statistics CSVs

| File | Contents |
|---|---|
| `stats_by_stage_long.csv` | ★ one row per night × stage — the tidy table to do your own analysis on |
| `stats_quality.csv` | descriptives (n, mean, SD, median, IQR, min, max) overall and by stage |
| `stats_stage_matrix.csv` | participants × stages, listwise complete — the matrix the omnibus test used |
| `stats_stage_comparison_posthoc.csv` | pairwise differences, Cohen's d_z, raw and adjusted p |
| `stats_night_drift.csv` | mean slope per hour by stage, with the test against zero |
| `stats_night_retest.csv` | ICC(2,1) across nights, with bootstrap CI |
| `stats_reliability_by_duration.csv` | the full duration curve: split-half, ICC, n at each length |
| `stats_adjacent_icc.csv` | adjacent-duration ICC |
| `stats_settling_sensitivity.csv` | settling minutes across tolerances |
| `stats_band_sensitivity.csv` | primary vs sensitivity band agreement |
| `stats_biomarkers.csv` | every biomarker / group test, with adjusted p |
| `stats_pathology_markers.csv` | ★★ the primary result: one row per sleep stage × marker, with the predicted vs observed direction |
| `stats_biphasic_exploratory.csv` | the exploratory reversal test across the AD continuum, one row per sleep stage |
| `stats_summary.csv` | every scalar in one row |

---

## 4.6 How to read a new run in five minutes

0. **`preflight.csv`** (or `preflight_pairing.csv`) — did every night pair with the right
   scoring file? Anything with a `FAIL` status, or `pairing_ambiguous = True`, is not a
   result yet.
1. **`gallery.html`** — click **"⚠ Alignment failed"**. If anything appears there, fix it
   before reading anything else.
2. **`cohort_report.html`** → "Key takeaways" at the top.
3. **`pct_epochs_rejected`** in the master CSV — sort descending. Anything over 50 %?
4. For those, open their `qc_report_*.html` and look at `night_overview_*.png`: is the loss
   spread across the night (a noisy recording) or concentrated (a lead came off)?
5. **`{STAGE}_r2`** — anything below 0.90 gets eyes on its `stage_spectra_*.png`.
6. **`{STAGE}_clean_minutes`** — is there enough of the stage you care about to say
   anything at all?
7. **Section 6 of the report** — did the biomarker table actually match your participants?
8. **Section 8** — the biphasic result. Check the **linkage match rate** first: a low one
   means most of the cohort is missing from this section entirely. Then read
   `supports_biphasic`, not `quadratic_p`.
