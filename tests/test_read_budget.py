# Tests for the optional max_read_bytes read budget of mutagen.File,
# mutagen.flac.FLAC and mutagen.mp4.MP4.

import os
import warnings
from io import BytesIO

from tests import TestCase, DATA_DIR

from mutagen import File, MutagenError, ReadBudgetError
from mutagen.flac import FLAC
from mutagen.mp4 import MP4
from mutagen.mp3 import MP3
from mutagen._budget import BudgetedReader

FLAC_WITH_TAGS = os.path.join(DATA_DIR, "silence-44-s.flac")
FLAC_NO_TAGS = os.path.join(DATA_DIR, "no-tags.flac")
MP4_WITH_TAGS = os.path.join(DATA_DIR, "has-tags.m4a")
MP4_NO_TAGS = os.path.join(DATA_DIR, "no-tags.m4a")
MP4_WITH_CHAPTERS = os.path.join(DATA_DIR, "ep7.m4b")
MP3_FIXTURE = os.path.join(DATA_DIR, "silence-44-s.mp3")

BIG_BUDGET = 10 ** 9


def fixture_bytes(path):
    with open(path, "rb") as fileobj:
        return fileobj.read()


class TrackingStream(object):
    """Seekable binary stream recording every underlying read."""

    def __init__(self, data):
        self._bio = BytesIO(data)
        self.ranges = []
        self.requested_sizes = []

    def read(self, size=-1):
        self.requested_sizes.append(size)
        data = self._bio.read(size)
        pos = self._bio.tell() - len(data)
        self.ranges.append((pos, pos + len(data)))
        return data

    def seek(self, offset, whence=0):
        return self._bio.seek(offset, whence)

    def tell(self):
        return self._bio.tell()

    def read_at_most_total(self):
        return sum(end - start for start, end in self.ranges)


def disjoint_ranges(ranges):
    ordered = sorted(ranges)
    for (start_a, end_a), (start_b, _end_b) in zip(ordered, ordered[1:]):
        if start_b < end_a:
            return False, (start_a, end_a, start_b)
    return True, None


def minimal_budget(make_call, upper):
    """Smallest non-negative budget for which ``make_call(n)`` succeeds."""

    make_call(upper)  # the upper bound has to work
    lo, hi = 0, upper
    while lo < hi:
        mid = (lo + hi) // 2
        try:
            make_call(mid)
        except ReadBudgetError:
            lo = mid + 1
        else:
            hi = mid
    return lo


def empty_flac():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return FLAC()


def empty_mp4():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return MP4()


class TestReadBudgetError(TestCase):

    def test_is_mutagen_error(self):
        self.assertTrue(issubclass(ReadBudgetError, MutagenError))
        try:
            raise ReadBudgetError("boom")
        except MutagenError as err:
            self.assertEqual(str(err), "boom")
        else:
            self.fail("ReadBudgetError is not a MutagenError")

    def test_budgeted_reader_checks_before_source(self):
        class Source(object):
            def __init__(self):
                self._bio = BytesIO(b"x" * 100)
                self.read_calls = []

            def tell(self):
                return self._bio.tell()

            def seek(self, offset, whence=0):
                return self._bio.seek(offset, whence)

            def read(self, size=-1):
                self.read_calls.append(size)
                return self._bio.read(size)

        source = Source()
        reader = BudgetedReader(source, 10)
        # The request needs 11 uncached bytes > 10: it must raise before
        # anything is sent to the source.
        self.assertRaises(ReadBudgetError, reader.read, 11)
        self.assertEqual(source.read_calls, [])

        # A fitting request reaches the source and is cached.
        self.assertEqual(reader.read(5), b"xxxxx")
        self.assertEqual(source.read_calls, [5])

    def test_cache_serves_same_offset_once(self):
        source = BytesIO(b"0123456789")
        reader = BudgetedReader(source, 10)
        self.assertEqual(reader.read(10), b"0123456789")
        self.assertEqual(reader.bytes_read, 10)
        reader.seek(0)
        self.assertEqual(reader.read(10), b"0123456789")
        # Re-reading the same range is served from the cache.
        self.assertEqual(reader.bytes_read, 10)
        self.assertEqual(source.tell(), 10)

    def test_cache_reuses_out_of_order_ranges(self):
        source = TrackingStream(bytes(range(100)))
        reader = BudgetedReader(source, 10 ** 9)
        # Fetch a high range first, then a low range: insertion order is
        # not offset order, but both must be cached and reused.
        reader.seek(40)
        self.assertEqual(reader.read(8), bytes(range(40, 48)))
        reader.seek(0)
        self.assertEqual(reader.read(8), bytes(range(0, 8)))
        reader.seek(40)
        self.assertEqual(reader.read(8), bytes(range(40, 48)))
        reader.seek(0)
        self.assertEqual(reader.read(8), bytes(range(0, 8)))
        # Only the two distinct ranges were fetched from the source.
        self.assertEqual(sorted(source.ranges),
                         [(0, 8), (40, 48)])
        self.assertEqual(reader.bytes_read, 16)


class TestMaxReadBytesValidation(TestCase):

    BAD_VALUES = [
        True,
        False,
        -1,
        -100,
        1.0,
        0.5,
        "10",
        b"10",
        object(),
        [10],
        (10,),
        1 + 2j,
    ]

    def test_invalid_values_raise_value_error(self):
        flac_obj = empty_flac()
        mp4_obj = empty_mp4()
        for value in self.BAD_VALUES:
            with self.subTest(value=value):
                self.assertRaises(
                    ValueError, File, FLAC_WITH_TAGS, max_read_bytes=value)
                self.assertRaises(
                    ValueError, FLAC, FLAC_WITH_TAGS, max_read_bytes=value)
                self.assertRaises(
                    ValueError, MP4, MP4_WITH_TAGS, max_read_bytes=value)
                self.assertRaises(
                    ValueError, flac_obj.load, FLAC_WITH_TAGS,
                    max_read_bytes=value)
                self.assertRaises(
                    ValueError, mp4_obj.load, MP4_WITH_TAGS,
                    max_read_bytes=value)

    def test_boolean_is_not_accepted_as_int(self):
        for value in (True, False):
            self.assertRaises(ValueError, File, FLAC_WITH_TAGS,
                              max_read_bytes=value)
            self.assertRaises(ValueError, FLAC, FLAC_WITH_TAGS,
                              max_read_bytes=value)
            self.assertRaises(ValueError, MP4, MP4_WITH_TAGS,
                              max_read_bytes=value)

    def test_zero_is_a_valid_budget(self):
        # 0 is accepted as an integer; the first read then exceeds it.
        self.assertRaises(ReadBudgetError, File, FLAC_WITH_TAGS,
                          max_read_bytes=0)
        self.assertRaises(ReadBudgetError, FLAC, FLAC_WITH_TAGS,
                          max_read_bytes=0)
        self.assertRaises(ReadBudgetError, MP4, MP4_WITH_TAGS,
                          max_read_bytes=0)

    def test_none_and_omitted_mean_no_limit(self):
        self.assertIsInstance(File(FLAC_WITH_TAGS), FLAC)
        self.assertIsInstance(File(FLAC_WITH_TAGS, max_read_bytes=None), FLAC)
        self.assertIsInstance(FLAC(FLAC_WITH_TAGS), FLAC)
        self.assertIsInstance(FLAC(FLAC_WITH_TAGS, max_read_bytes=None), FLAC)
        self.assertIsInstance(MP4(MP4_WITH_TAGS), MP4)
        self.assertIsInstance(MP4(MP4_WITH_TAGS, max_read_bytes=None), MP4)

        flac_obj = empty_flac()
        flac_obj.load(FLAC_WITH_TAGS)
        flac_obj.load(FLAC_WITH_TAGS, max_read_bytes=None)
        self.assertEqual(flac_obj.tags["title"], ["Silence"])

        mp4_obj = empty_mp4()
        mp4_obj.load(MP4_WITH_TAGS)
        mp4_obj.load(MP4_WITH_TAGS, max_read_bytes=None)
        self.assertEqual(mp4_obj.tags["\xa9ART"], ["Test Artist"])


class TestBudgetedParsingResults(TestCase):

    BIG = BIG_BUDGET

    def test_flac_budgeted_matches_unbudgeted(self):
        baseline = FLAC(FLAC_WITH_TAGS)

        via_ctor = FLAC(FLAC_WITH_TAGS, max_read_bytes=self.BIG)
        via_file = File(FLAC_WITH_TAGS, max_read_bytes=self.BIG)
        via_load = empty_flac()
        via_load.load(FLAC_WITH_TAGS, max_read_bytes=self.BIG)
        via_stream = FLAC(BytesIO(fixture_bytes(FLAC_WITH_TAGS)),
                          max_read_bytes=self.BIG)

        for audio in (via_ctor, via_file, via_load, via_stream):
            self.assertIsInstance(audio, FLAC)
            self.assertEqual(audio.tags.as_dict(), baseline.tags.as_dict())
            self.assertEqual(audio.info, baseline.info)
            self.assertEqual(
                [bytes(picture.data) for picture in audio.pictures],
                [bytes(picture.data) for picture in baseline.pictures])
            self.assertEqual(
                [(p.mime, p.type, p.desc) for p in audio.pictures],
                [(p.mime, p.type, p.desc) for p in baseline.pictures])
            self.assertIsNotNone(audio.cuesheet)
            self.assertIsNotNone(audio.seektable)
            self.assertEqual(
                [(sp.first_sample, sp.byte_offset, sp.num_samples)
                 for sp in audio.seektable.seekpoints],
                [(sp.first_sample, sp.byte_offset, sp.num_samples)
                 for sp in baseline.seektable.seekpoints])

    def test_flac_no_tags_fixture(self):
        audio = FLAC(FLAC_NO_TAGS, max_read_bytes=self.BIG)
        self.assertIsNone(audio.tags)
        self.assertEqual(audio.pictures, [])
        self.assertIsNone(audio.cuesheet)
        self.assertIsNone(audio.seektable)
        self.assertEqual(audio.info.sample_rate, 44100)
        detected = File(FLAC_NO_TAGS, max_read_bytes=self.BIG)
        self.assertIsInstance(detected, FLAC)

    def test_mp4_budgeted_matches_unbudgeted(self):
        baseline = MP4(MP4_WITH_TAGS)

        via_ctor = MP4(MP4_WITH_TAGS, max_read_bytes=self.BIG)
        via_file = File(MP4_WITH_TAGS, max_read_bytes=self.BIG)
        via_load = empty_mp4()
        via_load.load(MP4_WITH_TAGS, max_read_bytes=self.BIG)
        via_stream = MP4(BytesIO(fixture_bytes(MP4_WITH_TAGS)),
                         max_read_bytes=self.BIG)

        for audio in (via_ctor, via_file, via_load, via_stream):
            self.assertIsInstance(audio, MP4)
            self.assertEqual(list(audio.tags.keys()),
                             list(baseline.tags.keys()))
            self.assertEqual(audio.tags["\xa9ART"], baseline.tags["\xa9ART"])
            self.assertEqual(
                [bytes(cover) for cover in audio.tags["covr"]],
                [bytes(cover) for cover in baseline.tags["covr"]])
            self.assertEqual(audio.info.sample_rate,
                             baseline.info.sample_rate)
            self.assertEqual(audio.info.codec, baseline.info.codec)
            self.assertAlmostEqual(audio.info.length, baseline.info.length)

    def test_mp4_chapters_budgeted(self):
        baseline = MP4(MP4_WITH_CHAPTERS)
        audio = MP4(MP4_WITH_CHAPTERS, max_read_bytes=self.BIG)
        detected = File(MP4_WITH_CHAPTERS, max_read_bytes=self.BIG)
        for obj in (audio, detected):
            self.assertIsInstance(obj, MP4)
            self.assertEqual(len(obj.chapters), len(baseline.chapters))
            self.assertEqual(
                [(chapter.start, chapter.title) for chapter in obj.chapters],
                [(chapter.start, chapter.title)
                 for chapter in baseline.chapters])

    def test_exact_budget_boundary_flac(self):
        n = minimal_budget(
            lambda budget: FLAC(FLAC_WITH_TAGS, max_read_bytes=budget),
            os.path.getsize(FLAC_WITH_TAGS))
        # The measured minimum for this fixture is 4186 source bytes.
        self.assertEqual(n, 4186)
        exact = FLAC(FLAC_WITH_TAGS, max_read_bytes=n)
        self.assertEqual(exact.tags["title"], ["Silence"])
        self.assertEqual(len(exact.pictures), 1)
        self.assertRaises(
            ReadBudgetError, FLAC, FLAC_WITH_TAGS, max_read_bytes=n - 1)

        n_file = minimal_budget(
            lambda budget: File(FLAC_WITH_TAGS, max_read_bytes=budget),
            os.path.getsize(FLAC_WITH_TAGS))
        self.assertEqual(n_file, n)
        self.assertIsInstance(
            File(FLAC_WITH_TAGS, max_read_bytes=n_file), FLAC)
        self.assertRaises(
            ReadBudgetError, File, FLAC_WITH_TAGS, max_read_bytes=n_file - 1)

    def test_exact_budget_boundary_mp4(self):
        n = minimal_budget(
            lambda budget: MP4(MP4_WITH_TAGS, max_read_bytes=budget),
            os.path.getsize(MP4_WITH_TAGS))
        self.assertEqual(n, 980)
        exact = MP4(MP4_WITH_TAGS, max_read_bytes=n)
        self.assertEqual(len(exact.tags["covr"]), 2)
        self.assertRaises(
            ReadBudgetError, MP4, MP4_WITH_TAGS, max_read_bytes=n - 1)

        n_file = minimal_budget(
            lambda budget: File(MP4_WITH_TAGS, max_read_bytes=budget),
            os.path.getsize(MP4_WITH_TAGS))
        # The 128-byte detection prefix is fetched once and counted too.
        self.assertEqual(n_file, 1092)
        detected = File(MP4_WITH_TAGS, max_read_bytes=n_file)
        self.assertIsInstance(detected, MP4)
        self.assertEqual(len(detected.tags["covr"]), 2)
        self.assertRaises(
            ReadBudgetError, File, MP4_WITH_TAGS, max_read_bytes=n_file - 1)

    def test_budget_never_exceeds_bytes_fetched_from_source(self):
        cases = [
            (FLAC_WITH_TAGS, FLAC),
            (FLAC_NO_TAGS, FLAC),
            (MP4_WITH_TAGS, MP4),
            (MP4_NO_TAGS, MP4),
            (MP4_WITH_CHAPTERS, MP4),
        ]
        budgets = [0, 1, 2, 3, 7, 16, 31, 63, 127, 128, 255, 256,
                   511, 512, 1024, 4096, self.BIG]
        for path, Kind in cases:
            data = fixture_bytes(path)
            for budget in budgets:
                stream = TrackingStream(data)
                try:
                    Kind(stream, max_read_bytes=budget)
                except ReadBudgetError:
                    pass
                self.assertLessEqual(
                    stream.read_at_most_total(), budget,
                    msg="%s budget=%d fetched=%d" % (
                        path, budget, stream.read_at_most_total()))

                stream_file = TrackingStream(data)
                try:
                    File(stream_file, max_read_bytes=budget)
                except ReadBudgetError:
                    pass
                self.assertLessEqual(
                    stream_file.read_at_most_total(), budget,
                    msg="File %s budget=%d fetched=%d" % (
                        path, budget, stream_file.read_at_most_total()))

    def test_same_offset_is_fetched_once(self):
        for path, Kind in ((FLAC_WITH_TAGS, FLAC), (MP4_WITH_TAGS, MP4),
                           (MP4_WITH_CHAPTERS, MP4)):
            data = fixture_bytes(path)

            stream = TrackingStream(data)
            Kind(stream, max_read_bytes=self.BIG)
            clean, overlap = disjoint_ranges(stream.ranges)
            self.assertTrue(clean, msg="overlapping ranges: %r" % (overlap,))

            stream_file = TrackingStream(data)
            File(stream_file, max_read_bytes=self.BIG)
            clean, overlap = disjoint_ranges(stream_file.ranges)
            self.assertTrue(clean, msg="File overlapping ranges: %r"
                            % (overlap,))

        # The 128-byte detection prefix is fetched as one range and the
        # parser reuses it instead of reading the same offsets again.
        stream = TrackingStream(fixture_bytes(MP4_WITH_TAGS))
        File(stream, max_read_bytes=self.BIG)
        self.assertIn((0, 128), stream.ranges)
        for start, end in stream.ranges:
            if (start, end) != (0, 128):
                self.assertFalse(start < 128 and end > 0,
                                 msg="prefix offset re-read: %r"
                                     % ((start, end),))


class TestFileBudgetOptions(TestCase):

    def test_default_options_restricted_to_flac_and_mp4(self):
        self.assertIsInstance(
            File(FLAC_WITH_TAGS, max_read_bytes=BIG_BUDGET), FLAC)
        self.assertIsInstance(
            File(MP4_WITH_TAGS, max_read_bytes=BIG_BUDGET), MP4)
        self.assertIsInstance(
            File(MP4_WITH_CHAPTERS, max_read_bytes=BIG_BUDGET), MP4)

    def test_explicit_allowed_option_sequences(self):
        self.assertIsInstance(
            File(FLAC_WITH_TAGS, options=[FLAC], max_read_bytes=BIG_BUDGET),
            FLAC)
        self.assertIsInstance(
            File(MP4_WITH_TAGS, options=[MP4], max_read_bytes=BIG_BUDGET),
            MP4)
        self.assertIsInstance(
            File(FLAC_WITH_TAGS, options=(FLAC, MP4),
                 max_read_bytes=BIG_BUDGET), FLAC)
        # Restricting to the wrong class yields "not recognized".
        self.assertIsNone(
            File(FLAC_WITH_TAGS, options=[MP4], max_read_bytes=BIG_BUDGET))
        self.assertIsNone(
            File(MP4_WITH_TAGS, options=[FLAC], max_read_bytes=BIG_BUDGET))

    def test_other_classes_in_options_raise_value_error(self):
        bad_options = [
            [MP3],
            [FLAC, MP3],
            [MP4, MP3],
            [object()],
            [FLAC, object()],
        ]
        for options in bad_options:
            with self.subTest(options=options):
                self.assertRaises(
                    ValueError, File, FLAC_WITH_TAGS,
                    options=options, max_read_bytes=BIG_BUDGET)

    def test_empty_options_returns_none(self):
        self.assertIsNone(
            File(FLAC_WITH_TAGS, options=[], max_read_bytes=BIG_BUDGET))

    def test_unrecognized_file_returns_none(self):
        self.assertIsNone(File(MP3_FIXTURE, max_read_bytes=BIG_BUDGET))

    def test_options_without_budget_keep_all_formats(self):
        self.assertIsInstance(File(MP3_FIXTURE, options=[MP3]), MP3)
        self.assertIsInstance(File(FLAC_WITH_TAGS, options=[FLAC]), FLAC)
        # The full default detection still works without a budget.
        self.assertIsInstance(File(MP3_FIXTURE), MP3)


class TestBorrowedStreams(TestCase):

    def _check_restore(self, path, Kind):
        data = fixture_bytes(path)
        for start_pos in (0, 17, 4096):
            stream = BytesIO(data)
            stream.seek(start_pos)
            audio = Kind(stream, max_read_bytes=BIG_BUDGET)
            self.assertEqual(stream.tell(), start_pos)
            # The stream is still open and usable.
            self.assertEqual(stream.read(0), b"")
            self.assertTrue(audio is not None)

            failing = BytesIO(data)
            failing.seek(start_pos)
            self.assertRaises(
                ReadBudgetError, Kind, failing, max_read_bytes=1)
            self.assertEqual(failing.tell(), start_pos)
            self.assertEqual(failing.read(0), b"")

    def test_flac_stream_position_restored(self):
        self._check_restore(FLAC_WITH_TAGS, FLAC)

    def test_mp4_stream_position_restored(self):
        self._check_restore(MP4_WITH_TAGS, MP4)
        self._check_restore(MP4_WITH_CHAPTERS, MP4)

    def test_file_stream_position_restored(self):
        for path in (FLAC_WITH_TAGS, MP4_WITH_TAGS):
            data = fixture_bytes(path)
            for start_pos in (0, 333):
                stream = BytesIO(data)
                stream.seek(start_pos)
                result = File(stream, max_read_bytes=BIG_BUDGET)
                self.assertIsNotNone(result)
                self.assertEqual(stream.tell(), start_pos)
                self.assertEqual(stream.read(0), b"")

                failing = BytesIO(data)
                failing.seek(start_pos)
                self.assertRaises(
                    ReadBudgetError, File, failing, max_read_bytes=1)
                self.assertEqual(failing.tell(), start_pos)
                self.assertEqual(failing.read(0), b"")

    def test_stream_is_parsed_from_beginning(self):
        # A stream positioned away from zero still parses the whole file
        # and yields the same tags as a from-zero load.
        stream = BytesIO(fixture_bytes(FLAC_WITH_TAGS))
        stream.seek(999)
        audio = FLAC(stream, max_read_bytes=BIG_BUDGET)
        self.assertEqual(audio.tags["title"], ["Silence"])
        self.assertEqual(stream.tell(), 999)

        stream = BytesIO(fixture_bytes(MP4_WITH_CHAPTERS))
        stream.seek(1234)
        audio = MP4(stream, max_read_bytes=BIG_BUDGET)
        self.assertEqual(audio.chapters[0].title, "Chapter 1")
        self.assertEqual(stream.tell(), 1234)


class TestAtomicReload(TestCase):

    def test_flac_failed_reload_preserves_previous_state(self):
        audio = FLAC(FLAC_WITH_TAGS, max_read_bytes=BIG_BUDGET)
        tags = audio.tags
        blocks = audio.metadata_blocks
        picture = audio.pictures[0]
        info = audio.info
        picture_data = bytes(picture.data)

        self.assertRaises(
            ReadBudgetError, audio.load, FLAC_WITH_TAGS, max_read_bytes=1)

        self.assertIs(audio.tags, tags)
        self.assertIs(audio.metadata_blocks, blocks)
        self.assertIs(audio.pictures[0], picture)
        self.assertIs(audio.info, info)
        self.assertEqual(audio.filename, FLAC_WITH_TAGS)
        self.assertEqual(audio.tags["title"], ["Silence"])
        self.assertEqual(bytes(audio.pictures[0].data), picture_data)

    def test_flac_cross_source_failure_preserves_association(self):
        audio = FLAC(FLAC_WITH_TAGS, max_read_bytes=BIG_BUDGET)
        self.assertRaises(
            ReadBudgetError, audio.load, MP4_WITH_TAGS, max_read_bytes=1)
        self.assertEqual(audio.filename, FLAC_WITH_TAGS)
        self.assertEqual(audio.tags["title"], ["Silence"])
        self.assertEqual(len(audio.pictures), 1)

        # Each call starts from its own fresh quota.
        audio.load(FLAC_WITH_TAGS, max_read_bytes=BIG_BUDGET)
        self.assertEqual(audio.filename, FLAC_WITH_TAGS)
        self.assertEqual(audio.tags["title"], ["Silence"])
        self.assertEqual(len(audio.pictures), 1)

    def test_mp4_failed_reload_preserves_tags_and_covers(self):
        audio = MP4(MP4_WITH_TAGS, max_read_bytes=BIG_BUDGET)
        tags = audio.tags
        info = audio.info
        covers = [bytes(cover) for cover in audio.tags["covr"]]
        titles = list(audio.tags.keys())

        self.assertRaises(
            ReadBudgetError, audio.load, MP4_WITH_TAGS, max_read_bytes=1)

        self.assertIs(audio.tags, tags)
        self.assertIs(audio.info, info)
        self.assertEqual(list(audio.tags.keys()), titles)
        self.assertEqual(
            [bytes(cover) for cover in audio.tags["covr"]], covers)
        self.assertEqual(audio.filename, MP4_WITH_TAGS)

    def test_mp4_failed_reload_preserves_chapters(self):
        audio = MP4(MP4_WITH_CHAPTERS, max_read_bytes=BIG_BUDGET)
        chapters = audio.chapters
        chapter = audio.chapters[0]
        start = chapter.start
        title = chapter.title

        self.assertRaises(
            ReadBudgetError, audio.load, MP4_WITH_CHAPTERS,
            max_read_bytes=1)

        self.assertIs(audio.chapters, chapters)
        self.assertEqual(audio.chapters[0].start, start)
        self.assertEqual(audio.chapters[0].title, title)
        self.assertEqual(audio.filename, MP4_WITH_CHAPTERS)

    def test_format_error_reload_preserves_state(self):
        flac_audio = FLAC(FLAC_WITH_TAGS, max_read_bytes=BIG_BUDGET)
        self.assertRaises(
            MutagenError, flac_audio.load, MP3_FIXTURE,
            max_read_bytes=BIG_BUDGET)
        self.assertEqual(flac_audio.filename, FLAC_WITH_TAGS)
        self.assertEqual(flac_audio.tags["title"], ["Silence"])
        self.assertEqual(len(flac_audio.pictures), 1)

        mp4_audio = MP4(MP4_WITH_CHAPTERS, max_read_bytes=BIG_BUDGET)
        self.assertRaises(
            MutagenError, mp4_audio.load, FLAC_WITH_TAGS,
            max_read_bytes=BIG_BUDGET)
        self.assertEqual(mp4_audio.filename, MP4_WITH_CHAPTERS)
        self.assertEqual(mp4_audio.chapters[0].title, "Chapter 1")

    def test_repeated_calls_use_independent_budgets(self):
        audio = FLAC(FLAC_WITH_TAGS)
        self.assertRaises(
            ReadBudgetError, audio.load, FLAC_WITH_TAGS, max_read_bytes=1)
        self.assertRaises(
            ReadBudgetError, audio.load, FLAC_WITH_TAGS, max_read_bytes=0)
        # A generous call after failures works and commits fresh state.
        audio.load(FLAC_WITH_TAGS, max_read_bytes=BIG_BUDGET)
        self.assertEqual(audio.tags["title"], ["Silence"])
        # A later tight call fails again without affecting the good state.
        self.assertRaises(
            ReadBudgetError, audio.load, FLAC_WITH_TAGS, max_read_bytes=1)
        self.assertEqual(audio.tags["title"], ["Silence"])
        self.assertEqual(len(audio.pictures), 1)
