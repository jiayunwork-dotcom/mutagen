# Copyright 2006 Joe Wreschnig
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""Split a multiplexed/chained Ogg file into its component parts.

Pages are grouped into logical stream *segments*. A segment starts at
the BOS page of a serial number and ends at the matching EOS page,
both included; pages of different serials may interleave. After a
segment ended the same serial may be reused for another segment, which
is numbered with an increasing occurrence count.
"""

import os
import sys

import mutagen.ogg

from mutagen.ogg import OggPage, OggSegmentTracker, error as OggError
from ._util import SignalHandler, OptionParser


_sig = SignalHandler()


class MoggSplitError(Exception):
    """A single input cannot be split safely."""


def default_filename(base, serial, ext, occurrence):
    """Default output name for a segment.

    The first segment of a serial keeps ``BASE-SERIAL.EXT``; later
    segments reusing the serial are named
    ``BASE-SERIAL-OCCURRENCE.EXT``.
    """

    if occurrence == 1:
        return "%s-%d.%s" % (base, serial, ext)
    return "%s-%d-%d.%s" % (base, serial, occurrence, ext)


def format_filename(pattern, base, serial, ext, occurrence):
    """Format ``pattern`` with the available naming variables."""

    try:
        return pattern % {
            "base": base,
            "stream": serial,
            "ext": ext,
            "occurrence": occurrence,
        }
    except (KeyError, TypeError, ValueError) as e:
        raise MoggSplitError(
            "invalid --pattern %r: %s" % (pattern, e))


def _resolve_path(path):
    return os.path.normcase(os.path.abspath(path))


def plan_input(filename, pattern, extension, m3u):
    """Read the whole input and determine the output plan.

    This is the validation pass: every page must belong to a BOS..EOS
    segment, ambiguous serial reuse is rejected, all segments must be
    finished and all output paths must be distinct. No output files are
    created here.

    Returns a list of ``(segment, output_filename)`` tuples in BOS
    order and the playlist filename (or None).
    """

    base = os.path.splitext(os.path.basename(filename))[0]

    tracker = OggSegmentTracker()
    with open(filename, "rb") as fileobj:
        while True:
            try:
                page = OggPage(fileobj)
            except EOFError:
                break
            tracker.feed(page)
    # Raises OggError if any segment lacks an EOS page.
    segments = tracker.finish()

    plan = []
    seen_paths = {}
    input_path = _resolve_path(filename)

    for segment in segments:
        if pattern is None:
            out_name = default_filename(
                base, segment.serial, extension, segment.occurrence)
        else:
            out_name = format_filename(
                pattern, base, segment.serial, extension,
                segment.occurrence)

        if not out_name:
            raise MoggSplitError("output pattern produced an empty filename")

        resolved = _resolve_path(out_name)
        if resolved == input_path:
            raise MoggSplitError(
                "output file %r is the same as the input file" % out_name)
        if resolved in seen_paths:
            raise MoggSplitError(
                "output path %r is used by both serial %d occurrence %d "
                "and serial %d occurrence %d" % (
                    out_name, seen_paths[resolved][0],
                    seen_paths[resolved][1], segment.serial,
                    segment.occurrence))
        seen_paths[resolved] = (segment.serial, segment.occurrence)
        plan.append((segment, out_name))

    m3u_name = None
    if m3u:
        # Preserve the historical location/name: BASE.M3U in the
        # current working directory.
        m3u_name = base + ".m3u"
        m3u_resolved = _resolve_path(m3u_name)
        if m3u_resolved == input_path:
            raise MoggSplitError(
                "playlist %r is the same as the input file" % m3u_name)
        if m3u_resolved in seen_paths:
            raise MoggSplitError(
                "playlist path %r collides with a stream output" % m3u_name)
        seen_paths[m3u_resolved] = ("m3u", 0)

    return plan, m3u_name


def write_outputs(filename, plan, m3u_name):
    """Stream the input a second time and copy each segment's pages.

    Pages are copied as their raw bytes in input order; the whole
    input is never held in memory. Output files are only opened after
    :func:`plan_input` confirmed the attribution.
    """

    handles = {}
    created = []
    m3u_file = None
    try:
        if m3u_name is not None:
            m3u_file = open(m3u_name, "w")
            created.append(m3u_name)
            # List the actual file names in BOS order.
            for _segment, out_name in plan:
                m3u_file.write(out_name + "\r\n")
            m3u_file.close()
            m3u_file = None

        for segment, out_name in plan:
            handle = open(out_name, "wb")
            handles[(segment.serial, segment.occurrence)] = handle
            created.append(out_name)

        with open(filename, "rb") as fileobj:
            tracker = OggSegmentTracker()
            while True:
                try:
                    page = OggPage(fileobj)
                except EOFError:
                    break
                segment = tracker.feed(page)
                handle = handles[(segment.serial, segment.occurrence)]
                # Copy the exact page bytes (header, lacing and data)
                # without re-serializing or buffering the whole stream.
                fileobj.seek(page.offset)
                handle.write(fileobj.read(page.size))
                fileobj.seek(page.offset + page.size, 0)
            tracker.finish()

        for handle in handles.values():
            handle.close()
        handles.clear()
    except BaseException:
        for handle in handles.values():
            try:
                handle.close()
            except OSError:
                pass
        if m3u_file is not None:
            try:
                m3u_file.close()
            except OSError:
                pass
        # The input was validated up front; anything created during
        # delivery is removed so a failed input leaves no new files.
        for path in created:
            try:
                os.unlink(path)
            except OSError:
                pass
        raise


def split_file(filename, pattern, extension, m3u):
    plan, m3u_name = plan_input(filename, pattern, extension, m3u)
    write_outputs(filename, plan, m3u_name)


def main(argv):
    parser = OptionParser(
        usage="%prog [options] filename.ogg ...",
        description="Split Ogg logical streams using Mutagen.",
        version="Mutagen %s" % ".".join(map(str, mutagen.version))
    )

    parser.add_option(
        "--extension", dest="extension", default="ogg", metavar='ext',
        help="use this extension (default 'ogg')")
    parser.add_option(
        "--pattern", dest="pattern", default=None, metavar='pattern',
        help="name files using this pattern; variables: base, stream, "
             "ext and occurrence (1-based per serial in BOS order). "
             "Without this option the first segment of a serial is "
             "named BASE-STREAM.EXT and later reused-serial segments "
             "BASE-STREAM-OCCURRENCE.EXT")
    parser.add_option(
        "--m3u", dest="m3u", action="store_true", default=False,
        help="generate an m3u (playlist) file")

    (options, args) = parser.parse_args(argv[1:])
    if not args:
        raise SystemExit(parser.print_help() or 1)

    exit_code = 0
    for filename in args:
        with _sig.block():
            try:
                split_file(filename, options.pattern,
                           options.extension, options.m3u)
            except (OggError, MoggSplitError, OSError, IOError) as e:
                print("moggsplit: %s: %s" % (filename, e), file=sys.stderr)
                exit_code = 1

    return exit_code


def entry_point():
    _sig.init()
    return main(sys.argv)
