# Copyright (C) 2026 Mutagen Authors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

import os
import shutil
import sys
import tempfile
import multiprocessing

from tests import TestCase, DATA_DIR, get_temp_copy

from mutagen import MutagenError
from mutagen.mp3 import MP3, SCRUBBABLE_FIELDS
from mutagen.id3 import ID3, TPE1, COMM
from mutagen.apev2 import APEv2


def _v1_tag(artist=b"\x00" * 30, comment=b"\x00" * 28, track=0,
            genre=255, title=b"\x00" * 30, album=b"\x00" * 30,
            year=b"\x00" * 4):
    # ID3v1.1 layout: TAG, title(30), artist(30), album(30), year(4),
    # comment(28), null separator, track(1), genre(1)
    tag = b"TAG"
    tag += title[:30].ljust(30, b"\x00")
    tag += artist[:30].ljust(30, b"\x00")
    tag += album[:30].ljust(30, b"\x00")
    tag += year[:4].ljust(4, b"\x00")
    tag += comment[:28].ljust(28, b"\x00")
    tag += b"\x00"
    tag += bytes([track, genre])
    assert len(tag) == 128
    return tag


def _append_v1(path, **kwargs):
    with open(path, "ab") as fileobj:
        fileobj.write(_v1_tag(**kwargs))


def _read_v1(path):
    with open(path, "rb") as fileobj:
        fileobj.seek(-128, 2)
        return fileobj.read(128)


class TScrubValidation(TestCase):

    def setUp(self):
        self.filename = get_temp_copy(
            os.path.join(DATA_DIR, "silence-44-s.mp3"))

    def tearDown(self):
        os.unlink(self.filename)

    def test_fields_must_be_a_non_empty_list(self):
        mp3 = MP3(self.filename)
        for bad in ([], None, "artist", ("artist",), {"artist"}):
            self.assertRaises(ValueError, mp3.scrub_tags, bad)

    def test_unknown_field(self):
        mp3 = MP3(self.filename)
        for bad in (["title"], ["artist", "nope"], [""], ["Artist"], [5]):
            self.assertRaises(ValueError, mp3.scrub_tags, bad)

    def test_valid_fields(self):
        self.assertEqual(
            sorted(SCRUBBABLE_FIELDS), ["artist", "comment"])
        mp3 = MP3(self.filename)
        mp3.scrub_tags(["artist"], dry_run=True)
        mp3.scrub_tags(["comment"], dry_run=True)
        mp3.scrub_tags(["artist", "comment"], dry_run=True)

    def test_dry_run_must_be_bool(self):
        mp3 = MP3(self.filename)
        self.assertRaises(
            ValueError, mp3.scrub_tags, ["artist"], dry_run=1)
        self.assertRaises(
            ValueError, mp3.scrub_tags, ["artist"], dry_run="yes")

    def test_requires_path(self):
        from io import BytesIO
        mp3 = MP3(self.filename)
        mp3.filename = None
        self.assertRaises(
            MutagenError, mp3.scrub_tags, ["artist"])
        mp3.filename = BytesIO(b"")
        self.assertRaises(
            MutagenError, mp3.scrub_tags, ["artist"])


class TScrubDryRun(TestCase):

    def setUp(self):
        self.filename = get_temp_copy(
            os.path.join(DATA_DIR, "silence-44-s.mp3"))

    def tearDown(self):
        os.unlink(self.filename)

    def test_dry_run_reports_and_does_not_modify(self):
        before = open(self.filename, "rb").read()
        result = MP3(self.filename).scrub_tags(
            ["artist", "comment"], dry_run=True)
        self.assertEqual(result, {
            "id3v1": ["artist"],
            "id3v2": ["artist"],
            "apev2": [],
        })
        self.assertEqual(open(self.filename, "rb").read(), before)

    def test_dry_run_duplicates_count_once(self):
        result = MP3(self.filename).scrub_tags(
            ["artist", "artist", "comment", "comment"], dry_run=True)
        self.assertEqual(result["id3v2"], ["artist"])

    def test_results_sorted_without_values(self):
        result = MP3(self.filename).scrub_tags(
            ["comment", "artist"], dry_run=True)
        self.assertEqual(result["id3v1"], ["artist"])
        for layer in result.values():
            self.assertIsInstance(layer, list)
            self.assertEqual(layer, sorted(layer))

    def test_empty_layers_present(self):
        filename = get_temp_copy(os.path.join(DATA_DIR, "no-tags.mp3"))
        try:
            result = MP3(filename).scrub_tags(
                ["artist", "comment"], dry_run=True)
            self.assertEqual(result, {
                "id3v1": [], "id3v2": [], "apev2": []})
        finally:
            os.unlink(filename)


class TScrubID3v1(TestCase):

    def setUp(self):
        # silence-44-s-v1.mp3 only has an ID3v1 tag.
        self.filename = get_temp_copy(
            os.path.join(DATA_DIR, "silence-44-s-v1.mp3"))

    def tearDown(self):
        os.unlink(self.filename)

    def test_artist_zeroed_track_kept(self):
        result = MP3(self.filename).scrub_tags(["artist"])
        self.assertEqual(result, {
            "id3v1": ["artist"], "id3v2": [], "apev2": []})
        raw = _read_v1(self.filename)
        self.assertEqual(raw[33:63], b"\x00" * 30)
        # track number and the rest of the tag stay untouched
        self.assertEqual(raw[126], 2)
        self.assertEqual(raw[:3], b"TAG")

    def test_comment_zeroed(self):
        filename = get_temp_copy(
            os.path.join(DATA_DIR, "id3v1v2-combined.mp3"))
        try:
            MP3(filename).scrub_tags(["comment"])
            raw = _read_v1(filename)
            self.assertEqual(raw[97:125], b"\x00" * 28)
            # artist is not requested and survives
            self.assertTrue(raw[33:63].rstrip(b"\x00"))
        finally:
            os.unlink(filename)

    def test_all_spaces_count_as_missing(self):
        filename = get_temp_copy(os.path.join(DATA_DIR, "no-tags.mp3"))
        try:
            _append_v1(filename, artist=b" " * 30,
                       comment=b"hello".ljust(29, b"\x00"))
            before = open(filename, "rb").read()
            result = MP3(filename).scrub_tags(["artist", "comment"])
            self.assertEqual(result["id3v1"], ["comment"])
            raw = _read_v1(filename)
            self.assertEqual(raw[33:63], b" " * 30)
            self.assertEqual(raw[97:125], b"\x00" * 28)
            self.assertNotEqual(open(filename, "rb").read(), before)
        finally:
            os.unlink(filename)

    def test_all_zero_bytes_count_as_missing(self):
        filename = get_temp_copy(os.path.join(DATA_DIR, "no-tags.mp3"))
        try:
            _append_v1(filename)
            before = open(filename, "rb").read()
            result = MP3(filename).scrub_tags(["artist", "comment"])
            self.assertEqual(result["id3v1"], [])
            self.assertEqual(open(filename, "rb").read(), before)
        finally:
            os.unlink(filename)

    def test_second_scrub_reports_nothing(self):
        MP3(self.filename).scrub_tags(["artist"])
        again = MP3(self.filename).scrub_tags(["artist", "comment"])
        self.assertEqual(again["id3v1"], [])
        # idempotent: another call must not change bytes either
        before = open(self.filename, "rb").read()
        MP3(self.filename).scrub_tags(["artist"])
        self.assertEqual(open(self.filename, "rb").read(), before)


class TScrubID3v2(TestCase):

    def test_tpe1_removed_version_kept(self):
        filename = get_temp_copy(
            os.path.join(DATA_DIR, "silence-44-s.mp3"))
        try:
            result = MP3(filename).scrub_tags(["artist"])
            self.assertEqual(result["id3v2"], ["artist"])
            tags = ID3(filename, load_v1=False)
            self.assertNotIn("TPE1", tags)
            self.assertEqual(tags.version, (2, 3, 0))
            self.assertIn("TIT2", tags)
        finally:
            os.unlink(filename)

    def test_all_comm_frames_removed(self):
        filename = get_temp_copy(os.path.join(DATA_DIR, "no-tags.mp3"))
        try:
            tags = ID3()
            tags.add(TPE1(encoding=3, text=["artist"]))
            tags.add(COMM(encoding=3, lang="eng", desc="one",
                          text=["first"]))
            tags.add(COMM(encoding=3, lang="fra", desc="two",
                          text=["second"]))
            tags.save(filename, v2_version=4)

            result = MP3(filename).scrub_tags(["comment"])
            self.assertEqual(result["id3v2"], ["comment"])
            reloaded = ID3(filename, load_v1=False)
            self.assertEqual(reloaded.getall("COMM"), [])
            self.assertIn("TPE1", reloaded)
            self.assertEqual(reloaded.version, (2, 4, 0))
        finally:
            os.unlink(filename)

    def test_no_tag_layer_added(self):
        filename = get_temp_copy(os.path.join(DATA_DIR, "no-tags.mp3"))
        try:
            before = open(filename, "rb").read()
            MP3(filename).scrub_tags(["artist", "comment"])
            self.assertEqual(open(filename, "rb").read(), before)
            self.assertIsNone(MP3(filename).tags)
        finally:
            os.unlink(filename)

    def test_unsupported_v22_rejected(self):
        filename = get_temp_copy(
            os.path.join(DATA_DIR, "id3v22-test.mp3"))
        try:
            before = open(filename, "rb").read()
            mp3 = MP3(filename)
            self.assertRaises(MutagenError, mp3.scrub_tags, ["artist"])
            self.assertEqual(open(filename, "rb").read(), before)
        finally:
            os.unlink(filename)


class TScrubAPEv2(TestCase):

    def _make_ape_file(self, items):
        filename = get_temp_copy(os.path.join(DATA_DIR, "no-tags.mp3"))
        tag = APEv2()
        for key, value in items.items():
            tag[key] = value
        tag.save(filename)
        return filename

    def test_ape_keys_removed_case_insensitive(self):
        filename = self._make_ape_file(
            {"artist": "low", "COMMENT": "up", "Title": "kept"})
        try:
            result = MP3(filename).scrub_tags(["artist", "comment"])
            self.assertEqual(result["apev2"], ["artist", "comment"])
            tag = APEv2(filename)
            self.assertNotIn("Artist", tag)
            self.assertNotIn("Comment", tag)
            self.assertIn("Title", tag)
        finally:
            os.unlink(filename)

    def test_ape_with_id3v1_written_before_trailer(self):
        from mutagen.apev2 import APENoHeaderError

        filename = self._make_ape_file(
            {"Artist": "Joe", "Comment": "hi"})
        _append_v1(filename, artist=b"V1Artist".ljust(30, b"\x00"))
        try:
            result = MP3(filename).scrub_tags(["artist", "comment"])
            self.assertEqual(result["apev2"], ["artist", "comment"])
            self.assertEqual(result["id3v1"], ["artist"])

            # Every key was requested, so the now-empty APE tag was
            # removed instead of being written back unreadable.
            self.assertRaises(APENoHeaderError, APEv2, filename)

            raw = _read_v1(filename)
            self.assertEqual(raw[:3], b"TAG")
            self.assertEqual(raw[33:63], b"\x00" * 30)
            self.assertEqual(raw[126], 0)
        finally:
            os.unlink(filename)

    def test_ape_at_start_rejected(self):
        fd, filename = tempfile.mkstemp(suffix=".mp3")
        os.close(fd)
        tag = APEv2()
        tag["Artist"] = "Joe"
        tag.save(filename)
        with open(os.path.join(DATA_DIR, "no-tags.mp3"), "rb") as src:
            with open(filename, "ab") as dst:
                shutil.copyfileobj(src, dst)
        try:
            before = open(filename, "rb").read()
            mp3 = MP3(filename)
            self.assertRaises(MutagenError, mp3.scrub_tags, ["artist"])
            self.assertEqual(open(filename, "rb").read(), before)
        finally:
            os.unlink(filename)


class TScrubLayouts(TestCase):

    def _assert_rejected_unchanged(self, fixture):
        filename = get_temp_copy(os.path.join(DATA_DIR, fixture))
        try:
            before = open(filename, "rb").read()
            mp3 = MP3(filename)
            self.assertRaises(
                MutagenError, mp3.scrub_tags, ["artist"])
            self.assertEqual(open(filename, "rb").read(), before)
        finally:
            os.unlink(filename)

    def test_lyrics3_between_ape_and_id3v1(self):
        self._assert_rejected_unchanged("apev2-lyricsv2.mp3")

    def test_trailing_id3v2_after_ape(self):
        self._assert_rejected_unchanged(
            "audacious-trailing-id32-apev2.mp3")

    def test_trailing_id3v2(self):
        self._assert_rejected_unchanged(
            "audacious-trailing-id32-id31.mp3")

    def test_empty_file(self):
        # An empty file can not even be parsed as an MP3; opening it must
        # raise MutagenError without touching the (empty) bytes.
        filename = get_temp_copy(os.path.join(DATA_DIR, "emptyfile.mp3"))
        try:
            before = open(filename, "rb").read()
            self.assertRaises(MutagenError, MP3, filename)
            self.assertEqual(open(filename, "rb").read(), before)
        finally:
            os.unlink(filename)


class TScrubRollback(TestCase):

    def test_failure_restores_original_bytes(self):
        import mutagen.mp3._scrub as scrub

        filename = get_temp_copy(
            os.path.join(DATA_DIR, "silence-44-s.mp3"))
        before = open(filename, "rb").read()
        original = scrub._apply_id3v2

        def boom(path, fields):
            raise OSError("simulated failure")

        scrub._apply_id3v2 = boom
        try:
            mp3 = MP3(filename)
            self.assertRaises(
                MutagenError, mp3.scrub_tags, ["artist", "comment"])
        finally:
            scrub._apply_id3v2 = original
        self.assertEqual(open(filename, "rb").read(), before)
        os.unlink(filename)

    def test_no_backup_left_behind(self):
        filename = get_temp_copy(
            os.path.join(DATA_DIR, "silence-44-s.mp3"))
        directory = os.path.dirname(filename)
        MP3(filename).scrub_tags(["artist"])
        self.assertEqual(
            [name for name in os.listdir(directory)
             if name.endswith(".scrubbak")], [])
        os.unlink(filename)


class TScrubAudioPreserved(TestCase):

    def test_audio_and_unrequested_frames_kept(self):
        filename = get_temp_copy(
            os.path.join(DATA_DIR, "id3v1v2-combined.mp3"))
        try:
            original = ID3(filename, load_v1=False)
            removed = {"TPE1"} | {
                key for key in original.keys() if key.startswith("COMM")}
            MP3(filename).scrub_tags(["artist", "comment"])
            reloaded = ID3(filename, load_v1=False)
            self.assertEqual(
                set(reloaded.keys()), set(original.keys()) - removed)
            # the MPEG stream info is still readable
            self.assertGreater(MP3(filename).info.length, 0)
        finally:
            os.unlink(filename)


def _mp_worker(target, field, dry_run, barrier):
    # Runs in a forked child: wait on the shared barrier so all processes
    # contend for the same file lock at once.
    barrier.wait()
    MP3(target).scrub_tags([field], dry_run=dry_run)


class TScrubMultiprocess(TestCase):

    def test_serialized_view_and_clean(self):
        if sys.platform == "win32":
            self.skipTest("flock based locking is POSIX specific")

        filename = get_temp_copy(
            os.path.join(DATA_DIR, "silence-44-s.mp3"))
        tag = APEv2()
        tag["Artist"] = "ape artist"
        tag["Comment"] = "ape comment"
        tag.save(filename, preserve_id3v1=True)

        ctx = multiprocessing.get_context("fork")
        barrier = ctx.Barrier(6)
        specs = [
            ("artist", False), ("comment", True), ("comment", False),
            ("artist", True), ("artist", False), ("comment", False),
        ]
        processes = [
            ctx.Process(target=_mp_worker,
                        args=(filename, field, dry_run, barrier))
            for field, dry_run in specs
        ]
        try:
            for process in processes:
                process.start()
            for process in processes:
                process.join(30)
            for process in processes:
                self.assertEqual(process.exitcode, 0)

            remaining = MP3(filename).scrub_tags(
                ["artist", "comment"], dry_run=True)
            self.assertEqual(remaining, {
                "id3v1": [], "id3v2": [], "apev2": []})

            tags = ID3(filename, load_v1=False)
            self.assertNotIn("TPE1", tags)
            self.assertEqual(tags.getall("COMM"), [])
            raw = _read_v1(filename)
            self.assertEqual(raw[:3], b"TAG")
            self.assertEqual(raw[33:63], b"\x00" * 30)
            self.assertEqual(raw[97:125], b"\x00" * 28)
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
            os.unlink(filename)
