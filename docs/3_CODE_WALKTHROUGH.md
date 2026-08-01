# 3 — Code walkthrough

*Every module and every function that matters: what it does, why it exists, and whether it
is **ON or OFF by default**. Written to be readable by someone who is not going to open the
source.*

---

## The flow, end to end

```
  LOAD the .edf                       io_edf.load_edf_as_raw
    │  pick the analysis channel, re-type the non-EEG PSG signals
    │
  ATTACH sleep stages                 hypnogram.attach_stages          ← the sleep-specific core
    │  find the scoring file, read it, align clock time to elapsed time, CHECK the alignment
    │
  CROP (off by default)               preprocess.crop_recording
    │
  FILTER  0.3 Hz high-pass + 60 Hz notch and harmonics
    │                                 preprocess.apply_filter
  RESAMPLE to 128 Hz                  preprocess.resample
    │
  ── ARTIFACT HANDLING ──
  SCAN the continuous signal for bad spans (ON)
    │                                 artifacts.annotate_raw_artifacts
  EPOCH on the scoring (one epoch per scored 30 s)
    │                                 epoching.make_stage_epochs
  REJECT epochs — amplitude / flat / gradient, then variance-z and muscle-z
    │  z-scores computed WITHIN each sleep stage
    │                                 artifacts.reject_artifacts
  ── ANALYSIS, PER STAGE ──
  FIT the exponent for every stage (primary band + sensitivity band)
    │                                 spectral.fit_both_bands
  SWEEP it across the night in blocks (ON)
  SUMMARISE early / middle / late (ON)
  DOSE test: fixed-size blocks, first vs spread (ON)
  DOSE curve: all / odd / even at every duration (ON)
    │                                 spectral.compute_dose_curve
  ── OUTPUT ──
  per-night figures + QC report       diagnostics.build_all, write_qc_report
  cohort stats, figures, report       reporting/
```

---

## `config.py` — one file to edit

Loads `config/config.yaml` into a `Config` dataclass, deep-merged over in-code defaults.
Nothing in the codebase reads a global constant; every function receives `cfg` or the
specific values it needs.

| Function | What it does |
|---|---|
| `Config.from_yaml` | load and validate; the project root is inferred so relative paths work from anywhere |
| `Config.validate` | catches contradictions **before** an 8-hour file is loaded — e.g. resampling below twice the top of the fit band, which would put the fit band above Nyquist |
| `Config.canonical_stage` | maps a scorer's label onto W / N1 / N2 / N3 / R. An unrecognised label is **kept and reported**, never silently dropped |
| `Config.fooof_settings` | the FOOOF keyword arguments, in one place |

**Because defaults live in code as well as YAML**, an old `config.yaml` preserved by the
updater still picks up any new setting automatically.

---

## `io_edf.py` — reading an overnight PSG file

| Function | On/off | What and why |
|---|---|---|
| `load_edf_as_raw` | always | Loads the EDF, reports duration, start clock and channel list, and prints a **typical peak-to-peak amplitude** so a units problem is visible in the log *before* artifact rejection throws the night away. |
| `retype_non_eeg_channels` | always | A polysomnograph records chin EMG, ECG, EOG, airflow, thermistors, snore, position and SpO2. EDF headers rarely encode a channel type, so MNE calls all of them "eeg". Those signals live on wildly different scales — leaving them typed as EEG is **the single most common way this kind of pipeline rejects 100 % of a night**. |
| `resolve_channel` | always | One channel → use it. Several → first match in `edf.channel_preference`, else the first EEG-typed channel. An explicit `edf.channel` that doesn't exist raises with the available names, so a typo is obvious. |
| `measurement_start_seconds` | always | The recording's start time as seconds since midnight. This is the anchor the whole hypnogram alignment hangs on. |
| `describe_edf` | on demand | Header-only read behind `adrc-pipeline inspect` — look inside a file without loading gigabytes. |

---

## `hypnogram.py` — the sleep-specific core

This module is the one most likely to need attention on new data, so it is deliberately
loud: every decision it makes is logged and returned in a `StageInfo` record that lands in
the QC report and the master CSV.

| Function | On/off | What and why |
|---|---|---|
| `find_hypnogram_file` | ON | Builds a **cached index** of every candidate scoring file under the recording's folder, `hypnogram.search_dirs` and the input root (all recursive), then tries each pattern in `hypnogram.file_patterns` against it. Indexing once matters: N recordings × M patterns × a fresh directory walk is minutes of pure I/O on a folder of hundreds of nights. A manifest `hypnogram` column overrides everything. |
| — *ownership rule* | ON | **The guard that prevents a silently ruined study.** Each candidate is assigned to the recording whose stem is the *longest prefix* of its name, and a candidate owned by someone else is rejected outright — so `SP001_N2_EpochReport.xlsx` can never be handed to `SP001_N1.edf`. That mistake produces a completely plausible, completely wrong result, so it is blocked structurally rather than by sort order. |
| — *ambiguity* | ON | If two files both plausibly belong to one recording, the most likely is used **and reported** (`pairing_ambiguous`), never resolved quietly. |
| `read_scoring_table` | ON | Reads `.xlsx` / `.xls` / `.csv` / `.tsv`. Auto-detects whether row 1 is a header. If the file *does* have named columns, a name match beats the configured position — so a lab adding a column to its export doesn't break the read. |
| `_time_of_day_seconds` | — | Parses `"HH:MM:SS"`, `datetime.time`, `datetime`, and **Excel time serials**. Real Epoch Reports need all of these in ONE column: the scoring software writes a running Excel serial, so crossing midnight rolls it past 1.0 and openpyxl hands back a `time` for rows before midnight and a `datetime` pinned to 1900-01-01 for rows after. Returns `None` rather than guessing. |
| `_unwrap_clock` | — | A night runs 21:58 → 06:31, so the raw times fall off a cliff at midnight. Adds a day whenever the series steps backwards, turning it into a continuous timeline. |
| `attach_stages` | ON | Ties it together: embedded stages if the EDF has them (`source: auto`), else the sidecar file. Converts clock times to offsets, clips to the recording, attaches canonical labels as MNE annotations. |
| — *alignment checks* | ON | Consecutive scored epochs must land `epoch_sec` apart; the scoring must cover a sensible share of the recording; zero overlap raises a **hard error naming the three likely causes**. Everything else sets `alignment_ok = False` and is reported everywhere. |
| `stages_available` | — | Which canonical stages are present and configured for analysis, in the configured display order — so every figure across the cohort lists stages the same way. |

**`L` and `M` are not sleep stages.** `L` marks epochs outside the lights-off to
lights-on window — before bed and after rising — which the technician deliberately leaves
unscored, so they bracket the recording at both ends. `M` is movement / artifact. Both map
to `LIGHTS` / `MOVEMENT`, both are in `NON_SLEEP_STAGES`, and both are counted and reported
(`scored_minutes_LIGHTS`) but never fitted. Treating `L` as wake would pour out-of-bed
activity and electrode setup into the wake exponent, in the direction that flattens the
slope.

**Why so much machinery for reading a spreadsheet:** a misaligned hypnogram produces
results that look completely normal and are entirely wrong. It is the one failure in this
pipeline that cannot be caught by eye.

---

## `preflight.py` — check the folder before spending hours on it

`preflight()` walks every recording and, **without loading any signal data**, reports the
parsed participant and night, the channel that would be analysed, the duration and start
clock, the scoring file it paired with and why, whether the two overlap in time, and what
stage labels the scoring contains. `log_report()` prints it; the CLI writes a per-recording
CSV and exits non-zero if anything would fail.

`gate_batch()` is the fast half of the same thing, run automatically by `run_batch()`. It
checks pairing only — no scoring files are opened — so it stays quick on a large folder,
and with `hypnogram.strict_pairing` it **raises before any processing starts** if a
recording has no scoring file. Discovering that three hours into a run, after those nights
were quietly analysed unstaged, is the outcome this exists to prevent.

## `metadata.py` — participant, night, and the join key

Parses the participant id and night from the filename with configurable regexes, then lets
an optional manifest CSV override or fill in anything (including an explicit path to the
scoring file).

The participant id is not cosmetic: **it is the join key to the ADRC biomarker table**. So
the resolver normalises case, the batch layer prints every id it derived at the start of a
run, and the cohort report lists ids that failed to match on both sides.

---

## `preprocess.py` — short, because one channel removes most of it

What is **not** here is the point: no ICA (nothing to unmix with one channel), no
bad-channel detection or interpolation (no neighbours), no montage or re-referencing (one
derivation). Everything therefore rests on the time-domain layers in `artifacts.py`.

| Function | On/off | What and why |
|---|---|---|
| `crop_recording` | OFF | Overnight PSG rarely needs it — pre-sleep time is simply scored as W. |
| `apply_filter` | ON | 0.3 Hz high-pass, 60 Hz notch and harmonics. Applied to the **continuous** recording so the filter never sees an epoch boundary and ring into it. |
| `resample` | ON (128 Hz) | Nothing above the fit band is used, so this is lossless for the exponent and roughly halves memory and runtime. Refuses to resample below twice the fit band. The notch runs first, so mains cannot alias down. |
| `pick_analysis_channel` | ON | Reduces to the single analysis channel **before** any artifact test — see the note in `io_edf` about PSG signals on other scales. |

---

## `artifacts.py` — two layers

### `annotate_raw_artifacts()` — the raw-level scan (**ON**)

Slides a 2-second window (1-second step) across the whole night and marks bad spans as
`BAD_auto_amp`, `BAD_auto_flat`, `BAD_auto_muscle` annotations. MNE then drops any 30-second
epoch overlapping one.

- **Why it matters more here than for short awake recordings:** a 30-second epoch is a big
  thing to throw away over a one-second pop. Localising the pop rescues the rest of the
  night and produces an honest map of where the trouble was.
- Muscle detection uses the **log** of high-frequency variance, because power is
  heavy-tailed and its log is close to normal — a plain z-score on raw power is dominated
  by a handful of bursts.
- Spans are padded by `pad_sec` on both sides, because filter ringing around a big
  transient extends past the transient.
- **Safety cap:** if the scan would mark more than `max_bad_fraction` (default 50 %) of the
  night bad, it is mis-calibrated, not right. The annotations are discarded for that
  recording and the reason is reported. A pipeline that silently deletes a night is worse
  than one that refuses to.

### `reject_artifacts()` — epoch-level rejection (**ON**)

Four tests in two passes:

| Pass | Test | Catches |
|---|---|---|
| 1 | Amplitude / flat (peak-to-peak) | movement, electrode pops, dead electrode |
| 1 | **Gradient** (sample-to-sample slope) | fast steps peak-to-peak can miss |
| 2 | Variance z-score | epochs far noisier than normal *for that stage* |
| 2 | Muscle z-score (power above 30 Hz) | EMG — the artifact that would fake this study's finding |

**Pass 2 runs only on pass-1 survivors.** One enormous artifact would otherwise inflate the
SD until every moderate outlier looked normal.

**`_grouped_zscores()` is the sleep-specific heart of the module.** It z-scores within each
sleep stage, falling back to the whole-night distribution for a stage too small to
characterise. Whole-night z-scoring would flag most N3 epochs as outliers purely for being
N3 while letting genuinely noisy REM epochs through — i.e. it would delete your deepest
sleep and keep your worst artifacts. See methods §1.4.

**Attribution.** With one channel, "which channel caused this rejection" is meaningless. The
analogue recorded here is **per-stage, per-test counts**: `{STAGE}_rej_amplitude`,
`_rej_gradient`, `_rej_variance`, `_rej_muscle`, plus `worst_reject_stage`.

---

## `epoching.py`

`make_stage_epochs()` creates one epoch at the onset of each scored epoch of a wanted stage,
with `tmax` one sample short of the full length so back-to-back scored epochs never overlap
by a sample. `reject_by_annotation=True` drops anything overlapping a `BAD_auto_*` span, and
the log prints how many epochs each stage lost to that filter.

If a recording has no stages at all it falls back to fixed-length windows over the whole
night, labelled `ALL`, **with a loud warning** — that mixes wake and every sleep stage
together and is a pipeline test, not a scientific analysis.

---

## `spectral.py`

| Function | On/off | What and why |
|---|---|---|
| `per_epoch_psd` | ON | Welch PSD of every epoch, computed **once**. Everything downstream is a mean over a subset of these spectra plus one FOOOF fit — which is what makes hundreds of cumulative estimates affordable on an 8-hour night. |
| `fit_fooof` | ON | One PSD, one band → exponent, offset, r², error, peak count. Caps the fit band at what the data actually reaches instead of failing. |
| `fit_both_bands` | ON | Fits the primary band, then the sensitivity band, prefixing the second `alt_`. Free, and it means every result carries its own robustness check. |
| `extract_peak_table` | ON | The oscillatory peaks FOOOF fitted. In sleep this is how you confirm spindles and slow waves were modelled as **peaks** rather than absorbed into the slope — the main way a sleep exponent goes quietly wrong. |
| `select_block` | ON | `first` / `spread` / `sequential` selection of clean epochs. `first` vs `spread` is what separates *how much* sleep from *when in the night* it came from. |
| `compute_dose_curve` | ON | At each cumulative duration, fits all / odd / even epochs. Odd-vs-even powers split-half reliability; the all-epochs series powers convergence and the cohort curves. |
| `duration_stabilization` | ON | First duration at which the two **independent** halves agree within tolerance and stay agreed → the estimate is *repeatable*. |
| `duration_convergence_to_full` | ON | First duration at which the running estimate reaches the full-night value and stays → the estimate is *unbiased*. Usually much later than the above. |

---

## `pipeline.py` — one night, orchestrated

Runs the flow at the top of this page, then for **every** stage with enough clean data:

1. fits the whole-stage exponent (both bands);
2. tiles the stage into consecutive blocks across the night and fits each, then takes the
   least-squares slope of exponent against time of night (`{STAGE}_drift_per_hour`);
3. summarises early / middle / late thirds;

and for the **dose stage** only (default N2, because it is usually the only stage with
enough data to answer the question):

4. fixed-size dose blocks, `first` and `spread`;
5. the full dose/reliability curve, and the two settling points.

`_build_master_record()` flattens all of it into one wide row: identity, hypnogram
provenance and alignment, raw-scan summary, QC counts, per-stage exponents and yields, drift
slopes, thirds, settling points, and every setting used.

---

## `batch.py`

Finds recordings, resolves metadata, runs nights in parallel (default 3 workers — lower
than an awake pipeline because a preloaded overnight EDF is large), and assembles
`combined_aperiodic_results.csv` (long) and `master_everything.csv` (wide).

Two things it does deliberately:

- **prints every parsed participant id** before processing, because that is the join key to
  the biomarker table and a silent mismatch empties the whole biomarker section;
- **lists nights whose scoring alignment failed** at the end of the run, so they get eyes on
  before anyone reads the statistics.

A failure in one night is caught and recorded as `status = "error"`; the batch continues.

---

## `diagnostics.py` — per-night figures and the QC page

| Output | What it shows |
|---|---|
| `night_overview_*.png` | Three panels on one time axis: the **hypnogram**, **which epochs survived** rejection, and the **exponent of each sweep block per stage**. Data loss can be read directly against sleep architecture. |
| `stage_spectra_*.png` | Every stage's PSD with its fitted aperiodic line, plus a bar of exponent per stage with r². |
| `epoch_qc_*.png` | Yield per stage, and which test did the rejecting. |
| `dose_*.png` | The dose curve (all / odd / even) and the `first` vs `spread` block comparison. |
| `qc_report_*.html` | All of the above plus every number, in one self-contained page, with a verdict banner that flags high rejection, failed alignment, poor fits and skipped stages. |

---

## `linkage.py` — which participant is this recording?

The chain is `filename -> eeg code -> sleep id (dem_sid) -> mapid`, and the middle link is
**not yet confirmed** — so it is a *setting*, not an assumption baked into code.

| Strategy | What it assumes |
|---|---|
| `sleep_id` | the digits of the EEG code are `dem_sid` (`SP001` -> 1), matched through `sleep_IDs.csv` |
| `sleep_id_padded` | the same, compared as zero-padded text |
| `direct_mapid` | the code already IS the 5-digit ADRC id |
| `strip_prefix` | remove a configured prefix, the rest is the mapid |
| `crosswalk` | an explicit `eeg_code,mapid` CSV you supply |
| `auto` (default) | try them all, use the best, and **say which** every run |

`explore_linkage()` behind `adrc-pipeline link` runs every strategy against the real
filenames and reports match rate, distinct ids and **collisions** — because a strategy that
maps two recordings onto one participant is worse than one that matches nothing.
`crosswalk_maps()` verifies the crosswalk is 1:1 and reports it if not: a one-to-many
crosswalk means a sleep study could be attributed to the wrong person.

## `cohort.py` — attaching the ADRC table

Reads `ADRC_eeg.csv` from the adrceeg R package (that table stays in R), links each night
via `linkage.py`, then **date-matches** an imaging visit to it.

| Function | What and why |
|---|---|
| `load_adrc_table` | Reads the R output, handles the UTF-8 BOM the ADRC exports carry, and coerces the numeric columns |
| `_parse_dates` | ADRC dates arrive as ISO, US `M/D/YYYY` and 2-digit-year in the same corpus; a plain parse silently NaTs the ones it dislikes, which would drop those visits from every match |
| `match_visits` | Picks ONE imaging visit per night — nearest in time by default, using the recording date from the **EDF header** so no extra file is needed — and records `visit_gap_years` |
| `build_analysis_table` | Emits one row per (night × sleep stage) with every participant variable beside the exponent |

Nights whose nearest visit falls outside `cohort.match_window_years` are dropped and
counted, not silently kept with a five-year gap.

## `trajectory.py` — does the exponent track Alzheimer's pathology?

The scientific core. It is built around **Ranasinghe et al. 2025** (*Nature
Communications* 16:7957), which measured the aperiodic slope with MEG in 82
biomarker-positive early-stage AD patients and found a **monotone** pattern: more amyloid,
more tau, more hypometabolism and worse cognition each went with a **flatter** slope —
more neural excitability. There is no U-shape in that paper, and there could not be: every
patient was CDR 0.5–1, so only the first limb of any two-phase model was ever sampled.

### The sign convention, which is the easiest thing here to get wrong

| | this pipeline | the paper |
|---|---|---|
| quantity | FOOOF **exponent** χ | regression **slope** = −χ |
| range | always **non-negative** | always negative |
| higher value means | **steeper** → *less* excitable | flatter → *more* excitable |
| the paper's headline, in these units | more amyloid → **lower exponent** | more amyloid → higher slope |

Both are written to every output (`{stage}_exponent` and `{stage}_slope`), and every
marker carries an explicit `expect_exponent` in **our** units so a direction can never be
inferred from a p-value alone.

### Primary — the paper's directional tests

| Function | What and why |
|---|---|
| `one_row_per_participant` | Averages a person's nights and visits **first**, so a participant with four recordings is one data point, not four |
| `test_marker` | One sleep stage × one marker: Pearson, Spearman, and a covariate-adjusted linear model. Reports `observed_exponent_direction`, `direction_matches_prediction` and a plain-English `interpretation` — because "significant" and "significant *in the predicted direction*" are different claims and only the second replicates the paper |
| `group_comparison` | Impaired vs unimpaired (the paper's Fig 2I), Mann–Whitney, with the direction spelled out |
| `mmse_quartiles` | Exponent by cognition quartile (Fig 2J/K). Cuts on **rank**, because MMSE is ceiling-clustered and cutting on raw values collapses the split; flags the tied fraction so quartiles of a ceiling-bound score aren't over-read |
| `compute_trajectory` | Runs every combination, corrects across all of them, and reports `replicated_in` — significant **and** predicted |

### Exploratory — the biphasic question

The two-phase idea (flatter early, steeper late) goes beyond the paper. Two things are
done differently from the naive version of that test.

| Function | What and why |
|---|---|
| `stage_coverage` | **Runs first and gates the interpretation.** A biphasic trajectory needs people at both ends of the disease course. If the cohort is mostly CN and early MCI — as an ADRC sleep cohort usually is — the verdict is *"cannot address a two-phase model"*, and a null result says nothing about the hypothesis |
| `clinical_stage` | Orders participants CN amyloid− → preclinical → MCI → dementia. Amyloid positivity splits the cognitively normal group, because "early in the disease" means biomarker-positive but unimpaired |
| `biphasic_on_stage` | Runs the reversal test on the **ordered clinical stage**, not on amyloid. Amyloid rises early and then plateaus, so it does not order people along the disease course: a high-amyloid participant may be preclinical or demented, and a U in amyloid would not be evidence of a two-phase trajectory |
| `two_lines_test` | Fits a line either side of a break and requires both slopes individually significant *and* opposite in sign, with the break placed by Simonsohn's Robin Hood procedure. A significant quadratic term does **not** establish a U — see methods §1.11 |
| `bootstrap_turning_point` | Where the curve turns, with a bootstrap CI. A turning point whose CI spans most of the data range has not been located, whatever the p-values say |

Covariates (`visitage`, `SEX`, `EDUC`) enter every model. Age matters most: the exponent
flattens with normal aging *and* AD severity rises with age, so without that adjustment
part of any "flatter with pathology" result is simply an age effect.

## `reporting/` — cohort layer

| Module | Contents |
|---|---|
| `stats.py` | `long_stage_table` (the wide master → one row per night × stage, applying the `min_clean_minutes` inclusion rule), stage comparison, night drift, thirds, across-night ICC, dose reliability, settling sensitivity, **biomarker linkage**, band sensitivity |
| `figures.py` | Ten publication figures at 300 dpi, each guarding on data availability and returning `None` rather than crashing a small cohort |
| `report.py` | Assembles the statistics CSVs and `cohort_report.html` |
| `gallery.py` | `gallery.html` — one card per night, colour-flagged, with a filter for failed alignment |
| `export.py` | `figures.pdf`, single-file standalone HTML with images inlined, and a results `.zip` |

**Every group-level test aggregates to one value per participant first.** A participant may
contribute several nights and every night contributes five stages; treating those as
independent observations inflates significance. See methods §1.9.

---

## `cli.py` and `gui.py`

The CLI exposes `run`, `preflight`, `inspect`, `stages`, `gui`, `webgui`, `export` and
`config`, with `--set section.key=value` to override any setting for one run.

`preflight`, `inspect` and `stages` exist for a specific reason: on new data the things most
likely to be wrong are *which channel*, *which scoring file*, and *whether the two line up*
— and all three are cheap to check before committing hours to a full run. `preflight` does
all of it for a whole folder at once and is the command to run first on any new dataset.

The desktop GUI is Tkinter with drag-and-drop (optional `tkinterdnd2`; falls back to Browse
buttons). Every setting has hover help written in the same voice as this document. It runs
entirely locally — no server, no network calls.
