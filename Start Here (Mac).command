#!/bin/bash
# =============================================================================
#  DOUBLE-CLICK THIS FILE to start the ADRC sleep pipeline. No terminal knowledge
#  needed.
#
#  What happens: the first time, it quietly sets itself up (a couple of minutes),
#  then a small app window opens. In that window you choose the folder with your
#  overnight .edf recordings and press one button. That's it.
#
#  (Others in the lab: you can change the two default folders just below.)
# =============================================================================
cd "$(dirname "$0")"

# Default folders shown in the app (you can change these in the app too).
export ADRC_DEFAULT_INPUT="$HOME/Downloads/ADRC EEG"
export ADRC_DEFAULT_OUTPUT="$HOME/Desktop/ADRC sleep results"

echo "----------------------------------------------------------------"
echo "  Starting the ADRC sleep aperiodic pipeline."
echo "  The FIRST time, setup can take about a minute. Please wait..."
echo "  An app window will open when it's ready."
echo "  (Keep this black window open while you use the app.)"
echo "----------------------------------------------------------------"
echo ""

bash scripts/run.sh gui
