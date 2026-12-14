import os
import subprocess
import unittest
from unittest.mock import Mock, patch

from campus_vpn_gateway.config import Refused
from campus_vpn_gateway.container import ARM64_IMAGE, ImageMissing, arm64_image, execute

ENDPOINT = "unix:///tmp/example.sock"
ID = "sha256:" + "3" * 64


@patch.dict(os.environ, {"DOCKER_HOST": "", "DOCKER_CONTEXT": ""})
class ImageTests(unittest.TestCase):
    def test_cached_image_never_downloads(self):
        run = Mock(side_effect=[ENDPOINT, "linux/arm64", "linux/arm64 " + ID])
        self.assertEqual(arm64_image(True, run),
                         {"image": ID, "downloaded": False, "platform": "linux/arm64"})
        self.assertEqual(run.call_count, 3)
        self.assertEqual(run.call_args.args[0][-1], ARM64_IMAGE)

    def test_explicit_download_only_when_missing(self):
        run = Mock(side_effect=[ENDPOINT, "linux/arm64", ImageMissing()])
        self.assertRaises(ImageMissing, arm64_image, False, run)
        run = Mock(side_effect=[ENDPOINT, "linux/aarch64", ImageMissing(), "", "linux/arm64 " + ID])
        with patch("builtins.print"):
            self.assertTrue(arm64_image(True, run)["downloaded"])
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(commands[3], ["docker", "--host", ENDPOINT, "image", "pull",
                                      "--platform=linux/arm64", ARM64_IMAGE])
        self.assertEqual(commands[2], commands[4])
        self.assertEqual(len(commands), 5)

    def test_invalid_platform_and_engine_failure_do_not_download(self):
        for replies in ([ENDPOINT, "linux/amd64"], [ENDPOINT, "linux/arm64", Refused("denied")],
                        [ENDPOINT, "linux/arm64", "linux/amd64 " + ID], ["tcp://host.invalid"]):
            run = Mock(side_effect=replies)
            self.assertRaises(Refused, arm64_image, True, run)
            self.assertFalse(any("pull" in call.args[0] for call in run.call_args_list))

    def test_docker_missing_image_diagnostic(self):
        command = ["docker", "--host", ENDPOINT, "image", "inspect", ARM64_IMAGE]
        reply = subprocess.CompletedProcess(command, 1, b"", b"Error: No such image: test")
        with patch("subprocess.run", return_value=reply):
            self.assertRaises(ImageMissing, execute, command)
