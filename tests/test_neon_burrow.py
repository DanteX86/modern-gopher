"""Offline CLI tests. All assertions use reloaded JSON, never console output."""
import contextlib
import io
import json
from pathlib import Path
import runpy
import socket
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

SCRIPT = Path(__file__).resolve().parents[1] / "neon_burrow.py"
END = b".\r\n"
INFO = b"iHello\tfake\texample.invalid\t0\r\n"


class RetrievalTests(unittest.TestCase):
    def run_cli(self, replies, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            crawl = Path(tmp) / "crawl.json"
            index = Path(tmp) / "index.json"
            log = Path(str(crawl) + ".retrievals.json")
            argv = [str(SCRIPT), "--host", "example.invalid", "--delay", "0",
                    "--output", str(crawl), "--index-output", str(index), *extra]
            sockets = []
            for reply in replies:
                conn = MagicMock()
                conn.__enter__.return_value.recv.side_effect = [reply, b""]
                sockets.append(conn)
            with patch("socket.create_connection", side_effect=sockets) as connect, \
                    patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
                runpy.run_path(str(SCRIPT), run_name="__main__")
            self.assertEqual(connect.call_count, len(replies))
            return [json.loads(p.read_text(encoding="utf-8")) for p in (crawl, index, log)]

    def test_timeout_empty_and_populated(self):
        for reply, status, count in [(socket.timeout(), "timeout", 0),
                                     (END, "empty", 0), (INFO + END, "populated", 1)]:
            with self.subTest(status=status):
                items, index, log = self.run_cli([reply])
                self.assertEqual(items, index)
                self.assertEqual(len(items), count)
                self.assertTrue(log["finished"])
                attempt, = log["attempts"]
                self.assertEqual(attempt["status"], status)
                self.assertEqual(attempt["items_saved"], count)
                self.assertEqual(attempt.get("items_parsed"), None if status == "timeout" else count)
                if count:
                    self.assertEqual(items, [dict(item_type="i", display_text="Hello",
                                                  host="example.invalid", port=0,
                                                  selector="fake", parent_selector="/")])

    def test_child_failure_preserves_parent(self):
        menu = b"1Child\t/sub\texample.invalid\t70\r\n" + END
        items, _, log = self.run_cli([menu, ConnectionResetError()])
        self.assertEqual(items[0]["selector"], "/sub")
        self.assertEqual([(a["selector"], a["status"]) for a in log["attempts"]],
                         [("/", "populated"), ("/sub", "socket_error")])

    def test_unusable_responses(self):
        for reply, status in [(b"", "incomplete"), (b".", "incomplete"),
                              (INFO, "incomplete"), (b"junk\r\n" + END, "malformed"),
                              (b"1Bad\t/a\thost\tbad\r\n" + END, "malformed"),
                              (b"3Error\t\thost\t70\r\n" + END, "menu_error"),
                              (b"x" * 1048576, "limit")]:
            with self.subTest(status=status):
                _, _, log = self.run_cli([reply])
                self.assertEqual(log["attempts"][0]["status"], status)

    def test_index_attempts(self):
        root = b"0Text\t/doc\texample.invalid\t70\r\n" + END
        for reply, status in [(socket.timeout(), "timeout"), (b"", "no_data"),
                              (b"hello", "received")]:
            with self.subTest(status=status):
                items, index, log = self.run_cli([root, reply])
                self.assertNotIn("content", items[0])
                self.assertEqual(index[0]["content"], "hello" if status == "received" else "")
                self.assertEqual([(a["kind"], a["status"]) for a in log["attempts"]],
                                 [("menu", "populated"), ("text", status)])

    def test_output_limit(self):
        _, _, log = self.run_cli([INFO + INFO + END], "--max-items", "1")
        record, = log["attempts"]
        self.assertEqual((record["items_parsed"], record["items_saved"]), (2, 1))

    def test_interruption(self):
        _, _, log = self.run_cli([KeyboardInterrupt()])
        self.assertFalse(log["finished"])
        self.assertEqual(log["attempts"][0]["status"], "interrupted")

    def test_alias_rejected_before_any_fetch_or_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "existing.json"
            output.write_text("original", encoding="utf-8")
            argv = [str(SCRIPT), "--output", str(output), "--retrieval-output", str(output)]
            with patch("socket.create_connection") as connect, patch.object(sys, "argv", argv), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
                runpy.run_path(str(SCRIPT), run_name="__main__")
            self.assertEqual(stop.exception.code, 2)
            connect.assert_not_called()
            self.assertEqual(output.read_text(encoding="utf-8"), "original")

    def test_interrupted_log_write_preserves_previous_file(self):
        save = runpy.run_path(str(SCRIPT))["save_attempts"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "custom.json"
            save(path, [], False)
            with patch("json.dump", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                save(path, [], True)
            self.assertFalse(json.loads(path.read_text(encoding="utf-8"))["finished"])
            self.assertEqual(list(Path(tmp).iterdir()), [path])
