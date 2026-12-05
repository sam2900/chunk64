"""Run with: python3 -I chunk64/tests/test_chunk64.py"""

from __future__ import annotations

import base64
import contextlib
import csv
import importlib.util
import io
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


TOOL = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("chunk64", TOOL / "chunk64.py")
codec = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = codec
spec.loader.exec_module(codec)
HTML = b"\xef\xbb\xbf<!doctype html>\r\n" + "<html><body>नमस्ते 🌍 café</body></html>".encode() + b"\r\n"


class CodecTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="chunk64-tests-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def file(self, name, data):
        path = self.root / name
        path.write_bytes(data)
        return path

    def csv_file(self, rows, name="input.csv", headers=("ChunkIndex", "Base64Chunk"), bom=False):
        path = self.root / name
        with path.open("w", encoding="utf-8-sig" if bom else "utf-8", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(headers)
            writer.writerows(rows)
        return path

    def cli(self, *args, cwd=None, **kwargs):
        return subprocess.run(
            [sys.executable, "-I", str(TOOL / "chunk64.py"), *map(str, args)],
            cwd=cwd or self.root, text=True, capture_output=True, **kwargs,
        )

    def assert_no_stages(self):
        self.assertEqual(list(self.root.glob(".chunk64-*.tmp")), [])

    def test_html_base64_html_preserves_all_bytes(self):
        source = self.file("source.html", HTML + bytes(range(256)) * 1024)
        encoded, decoded = self.root / "encoded.txt", self.root / "restored.html"
        codec.convert("html-to-base64", source, encoded)
        self.assertEqual(encoded.read_bytes(), base64.b64encode(source.read_bytes()))
        codec.convert("base64-to-html", encoded, decoded)
        self.assertEqual(decoded.read_bytes(), source.read_bytes())
        self.assert_no_stages()

    def test_complete_workflows_and_arbitrary_csv_row_lengths(self):
        source = self.file("source.html", HTML * 1000)
        expected = base64.b64encode(source.read_bytes())
        for size in (1, 3, 4, 29_999, 30_000, 30_001, 150_001):
            with self.subTest(size=size), tempfile.TemporaryDirectory(dir=self.root) as directory:
                folder = Path(directory)
                csv_path, text = folder / "chunks.csv", folder / "encoded.txt"
                result = codec.convert("html-to-csv", source, csv_path, base64_output=text, chunk_size=size)
                with csv_path.open(newline="", encoding="utf-8") as file:
                    reader = csv.reader(file)
                    self.assertEqual(next(reader), ["ChunkIndex", "Base64Chunk"])
                    chunks = []
                    for index, row in enumerate(reader, 1):
                        self.assertEqual(int(row[0]), index)
                        self.assertGreater(len(row[1]), 0)
                        self.assertLessEqual(len(row[1]), size)
                        chunks.append(row[1])
                    self.assertEqual(result.rows, len(chunks))
                    self.assertTrue(all(len(chunk) == size for chunk in chunks[:-1]))
                self.assertEqual("".join(chunks).encode(), expected)
                self.assertEqual(text.read_bytes(), expected)
                restored, merged = folder / "index.html", folder / "merged.txt"
                codec.convert("csv-to-html", csv_path, restored, base64_output=merged)
                self.assertEqual(restored.read_bytes(), source.read_bytes())
                self.assertEqual(merged.read_bytes(), expected)

    def test_bom_whitespace_and_every_small_read_boundary(self):
        encoded = base64.b64encode(HTML)
        spaced = codec.BOM + b" \r\n" + b" \t\r\n".join(encoded[i:i + 3] for i in range(0, len(encoded), 3)) + b"\v\f"
        source = self.file("input.b64", spaced)
        for buffer_size in (1, 2, 3, 5, 7, 64 * 1024):
            with self.subTest(buffer_size=buffer_size), patch.object(codec, "BUFFER_SIZE", buffer_size):
                target = self.root / f"restored_{buffer_size}.html"
                codec.convert("base64-to-html", source, target)
                self.assertEqual(target.read_bytes(), HTML)
                csv_path = self.root / f"chunks_{buffer_size}.csv"
                codec.convert("base64-to-csv", source, csv_path, chunk_size=3)

    def test_encoding_read_boundaries_and_input_remainders(self):
        for buffer_size in (1, 2, 4, 7):
            for length in (1, 2, 3, 4, 8, 13):
                with self.subTest(buffer=buffer_size, length=length), patch.object(codec, "BUFFER_SIZE", buffer_size):
                    data = bytes(range(length))
                    source = self.file("source.html", data)
                    target = self.root / f"encoded_{buffer_size}_{length}.txt"
                    codec.convert("html-to-base64", source, target)
                    self.assertEqual(target.read_bytes(), base64.b64encode(data))

    def test_unordered_csv_extra_columns_and_bom(self):
        encoded = base64.b64encode(HTML).decode()
        rows = [[i + 1, encoded[i:i + 1], 1] for i in range(len(encoded))]
        source = self.csv_file(rows[::-1], headers=("ChunkIndex", "Base64Chunk", "Chunk_Length"), bom=True)
        target = self.root / "merged.txt"
        result = codec.convert("csv-to-base64", source, target)
        self.assertEqual(target.read_bytes(), encoded.encode())
        self.assertEqual(result.rows, len(rows))

    def test_csv_large_fields_exceed_default_reader_limit(self):
        data = b"x" * 150_000
        source = self.csv_file([[1, base64.b64encode(data).decode()]])
        target = self.root / "large.html"
        codec.convert("csv-to-html", source, target, base64_output=self.root / "large.txt")
        self.assertEqual(target.read_bytes(), data)

    def test_invalid_base64_cleans_up(self):
        cases = (b"", b" \t\r\n", b"A", b"AAA", b"AA=A", b"A===", b"====", b"AAAA====",
                 b"AA==AAAA", b"AA==A", b"AA==\nA", b"@@@@", b"AAAA-AAA", b"AA\xff=", b"\xef\xbb", b"data:text/html;base64,AAAA")
        for index, bad in enumerate(cases):
            for operation in ("base64-to-html", "base64-to-csv"):
                with self.subTest(input=bad, operation=operation):
                    source = self.file("invalid.txt", bad)
                    target = self.root / f"output_{index}_{operation}"
                    with self.assertRaises(codec.CodecError):
                        codec.convert(operation, source, target)
                    self.assertFalse(target.exists())
                    self.assert_no_stages()

    def test_padding_after_read_boundary_is_rejected(self):
        source = self.file("bad.txt", b"AA==AAAA")
        with patch.object(codec, "BUFFER_SIZE", 4), self.assertRaises(codec.CodecError):
            codec.convert("base64-to-html", source, self.root / "out.html")
        self.assert_no_stages()

    def test_invalid_csv_cases(self):
        cases = (
            ([(1, "AAAA"), (1, "AAAA")], ("ChunkIndex", "Base64Chunk")),
            ([(2, "AAAA")], ("ChunkIndex", "Base64Chunk")),
            ([(1, "AAAA"), (3, "AAAA")], ("ChunkIndex", "Base64Chunk")),
            ([(0, "AAAA")], ("ChunkIndex", "Base64Chunk")),
            ([(-1, "AAAA")], ("ChunkIndex", "Base64Chunk")),
            ([(2**63, "AAAA")], ("ChunkIndex", "Base64Chunk")),
            ([("bad", "AAAA")], ("ChunkIndex", "Base64Chunk")),
            ([(1, " ")], ("ChunkIndex", "Base64Chunk")),
            ([(1, "é")], ("ChunkIndex", "Base64Chunk")),
            ([(1, "@@@@")], ("ChunkIndex", "Base64Chunk")),
            ([(1,)], ("ChunkIndex", "Base64Chunk")),
            ([(1, "AAAA", "extra")], ("ChunkIndex", "Base64Chunk")),
            ([], ("ChunkIndex", "Base64Chunk")),
            ([(1, "AAAA")], ("Index", "Data")),
            ([(1, "AAAA", "AAAA")], ("ChunkIndex", "Base64Chunk", "Base64Chunk")),
        )
        for index, (rows, headers) in enumerate(cases):
            with self.subTest(case=index):
                source = self.csv_file(rows, headers=headers)
                target, intermediate = self.root / "out.html", self.root / "out.txt"
                with self.assertRaises(codec.CodecError):
                    codec.convert("csv-to-html", source, target, base64_output=intermediate)
                self.assertFalse(target.exists())
                self.assertFalse(intermediate.exists())
                self.assert_no_stages()
        malformed = self.file("malformed.csv", b'ChunkIndex,Base64Chunk\r\n1,"AAAA')
        with self.assertRaises(csv.Error):
            codec.convert("csv-to-base64", malformed, self.root / "malformed.txt")
        self.assert_no_stages()

    def test_empty_html_and_invalid_chunk_size(self):
        source = self.file("empty.html", b"")
        with self.assertRaises(codec.CodecError):
            codec.convert("html-to-csv", source, self.root / "out.csv", base64_output=self.root / "out.txt")
        for value in (0, -1, 1.5, True):
            with self.assertRaises(codec.CodecError):
                codec.convert("html-to-base64", source, self.root / "out.txt", chunk_size=value)
        self.assert_no_stages()

    def test_collisions_aliases_missing_folders_and_reserved_defaults(self):
        source = self.file("source.html", HTML)
        existing = self.file("existing.txt", b"KEEP")
        for target in (source, existing, self.root / "missing" / "out.txt"):
            with self.assertRaises(codec.CodecError):
                codec.convert("html-to-base64", source, target)
        self.assertEqual(existing.read_bytes(), b"KEEP")
        with self.assertRaises(codec.CodecError):
            codec.convert("html-to-csv", source, self.root / "same", base64_output=self.root / "same")
        if hasattr(os, "symlink"):
            link = self.root / "dangling.txt"
            try:
                link.symlink_to(self.root / "absent.txt")
            except OSError:
                pass
            else:
                with self.assertRaises(codec.CodecError):
                    codec.convert("html-to-base64", source, link)
                self.assertTrue(link.is_symlink())
                self.assertFalse((self.root / "absent.txt").exists())
        self.file("base64_output_1.txt", b"KEEP")
        self.assertEqual(codec.next_output(self.root, "base64_output", ".txt").name, "base64_output_2.txt")
        self.assertEqual(codec.next_output(self.root, "index", ".html", [self.root / "index_1.html"]).name, "index_2.html")
        self.assert_no_stages()

    def test_cancellation_and_publication_failure_rollback(self):
        source = self.file("source.html", HTML * 2000)
        output, intermediate = self.root / "out.csv", self.root / "out.txt"

        class CancelProgress(codec.Progress):
            def update(self, done):
                if done:
                    raise KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            codec.convert("html-to-csv", source, output, base64_output=intermediate, progress=CancelProgress())
        self.assertFalse(output.exists())
        self.assertFalse(intermediate.exists())
        self.assert_no_stages()
        real_replace = codec.os.replace
        calls = 0

        def fail_second_replace(stage, destination):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated disk failure")
            return real_replace(stage, destination)

        with patch.object(codec.os, "replace", side_effect=fail_second_replace), self.assertRaises(OSError):
            codec.convert("html-to-csv", source, output, base64_output=intermediate)
        self.assertFalse(output.exists())
        self.assertFalse(intermediate.exists())
        self.assert_no_stages()

    def test_destination_created_during_processing_is_preserved(self):
        source = self.file("source.html", HTML)
        target = self.root / "race.txt"
        real_publish = codec.StagedOutputs.publish

        def race(stages):
            target.write_bytes(b"OTHER RUN")
            real_publish(stages)

        with patch.object(codec.StagedOutputs, "publish", race), self.assertRaises(FileExistsError):
            codec.convert("html-to-base64", source, target)
        self.assertEqual(target.read_bytes(), b"OTHER RUN")
        self.assert_no_stages()

    def test_indexed_csv_matches_known_base64_and_html(self):
        source = self.file(
            "chunks.csv",
            b"ChunkIndex,Base64Chunk,Chunk_Length\r\n2,bWw+PC9o,8\r\n3,dG1sPg==,8\r\n1,PGh0,4\r\n",
        )
        joined = self.root / "joined.txt"
        codec.convert("csv-to-base64", source, joined)
        self.assertEqual(joined.read_bytes(), b"PGh0bWw+PC9odG1sPg==")
        restored = self.root / "restored.html"
        intermediate = self.root / "intermediate.txt"
        codec.convert("csv-to-html", source, restored, base64_output=intermediate)
        self.assertEqual(intermediate.read_bytes(), joined.read_bytes())
        self.assertEqual(restored.read_bytes(), b"<html></html>")

    def test_direct_commands_defaults_exit_codes_and_plain_output(self):
        source = self.file("source ü space.html", HTML)
        self.file("base64_output_1.txt", b"KEEP")
        result = self.cli("html-to-csv", source, "--chunk-size", "3", "--no-color")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("\033", result.stdout + result.stderr)
        self.assertNotIn("Chunk64", result.stdout)
        self.assertTrue((self.root / "base64_output_2.txt").is_file())
        self.assertTrue((self.root / "base64_output_1.csv").is_file())
        self.assertEqual((self.root / "base64_output_1.txt").read_bytes(), b"KEEP")
        restored = self.root / "restored.html"
        result = self.cli("base64-to-html", self.root / "base64_output_2.txt", "-o", restored)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(restored.read_bytes(), HTML)
        self.assertEqual(self.cli("base64-to-html", "missing.txt").returncode, 1)
        self.assertEqual(self.cli("base64-to-csv", source, "--chunk-size", "0").returncode, 2)
        self.assertEqual(self.cli("html-to-base64", self.root).returncode, 1)
        self.assertEqual(self.cli().returncode, 2)
        self.assertEqual(self.cli("--version").returncode, 0)
        self.assertEqual(self.cli("--help").returncode, 0)

    def test_direct_paths_preserve_literal_filenames(self):
        source = self.file(" source.html", HTML)
        output = self.root / "'chunks.csv'"
        encoded = self.root / "'encoded.txt'"
        result = self.cli("html-to-csv", source.name, "-o", output.name, "--base64-output", encoded.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(output.is_file())
        self.assertEqual(encoded.read_bytes(), base64.b64encode(HTML))

    @unittest.skipIf(os.name == "nt", "Named user home expansion is POSIX-specific")
    def test_direct_unresolvable_path_reports_a_conversion_error(self):
        result = self.cli("file-to-base64", "~chunk64-no-such-user/source.bin")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Error: Cannot resolve path", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_paths_scan_indexes_and_chunk_prompt(self):
        self.assertEqual(codec.clean_path_text('"/c/Users/Name/My File.html"', windows=True), "C:/Users/Name/My File.html")
        self.assertEqual(codec.clean_path_text("/z", windows=True), "Z:/")
        self.assertEqual(codec.clean_path_text("/Users/a", windows=False), "/Users/a")
        self.assertEqual(codec.clean_path_text("'C:\\Users\\Name\\file.html'", windows=True), "C:\\Users\\Name\\file.html")
        first = self.file("A ü.HTML", HTML)
        second = self.file("b.htm", HTML)
        self.file("not-html.txt", b"AAAA")
        with patch("builtins.input", side_effect=[str(self.root), "bad", "²", "3", "2"]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(codec.pick_source("html-to-base64"), second)
        with patch("builtins.input", side_effect=['"' + str(first) + '"']):
            self.assertEqual(codec.pick_source("html-to-base64"), first)
        with patch("builtins.input", side_effect=["0", "bad", "-1", "3"]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(codec.pick_chunk_size(), 3)
        with patch("builtins.input", return_value=""):
            self.assertEqual(codec.pick_chunk_size(), 30000)
        with patch("builtins.input", return_value="b"), self.assertRaises(codec.Back):
            codec.pick_source("html-to-base64")

    def test_interactive_complete_workflow_back_and_custom_names(self):
        source = self.file("source.html", HTML)
        answers = ["²", "3", "b", "6", str(source), "", str(self.root), "encoded", "export", "3", "0"]
        with patch("builtins.input", side_effect=answers), contextlib.redirect_stdout(io.StringIO()) as stdout, patch.object(codec, "collect_system_stats", return_value=codec.SystemStats()):
            self.assertEqual(codec.interactive(no_color=True), 0)
        self.assertTrue((self.root / "export.csv").is_file())
        self.assertEqual((self.root / "encoded.txt").read_bytes(), base64.b64encode(HTML))
        self.assertIn("Chunk64", stdout.getvalue())
        self.assertNotIn("\033", stdout.getvalue())

    def test_interactive_defaults_and_no_color_environment(self):
        source = self.file("source.html", HTML)
        answers = ["3", str(source), str(self.root), "", "0"]
        with patch("builtins.input", side_effect=answers), contextlib.redirect_stdout(io.StringIO()), patch.dict(os.environ, {"NO_COLOR": "1"}), patch.object(codec, "collect_system_stats", return_value=codec.SystemStats()):
            self.assertEqual(codec.interactive(), 0)
        self.assertEqual((self.root / "base64_output_1.txt").read_bytes(), base64.b64encode(HTML))

    def test_native_windows_terminal_fallback_and_color_control(self):
        stream = io.StringIO()
        with patch.object(codec.os, "name", "nt"), patch.dict(os.environ, {"CHUNK64_STDIN_TTY": "1", "CHUNK64_STDOUT_TTY": "1"}):
            self.assertTrue(codec.terminal_stream(stream, "STDIN"))
            with patch("sys.stdout", stream), patch.dict(os.environ, {"NO_COLOR": "1"}):
                codec.banner(False)
            self.assertNotIn("\033", stream.getvalue())
        with patch.object(codec.os, "name", "posix"), patch.dict(os.environ, {"CHUNK64_STDIN_TTY": "1"}):
            self.assertFalse(codec.terminal_stream(stream, "STDIN"))

    @unittest.skipUnless(shutil.which("bash"), "Bash is needed for installer checks")
    def test_installer_login_profile_default_and_conflict_handling(self):
        user_root = self.root / "new user"
        environment = dict(os.environ, CHUNK64_USER_ROOT=str(user_root))
        result = subprocess.run(["bash", str(TOOL / "install.sh")], env=environment, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((user_root / ".bash_profile").is_file())
        before = (user_root / ".bashrc").read_bytes()
        launcher = user_root / ".local" / "bin" / "chunk64"
        launcher.write_text("#!/bin/bash\n# unrelated command\n")
        result = subprocess.run(["bash", str(TOOL / "install.sh")], env=environment, text=True, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Another command", result.stderr)
        self.assertEqual(launcher.read_text(), "#!/bin/bash\n# unrelated command\n")
        self.assertEqual((user_root / ".bashrc").read_bytes(), before)

    @unittest.skipUnless(shutil.which("bash"), "Bash is needed for installer checks")
    def test_installer_preserves_unrelated_app_files(self):
        for name in ("chunk64.py", "uninstall.sh"):
            with self.subTest(name=name):
                user_root = self.root / name
                app = user_root / ".local" / "share" / "chunk64"
                app.mkdir(parents=True)
                occupied = app / name
                occupied.write_bytes(b"user file\n")
                env = dict(os.environ, CHUNK64_USER_ROOT=str(user_root))
                result = subprocess.run(["bash", str(TOOL / "install.sh")], env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 1)
                self.assertIn("An unrelated file already occupies", result.stderr)
                self.assertEqual(occupied.read_bytes(), b"user file\n")
                self.assertFalse((user_root / ".local" / "bin").exists())
                self.assertFalse((user_root / ".bashrc").exists())

    @unittest.skipUnless(shutil.which("bash"), "Bash is needed for installer checks")
    def test_install_and_uninstall_reject_symlinked_records(self):
        user_root = self.root / "isolated-user"
        env = dict(os.environ, CHUNK64_USER_ROOT=str(user_root))
        result = subprocess.run(["bash", str(TOOL / "install.sh")], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = user_root / ".local" / "share" / "chunk64" / "install.json"
        before = manifest.read_bytes()
        linked = self.file("user-install-record.json", before)
        manifest.unlink()
        try:
            manifest.symlink_to(linked)
        except OSError:
            self.skipTest("Symlinks are unavailable for this account.")
        for script in ("install.sh", "uninstall.sh"):
            with self.subTest(script=script):
                result = subprocess.run(["bash", str(TOOL / script)], env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 1)
                self.assertIn("Unrecognized installation record", result.stderr)
                self.assertTrue(manifest.is_symlink())
                self.assertEqual(linked.read_bytes(), before)
                self.assertTrue((user_root / ".local" / "bin" / "chunk64").is_file())

    @unittest.skipUnless(shutil.which("bash"), "Bash is needed for installer checks")
    def test_installer_isolated_idempotent_movable_and_on_path(self):
        user_root = self.root / "user space ' ü"
        user_root.mkdir()
        original = b"# keep user settings\r\nexport CODEC_TEST_SETTING=preserved\n"
        (user_root / ".bashrc").write_bytes(original)
        (user_root / ".profile").write_bytes(b"# existing login profile\n")
        source_copy = self.root / "downloaded source"
        shutil.copytree(TOOL, source_copy, ignore=shutil.ignore_patterns("__pycache__"))
        environment = dict(os.environ, CHUNK64_USER_ROOT=str(user_root))
        for _ in range(2):
            result = subprocess.run(["bash", str(source_copy / "install.sh")], env=environment, cwd=self.root, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        profile = (user_root / ".bashrc").read_bytes()
        self.assertTrue(profile.startswith(original))
        self.assertEqual(profile.count(b"# >>> chunk64 PATH >>>"), 1)
        self.assertIn(b"# >>> chunk64 PATH >>>", (user_root / ".profile").read_bytes())
        self.assertFalse((user_root / ".bash_profile").exists())
        if sys.platform == "darwin":
            self.assertIn("# >>> chunk64 PATH >>>", (user_root / ".zshrc").read_text())
        shutil.rmtree(source_copy)
        unrelated = self.root / "unrelated folder"
        unrelated.mkdir()
        (unrelated / "base64.py").write_text("raise RuntimeError('local module must not load')\n")
        source = unrelated / "input ü.html"
        source.write_bytes(HTML)
        launcher = user_root / ".local" / "bin" / "chunk64"
        result = subprocess.run(["bash", str(launcher), "html-to-base64", str(source)], cwd=unrelated, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((unrelated / "base64_output_1.txt").read_bytes(), base64.b64encode(HTML))
        command = f"source {shlex.quote(str(user_root / '.bashrc'))}\ncommand -v chunk64\nprintf '%s' \"$CODEC_TEST_SETTING\""
        result = subprocess.run(["bash", "-c", command], cwd=unrelated, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(str(launcher), result.stdout)
        self.assertTrue(result.stdout.endswith("preserved"))

    def test_generic_file_round_trips_including_regular_csv_and_empty_files(self):
        examples = {
            "table.csv": b'Name,Amount\r\nAlice,12\r\n"Bob, Jr.",0\r\n',
            "example.json": '{"name":"工具 🌍"}\n'.encode(),
            "binary.dat": bytes(range(256)) * 500,
            "empty.bin": b"",
        }
        for name, data in examples.items():
            with self.subTest(name=name):
                source = self.file(name, data)
                encoded, decoded = self.root / (name + ".txt"), self.root / (name + ".restored")
                codec.convert("file-to-base64", source, encoded)
                self.assertEqual(encoded.read_bytes(), base64.b64encode(data))
                codec.convert("base64-to-file", encoded, decoded)
                self.assertEqual(decoded.read_bytes(), data)
        result = self.cli("base64-to-file", self.root / "table.csv.txt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "file_output_1.bin").read_bytes(), examples["table.csv"])

    def test_custom_indexed_csv_unicode_names_and_column_order(self):
        encoded = base64.b64encode(HTML).decode()
        pieces = [encoded[i:i + 3] for i in range(0, len(encoded), 3)]
        source = self.csv_file(
            [[piece, "ignored", i] for i, piece in reversed(list(enumerate(pieces, 1)))],
            headers=("内容", "Owner", "顺序"), bom=True,
        )
        config = codec.CsvFormat("内容", "顺序")
        result = codec.convert("csv-to-html", source, self.root / "restored.html", base64_output=self.root / "merged.txt", csv_format=config)
        self.assertEqual(result.rows, len(pieces))
        self.assertEqual((self.root / "restored.html").read_bytes(), HTML)
        codec.convert("base64-to-csv", self.root / "merged.txt", self.root / "custom.csv", chunk_size=3, csv_format=config)
        with (self.root / "custom.csv").open(encoding="utf-8", newline="") as file:
            reader = csv.reader(file)
            self.assertEqual(next(reader), ["顺序", "内容"])
            self.assertEqual([row[1] for row in reader], pieces)

    def test_custom_no_index_streams_in_file_order_without_database(self):
        encoded = base64.b64encode(HTML)
        source = self.file("encoded.txt", encoded)
        config = codec.CsvFormat("Payload", None)
        csv_path = self.root / "single.csv"
        codec.convert("base64-to-csv", source, csv_path, chunk_size=1, csv_format=config)
        with csv_path.open(encoding="utf-8", newline="") as file:
            rows = list(csv.reader(file))
        self.assertEqual(rows[0], ["Payload"])
        self.assertTrue(all(len(row) == 1 for row in rows))
        with patch.object(codec.sqlite3, "connect", side_effect=AssertionError("file-order CSV should stream")):
            result = codec.convert("csv-to-base64", csv_path, self.root / "merged.txt", csv_format=config)
        self.assertEqual((self.root / "merged.txt").read_bytes(), encoded)
        self.assertEqual(result.rows, len(encoded))
        ordered = self.csv_file([[999, encoded[:4].decode()], [-3, encoded[4:].decode()]], name="file_order.csv", headers=("Ignore", "Payload"))
        codec.convert("csv-to-base64", ordered, self.root / "ordered.txt", csv_format=config)
        self.assertEqual((self.root / "ordered.txt").read_bytes(), encoded)

    def test_custom_csv_cli_flags_and_invalid_names(self):
        source = self.file("input.txt", base64.b64encode(HTML))
        result = self.cli("base64-to-csv", source, "--chunk-column", "Data", "--index-column", "Part", "--chunk-size", "3")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.cli("csv-to-base64", self.root / "base64_output_1.csv", "--chunk-column", "Data", "--index-column", "Part", "-o", self.root / "merged.txt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "merged.txt").read_bytes(), source.read_bytes())
        result = self.cli("base64-to-csv", source, "--chunk-column", "Data", "--no-index")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.cli("csv-to-base64", self.root / "base64_output_2.csv", "--chunk-column", "Data", "--no-index", "-o", self.root / "single.txt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "single.txt").read_bytes(), source.read_bytes())
        self.assertEqual(self.cli("base64-to-csv", source, "--no-index", "--index-column", "Part").returncode, 2)
        self.assertEqual(self.cli("base64-to-csv", source, "--index-column", "Base64Chunk").returncode, 1)
        self.assertEqual(self.cli("base64-to-csv", source, "--chunk-column", "").returncode, 1)
        with self.assertRaises(codec.CodecError):
            codec.convert("csv-to-base64", self.root / "base64_output_1.csv", self.root / "bad.txt", csv_format=codec.CsvFormat("Missing", None))
        self.assertFalse((self.root / "bad.txt").exists())

    def test_custom_csv_menu_selection_and_file_scan_for_any_extension(self):
        source = self.csv_file([[1, "AAAA", "extra"]], headers=("Sequence", "Data", "Owner"))
        with patch("builtins.input", side_effect=["2", "²", "2", "²", "1"]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(codec.pick_csv_format("csv-to-base64", source), codec.CsvFormat("Data", "Sequence"))
        with patch("builtins.input", side_effect=["2", "2", ""]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(codec.pick_csv_format("csv-to-base64", source), codec.CsvFormat("Data", None))
        with patch("builtins.input", side_effect=["2", "Data", "n"]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(codec.pick_csv_format("base64-to-csv", source), codec.CsvFormat("Data", None))
        self.file("archive.xyz", b"binary")
        with patch("builtins.input", side_effect=[str(self.root), "1"]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(codec.pick_source("file-to-base64").name, "archive.xyz")

    def test_interactive_generic_and_custom_csv_workflow(self):
        source = self.file("input.bin", bytes(range(256)))
        answers = ["7", str(source), str(self.root), "encoded", "4", str(self.root / "encoded.txt"), "2", "Data", "n", str(self.root), "chunks", "3", "0"]
        with patch("builtins.input", side_effect=answers), contextlib.redirect_stdout(io.StringIO()), patch.object(codec, "collect_system_stats", return_value=codec.SystemStats()):
            self.assertEqual(codec.interactive(True), 0)
        with (self.root / "chunks.csv").open(newline="") as file:
            reader = csv.reader(file)
            self.assertEqual(next(reader), ["Data"])
            self.assertEqual("".join(row[0] for row in reader).encode(), base64.b64encode(source.read_bytes()))

    def test_metrics_cpu_sampling_colors_and_unavailable_fallback(self):
        self.assertEqual(codec.cpu_percentage((10, 100), (30, 200)), 20)
        self.assertEqual(codec.cpu_percentage((10, 100), (10, 200)), 0)
        for after in ((10, 100), (9, 200), (300, 200)):
            self.assertIsNone(codec.cpu_percentage((10, 100), after))
        with patch.object(codec, "_cpu_times", side_effect=[(10, 100), (30, 200)]), patch.object(codec.time, "sleep"), patch.object(codec, "_memory_usage", return_value=(4 * 2**30, 16 * 2**30, 1)), patch.object(codec.shutil, "disk_usage", return_value=SimpleNamespace(free=100, total=1000)):
            stats = codec.collect_system_stats()
        self.assertEqual(stats.cpu_percent, 20)
        plain = codec.format_system_stats(stats)
        self.assertIn("CPU 20%", plain)
        self.assertIn("RAM 4.0/16 GiB", plain)
        self.assertNotIn("\n", plain)
        self.assertNotIn("\033", plain)
        colored = codec.format_system_stats(codec.SystemStats(cpu_percent=95, ram_used=1, ram_total=10, ram_level=4), color=True)
        self.assertIn("\033[31m95%", colored)
        self.assertIn("\033[90mN/A", colored)
        with patch.object(codec, "_cpu_times", side_effect=OSError()), patch.object(codec, "_memory_usage", side_effect=OSError()), patch.object(codec.shutil, "disk_usage", side_effect=OSError()), patch.object(codec.time, "sleep") as sleep:
            stats = codec.collect_system_stats()
        self.assertEqual(codec.format_system_stats(stats).count("N/A"), 3)
        sleep.assert_not_called()

    def test_windows_native_metrics_layout_and_accounting(self):
        self.assertEqual(codec.ctypes.sizeof(codec._WindowsMemory), 64)

        def cpu(idle, kernel, user):
            idle._obj.value, kernel._obj.value, user._obj.value = 500, 1000, 1000
            return 1

        def memory(pointer):
            pointer._obj.total, pointer._obj.available = 16 * 2**30, 4 * 2**30
            return 1

        native = SimpleNamespace(GetSystemTimes=cpu, GlobalMemoryStatusEx=memory)
        with patch.object(codec.sys, "platform", "win32"), patch.object(codec.os, "name", "nt"), patch.object(codec.os, "cpu_count", return_value=8), patch.object(codec, "_metrics_library", return_value=native):
            self.assertEqual(codec._cpu_times(), (1500, 2000))
            self.assertEqual(codec._memory_usage(), (12 * 2**30, 16 * 2**30, 2))
            with patch.object(codec.os, "cpu_count", return_value=128), self.assertRaises(OSError):
                codec._cpu_times()

    def test_cached_cpu_counters_retry_with_a_bounded_wait(self):
        with patch.object(codec, "_cpu_times", side_effect=[(10, 100), (10, 100), (30, 200)]), patch.object(codec.time, "sleep") as sleep, patch.object(codec, "_memory_usage", side_effect=OSError()):
            self.assertEqual(codec.collect_system_stats().cpu_percent, 20)
            self.assertEqual(sleep.call_count, 2)
        with patch.object(codec, "_cpu_times", return_value=(10, 100)), patch.object(codec.time, "sleep") as sleep, patch.object(codec, "_memory_usage", side_effect=OSError()):
            self.assertIsNone(codec.collect_system_stats().cpu_percent)
            self.assertEqual(sleep.call_count, 3)

    def test_progress_avoids_repeated_identical_final_updates(self):
        stream = io.StringIO()
        with patch("sys.stderr", stream):
            progress = codec.Progress(True)
            progress.start("Reading CSV", 100)
            for _ in range(20):
                progress.update(100)
            progress.end()
        self.assertEqual(stream.getvalue().count("100%"), 1)

    @unittest.skipUnless(shutil.which("bash"), "Bash is needed for uninstall checks")
    def test_uninstall_preserves_user_data_and_supports_repeat_runs(self):
        user_root = self.root / "user 工具 space"
        user_root.mkdir()
        original = b"# original\r\nexport KEEP_ME=yes\n"
        (user_root / ".bashrc").write_bytes(original)
        (user_root / ".profile").write_bytes(b"# login\n")
        env = dict(os.environ, CHUNK64_USER_ROOT=str(user_root))
        installed = subprocess.run(["bash", str(TOOL / "install.sh")], env=env, text=True, capture_output=True)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        with (user_root / ".bashrc").open("ab") as file:
            file.write(b"export ADDED_LATER=yes\n")
        output = user_root / "my_output.csv"
        output.write_bytes(b"KEEP")
        other = user_root / ".local" / "bin" / "other-tool"
        other.write_bytes(b"KEEP")
        for _ in range(2):
            result = subprocess.run(["bash", str(TOOL / "uninstall.sh")], env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((user_root / ".bashrc").read_bytes(), original + b"export ADDED_LATER=yes\n")
        self.assertEqual((user_root / ".profile").read_bytes(), b"# login\n")
        self.assertFalse((user_root / ".local" / "bin" / "chunk64").exists())
        self.assertFalse((user_root / ".local" / "share" / "chunk64").exists())
        self.assertEqual(output.read_bytes(), b"KEEP")
        self.assertEqual(other.read_bytes(), b"KEEP")
        self.assertTrue((TOOL / "chunk64.py").is_file())

    @unittest.skipUnless(shutil.which("bash"), "Bash is needed for uninstall checks")
    def test_installed_uninstaller_survives_source_removal_and_removes_empty_profiles(self):
        user_root = self.root / "isolated user ' 工具"
        source_copy = self.root / "cloned repository"
        shutil.copytree(TOOL, source_copy, ignore=shutil.ignore_patterns("__pycache__"))
        env = dict(os.environ, CHUNK64_USER_ROOT=str(user_root))
        result = subprocess.run(["bash", str(source_copy / "install.sh")], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        shutil.rmtree(source_copy)
        uninstall = user_root / ".local" / "share" / "chunk64" / "uninstall.sh"
        env.pop("CHUNK64_USER_ROOT")
        result = subprocess.run(["bash", str(uninstall)], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((user_root / ".bash_profile").exists())
        self.assertFalse((user_root / ".bashrc").exists())
        self.assertFalse(uninstall.exists())

    @unittest.skipUnless(shutil.which("bash"), "Bash is needed for uninstall checks")
    def test_uninstall_preserves_replacement_commands_and_unknown_app_files(self):
        user_root = self.root / "isolated-user"
        env = dict(os.environ, CHUNK64_USER_ROOT=str(user_root))
        result = subprocess.run(["bash", str(TOOL / "install.sh")], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        launcher = user_root / ".local" / "bin" / "chunk64"
        launcher.write_bytes(b"\x00\xffOTHER PROGRAM")
        note = user_root / ".local" / "share" / "chunk64" / "user-note.txt"
        note.write_text("KEEP")
        result = subprocess.run(["bash", str(TOOL / "uninstall.sh")], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(launcher.read_bytes(), b"\x00\xffOTHER PROGRAM")
        self.assertEqual(note.read_text(), "KEEP")

    @unittest.skipUnless(shutil.which("bash"), "Bash is needed for uninstall checks")
    def test_uninstall_rejects_incomplete_profile_blocks_before_removing_files(self):
        user_root = self.root / "isolated-user"
        env = dict(os.environ, CHUNK64_USER_ROOT=str(user_root))
        result = subprocess.run(["bash", str(TOOL / "install.sh")], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        profile = user_root / ".bashrc"
        profile.write_text(profile.read_text().replace("# <<< chunk64 PATH <<<", "# damaged block"))
        result = subprocess.run(["bash", str(TOOL / "uninstall.sh")], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertTrue((user_root / ".local" / "bin" / "chunk64").is_file())

    @unittest.skipUnless(shutil.which("bash"), "Bash is needed for uninstall checks")
    def test_uninstall_preserves_profile_symlinks_added_after_installation(self):
        user_root = self.root / "isolated-user"
        env = dict(os.environ, CHUNK64_USER_ROOT=str(user_root))
        result = subprocess.run(["bash", str(TOOL / "install.sh")], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        profile = user_root / ".bashrc"
        linked = user_root / "my-shell-settings"
        linked.write_bytes(profile.read_bytes())
        profile.unlink()
        try:
            profile.symlink_to(linked)
        except OSError:
            self.skipTest("Profile symlinks are unavailable for this account.")
        result = subprocess.run(["bash", str(TOOL / "uninstall.sh")], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(profile.is_symlink())
        self.assertEqual(linked.read_bytes(), b"")

    @unittest.skipUnless(shutil.which("bash"), "Bash is needed for uninstall checks")
    def test_uninstall_legacy_layout_without_installation_record(self):
        user_root = self.root / "legacy-user"
        env = dict(os.environ, CHUNK64_USER_ROOT=str(user_root))
        result = subprocess.run(["bash", str(TOOL / "install.sh")], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        app = user_root / ".local" / "share" / "chunk64"
        (app / "install.json").unlink()
        (app / "uninstall.sh").unlink()
        result = subprocess.run(["bash", str(TOOL / "uninstall.sh")], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((user_root / ".local" / "bin" / "chunk64").exists())
        self.assertFalse(app.exists())
        self.assertNotIn("chunk64 PATH", (user_root / ".bashrc").read_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
