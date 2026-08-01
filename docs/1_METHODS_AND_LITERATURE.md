# 1 — Methods & the literature behind them

*Why each setting is what it is, and the paper or convention it comes from. Every default
in `config/config.yaml` should be traceable to a row in this document.*

---

## 1.1 The measure: the aperiodic exponent

The EEG power spectrum is the sum of **rhythmic peaks** (slow waves, spindles, alpha …)
sitting on a **broadband 1/f-like background**. The background's slope on log-log axes is
the **aperiodic exponent**.

- **Method:** FOOOF / specparam — Donoghue et al. (2020), *Parameterizing neural power
  spectra into periodic and aperiodic components*, **Nature Neuroscience** 23:1655–1665.
- **Why it matters for AD:** a flatter slope (lower exponent) is interpreted as a shift
  toward **excitation** in excitation–inhibition (E/I) balance. Alzheimer's disease
  disrupts E/I balance in ways tied to amyloid and tau, and network hyperexcitability is
  observable in preclinical disease.
- **Honest caveat we keep in the report:** the exponent→E/I link is a *putative* marker
  from modelling and pharmacology work, and it is debated. It is a plausible index, not a
  measurement of excitability.
- **Aging confound:** the exponent flattens with normal aging (Voytek et al. 2015), so an
  AD-vs-control comparison must be age-matched or age-adjusted.

## 1.2 Why sleep, and why this is not just "the Xon pipeline for .edf"

Sleep is not a nuisance variable here, it is the point.

| | Awake headset study | This study |
|---|---|---|
| Recording | ~30 min, 7 channels | 8+ hours, **1 channel** |
| The within-recording dimension | rest vs movie | **sleep stage** (W / N1 / N2 / N3 / R) |
| The "how much data" question | how few minutes of an awake recording | how much of a **night** |
| Spatial information | frontal / central / parietal | **none** |
| Artifact strategy | bad-channel detection, interpolation, ICA | **time-domain only** |

Three consequences run through every design decision below:

1. **One channel removes half the toolkit.** ICA needs more channels than sources.
   Interpolation needs neighbours. Re-referencing needs a second derivation. None of them
   exist here, so *everything* rests on time-domain artifact handling — which is why this
   pipeline adds a raw-level bad-span scan the awake pipeline does not need (§1.5).
2. **Sleep stage is a first-class factor.** The exponent varies systematically across
   wake, NREM and REM (Lendner et al. 2020, *eLife*, showing the aperiodic slope tracks
   arousal across wake/NREM/REM; Bódizs et al. 2021 on the NREM spectral slope). Analysing
   a whole night as one block would average those states together and answer nothing.
3. **Stages differ in normal power by an order of magnitude.** That single fact drives the
   most important artifact setting in the config (§1.4).

## 1.3 Acquisition & preprocessing settings

| Setting | Value | Where it comes from |
|---|---|---|
| `hypnogram.epoch_sec` | **30 s** | AASM scoring convention. One row of the scoring file = one 30-second epoch. |
| `epoch.length_sec` | **30 s** | Deliberately equal to the scored epoch, so every analysis window carries exactly one stage label and none straddles a transition. |
| `filter.high_pass_hz` | **0.3 Hz** | AASM's recommended low-frequency filter for EEG. Kept well below the 1 Hz bottom of the fit band: a 1 Hz high-pass would bend the very part of the spectrum the exponent is measured on. |
| `filter.notch_freq_hz` | **60 Hz** (+ harmonics) | North-American mains. Set to `50` outside NA. An unremoved line peak is mis-fit as an oscillation. |
| `performance.resample_hz` | **128 Hz** | Nothing above the top of the fit band is used, so resampling an 8-hour PSG file from 256/512 Hz cuts memory and runtime substantially with no effect on the exponent. The notch is applied *before* resampling so the mains peak cannot alias down. |
| `artifacts.amplitude_threshold_uv` | **200 µV** | Higher than an awake protocol's 100 µV **because sleep slow waves are legitimately large** — a healthy N3 epoch routinely swings 150+ µV peak-to-peak and must not be discarded as an artifact. |
| `artifacts.gradient_threshold_uv_per_ms` | **10 µV/ms** | Catches electrode pops and steps that peak-to-peak can miss. Physiological slow waves are far too slow to trip it. |
| `artifacts.flat_threshold_uv` | **1 µV** | Disconnected electrode / saturated amplifier. |

## 1.4 The most important sleep-specific decision: z-score **within stage**

`artifacts.zscore_within_stage: true`

The adaptive artifact tests ask "is this epoch unusually noisy?" — but *unusual compared to
what?* Sleep stages differ enormously in normal power: N3 is dominated by large slow waves,
REM is low-amplitude and desynchronised.

- **Whole-night z-scoring gets it backwards.** Most N3 epochs would exceed the threshold
  purely for being N3, while a genuinely contaminated REM epoch — noisy for REM but still
  far below normal N3 power — would sail through. You would systematically delete your
  deepest sleep and keep your worst artifacts.
- **Within-stage z-scoring asks the only sensible question:** is this epoch unusual *for
  this stage*? A stage with too few epochs to characterise falls back to the whole-night
  distribution rather than being left untested.

This behaviour is asserted in the test suite
(`test_within_stage_zscores_protect_slow_wave_sleep`), because it is the kind of thing that
would otherwise silently break.

## 1.5 Two layers of artifact handling, and why the raw layer exists

| Layer | What it does | Why it is here |
|---|---|---|
| **Raw-level scan** (`raw_annotation`) | Slides a 2-second window across the continuous night and marks bad spans as `BAD_auto_*` annotations *before* epoching | A 30-second epoch is a big thing to throw away over a one-second electrode pop. Marking the pop at 2-second resolution rescues the rest of the epoch — and produces an honest map of *where in the night* the trouble was. |
| **Epoch-level rejection** (`artifacts`) | Amplitude / flat / gradient, then variance-z and muscle-z on the survivors | The final gate. Running the z-scores only on pass-1 survivors matters: one enormous artifact would otherwise inflate the SD until every moderate outlier looked normal. |

The raw scan carries a **safety cap** (`max_bad_fraction`, default 0.5): if it would mark
more than half a night bad, that is a mis-calibration (wrong units, wrong channel), not a
finding, so the annotations are discarded for that recording and the reason is reported.
A pipeline that silently deletes a whole night is worse than one that refuses to.

**Because there is one channel, "which channel caused this rejection" is meaningless.** The
analogous diagnostic — and the one the master CSV records — is **which stage and which
test** did the rejecting. Losing most of W and N1 is usually correct; losing most of N3
usually means the amplitude threshold is too tight for slow waves.

## 1.6 The FOOOF fit

| Setting | Value | Rationale |
|---|---|---|
| `fooof.freq_range` | **[1, 40] Hz** | The range used across the aperiodic literature, and the same band as our awake headset study, so exponents are directly comparable between the two. It does contain slow-wave, spindle and alpha activity, which FOOOF models as periodic peaks — that is intended, and why `max_n_peaks` is generous. |
| `fooof.secondary_freq_range` | **[15, 50] Hz** | A second fit computed on every spectrum and reported alongside the first as a **built-in sensitivity check**. 15–50 Hz sits above spindles and slow waves, and reproduces the earlier ADRC prototype's band — so you can see directly whether any conclusion depends on the band. |
| `fooof.aperiodic_mode` | **fixed** (no knee) | Standard for a band this narrow. A knee-mode run is a sensible robustness check on sleep data, where slow-wave power is high. |
| `fooof.peak_width_limits` | [1, 12] Hz | Wide enough for slow waves and spindles, narrow enough not to absorb the aperiodic component. |
| `fooof.max_n_peaks` | 6 | Sleep spectra genuinely contain several peaks (SWA, spindles, alpha, theta). Too few and a real peak gets absorbed into the slope, biasing it. |
| PSD method | **Welch**, 4-s windows, 50 % overlap | Standard; computed per epoch, then averaged over the clean epochs of a stage. |

**A caution about band choice in sleep.** A 1–40 Hz fit sits on top of the largest
oscillatory features the human EEG produces. If FOOOF mis-models a big slow-wave or spindle
peak, that error lands in the aperiodic slope. This is exactly why the sensitivity band is
computed every run rather than being an optional extra — and why the peak table is written
per stage, so you can check that spindles were fitted as *peaks*.

## 1.7 The EMG problem

Muscle activity overlaps EEG from roughly **20 Hz upward** and is far stronger at high
frequencies. Because the exponent is a *slope*, EMG contamination flattens it — **the same
direction as the "more excitation" effect this study is looking for.** A missed muscle
epoch can manufacture the finding.

**References:** Whitham et al. (2007), *EMG contamination of EEG*; Muthukumaraswamy (2013),
*High-frequency brain activity and muscle artifacts in MEG/EEG*.

**What we do about it (four layers):**

1. cap the primary fit at **40 Hz**;
2. notch out **60 Hz** mains and harmonics;
3. reject epochs on a **> 30 Hz muscle z-score**, computed within stage;
4. scan the continuous signal for high-frequency bursts before epoching.

**What we do *not* claim:** that EMG is eliminated. It is *mitigated*. Wake and REM remain
the most exposed stages — wake because of movement and muscle tone, REM because
phasic events and the low-amplitude background make contamination proportionally larger.
Treat a low wake or REM exponent with more suspicion than a low N3 one.

## 1.8 Sleep-stage scoring: the failure mode to worry about

Stages come from human scoring, delivered as a separate file of clock-timed 30-second
epochs — the ADRC "Epoch Report" export.

**Not every row is a sleep stage.** The label set is `W` (wake), `N1`, `N2`, `N3`, `R`
(REM), plus two that are not stages at all: `M` (movement / artifact) and `L` (epochs
**outside the lights-off to lights-on window** — before the participant went to bed and
after they got up, which the technician deliberately leaves unscored). `L` therefore
brackets the recording at both ends and covers the periods when the person was out of bed,
being set up, or moving around the room — the noisiest signal in the file. Both `L` and `M`
are counted and reported — you can see exactly how much of a night they account for in
`scored_minutes_LIGHTS` — but neither is ever fitted. Treating `L` as wake would pour
out-of-bed activity into the wake exponent, in the direction that flattens the slope.

Two things can go wrong, and one of them is silent:

- **Scorer disagreement.** Inter-scorer agreement is high for N2/N3/REM and modest for N1.
  N1 results should be read with that in mind, which is one reason N1 is not in the default
  `stats.compare_stages`.
- **Misalignment — the silent one.** The scoring file speaks in clock time; the EEG speaks
  in elapsed seconds. If the two are lined up wrongly, *every number in the study is wrong*
  and nothing looks obviously broken. So alignment is checked per night and reported:
  consecutive scored epochs must land one epoch apart, the scoring must cover a sensible
  share of the recording, and the midnight crossing must unwrap monotonically. Failures
  appear in the log, the QC report, `gallery.html`, and the `hypnogram_alignment_ok` column
  of the master CSV. **Check that column before anything else**, or run
  `adrc-pipeline preflight` over the whole folder before committing to a run.

- **Pairing the wrong night's scoring to a recording** is the same failure wearing a
  disguise: the numbers come out entirely plausible. A scoring file whose name begins with
  a different recording's stem is therefore rejected structurally, and genuine ambiguity is
  reported rather than resolved by sort order.

## 1.9 Statistics

| Analysis | Statistic | Source / rationale |
|---|---|---|
| Exponent across stages | **Friedman** omnibus + Holm-corrected pairwise **Wilcoxon signed-rank** | Non-parametric repeated measures, appropriate for small n and within-participant designs. |
| Drift across the night | Per-night least-squares slope, then **Wilcoxon vs 0** across participants | One number per night keeps the test at the participant level. |
| Thirds of the night | **Friedman** across early / middle / late | Coarser but better powered than the block sweep; survives small stage yields. |
| Reliability across nights | **ICC(2,1)**, two-way random, absolute agreement, bootstrap 95 % CI | Conventional test–retest statistic; applied to the exponent following **McKeown et al. (2024)**, *Cerebral Cortex* 34:bhad482. Thresholds: > 0.75 good, > 0.9 excellent. |
| Internal consistency vs duration | **Split-half** (odd vs even epochs), **Spearman-Brown** corrected | Epoch-increment reliability, target ≥ 0.90. |
| Biomarker associations | **Pearson and Spearman**; **Mann–Whitney** / **Kruskal–Wallis** for groups; Holm or FDR correction | Spearman is the one to lean on at ADRC sample sizes and with skewed biomarkers such as centiloid. |

### Pseudoreplication — the statistical rule of this codebase

A participant may contribute several nights, and every night contributes five stages.
Treating those as independent observations **inflates significance**. Every group-level test
therefore **aggregates to one value per participant first**. Pooled descriptive tables mix
nights and stages and must not be read as independent samples.

### Multiplicity in the biomarker section

Joining an exponent to a table of ADRC variables and testing everything is exactly the
situation multiplicity was invented for. Adjusted p-values are reported, but the honest
protection is to name the variables you care about in `stats.biomarker_columns` **before**
you look. The auto-detection is a convenience for exploration, not a licence.

## 1.10 The two different "how much sleep is enough?" questions

This distinction is easy to confuse and changes what you are allowed to claim.

| Question | Metric | Column |
|---|---|---|
| Does the estimate stop *changing* (is it precise)? | Odd vs even halves agree within tolerance | `minutes_to_stabilize` |
| Does it reach its *final value* (is it unbiased)? | Running estimate within tolerance of the full-night value | `minutes_to_converge` |
| Does it rank people consistently? | Split-half / adjacent-duration ICC | the reliability curve |

**The key insight:** rank-ordering is usually achieved almost immediately, while the
absolute value keeps drifting for much longer. A short block of sleep can be **precise but
biased**. So: short segments are often fine for **comparing people** — which is what a
biomarker-association study actually needs — and longer recordings are needed for
**absolute individual values**.

`analysis.stabilization_tolerance` (default **0.02**) sets how strict "settled" is. This is
a judgment call, so the cohort report prints a **sensitivity table** across tolerances
instead of committing to one number.

### And a sleep-specific twist: *when* the sleep came from

Sleep is not homogeneous across the night — N3 is front-loaded, REM is back-loaded. So "15
minutes of N2" taken from the first cycle is not the same sample as 15 minutes spread
across the night. The dose test runs both (`analysis.dose_sampling: both`):

- **`first`** — the earliest clean epochs: what a short early-night recording would give,
  and therefore confounded with time of night.
- **`spread`** — evenly spaced across the night, so every cycle contributes.

If `spread` matches the full-night value but `first` does not, the difference was **when**
the sleep came from, not **how much** of it there was. That distinction decides whether a
shortened protocol is viable.

## 1.11 The biphasic hypothesis, and how it is tested

**The claim.** In Alzheimer's disease the aperiodic exponent is *biphasic*: **flatter**
(lower — a shift toward excitation, network hyperexcitability) early in the disease, and
**steeper** (higher — hypoexcitability) later. Plotted against disease severity, a U.

This is the study's reason for existing, and it is a **non-monotonic** claim, which makes
it far easier to confirm by accident than "goes up" or "goes down".

### Why the obvious test is invalid

The reflex is to regress the exponent on disease stage plus a squared term and read off the
quadratic p-value. That test does not do what people think it does. A significant quadratic
term is routine for relationships that are genuinely **monotone** and merely flatten off at
one end, so it cannot separate *"rises then falls"* from *"rises then stops rising"*.

> Simonsohn, U. (2018). *Two lines: a valid alternative to the invalid testing of U-shaped
> relationships.* **Advances in Methods and Practices in Psychological Science** 1:538–555.

The test suite demonstrates the failure directly: a log curve — strictly monotone — produces
a quadratic p-value below 0.01, and `test_two_lines_rejects_a_monotone_curve` asserts the
pipeline still refuses to call it biphasic.

### What is required instead

A relationship is reported as biphasic only when **all three** hold:

| Requirement | Why |
|---|---|
| The **two-lines test** finds two individually significant slopes | This is what "the relationship reverses" actually asserts |
| Those slopes have **opposite signs** | A U that only bends is not a U |
| The **turning point** lies inside the data with a bootstrap CI narrower than half the observed range | A turning point that could be anywhere has not been located by the data |

The break point is chosen by Simonsohn's **Robin Hood** procedure: start where a quadratic
fit turns over, then move the break toward the segment with the weaker evidence, so the
flatter side gets the observations it needs to be tested fairly. The quadratic model is
still fitted and reported — readers expect it — and compared to the linear model by AIC, so
"the curve beats a straight line" is a number rather than an impression.

### The disease axes

| Axis | What it is | Why |
|---|---|---|
| `z_pib` | amyloid PET, z-scored vs controls | The **earliest** marker, so the natural axis for an "early in the disease" claim |
| `z_tau` | tau PET | A later marker; a turning point here should sit further along than for amyloid |
| `PACC` | cognitive composite (lower = worse) | The clinical end of the continuum |
| `cdrglob` | global CDR | Coarse, but the one clinicians read |

Plus an **ordered clinical staging** — CN amyloid-negative → preclinical (CN
amyloid-positive) → MCI (CDR 0.5) → dementia (CDR 1+) — which is how most readers of an AD
paper will want to see it. Amyloid positivity splits the cognitively normal group on
purpose: "early in the disease" means *biomarker-positive but still unimpaired*, and a CDR
alone cannot identify that group. Two contrasts are reported across the ordering: a
**linear trend** (what a simple "gets worse" hypothesis predicts) and a **quadratic
contrast** (what biphasic predicts). Reporting both is the point.

### Confounds that would manufacture this result

- **Age.** The exponent flattens with normal aging (Voytek et al. 2015), and AD severity
  rises with age. Age, sex and education are covariates in every model — without age
  adjustment the "flatter early" half is partly an age effect wearing a costume.
- **Muscle artifact.** EMG flattens the slope (§1.7). If artifact burden differs by disease
  stage — and it plausibly does, since impaired participants sleep worse — that alone
  produces a stage-dependent exponent. Check `{STAGE}_pct_epochs_kept` against disease
  stage before believing anything here.
- **Multiplicity.** Five sleep stages × four axes is twenty tests. Quadratic p-values are
  corrected across all of them, and the number tested is reported.
- **Cross-sectional design.** A biphasic *trajectory* is a within-person claim; a
  cross-sectional cohort approximates it by comparing different people at different stages,
  which also carries survivor and referral bias.

## 1.12 Linking the EEG to the ADRC participant data

Participant characteristics come from the **adrceeg** R package (which merges the raw ADRC
exports and filters to sleep-EEG participants). This pipeline reads its output and links it
to the recordings:

```
filename "SP001_N1.edf" -> eeg code -> sleep id (dem_sid) -> mapid -> ADRC tables
```

`sleep_IDs.csv` bridges the middle: `dem_sid` / `redcap_event_name` / `mapid`, one row per
sleep visit, a clean 1:1 crosswalk in the export we have (373 participants, 446 visits).

**The eeg-code-to-sleep-id link is not yet confirmed**, so it is a configurable strategy
rather than an assumption, and `adrc-pipeline link` measures which strategy fits the real
filenames instead of guessing.

**Which imaging visit goes with a night.** The ADRC table is longitudinal and the sleep
study happened on a particular date, so the two are date-matched: the imaging visit nearest
the recording (whose date comes from the EDF header), within a window, with the gap recorded
in `visit_gap_years`. This is the same logic the R pipeline already uses to attach CDR and
PACC to an MRI. A large gap weakens any inference and is visible rather than hidden.

## 1.13 What this design can and cannot support

- ✅ **Stage-dependent differences** in the exponent within participants.
- ✅ **Across-night dynamics** of the exponent.
- ✅ **How much sleep** is needed for a stable estimate.
- ✅ **Associations** between the exponent and participant-level biomarkers and cognition.
- ❌ **Spatial or source claims** — one channel, no topography.
- ❌ **Absolute accuracy** — no simultaneous reference recording, and the montage,
  reference and amplifier all shift absolute values.
- ❌ **Causation** — cross-sectional associations only; a stage-specific effect can also
  reflect differences in sleep architecture rather than neural excitability.

## 1.14 Software

Preprocessing with **MNE-Python** (Gramfort et al. 2013). Spectral parameterization with
**FOOOF/specparam** (Donoghue et al. 2020). Statistics with **SciPy**; ICCs and bootstrap
CIs computed internally (`reporting/stats.py`).
