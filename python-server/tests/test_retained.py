"""Tools a bot finds by search stay with it across rounds and replies."""
import asyncio
import builtins
import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# The dynamic loader normally supplies these decorators.
with patch.object(builtins, 'public', lambda f: f, create=True), \
     patch.object(builtins, 'visible', lambda f: f, create=True):
    turn = importlib.import_module('dynamic_functions.Chat.turn')
    retained_module = importlib.import_module('dynamic_functions.Chat.retained')

from mcp.shared.exceptions import McpError
from mcp.types import ErrorData

SUBJOB = {'robot': '$Media/Robot', 'startedAt': '2026-12-29T15:00:00+00:00'}


def row(name, app='Media', params='number:integer', connected=True):
    return {
        'type': 'tool', 'category': 'function', 'tool': f'{name} ({params}): string',
        'description': f'About {name}', 'owner': 'owner', 'remote': 'home', 'app': app,
        'filename': f'{app}/x.py', 'is_connected': connected,
    }


def term(name, app='Media'):
    return f'%owner/home/{app}/{name}'


def entry(name):
    return {'searchTerm': term(name), 'row': row(name)}


def names(tools):
    return [tool['function']['name'] for tool in tools]


class RetainedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.stack = []
        for patcher in (
            patch.object(retained_module, 'require_membership', lambda *_: tmp.name),
            patch.object(retained_module, 'load_subjob_state', lambda *_: {'stack': self.stack}),
            patch.object(turn, '_cursor_values', AsyncMock(return_value={})),
            patch.object(turn, '_robot_tools', AsyncMock(return_value=([], {}, None, None))),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def load(self, frame=None):
        return retained_module.RetainedTools('Setup', 'game', 'astrid', frame)

    def held(self, frame=None):
        return [r['tool'].split(' ')[0] for r in self.load(frame).rows()]

    def round(self, said, results):
        """One round's (tool names, note) when the search of `said` returns `results`."""
        with patch.object(turn, '_search_rows', AsyncMock(return_value=results)):
            tools, _, _, _, note, _ = asyncio.run(turn._build_round_tools(
                robot=None, tools=[], tool_argument_overrides={},
                transcript=[{'role': 'user', 'content': said}],
                retained=self.load(), discovery_open=True))
        return names(tools), note['content']

    def test_tool_survives_a_round_whose_search_misses_it(self):
        self.round('did you call it', [row('gallery_search'), row('image_description')])
        offered, note = self.round('let me do that', [row('gallery_search')])
        self.assertIn('Media__image_description', offered)
        self.assertEqual(len(offered), len(set(offered)))
        self.assertIn('fit what was just said, in your tools this round: Media__gallery_search.', note)
        self.assertIn('found earlier and can still call: Media__image_description.', note)

    def test_empty_search_still_offers_earlier_tools(self):
        self.round('image', [row('image_description')])
        offered, note = self.round('thanks', [])
        self.assertIn('Media__image_description', offered)
        self.assertIn('No new tool', note)
        self.assertIn('Media__image_description', note)

    def test_tool_the_bot_searches_for_is_retained(self):
        with patch.object(turn, '_search_rows', AsyncMock(return_value=[row('image_show')])):
            asyncio.run(turn._execute_discovery_tool(
                'search', {'query': 'image'}, [], {}, lambda *_: None, self.load()))
        self.assertEqual(self.held(), ['image_show'])
        self.assertIn('Media__image_show', self.round('ok', [])[0])

    def test_uncallable_rows_are_not_retained(self):
        self.round('x', [row('down', connected=False), row('get_status', app='Media.Robot')])
        self.assertEqual(self.held(), [])

    def test_disallowed_tool_is_held_back_but_kept(self):
        self.round('x', [row('brew')])
        blocked = ([], {}, set(), '$Media')
        with patch.object(turn, '_robot_tools', AsyncMock(return_value=blocked)):
            self.assertNotIn('Media__brew', self.round('y', [])[0])
        self.assertIn('Media__brew', self.round('y', [])[0])

    def test_cap_drops_the_least_recently_used(self):
        cap = retained_module.MAX_RETAINED_TOOLS
        for i in range(cap):
            self.load().remember([entry(f't{i}')])
        self.load().touch(term('t0'))
        self.load().remember([entry('new')])
        held = self.held()
        self.assertEqual(len(held), cap)
        self.assertEqual(held[:2], ['new', 't0'])
        self.assertNotIn('t1', held)

    def test_subjob_has_its_own_list_dropped_when_it_ends(self):
        self.load().remember([entry('parent')])
        self.stack = [SUBJOB]
        self.load(SUBJOB).remember([entry('child')])
        self.assertEqual(self.held(SUBJOB), ['child'])
        self.assertEqual(self.held(), ['parent'])
        self.stack = []
        self.load().remember([entry('later')])
        self.assertEqual(self.held(SUBJOB), [])
        self.assertEqual(self.held(), ['later', 'parent'])

    def test_gone_only_when_missing_or_disconnected(self):
        def gone(**ls):
            with patch.object(turn, '_ls', AsyncMock(**ls)):
                return asyncio.run(turn._tool_is_gone(term('image_show')))
        listed = {'name': 'image_show (number:integer): object', 'is_connected': True}
        self.assertFalse(gone(return_value=[listed]))
        self.assertTrue(gone(return_value=[dict(listed, is_connected=False)]))
        self.assertTrue(gone(return_value=[]))
        self.assertTrue(gone(side_effect=McpError(ErrorData(code=-32603, message='no folder'))))


if __name__ == '__main__':
    unittest.main()
