"""P9 options must reach running sessions, survive seek, and respect P8 gates."""
import os
from unittest import TestCase
from unittest.mock import Mock, patch

from server import make_service


class RefinementOptions(TestCase):
    switches = {
        'JOYSUN_PARTIAL_TAIL': 'partialTailEnabled',
        'JOYSUN_TERM_CUE': 'termCueEnabled',
        'JOYSUN_WHOLE_RESUME': 'wholeResumeEnabled',
        'JOYSUN_CONTINUATION': 'continuationEnabled',
    }

    def check_options(self, disabled, expected, modern=True):
        with patch.dict(os.environ, {k: '0' for k in disabled}, clear=True):
            service = make_service()
            try:
                status = service.status()
                self.assertEqual([status[k] for k in self.switches.values()], expected)
                service.model_factory = lambda **kw: Mock()
                rows = ['库存每天需要核对。', '货物每天都要登记。']
                sid = service.start(rows, 0, {'numericPaintVersion': int(modern)}, rows)['id']
                for at in (0, 1):
                    if at:
                        service.seek(sid, at)
                    s = service.sessions[sid]
                    self.assertEqual([
                        s.tail_paint.enabled and s.tail_paint.partial,
                        getattr(s.controller, 'term_cue_active', False),
                        getattr(s.controller, 'whole_resume_active', False),
                        s.continuation_paint.enabled,
                    ], expected if modern else [False]*4)
            finally:
                service.close()

    def test_defaults_and_one_switch_at_a_time(self):
        self.check_options([], [True]*4)
        self.check_options([], [True]*4, modern=False)
        for key in self.switches:
            with self.subTest(disabled=key):
                self.check_options([key], [name != key for name in self.switches])
        self.check_options(self.switches, [False]*4)

    def test_existing_dependencies(self):
        self.check_options(['JOYSUN_PRESENTATION'], [False]*4)
        self.check_options(['JOYSUN_TAIL_PAINT'], [False, True, True, True])
        for key in ('JOYSUN_CUE_RHYTHM', 'JOYSUN_PAIRED_RESUME'):
            self.check_options([key], [True, False, False, True])
