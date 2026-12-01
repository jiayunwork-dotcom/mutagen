===========
 moggsplit
===========

-------------------------
split Ogg logical streams
-------------------------

:Manual section: 1


SYNOPSIS
========

**moggsplit** [*options*] *filename* ...


DESCRIPTION
===========

**moggsplit** splits a multiplexed or chained Ogg file into one file
per logical stream segment. For example, it can separate an OGM into
separate Ogg DivX and Ogg Vorbis streams, or a chained Ogg Vorbis file
into two separate files.

A logical stream *segment* runs from the page carrying the BOS flag
(beginning of stream) of a serial number to the page carrying the EOS
flag (end of stream) of the same serial; both pages are included.
Pages of different serial numbers may be interleaved. After a segment
reached its EOS page, the same serial number may be reused by a later
segment; each segment of a serial is counted in BOS order and gets an
occurrence number starting at 1.

Each output file contains the pages of exactly one segment, written in
the order they appear in the input and with their original bytes. The
whole input is read and its stream attribution is verified before any
output file is delivered; pages are copied streaming, so neither the
input nor a whole stream is buffered in memory.

If the input contains an unfinished segment (a BOS without a matching
EOS), a page that has no preceding BOS for its serial, an ambiguous
reuse of a serial (a second BOS before the previous segment reached
EOS), or output paths that would overlap for the same input,
**moggsplit** exits with status 1. In that case no new files (and no
playlist) are left for that input and the original file is unchanged.


OPTIONS
=======

--extension
    Use the supplied extension when generating new files; the default is
    **ogg**.

--pattern
    Use the supplied pattern when generating new files. This is a Python
    keyword format string with the variables:

    * *base*: the original file's base name without its extension
    * *stream*: the segment's serial number
    * *ext*: the extension given by **--extension**
    * *occurrence*: the 1-based index of the segment among all BOS pages
      with the same serial number, in input order

    For example ``%(base)s-%(stream)d-%(occurrence)d.%(ext)s`` names the
    first segment of a serial ``BASE-SERIAL-1.EXT`` and a later segment
    reusing the same serial ``BASE-SERIAL-2.EXT``.

    If **--pattern** is not given, the historical naming is used and
    serial reuse is disambiguated automatically: the first segment of a
    serial is named ``BASE-SERIAL.EXT`` (for example
    ``album-12345.ogg``), while later segments of the same serial are
    named ``BASE-SERIAL-OCCURRENCE.EXT`` (for example
    ``album-12345-2.ogg``). With distinct serial numbers every segment
    keeps the original ``BASE-SERIAL.EXT`` name.

--m3u
    Generate an m3u playlist along with the newly generated files. The
    playlist lists the actual output file names in BOS order (the order
    in which the segments' starting pages appear in the input). Useful
    for large chained Oggs and for files that reuse a serial number.


EXAMPLES
========

Split a chained file whose two recordings happen to use the same serial
number, using the default names::

    moggsplit recording.ogg

    # produces recording-SERIAL.ogg and recording-SERIAL-2.ogg

Use an explicit pattern with the occurrence number::

    moggsplit --pattern '%(base)s-%(stream)d-%(occurrence)d.%(ext)s' \
        --m3u recording.ogg

    # produces recording-SERIAL-1.ogg, recording-SERIAL-2.ogg and
    # recording.m3u listing them in BOS order

Split a multiplexed file into the current directory with serial-based
names (the historical behavior for distinct serials)::

    moggsplit --pattern '%(stream)d.%(ext)s' movie.ogg


SEE ALSO
========

**mutagen-inspect**\(1), **ogginfo**\(1), **oggz-validate**\(1)


AUTHOR
======

Joe Wreschnig
