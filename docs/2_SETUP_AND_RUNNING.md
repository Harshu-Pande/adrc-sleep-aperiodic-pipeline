# 2 — Setup, running & troubleshooting

*Two tracks. **Track A** needs no coding at all. **Track B** is for whoever maintains the
code. Start with A.*

---

# TRACK A — No coding required

## A1. One-time setup

You need **Python 3.9 or newer**. Check by opening Terminal (Mac) or Command Prompt
(Windows) and typing `python3 --version` (Mac) / `python --version` (Windows). If it errors,
install from <https://www.python.org/downloads/> — tick **"Add Python to PATH"** on Windows.

Everything else installs itself on first run.

## A2. Running it

### The no-admin-password route (recommended on a locked-down Mac)

Double-clicking a downloaded `.command` file can trigger macOS's "unidentified developer"
prompt, which asks for an admin password you may not have. Pasting one line into Terminal
avoids that entirely — nothing is installed system-wide, so no password is needed.

Open **Terminal** (⌘-Space → type `Terminal`), paste this one line, press Return:

```bash
cd ~/Desktop && curl -L https://github.com/Harshu-Pande/adrc-sleep-aperiodic-pipeline/archive/refs/heads/main.zip -o adrc.zip && unzip -oq adrc.zip && cd adrc-sleep-aperiodic-pipeline-main && chmod +x scripts/run.sh && ./scripts/run.sh gui
```

It downloads the program to your Desktop, sets itself up, and opens a small app window.
Afterwards, just double-click **`Start Here (Mac).command`** in that folder — `run.sh`
clears the quarantine flag on its first run, so the security prompt does not come back.

### Or double-click

| Your computer | Do this |
|---|---|
| **Mac** | Double-click **`Start Here (Mac).command`** |
| **Windows** | Double-click **`Start Here (Windows).bat`** |

A window opens. The **first run takes a few minutes** (it builds a private Python
environment inside the project folder). Later runs start in seconds.

> **macOS security prompt.** If macOS says the file "cannot be opened because it is from an
> unidentified developer", either use the Terminal one-liner above, or right-click the file
> → **Open** → **Open**. That is a per-file confirmation, not an admin password.

Then, in the app:

1. **Choose** the folder holding your overnight `.edf` recordings.
2. **Choose** where results should go.
3. *(Optional but this is the point of the study)* choose your **participant CSV** of
   biomarker / cognition variables.
4. Adjust settings if needed — all optional, every one has hover help.
5. Click **Run**.

When it finishes, open **`cohort_report.html`** in the output folder. That is the summary
document. `gallery.html` shows every night on one page.

> **An 8-hour recording is not a 30-second one.** Expect a few minutes per night. The
> default of 3 parallel workers is deliberately conservative — a preloaded overnight EDF
> can occupy over a gigabyte of memory.

## A3. Getting your files ready

The pipeline needs two things per night: the **recording** and its **sleep scoring**.

**Recordings.** Name them so the participant id and night are readable:

```
SP001_N1.edf   ->  participant SP001, night 1
SP001_N2.edf   ->  participant SP001, night 2
ADRC0142_N1.edf ->  participant ADRC0142, night 1
```

The participant id is not cosmetic — **it is the join key to your biomarker table**. The
batch log prints every id it derived; check that list once at the start of a run.

**Scoring files.** The expected shape is the ADRC **Epoch Report** export: three columns,
no header needed —

| | | |
|---|---|---|
| 1 | L | 19:37:21 |
| 2 | L | 19:37:51 |
| … | | |
| 19 | N1 | 19:46:21 |
| 20 | N2 | 19:46:51 |

epoch number (ignored) · stage label · **clock time of that epoch's start**.

Three details of that file are handled for you, because all three are easy to get wrong:

- **`L` is not a sleep stage.** It marks epochs **outside the lights-off to lights-on
  window** — before the participant went to bed and after they got up — which the
  technician deliberately does not score. They bracket the recording at **both ends**, so
  they are **counted and reported** (`scored_minutes_LIGHTS`) but **never fitted**.
  `M` (movement / artifact) is treated the same way. If `L` means something else in your
  lab, remap it in `hypnogram.stage_aliases`.

  The full label set: `W` wake · `N1` stage 1 · `N2` stage 2 · `N3` stage 3 ·
  `R` REM · `M` movement/artifact · `L` outside lights-off/lights-on (unscored).
- **The clock column has two different data types.** Excel stores a bare time before
  midnight as a *time* and one after midnight as a *datetime* pinned to 1900-01-01, so a
  single column comes back mixed. Both are parsed, and the midnight crossing is unwrapped.
- **Naming.** `SP001_N1.edf` pairs with `SP001_N1_EpochReport.xlsx` out of the box.

**Where the pipeline looks**, in order: next to the recording, then any folder in
`hypnogram.search_dirs`, then the whole `io.input_dir` tree — all searched recursively. So
the common layout of "all the EDFs in one folder, all the spreadsheets in another" works
with no configuration at all; just point `--input-dir` at the folder containing both.

**How it avoids pairing the wrong night.** A scoring file whose name begins with a
*different* recording's stem is rejected outright, so `SP001_N2_EpochReport.xlsx` can never
be handed to `SP001_N1.edf`. That mistake would produce a completely plausible and
completely wrong result, which is why it is blocked structurally rather than by sort order.
If two files genuinely both fit one recording, that ambiguity is reported instead of
resolved silently.

If names don't line up at all, use a manifest CSV with a `hypnogram` column — see
`config/manifest_example.csv`.

## A3b. Check the whole folder before you run it — do this every time

```bash
./scripts/run.sh preflight --input-dir /path/to/nights
```

This is the single most useful command in the repo when you have hundreds of files. In
seconds, without loading any signal data, it tells you for **every** recording:

- the participant and night it parsed (your biomarker join key);
- which channel it would analyse, how long the recording is, and its start clock;
- **which scoring file it paired with, and why**;
- whether the scoring and the recording actually **overlap in time**;
- what stage labels the scoring contains, and whether any are unrecognised.

It prints a table, writes a per-recording CSV, and exits non-zero if anything would fail.
Processing hundreds of overnight studies takes hours — finding out at the end that a dozen
of them never found their scoring is the expensive mistake this prevents.

The batch runs the *pairing* half of this automatically and, with
`hypnogram.strict_pairing` (on by default), **refuses to start** if any recording is
unpaired rather than quietly analysing it unstaged.

**To look at one scoring file in detail:**

```bash
./scripts/run.sh stages /path/to/SP001_N1_EpochReport.xlsx
```

That prints the stage counts, the minutes per stage, and any label it did not recognise.

## A4. The participant / biomarker table

One row per participant, one column per variable, and a `participant` column whose ids
match the ones parsed from your filenames:

```csv
participant,age,sex,diagnosis,cdr,mmse,amyloid_status,centiloid,ptau181,apoe4
SP001,72,F,CN,0,29,negative,8.1,1.42,0
SP002,78,M,MCI,0.5,25,positive,74.6,3.11,1
```

Numeric columns become correlations with the exponent; text columns with a handful of
values become group comparisons. See `config/participants_example.csv`.

> **Name your variables in advance.** Set `stats.biomarker_columns` and
> `stats.group_columns` to the ones you care about *before* you look at the results. The
> auto-detection is for exploration; a pre-specified list is what makes the p-values mean
> something.

## A4b. Connecting the ADRC participant data

There are **two ways** to hand over the clinical / imaging / cognition data, and the
pipeline works out which one it got. Use whichever suits you.

### Option 1 (simplest): give it the folder of raw ADRC exports

Point `cohort.adrc_table_csv` at the **folder** holding the exports — the same folder the
R package would read:

```yaml
cohort:
  adrc_table_csv: "/path/to/ADRC participant characteristics data"
# sleep_IDs.csv normally lives in that same folder, so this can be left blank:
linkage:
  sleep_ids_csv: null
```

In the GUI, this is box 4 — drag the folder onto it, or press **Choose folder or
CSV…**. The pipeline
merges the exports in Python (a faithful port of the R package's table-building stage)
and prints exactly what it found before doing anything else.

The files it looks for:

| File | Gives you |
|---|---|
| `sleep_IDs.csv` | ★ who had a sleep EEG, and the `dem_sid → mapid` crosswalk everything links through |
| `b4_cdr.csv` | CDR global, the impaired/unimpaired split, MMSE — also defines the control group the biomarkers are z-scored against |
| `mri_3t.csv` | cortical thickness, hippocampal volume, and the imaging-visit dates the table is built on |
| `pib.csv` | amyloid — the primary marker |
| `tau.csv` | tau |
| `fdg.csv` | FDG metabolism |
| `demographics.csv` | education, sex, birth date → age, and the covariates in every adjusted model |
| `apoe.csv` | APOE genotype, e4 carrier and dosage |
| `psychometrics.csv` | PACC cognition |
| `ADRC_BAG.csv` | brain-age gap |

> **You do not need all of them.** Every file is optional. Whatever is missing is named
> in the log along with the analysis it costs you, and the run continues. Only
> `sleep_IDs.csv` really matters — without it nothing can be linked to a recording. If
> `mri_3t.csv` is absent the pipeline falls back to PET sessions, then to clinical
> visits, for the visit dates, and says which it used.

### Option 2: give it the R package's combined table

If your mentor's workflow is R and you would rather that stay the source of truth, run
the **adrceeg** package first:

1. open `adrceeg.Rproj` in RStudio,
2. put the ADRC CSV exports in its `data/` folder,
3. open `run_analysis.R` and click **Source**.

It writes `outputs/ADRC_eeg.csv` — one row per imaging visit, for the sleep-EEG
participants only. Point this pipeline at that **file** instead of a folder:

```yaml
cohort:
  adrc_table_csv: "/path/to/adrceeg/outputs/ADRC_eeg.csv"
linkage:
  sleep_ids_csv: "/path/to/sleep_IDs.csv"
```

Both routes produce the same column names, so nothing downstream changes. Option 2 keeps
one implementation of the science; option 1 means the GUI works on a machine with no R.

### Finding out how the ids link — do this before anything else

The EEG filenames and the ADRC ids are two different numbering schemes, bridged by
`sleep_IDs.csv`. **Which scheme the filenames use has not been confirmed**, so rather than
guessing, measure it:

```bash
./scripts/run.sh link --input-dir /path/to/nights --sleep-ids /path/to/sleep_IDs.csv
```

That prints a table like:

```
       strategy  matched  total  match_pct  collisions
       sleep_id       34     34      100.0           0
   direct_mapid        0     34        0.0           0
```

and tells you which line to put in `config.yaml`. Watch two columns: `match_pct` (how many
recordings linked) and `collisions` (how many codes landed on the *same* ADRC id — any
number above zero means that strategy is losing information and must not be used).

### When someone hands you the mapping

Two very different things can arrive, and they need different amounts of work.

**If the answer is a RULE** — "SP064 is sleep study 64", or "the number in the filename
*is* the ADRC id" — **there is nothing to do.** That is what `auto` already tries every
run. Run the `link` command above (or press **Check my files** in the GUI) and read the
match rate. If it says 100%, the rule was already being applied and the answer just
confirmed it. Only if you want to pin it down explicitly:

```yaml
linkage:
  strategy: "sleep_id"        # instead of "auto" - stops it re-guessing each run
```

**If the answer is a LIST** — a spreadsheet saying which participant each recording
belongs to — that is a *crosswalk*, and it goes in **box 5 of the GUI** (drag it on, or
press *Choose file…*). No config editing, no format conversion.

The file can be `.xlsx` or `.csv`. It needs **two columns**, in any order, any
capitalisation, and any number of extra columns alongside them:

| Column naming the EEG | Column naming the person |
|---|---|
| `eeg_code`, `participant`, `code`, `subject`, `filename`, `file`, `edf` | `sleep_id` or `dem_sid` **or** `mapid` |

Both of these work:

```
participant,sleep_id            filename,mapid
SP064,64                        SP064_V1_N1.edf,95136
SP180,180                       SP180_V2_N1.edf,95201
```

Three things that make it forgiving, because the person producing it is working in a
spreadsheet and shouldn't have to reformat anything:

* **`.xlsx` is fine** — no CSV export step.
* **Full filenames are fine** — `SP064_V1_N1.edf`, or even a full path. The participant
  part is extracted for you, so a file listing pulled straight from the folder works.
* **Sleep ids are fine** — give `sleep_id`/`dem_sid` and it is chained through
  `sleep_IDs.csv` to reach the `mapid` the biomarker tables are keyed on. You don't have
  to do that lookup by hand.

Choosing the file in the GUI reads it immediately and says which columns it will use, so
a wrong header is caught while the file is still in front of you rather than surfacing as
a mysterious 0% match at the end of a run. Anything that doesn't match is listed by name
in the report, never silently dropped.

Setting box 5 automatically switches `linkage.strategy` to `crosswalk` — handing over a
mapping means the automatic guess was wrong or unverified, so the file wins.

> **HIPAA.** `sleep_IDs.csv`, `ADRC_eeg.csv`, any crosswalk and the analysis table all
> contain participant identifiers. Keep them outside the repo — `.gitignore` blocks
> **every** `.csv` except the two committed examples.

## A5. Changing a setting without touching code

Change it in the app, or open **`config/config.yaml`** in any text editor — every option is
grouped and commented. Save, re-run.

> The app and command-line overrides apply to **that run only**. `config/config.yaml` is
> the permanent source of defaults.

## A6. Keeping your own changes when the code updates

The launchers auto-update from GitHub. `scripts/update.py` does a hash-based smart merge:
any file you edited locally is **kept**, and the incoming version is saved next to it as
`*.update` so you can compare. You will not silently lose edits to `config.yaml`.

To skip updating entirely, set the environment variable `ADRC_NO_UPDATE=1`.

---

# TRACK B — For whoever maintains the code

## B1. Install

```bash
git clone https://github.com/Harshu-Pande/adrc-sleep-aperiodic-pipeline.git
cd adrc-sleep-aperiodic-pipeline
python3 -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Dependencies: `mne`, `fooof`, `numpy`, `pandas`, `scipy`, `matplotlib`, `pyyaml`,
`openpyxl`. Optional extras: `tkinterdnd2` (drag-and-drop in the GUI), `streamlit` (the
alternative web GUI).

## B2. Commands

```bash
# ALWAYS start here on a new folder: pairing, channels, durations, time alignment
PYTHONPATH=src python -m adrc_aperiodic.cli preflight --input-dir /path/to/EDFs

# run the whole folder from config
PYTHONPATH=src python -m adrc_aperiodic.cli run

# point at specific folders
… run --input-dir /path/to/EDFs --output /path/to/results

# a single night
… run --input /path/to/SP001_N1.edf

# attach the biomarker table
… run --participants /path/to/participants.csv

# override any setting for one run (repeatable)
… run --set fooof.freq_range=[1,45] --set analysis.dose_stage=N3

# look inside a recording before running anything
… inspect /path/to/SP001_N1.edf

# check what the pipeline makes of a scoring file
… stages /path/to/SP001_N1_EpochReport.xlsx

# print the fully-resolved config and exit
… config

# GUIs
… gui        # native desktop (fast, recommended)
… webgui     # Streamlit alternative

# work out how the EEG filenames map onto the ADRC ids
… link --input-dir /path/to/nights --sleep-ids /path/to/sleep_IDs.csv

# regenerate share formats (PDF / standalone HTML / zip) for a finished run
… export --output /path/to/results
```

Useful `run` flags: `--pattern '*'`, `--recursive` / `--no-recursive`, `--no-stats`, and
`--if-exists overwrite|copy|ask`.

## B3. Try it without patient data

```bash
python examples/generate_synthetic_data.py --out data --participants 3 --nights 2
PYTHONPATH=src python -m adrc_aperiodic.cli run \
    --input-dir data --output outputs --participants data/participants.csv
```

That writes synthetic overnight `.edf` files with a **known aperiodic exponent per sleep
stage**, matching `.xlsx` scoring files in the real ADRC shape (unlabelled columns, clock
times, crossing midnight), and a participant biomarker table — then runs the whole thing.

## B4. Tests

```bash
PYTHONPATH="src:examples" python -m pytest tests/ -q
```

21 tests, **all on synthetic data — no patient data required or touched**. The important
one is `test_exponent_recovery_by_stage`, which generates a night whose per-stage exponents
are known and asserts the pipeline recovers them and preserves the ordering N3 > N2 > W. If
you change anything in `spectral.py` or the artifact layers, that test is your safety net.
`test_within_stage_zscores_protect_slow_wave_sleep` guards the sleep-specific z-score
behaviour, and `test_hypnogram_mismatched_file_raises` guards against silent misalignment.

## B5. Where things live

```
config/config.yaml          ← every setting (the one file to edit)
src/adrc_aperiodic/
  cli.py            command line
  config.py         loads + validates settings
  io_edf.py         read .edf, pick the analysis channel, re-type PSG signals
  hypnogram.py      find / read / align sleep scoring   ← the sleep-specific core
  metadata.py       filename or manifest → participant, night, scoring file
  preprocess.py     crop, filter, resample, pick channel
  artifacts.py      raw-level bad spans + epoch rejection (z-scores within stage)
  epoching.py       one epoch per scored sleep epoch
  spectral.py       Welch PSD → FOOOF → exponent; dose curves
  pipeline.py       orchestrates ONE night
  batch.py          many nights → master CSV
  diagnostics.py    per-night figures + QC page
  reporting/        cohort stats, figures, HTML report, gallery, exports
  gui.py            native desktop GUI
tests/              synthetic test suite
examples/           synthetic sleep-data generator
docs/               documentation (start at docs/README.md)
scripts/            launchers (run.sh, run.bat) + the smart updater (update.py)
```

---

# TROUBLESHOOTING

### The batch refused to start: "N recording(s) have no sleep-scoring file"
Deliberate. `hypnogram.strict_pairing` stops a run that would silently analyse those
nights unstaged, before hours of processing rather than after. Run
`adrc-pipeline preflight --input-dir ...` to see exactly which files and why, fix the
pairing, or set `hypnogram.strict_pairing: false` to process the paired ones and skip the
rest.

### My scoring files are in a different folder from my recordings
That works with no configuration: point `--input-dir` at the folder that contains **both**
trees. The pipeline searches the recording's own folder, `hypnogram.search_dirs`, and the
whole input tree, recursively. Confirm with `preflight` before running.

### Could it pair the wrong night's scoring to a recording?
No. A candidate whose filename begins with a different recording's stem is rejected, so
`SP001_N2_EpochReport.xlsx` is never offered to `SP001_N1.edf`. If two files genuinely both
fit one recording, `preflight` marks it ambiguous and names them rather than picking one
quietly.

### What is stage "L" in my scoring file?
The lights-on setup period before lights-out. It is counted (`scored_minutes_LIGHTS`) but
never fitted — it is not scored sleep or scored wake, and it is the noisiest part of the
night. `M` (movement time) is handled the same way. Remap either in
`hypnogram.stage_aliases` if your lab means something different by them.

### "No sleep-scoring file found"
Run `adrc-pipeline stages <your file>` to confirm the file is readable, then either put it
beside the recording, add its folder to `hypnogram.search_dirs`, add a `hypnogram` column
to a manifest, or add a new pattern to `hypnogram.file_patterns`.

### "None of the N scored epochs line up with this recording"
The scoring and the recording disagree about *when*. In order of likelihood:
1. the scoring file belongs to a different night;
2. the clock time is not in the column `hypnogram.columns.time` expects (default index 2);
3. `hypnogram.epoch_sec` is wrong.

`adrc-pipeline inspect <file>.edf` prints the recording's start clock, and
`adrc-pipeline stages <file>.xlsx` prints the first few scored times. Compare them.

### The run finishes but `hypnogram_alignment_ok` is False
The scoring attached, but a sanity check failed — usually the median spacing between scored
epochs is not 30 s, or the scoring covers less than half the recording. **Do not use those
nights** until you know why. The gallery has a filter button for exactly this.

### "Every epoch was rejected"
Almost always units or the wrong channel. In order:
1. check the amplitude the loader printed (`Typical peak-to-peak on …`); a plausible sleep
   EEG is roughly 20–300 µV. If it is off by 1000×, set `edf.unit_rescale`;
2. confirm the right channel was analysed — `adrc-pipeline inspect` lists them all, then set
   `edf.channel`;
3. raise `artifacts.amplitude_threshold_uv` (try 300);
4. set `artifacts.variance_zscore_threshold` and `muscle_zscore_threshold` to `null` to
   isolate which test is responsible.

### A whole night was marked bad by the raw scan
It wasn't — the scan refuses to apply itself when it would mark more than
`raw_annotation.max_bad_fraction` of a night, and reports the reason in
`auto_annotation_disabled_reason`. That message means the thresholds are mis-calibrated for
this recording, not that the recording is bad.

### One stage has a much lower yield than the others
Expected for **W** and **N1** — they are the noisy, movement-rich stages. Worrying for
**N3**: that usually means `artifacts.amplitude_threshold_uv` is too tight for slow waves.
Check `fig_stage_yield.png` and the per-stage table in any QC report.

### A stage is missing from the results
It had fewer than `hypnogram.min_clean_epochs` clean epochs, so it was not fitted — the
estimate would have been too noisy to interpret. The skipped stages and their counts are in
`stages_skipped_too_few_epochs`.

### The biphasic section says "no ADRC cohort table configured"
Set `cohort.adrc_table_csv` to the `ADRC_eeg.csv` written by the adrceeg R package, and
`linkage.sleep_ids_csv` to your crosswalk. Both live outside the repo.

### The linkage matched 0% (or a suspiciously low %)
The EEG codes and the ADRC ids relate in a way the configured strategy doesn't capture.
Run `adrc-pipeline link` — it tries every strategy and shows the match rate for each. If
none exceed `linkage.auto_min_match_pct` (60%), the pipeline warns every run rather than
quietly analysing a fraction of the cohort.

### Nights are being dropped with "no imaging visit within N years"
The sleep study and the imaging are too far apart. Either raise
`cohort.match_window_years`, or set `cohort.require_within_window: false` to keep them with
the gap recorded in `visit_gap_years` and filter later. Check the median gap the run
reports before deciding.

### The biomarker section says "0 participants matched"
The ids parsed from your filenames don't match the ids in your CSV. The batch log prints
every parsed id, and the report lists the unmatched ones on both sides. Fix
`metadata.patterns.participant`, or add a manifest.

### The run is slow, or runs out of memory
Overnight files are large. Lower `performance.max_workers` (default 3), keep
`performance.resample_hz` at 128, and set `performance.n_jobs: 1` to debug an error with a
clean traceback.

### The wrong channel is being analysed
`edf.channel: null` auto-picks. With one channel that is unambiguous; with a full PSG
montage it uses `edf.channel_preference`. Run `adrc-pipeline inspect` to see the names, then
set `edf.channel` explicitly.

### It crashed on one night and I lost the batch
It didn't — failures are caught per night. That recording gets `status = "error"` and an
`error_message` in the master CSV; everything else still completes.

### Results changed after an update
Compare the settings columns in `master_everything.csv` between the two runs — every row
records the parameters that produced it, so a settings difference is visible directly in the
data. Also check for `*.update` files from the updater.

---

## HIPAA / data-safety notes

- Recordings, scoring files and biomarker tables **never leave the machine**. The pipeline
  makes **zero network calls**, including both GUIs.
- `.gitignore` excludes `.edf`, `.xlsx`, `.csv` scoring files, `participants.csv`, data
  folders and outputs, so patient data can't be committed by accident.
- The updater only *downloads* public code; it never uploads anything.
- Outputs are keyed by coded ids (`SP001_N1`) — keep the code↔identity key elsewhere, per
  your IRB.
