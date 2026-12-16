import unittest
from speech.mobile_bridge import AdjacentMatcher


class AdjacentTests(unittest.TestCase):
    def run_case(self, tokens, rows=('你说得快','它就跟得快','你放慢语速'), weak=-1, gap=-1):
        matcher = AdjacentMatcher(list(rows))
        for j, token in enumerate(tokens):
            key = (0, int(0 <= gap <= j), j*3+2, 'window')
            matcher.note_window(key, token, .002 if j == weak else .025, True)
            result = matcher.add_event(token, event_id=key)
        return matcher, bool((getattr(result,'recovery_candidate',None) or {}).get('adjacent_mobile'))

    def test_adjacent(self):
        for rows,tokens in [
                (['你说得快','它就跟得快'], ['你','说的','快','它就跟']),
                (['风吹得慢','树叶轻轻摇'], ['风','吹的','慢','树叶轻'])]:
            m, applied = self.run_case(tokens,rows)
            self.assertTrue(applied)
            self.assertEqual(m.cursor,7)
            m.seek(0)
            self.assertFalse(m.recent or m.pending_end)

    def test_guarded(self):
        tokens = ['你','说的','快','它就跟']
        for kw in ({'weak':2},{'gap':2},{'rows':['你说得快','它就跟得快']*2}):
            self.assertFalse(self.run_case(tokens, **kw)[1])
        for bad in ('不','三','3','没','地不'):
            self.assertFalse(self.run_case(['你','说'+bad,'快','它就跟'])[1])
            for tail in ([bad+'快'],[bad,'快']):
                self.assertEqual(self.run_case(tokens+tail)[0].cursor,7,tail)
        for tail in [['不快你放慢语速'],['不快','你','放慢','语速']]:
            self.assertEqual(self.run_case(tokens+tail)[0].skipped_tail,(7,9))
        self.assertIsNone(self.run_case(tokens+['的快'])[0].skipped_tail)
        self.assertEqual(self.run_case(tokens+['的快'])[0].cursor,9)
        self.assertEqual(self.run_case(tokens+['的','快'])[0].cursor,9)
