import tempfile
import unittest
from pathlib import Path
from unittest import mock

import browser_choice

URL = 'http://127.0.0.1:8765/'
FOUND = {'Firefox': ['/bin/firefox'], 'Google Chrome': ['/bin/chrome']}


class BrowserChoiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.memory = Path(temp.name) / 'new' / 'browser.txt'

    def run_app(self, answer, found=FOUND):
        with mock.patch.object(browser_choice, 'browsers', return_value=found), \
                mock.patch.object(browser_choice, 'ask', side_effect=[answer]) as ask, \
                mock.patch.object(browser_choice, 'launch') as launch, \
                mock.patch.object(browser_choice.webbrowser, 'open') as default, mock.patch('builtins.print'):
            browser_choice.open_app(URL, self.memory)
        return ask, launch, default

    def test_choice_opens_and_is_selected_next_time(self):
        ask, launch, default = self.run_app('Google Chrome')
        ask.assert_called_once_with(['Firefox', 'Google Chrome'], 'Firefox')
        launch.assert_called_once_with(['/bin/chrome'], URL)
        default.assert_not_called()
        self.assertEqual(self.run_app('Firefox')[0].call_args[0][1], 'Google Chrome')

    def test_removed_browser_is_not_selected(self):
        self.run_app('Google Chrome')
        ask = self.run_app('Firefox', {'Firefox': ['/bin/firefox']})[0]
        ask.assert_called_once_with(['Firefox'], 'Firefox')

    def test_cancel_opens_nothing(self):
        _, launch, default = self.run_app(None)
        launch.assert_not_called()
        default.assert_not_called()
        self.assertFalse(self.memory.exists())

    def test_default_browser_without_window_or_known_browser(self):
        self.run_app(OSError('no window'))[2].assert_called_once_with(URL)
        self.run_app(None, {})[2].assert_called_once_with(URL)

    def test_dialog_results(self):
        for platform, code, output, expected in (('darwin', 0, b'Firefox\n', 'Firefox'), ('darwin', 0, b'\n', None),
                                                 ('win32', 0, b'Google Chrome\r\n', 'Google Chrome'), ('linux', 1, b'', None)):
            with mock.patch.object(browser_choice.sys, 'platform', platform), \
                    mock.patch.object(browser_choice.subprocess, 'run', return_value=mock.Mock(returncode=code, stdout=output)):
                self.assertEqual(browser_choice.ask(list(FOUND), 'Firefox'), expected)
        with mock.patch.object(browser_choice.sys, 'platform', 'darwin'), \
                mock.patch.object(browser_choice.subprocess, 'run', return_value=mock.Mock(returncode=1, stdout=b'')):
            self.assertRaises(OSError, browser_choice.ask, list(FOUND), 'Firefox')


if __name__ == '__main__':
    unittest.main()
