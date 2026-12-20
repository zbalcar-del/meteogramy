"""Krátký výpadek hostingu nesmí shodit celou aktualizaci; špatné heslo se naopak opakovat nemá."""
import types
import unittest
from unittest.mock import MagicMock, patch

import update_hosting

CONFIG = {'SFTP_HOST': 'example', 'SFTP_PORT': '22', 'SFTP_USER': 'test', 'SFTP_PASSWORD': 'test'}


class SSHException(Exception):
    pass


class AuthenticationException(SSHException):
    pass


class BadHostKeyException(SSHException):
    pass


PARAMIKO = types.SimpleNamespace(SSHException=SSHException, AuthenticationException=AuthenticationException,
                                 BadHostKeyException=BadHostKeyException)


class ConnectTest(unittest.TestCase):
    def attempt(self, *results):
        client = MagicMock()
        client.connect.side_effect = results
        with patch.dict('sys.modules', {'paramiko': PARAMIKO}), patch.object(update_hosting.time, 'sleep') as sleep, \
             patch('builtins.print'):
            try:
                update_hosting.connect(client, CONFIG, waits=(1, 2))
                error = None
            except Exception as e:
                error = e
        return error, client.connect.call_count, [c.args[0] for c in sleep.call_args_list]

    def test_short_outage_is_survived(self):
        self.assertEqual(self.attempt(TimeoutError(), ConnectionRefusedError(), None), (None, 3, [1, 2]))
        self.assertEqual(self.attempt(SSHException('banner'), None), (None, 2, [1]))

    def test_long_outage_still_fails(self):
        error, calls, waits = self.attempt(*[TimeoutError()] * 3)
        self.assertIsInstance(error, TimeoutError)
        self.assertEqual((calls, waits), (3, [1, 2]))

    def test_rejected_credentials_are_not_repeated(self):
        for problem in (AuthenticationException(), BadHostKeyException()):
            error, calls, waits = self.attempt(problem)
            self.assertIs(error, problem)
            self.assertEqual((calls, waits), (1, []))


if __name__ == '__main__':
    unittest.main()
