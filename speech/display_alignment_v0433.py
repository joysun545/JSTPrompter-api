"""V0433 inserts only a contextual fallback into the global matcher.

The accepted word layout, terminal-paint wrapper, reread observer and P2.6
bridge remain inherited. Diagnostics report real fallback commits only.
"""
from speech.alignment_v0433 import WebTextAlignmentV0433
from speech.display_alignment_v0432 import (
    DisplayLayout, DisplayMatcherView as _V0432MatcherView,
    DisplayFollowRecoveryBridge,
)


class DisplayMatcherView(_V0432MatcherView):
    def __init__(self, alignment_lines, display_lines, *, layout=None, inner=None):
        super().__init__(alignment_lines, display_lines,
                         layout=layout if layout is not None else DisplayLayout(alignment_lines, display_lines),
                         inner=inner if inner is not None else WebTextAlignmentV0433(alignment_lines))

    def get_layout_diagnostics(self):
        result = super().get_layout_diagnostics()
        if isinstance(self.inner, WebTextAlignmentV0433):
            result['short_transition'] = self.inner.short_transition_diagnostics()
        return result
