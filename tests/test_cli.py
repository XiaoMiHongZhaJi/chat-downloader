import os
import sys
import unittest
import tempfile

# Allow direct execution
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # noqa


from chat_downloader.cli import main


class TestCLI(unittest.TestCase):
    """
    Class used to run unit tests for the command line.
    """

    def test_cli(self):
        url = 'https://www.twitch.tv/luoshushu0'
        url = 'https://www.youtube.com/watch?v=kgx4WGK0oNU'
        url = 'https://www.twitch.tv/kyo1984123'
        args = [url, '--print', '--database', 'sqlite:///./chat_data.db', '--proxy', 'http://192.168.10.255:7890']
        main(args)
