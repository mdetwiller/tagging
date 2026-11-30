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

**Outlier**:
A highlight that still disagrees with its verdict when a proposal is tested with Jev.
_Avoid_: residual, failure

### Drift proposals

**Drift proposal**:
One AI-suggested change to a code's boundary, of a single change type, drafted from the code's
disagreements and filed only by the researcher.
_Avoid_: revision, suggestion, patch

**Change type**:
The kind of boundary move a drift proposal makes: narrow, widen, reframe, threshold only, or no
change.

**Narrow**:
A change type under which fewer highlights count for the code.

**Widen**:
A change type under which more highlights count for the code.

**Reframe**:
A change type that redraws the code on a different distinction instead of making it larger or
smaller.

**Threshold only**:
A change type that moves only the probability at or above which the tagger's call counts as yes.

**No change**:
A change type saying the code should stay as it is because the disagreements are not the code's
fault, with a one-line reason.
_Avoid_: rejection, empty proposal
