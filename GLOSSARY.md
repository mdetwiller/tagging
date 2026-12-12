# Tagging

The Tagging prototype applies a researcher's codebook to Cortico highlights with an AI tagger
(Jev) and keeps the codebook in line with the researcher's own judgments.

## Language

### Judgments

**Verdict**:
The researcher's latest judgment of whether a code applies to a highlight. It is the baseline
for right and wrong.
_Avoid_: label, ground truth

**Disagreement**:
A highlight whose verdict for a code differs from the tagger's latest call at that code's
threshold.
_Avoid_: error, mismatch

**Edge case**:
A yes verdict the researcher flags as borderline for one code. It is stored as an applied verdict
plus a per-code `edge_case` highlight mark, and counts as yes everywhere. Jev is sent it as a
borderline example, and drift prompts flag it when it is a disagreement.
_Avoid_: maybe, weak yes, partial

**Outlier**:
A highlight that still disagrees with its verdict when a proposal is tested with Jev.
_Avoid_: residual, failure

### Drift proposals

**Drift proposal**:
One AI-suggested change to a code's boundary, of a single change type, drafted from the code's
disagreements and filed only by the researcher.
_Avoid_: revision, suggestion, patch

**Change type**:
The kind of boundary move a drift proposal makes: narrow, widen, reframe, threshold only, no
change, or rewrite.

**Narrow**:
A change type under which fewer highlights count for the code.

**Widen**:
A change type under which more highlights count for the code.

**Reframe**:
A change type that redraws the code on a different distinction instead of making it larger or
smaller.

**Rewrite**:
A change type drafted only by "Rewrite from examples": a new name, definition and rules written
from the researcher's verdicts without looking at the current ones.

**Threshold only**:
A change type that moves only the probability at or above which the tagger's call counts as yes.

**No change**:
A change type saying the code should stay as it is because the disagreements are not the code's
fault, with a one-line reason.
_Avoid_: rejection, empty proposal

### Bulk tagging

**Refinement**:
A decision the researcher makes about a code's boundary: accepting, dismissing or rolling back a
drift proposal, or editing the code's name, definition or rules. A no-change answer from drift
is not one.
_Avoid_: revision, update

**Clean streak**:
The researcher's most recent verdicts on a code, since its last name, definition or rules
change, all matching the tagger's calls. Five unlock bulk tagging without a refinement.
_Avoid_: perfect score, approval run

**Bulk run**:
A run that asks the tagger about one code for every highlight in the corpus that has no verdict
for it and is not a facilitator turn.
_Avoid_: full run, batch job, auto-tagging

**Correction**:
A verdict that overturns the tagger's latest call for a code that has bulk results, in either
direction and from any code's view.
_Avoid_: disagreement (which needs no bulk run), override

**Complete**:
A code the researcher has signed off after a finished, current bulk run. It is left out of
all-codes runs and reopens when its name, definition or rules change.
_Avoid_: done, approved, retired
