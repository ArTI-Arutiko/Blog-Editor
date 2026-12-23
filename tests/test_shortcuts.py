import sys
import unittest
from types import SimpleNamespace

import shortcuts


class ShortcutTests(unittest.TestCase):
    def test_mod_editor_upgrade_respects_prior_bindings(self):
        action = shortcuts.OPEN_MOD_EDITOR
        keys = shortcuts.load_keys({}, ())
        self.assertEqual(shortcuts.opener_label(keys, action), '(Ctrl + M)')
        self.assertEqual(shortcuts.opener_label(keys), '(Ctrl + E)')
        old = {'shortcuts': {'另存为': 'ctrl+m'}}
        keys = shortcuts.load_keys(old, ())
        self.assertEqual(keys['另存为'], 'Ctrl+M')
        self.assertEqual(shortcuts.opener_label(keys, action), '(未设置)')
        self.assertEqual(shortcuts.load_keys({}, ('Ctrl+M',))[action], '')
        self.assertEqual(shortcuts.load_keys({'shortcuts': {action: ''}}, ())[action], '')
        saved = {'shortcuts': {action: 'alt+ctrl+shift+right'}}
        self.assertEqual(shortcuts.opener_label(shortcuts.load_keys(saved, ()), action),
                         '(Ctrl + Alt + Shift + Right)')

    def test_ctrl_m_distinct_from_enter(self):
        for code, symbol, state, expected in ((77, 'm', 4, 'Ctrl+M'), (13, 'Return', 0, 'Enter')):
            event = SimpleNamespace(keycode=code, keysym=symbol, state=state, char='\r')
            self.assertEqual(shortcuts.chord(event), expected)

    def test_open_editor_upgrade_and_display(self):
        action = shortcuts.OPEN_EDITOR
        old = {name: key for name, key in shortcuts.DEFAULTS.items() if name != action}
        old['标题 3'] = 'F10'
        keys = shortcuts.load_keys({'shortcuts': old}, shortcuts.DEFAULT_BLACKLIST)
        self.assertEqual(keys, {**old, action: 'Ctrl+E'})
        self.assertEqual(shortcuts.opener_label(keys), '(Ctrl + E)')
        keys[action] = 'alt + ctrl + right'
        self.assertEqual(shortcuts.opener_label(shortcuts.load_keys({'shortcuts': keys}, ())),
                         '(Ctrl + Alt + Right)')

    def test_opener_respects_previous_custom_keys_and_blacklist(self):
        for data, blacklist in (({'shortcuts': {'标题 3': 'Ctrl+E'}}, ()),
                                ({}, ('Ctrl+E',)), ({'shortcuts': {shortcuts.OPEN_EDITOR: ''}}, ())):
            keys = shortcuts.load_keys(data, blacklist)
            self.assertEqual(keys[shortcuts.OPEN_EDITOR], '')
            self.assertEqual(shortcuts.opener_label(keys), '(未设置)')
            self.assertEqual(keys['标题 3'], 'Ctrl+E' if '标题 3' in data.get('shortcuts', {}) else 'Ctrl+Alt+3')

    def test_default_exclusions_and_arrow_names(self):
        expected = ('Ctrl+Alt+P','Ctrl+Alt+Left','Ctrl+Alt+Right','Ctrl+Alt+L')
        self.assertEqual(shortcuts.load_blacklist({}), expected)
        for key, vk, value in zip(('p','Left','Right','l'),(80,37,39,76),expected):
            for state in (0x20004, 0x0c):
                event = SimpleNamespace(keysym=key, keycode=vk, state=state)
                self.assertEqual(shortcuts.chord(event), value)
            self.assertFalse(shortcuts.valid(value))
            self.assertTrue(shortcuts.valid(value, ()))

    def test_manual_json(self):
        names = shortcuts.load_blacklist({'shortcut_blacklist':['alt+ctrl+left', 'Ctrl+Alt+Left', 'ctrl+z']})
        self.assertEqual(names, ('Ctrl+Alt+Left', 'Ctrl+Z'))
        self.assertEqual(shortcuts.load_blacklist({'shortcut_blacklist':[]}), ())
        for data in (None, 42, 'Ctrl+Alt+P', [[]]):
            self.assertEqual(shortcuts.load_blacklist({'shortcut_blacklist':data}),
                             shortcuts.DEFAULT_BLACKLIST)

    def test_conflicts_leave_other_keys_alone(self):
        blacklist = ('Ctrl+Alt+Left', 'Ctrl+Z', 'Ctrl+S')
        saved = {'shortcuts': {'标题 2':'Alt+Ctrl+Left', '标题 4':'F8'}}
        keys = shortcuts.load_keys(saved, blacklist)
        self.assertEqual(keys['标题 4'], 'F8')
        self.assertEqual(keys['标题 2'], '')
        self.assertEqual(keys['撤销'], '')
        self.assertEqual(keys['保存'], '')
        self.assertEqual(shortcuts.load_keys({'shortcuts':keys}, ()), keys)
        self.assertEqual(shortcuts.load_keys({}, blacklist)['撤销'], '')

    def test_reserved_and_malformed_values(self):
        for value in ['A','Ctrl+V','Ctrl+A','Ctrl+C','Ctrl+X','Alt+F4','F13','Ctrl+Ctrl+Z','Win+P',{},None]:
            self.assertFalse(shortcuts.valid(value))
        for value in ['Enter','Shift+Enter','Alt+Right','Ctrl+Alt+Shift+F10','F12','Ctrl+Alt+1']:
            self.assertTrue(shortcuts.valid(value))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows shortcuts')
    def test_only_exact_current_bindings_are_protected(self):
        from foreground_keys import combinations, CTRL, ALT, SHIFT
        values = ['Ctrl+Alt+Left', 'Ctrl+Alt+L', 'Ctrl+L', 'Shift+Enter', 'Enter', '', 'F12', 'Ctrl+M']
        keys = combinations(values, shortcuts.DEFAULT_BLACKLIST)
        self.assertNotIn(0x25, keys)
        self.assertEqual(keys[ord('L')], {CTRL})
        self.assertEqual(keys[ord('M')], {CTRL})
        self.assertNotIn(ord('M'), combinations(values, ['Ctrl+M']))
        self.assertNotIn(CTRL | ALT, keys[ord('L')])
        self.assertEqual(keys[13], {0, SHIFT})
        self.assertEqual(keys[0x7b], {0})
        self.assertNotIn(ord('Z'), keys)


if __name__ == '__main__':
    unittest.main()
