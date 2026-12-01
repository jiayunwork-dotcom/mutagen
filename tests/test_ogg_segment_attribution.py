
import os
import shutil
import tempfile

from tests import TestCase, DATA_DIR
from tests.test_tools import _TTools
from mutagen.ogg import (
    OggPage, OggSegmentTracker, parse_segments, error as OggError)
from mutagen.oggvorbis import OggVorbis, OggVorbisHeaderError, \
    delete as vorbis_delete
from mutagen.oggopus import OggOpus, OggOpusHeaderError, \
    delete as opus_delete


MULTIPAGE_COMMENT = os.path.join(DATA_DIR, "multipagecomment.ogg")
MULTIPAGE_SETUP = os.path.join(DATA_DIR, "multipage-setup.ogg")
EXAMPLE_OPUS = os.path.join(DATA_DIR, "example.opus")

VORBIS_SERIAL = 1002429366
SETUP_SERIAL = 1806412655
OPUS_SERIAL = 1374109903

VORBIS_FIRST_LAST_POS = 162496
VORBIS_RATE = 44100
SETUP_LAST_POS = 182080
OPUS_LAST_POS = 610561


def read_pages(filename):
    pages = []
    with open(filename, "rb") as fileobj:
        while True:
            try:
                pages.append(OggPage(fileobj))
            except EOFError:
                break
    return pages


def write_pages(filename, pages):
    with open(filename, "wb") as fileobj:
        for page in pages:
            fileobj.write(page.write())


def rewrite_serial(src, dst, serial):
    pages = read_pages(src)
    for page in pages:
        page.serial = serial
    write_pages(dst, pages)
    return dst


def concatenate(srcs, dst):
    with open(dst, "wb") as out:
        for src in srcs:
            with open(src, "rb") as inp:
                shutil.copyfileobj(inp, out)
    return dst


def segment_raw_blobs(filename):
    """Return [(segment, raw bytes)] using a single attribution pass."""
    data = open(filename, "rb").read()
    ranges = {}
    order = []
    with open(filename, "rb") as fileobj:
        tracker = OggSegmentTracker()
        while True:
            try:
                page = OggPage(fileobj)
            except EOFError:
                break
            segment = tracker.feed(page)
            if segment not in ranges:
                ranges[segment] = []
                order.append(segment)
            ranges[segment].append((page.offset, page.size))
        tracker.finish()
    return [(segment, b"".join(
        data[offset:offset + size] for offset, size in ranges[segment]))
        for segment in order]


class TOggSegmentAttribution(TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ogg-segments-")
        self.addCleanup(shutil.rmtree, self.tmpdir)

        self.setup_same = rewrite_serial(
            MULTIPAGE_SETUP,
            os.path.join(self.tmpdir, "setup-same-serial.ogg"),
            VORBIS_SERIAL)
        self.vorbis_same = concatenate(
            [MULTIPAGE_COMMENT, self.setup_same],
            os.path.join(self.tmpdir, "vorbis-same.ogg"))
        self.vorbis_distinct = concatenate(
            [MULTIPAGE_COMMENT, MULTIPAGE_SETUP],
            os.path.join(self.tmpdir, "vorbis-distinct.ogg"))
        self.opus_same = concatenate(
            [EXAMPLE_OPUS, EXAMPLE_OPUS],
            os.path.join(self.tmpdir, "opus-same.ogg"))

    def test_parse_same_serial_chain(self):
        with open(self.vorbis_same, "rb") as fileobj:
            segments = parse_segments(fileobj)
        self.assertEqual(len(segments), 2)
        self.assertEqual([s.serial for s in segments],
                         [VORBIS_SERIAL, VORBIS_SERIAL])
        self.assertEqual([s.occurrence for s in segments], [1, 2])
        self.assertTrue(all(s.complete for s in segments))
        self.assertEqual(len(segments[0].pages), 0)  # metadata only by default

    def test_parse_distinct_serial_chain(self):
        with open(self.vorbis_distinct, "rb") as fileobj:
            segments = parse_segments(fileobj)
        self.assertEqual([(s.serial, s.occurrence) for s in segments],
                         [(VORBIS_SERIAL, 1), (SETUP_SERIAL, 1)])
        self.assertTrue(all(s.complete for s in segments))

    def test_tracker_orphan_page(self):
        page = read_pages(MULTIPAGE_SETUP)[5]  # non-BOS page
        tracker = OggSegmentTracker()
        self.assertRaises(OggError, tracker.feed, page)

    def test_tracker_ambiguous_bos(self):
        pages = read_pages(MULTIPAGE_COMMENT)
        tracker = OggSegmentTracker()
        for page in pages[:5]:
            tracker.feed(page)
        bos = OggPage()
        bos.serial = VORBIS_SERIAL
        bos.first = True
        bos.packets = [b"\x01vorbis" + b"\x00" * 30]
        self.assertRaises(OggError, tracker.feed, bos)

    def test_tracker_unfinished(self):
        pages = read_pages(MULTIPAGE_COMMENT)[:10]
        tracker = OggSegmentTracker()
        for page in pages:
            tracker.feed(page)
        self.assertRaises(OggError, tracker.finish)

    def test_renumber_stop_at_last_scopes_to_segment(self):
        target = os.path.join(self.tmpdir, "renumber.ogg")
        shutil.copy(self.vorbis_same, target)
        original_segments = segment_raw_blobs(target)
        second_original = original_segments[1][1]

        with open(target, "r+b") as fileobj:
            fileobj.seek(0)
            OggPage.renumber(fileobj, VORBIS_SERIAL, 10,
                            stop_at_last=True)

        pages = read_pages(target)
        bos_indexes = [i for i, p in enumerate(pages) if p.first]
        first = pages[:bos_indexes[1]]
        second = pages[bos_indexes[1]:]
        # First segment renumbered starting at 10 ...
        self.assertEqual([p.sequence for p in first],
                         list(range(10, 10 + len(first))))
        # Later segment reusing the serial keeps its own numbering ...
        self.assertEqual([p.sequence for p in second],
                         list(range(len(second))))
        # ... and its bytes are untouched.
        self.assertEqual(segment_raw_blobs(target)[1][1], second_original)


class TOggVorbisSegment(TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ogg-vorbis-seg-")
        self.addCleanup(shutil.rmtree, self.tmpdir)
        self.setup_same = rewrite_serial(
            MULTIPAGE_SETUP,
            os.path.join(self.tmpdir, "setup-same.ogg"), VORBIS_SERIAL)
        self.chain = concatenate(
            [MULTIPAGE_COMMENT, self.setup_same],
            os.path.join(self.tmpdir, "vorbis-chain.ogg"))
        self.second_bytes = open(self.setup_same, "rb").read()

    def test_reads_first_segment_tags_and_length(self):
        audio = OggVorbis(self.chain)
        self.assertAlmostEqual(
            audio.info.length, VORBIS_FIRST_LAST_POS / float(VORBIS_RATE),
            places=9)
        self.assertEqual(audio.info.serial, VORBIS_SERIAL)
        self.assertIn("big", audio.tags)
        self.assertIn("bigger", audio.tags)
        self.assertEqual(audio.tags["big"][0], "foobar" * 10000)
        self.assertEqual(audio.tags["bigger"][0], "quuxbaz" * 10000)

    def test_save_only_changes_first_segment(self):
        copy = os.path.join(self.tmpdir, "save.ogg")
        shutil.copy(self.chain, copy)
        audio = OggVorbis(copy)
        audio["NEWTAG"] = ["hello-world"]
        audio.save()

        blobs = segment_raw_blobs(copy)
        self.assertEqual(len(blobs), 2)
        # The later segment reusing the serial is byte-for-byte intact.
        self.assertEqual(blobs[1][1], self.second_bytes)

        pages = read_pages(copy)
        bos_indexes = [i for i, p in enumerate(pages) if p.first]
        second = pages[bos_indexes[1]:]
        self.assertEqual([p.sequence for p in second],
                         list(range(len(second))))
        self.assertTrue(second[-1].last)

        reloaded = OggVorbis(copy)
        self.assertEqual(reloaded["NEWTAG"], ["hello-world"])
        self.assertEqual(reloaded.tags["big"][0], "foobar" * 10000)
        self.assertAlmostEqual(
            reloaded.info.length,
            VORBIS_FIRST_LAST_POS / float(VORBIS_RATE), places=9)
        with open(copy, "rb") as fileobj:
            self.assertEqual(len(parse_segments(fileobj)), 2)

    def test_delete_only_changes_first_segment(self):
        copy = os.path.join(self.tmpdir, "delete.ogg")
        shutil.copy(self.chain, copy)
        OggVorbis(copy).delete()

        blobs = segment_raw_blobs(copy)
        self.assertEqual(blobs[1][1], self.second_bytes)
        audio = OggVorbis(copy)
        self.assertNotIn("big", audio.tags)
        self.assertAlmostEqual(
            audio.info.length,
            VORBIS_FIRST_LAST_POS / float(VORBIS_RATE), places=9)

    def test_module_delete_preserves_later_segment(self):
        copy = os.path.join(self.tmpdir, "mod-delete.ogg")
        shutil.copy(self.chain, copy)
        vorbis_delete(copy)
        self.assertEqual(segment_raw_blobs(copy)[1][1], self.second_bytes)

    def _bad_chain(self, name, pages):
        path = os.path.join(self.tmpdir, name)
        write_pages(path, pages)
        return path

    def test_unfinished_target_raises_and_preserves_bytes(self):
        chain_pages = read_pages(self.chain)
        path = self._bad_chain("unfinished.ogg", chain_pages[:10])
        original = open(path, "rb").read()
        self.assertRaises(OggVorbisHeaderError, OggVorbis, path)
        self.assertEqual(open(path, "rb").read(), original)
        self.assertRaises(OggVorbisHeaderError, vorbis_delete, path)
        self.assertEqual(open(path, "rb").read(), original)

    def test_ambiguous_target_raises_and_preserves_bytes(self):
        chain_pages = read_pages(self.chain)
        ambiguous = chain_pages[:5]
        bos = OggPage()
        bos.serial = VORBIS_SERIAL
        bos.first = True
        bos.packets = [b"\x01vorbis" + b"\x00" * 30]
        ambiguous = ambiguous + [bos]
        path = self._bad_chain("ambiguous.ogg", ambiguous)
        original = open(path, "rb").read()
        self.assertRaises(OggVorbisHeaderError, OggVorbis, path)
        self.assertEqual(open(path, "rb").read(), original)
        self.assertRaises(OggVorbisHeaderError, vorbis_delete, path)
        self.assertEqual(open(path, "rb").read(), original)


class TOggOpusSegment(TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ogg-opus-seg-")
        self.addCleanup(shutil.rmtree, self.tmpdir)
        self.chain = concatenate(
            [EXAMPLE_OPUS, EXAMPLE_OPUS],
            os.path.join(self.tmpdir, "opus-chain.ogg"))
        self.first_bytes = open(EXAMPLE_OPUS, "rb").read()

    def test_reads_first_segment_length(self):
        import struct
        first_page = read_pages(EXAMPLE_OPUS)[0]
        pre_skip = struct.unpack("<H", first_page.packets[0][10:12])[0]
        audio = OggOpus(self.chain)
        self.assertAlmostEqual(
            audio.info.length,
            (OPUS_LAST_POS - pre_skip) / float(48000), places=9)
        self.assertEqual(audio.info.channels, 1)
        self.assertTrue(audio.tags.vendor.startswith("libopus"))

    def test_save_preserves_later_segment(self):
        copy = os.path.join(self.tmpdir, "opus-save.ogg")
        shutil.copy(self.chain, copy)
        audio = OggOpus(copy)
        audio["FOO"] = ["BAR"]
        audio.save()

        blobs = segment_raw_blobs(copy)
        self.assertEqual(len(blobs), 2)
        self.assertEqual(blobs[1][1], self.first_bytes)
        reloaded = OggOpus(copy)
        self.assertEqual(reloaded["FOO"], ["BAR"])
        with open(copy, "rb") as fileobj:
            self.assertEqual(len(parse_segments(fileobj)), 2)

    def test_delete_preserves_later_segment(self):
        copy = os.path.join(self.tmpdir, "opus-delete.ogg")
        shutil.copy(self.chain, copy)
        OggOpus(copy).delete()
        self.assertEqual(segment_raw_blobs(copy)[1][1], self.first_bytes)
        self.assertNotIn("FOO", OggOpus(copy).tags)

    def test_unfinished_and_ambiguous_raise(self):
        pages = read_pages(self.chain)
        unfinished = os.path.join(self.tmpdir, "opus-unfin.ogg")
        write_pages(unfinished, pages[:10])
        original = open(unfinished, "rb").read()
        self.assertRaises(OggOpusHeaderError, OggOpus, unfinished)
        self.assertEqual(open(unfinished, "rb").read(), original)
        self.assertRaises(OggOpusHeaderError, opus_delete, unfinished)
        self.assertEqual(open(unfinished, "rb").read(), original)

        ambiguous_pages = pages[:5]
        bos = OggPage()
        bos.serial = OPUS_SERIAL
        bos.first = True
        bos.packets = [b"OpusHead\x01\x01" + b"\x00" * 9]
        ambiguous = os.path.join(self.tmpdir, "opus-amb.ogg")
        write_pages(ambiguous, ambiguous_pages + [bos])
        original_amb = open(ambiguous, "rb").read()
        self.assertRaises(OggOpusHeaderError, OggOpus, ambiguous)
        self.assertEqual(open(ambiguous, "rb").read(), original_amb)
        self.assertRaises(OggOpusHeaderError, opus_delete, ambiguous)
        self.assertEqual(open(ambiguous, "rb").read(), original_amb)


class TMoggSplitSegments(_TTools):

    TOOL_NAME = u"moggsplit"

    def setUp(self):
        super(TMoggSplitSegments, self).setUp()
        self.tmpdir = tempfile.mkdtemp(prefix="mogg-segments-")
        self.addCleanup(shutil.rmtree, self.tmpdir)
        self.setup_same = rewrite_serial(
            MULTIPAGE_SETUP,
            os.path.join(self.tmpdir, "setup-same.ogg"), VORBIS_SERIAL)
        self.vorbis_same = concatenate(
            [MULTIPAGE_COMMENT, self.setup_same],
            os.path.join(self.tmpdir, "chain.ogg"))
        self.vorbis_same_bytes = open(self.vorbis_same, "rb").read()
        self.opus_same = concatenate(
            [EXAMPLE_OPUS, EXAMPLE_OPUS],
            os.path.join(self.tmpdir, "opus-chain.ogg"))

    def _chdir(self):
        old = os.getcwd()
        os.chdir(self.tmpdir)
        self.addCleanup(os.chdir, old)

    def test_default_names_for_serial_reuse(self):
        self._chdir()
        rc, out = self.call(self.vorbis_same)
        self.assertEqual(rc, 0, out)
        first = os.path.join(
            self.tmpdir, "chain-%d.ogg" % VORBIS_SERIAL)
        second = os.path.join(
            self.tmpdir, "chain-%d-2.ogg" % VORBIS_SERIAL)
        self.assertTrue(os.path.exists(first))
        self.assertTrue(os.path.exists(second))
        self.assertEqual(open(first, "rb").read(),
                         open(MULTIPAGE_COMMENT, "rb").read())
        self.assertEqual(open(second, "rb").read(),
                         open(self.setup_same, "rb").read())
        audio = OggVorbis(first)
        self.assertEqual(audio.tags["big"][0], "foobar" * 10000)
        self.assertAlmostEqual(
            audio.info.length,
            VORBIS_FIRST_LAST_POS / float(VORBIS_RATE), places=9)
        self.assertAlmostEqual(
            OggVorbis(second).info.length,
            SETUP_LAST_POS / float(VORBIS_RATE), places=9)

    def test_occurrence_pattern(self):
        outdir = os.path.join(self.tmpdir, "out")
        os.mkdir(outdir)
        pattern = os.path.join(
            outdir, "%(base)s-%(stream)d-%(occurrence)d.%(ext)s")
        rc, out = self.call("--pattern", pattern, self.opus_same)
        self.assertEqual(rc, 0, out)
        first = os.path.join(
            outdir, "opus-chain-%d-1.ogg" % OPUS_SERIAL)
        second = os.path.join(
            outdir, "opus-chain-%d-2.ogg" % OPUS_SERIAL)
        self.assertTrue(os.path.exists(first))
        self.assertTrue(os.path.exists(second))
        self.assertEqual(open(first, "rb").read(),
                         open(EXAMPLE_OPUS, "rb").read())
        self.assertEqual(open(second, "rb").read(),
                         open(EXAMPLE_OPUS, "rb").read())

    def test_m3u_lists_names_in_bos_order(self):
        self._chdir()
        rc, out = self.call("--m3u", self.vorbis_same)
        self.assertEqual(rc, 0, out)
        m3u = os.path.join(self.tmpdir, "chain.m3u")
        self.assertTrue(os.path.exists(m3u))
        lines = [line for line in open(m3u).read().splitlines() if line]
        self.assertEqual(lines, [
            "chain-%d.ogg" % VORBIS_SERIAL,
            "chain-%d-2.ogg" % VORBIS_SERIAL])
        for line in lines:
            self.assertTrue(os.path.exists(os.path.join(self.tmpdir, line)))

    def test_legacy_distinct_serials_unchanged(self):
        pattern = os.path.join(self.tmpdir, "%(stream)d.%(ext)s")
        distinct = concatenate(
            [MULTIPAGE_COMMENT, MULTIPAGE_SETUP],
            os.path.join(self.tmpdir, "distinct.ogg"))
        rc, out = self.call("--pattern", pattern, distinct)
        self.assertEqual(rc, 0, out)
        for serial in (VORBIS_SERIAL, SETUP_SERIAL):
            self.assertTrue(os.path.exists(
                os.path.join(self.tmpdir, "%d.ogg" % serial)))
        self.assertFalse(os.path.exists(
            os.path.join(self.tmpdir, "%d-2.ogg" % VORBIS_SERIAL)))

    def test_collision_exits_one_and_leaves_nothing(self):
        target = os.path.join(self.tmpdir, "collide.ogg")
        rc, out = self.call("--pattern", target, self.vorbis_same)
        self.assertEqual(rc, 1)
        self.assertFalse(os.path.exists(target))
        self.assertEqual(
            sorted(os.listdir(self.tmpdir)),
            sorted(["setup-same.ogg", "chain.ogg", "opus-chain.ogg"]))
        self.assertEqual(open(self.vorbis_same, "rb").read(),
                         self.vorbis_same_bytes)

    def test_unfinished_input_exits_one_without_outputs(self):
        chain_pages = read_pages(self.vorbis_same)
        bos = [i for i, p in enumerate(chain_pages) if p.first][1]
        trunc = os.path.join(self.tmpdir, "trunc.ogg")
        write_pages(trunc, chain_pages[:bos] + chain_pages[bos:bos + 3])
        original = open(trunc, "rb").read()
        self._chdir()
        rc, out = self.call("--m3u", trunc)
        self.assertEqual(rc, 1)
        self.assertEqual(open(trunc, "rb").read(), original)
        self.assertFalse(os.path.exists(os.path.join(self.tmpdir, "trunc.m3u")))
        self.assertEqual(
            [f for f in os.listdir(self.tmpdir)
             if f.endswith(".ogg") and f != "trunc.ogg"
             and f not in ("chain.ogg", "setup-same.ogg", "opus-chain.ogg")],
            [])

    def test_orphan_page_exits_one(self):
        orphan = os.path.join(self.tmpdir, "orphan.ogg")
        write_pages(orphan, [read_pages(MULTIPAGE_SETUP)[5]])
        original = open(orphan, "rb").read()
        rc, out = self.call(orphan)
        self.assertEqual(rc, 1)
        self.assertEqual(open(orphan, "rb").read(), original)
        self.assertIn("orphan.ogg", os.listdir(self.tmpdir))

    def test_ambiguous_bos_exits_one(self):
        pages = read_pages(MULTIPAGE_COMMENT)[:5]
        bos = OggPage()
        bos.serial = VORBIS_SERIAL
        bos.first = True
        bos.packets = [b"\x01vorbis" + b"\x00" * 30]
        ambiguous = os.path.join(self.tmpdir, "ambiguous.ogg")
        write_pages(ambiguous, pages + [bos])
        original = open(ambiguous, "rb").read()
        rc, out = self.call(ambiguous)
        self.assertEqual(rc, 1)
        self.assertEqual(open(ambiguous, "rb").read(), original)
        self.assertEqual(
            [f for f in os.listdir(self.tmpdir) if f == "ambiguous.ogg"],
            ["ambiguous.ogg"])
