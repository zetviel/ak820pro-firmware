import os
import unittest
from unittest.mock import patch


@unittest.skipUnless(os.name == 'nt', 'Windows HIDAPI')
class Windows(unittest.TestCase):
    def test_report_and_reply(self):
        from test_linux import kb
        import winhost
        request = bytes([8, 17, 1])
        reply = request + bytes(29)

        def receive(handle, buffer, length, timeout):
            self.assertEqual((handle, length, timeout), (123, 33, 600))
            buffer.raw = reply + b'\0'
            return 32

        with patch.object(winhost.hid, 'hid_open_path', return_value=123), \
             patch.object(winhost.hid, 'hid_write', return_value=33) as write, \
             patch.object(winhost.hid, 'hid_read_timeout', side_effect=receive):
            port = kb.Port(b'test')
            self.assertEqual(port.ask(*request), reply)
            write.assert_called_once_with(123, b'\0' + reply, 33)
            with self.assertRaises(OSError):
                port.send(bytes(33))
            with self.assertRaises(OSError):
                port.ask(7, 17, 1)