# Copyright (C) 2026 Mutagen contributors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""Byte read budgets for bounded file parsing.

This module is internal to Mutagen and may change without notice. The
public exception is :class:`mutagen.ReadBudgetError`.
"""

from contextlib import contextmanager

from mutagen._util import MutagenError


class ReadBudgetError(MutagenError):
    """Raised when a read would exceed the configured ``max_read_bytes``.

    The failing read request is checked before it is sent to the
    underlying source, so no bytes beyond the budget are fetched.

    .. versionadded:: 1.48

    Attributes:
        max_read_bytes (int): The configured budget, or ``None`` for an
            unlimited reader.
        bytes_read (int): Number of bytes fetched from the source before
            the failure.
    """

    __module__ = "mutagen"

    def __init__(self, message=None, max_read_bytes=None, bytes_read=None):
        super(ReadBudgetError, self).__init__(message)
        self.max_read_bytes = max_read_bytes
        self.bytes_read = bytes_read


def validate_max_read_bytes(value):
    """Validate a ``max_read_bytes`` argument.

    Args:
        value: ``None`` or an integer.

    Returns:
        None if ``value`` is ``None``, otherwise the validated integer.

    Raises:
        ValueError: if ``value`` is a boolean, not an ``int`` or negative.
    """

    if value is None:
        return None

    # ``bool`` is a subclass of ``int``; it is explicitly rejected.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(
            "max_read_bytes must be None or a non-negative integer, "
            "got %r" % (value,))

    if value < 0:
        raise ValueError(
            "max_read_bytes must be greater than or equal to 0, got %d"
            % value)

    return value


class BudgetedReader(object):
    """A binary file-like wrapper enforcing a byte read budget.

    Bytes fetched from the underlying source are counted against
    ``max_read_bytes``. Ranges already fetched are kept in a small cache
    and served from memory on repeated reads at the same offset, so each
    offset is read from the source at most once. Seeking and telling do
    not consume any budget.

    The wrapper only implements the subset of the file object interface
    used by the FLAC and MP4 parsers (``read``/``seek``/``tell`` and an
    optional ``name``).
    """

    def __init__(self, fileobj, max_read_bytes):
        self._fileobj = fileobj
        self._limit = max_read_bytes
        self._bytes_read = 0
        self._pos = 0
        # Cached source chunks as ``[start, end, data]`` in fetch order.
        self._cache = []

    @property
    def name(self):
        return getattr(self._fileobj, "name", "")

    @property
    def bytes_read(self):
        """Total number of bytes fetched from the source so far."""

        return self._bytes_read

    def tell(self):
        """Return the current logical position."""

        return self._pos

    def seek(self, offset, whence=0):
        """Move the logical position.

        Seeking is free and never touches the byte budget. The underlying
        source is only positioned when a cache miss needs to be read.
        """

        if whence == 0:
            pos = offset
        elif whence == 1:
            pos = self._pos + offset
        elif whence == 2:
            pos = self._source_size() + offset
        else:
            raise ValueError("invalid seek whence value %r" % (whence,))

        if pos < 0:
            raise IOError("negative seek position %d" % pos)

        self._pos = pos
        return pos

    def _source_size(self):
        """Return the size of the underlying source without moving the
        source position permanently."""

        raw = self._fileobj
        old_pos = raw.tell()
        try:
            raw.seek(0, 2)
            return raw.tell()
        finally:
            raw.seek(old_pos, 0)

    def read(self, size=-1):
        """Read up to ``size`` bytes at the current logical position.

        A negative or omitted ``size`` reads until the end of the source.

        Raises:
            ReadBudgetError: if the uncached bytes required for the read
                would push the total source reads over the budget. The
                check happens before the source is accessed.
        """

        if size is None or size < 0:
            size = max(0, self._source_size() - self._pos)

        if size == 0:
            return b""

        start = self._pos
        data = self._read_at(start, size)
        self._pos = start + len(data)
        return data

    def _cached_chunk_at(self, pos):
        # Chunks are appended in fetch order, which is not necessarily
        # sorted by offset (parsers seek around), so scan all of them.
        for chunk in self._cache:
            start, end, _data = chunk
            if start <= pos < end:
                return chunk
        return None

    def _next_cached_start(self, pos):
        next_start = None
        for chunk in self._cache:
            start = chunk[0]
            if start > pos and (next_start is None or start < next_start):
                next_start = start
        return next_start

    def _read_at(self, start, length):
        """Assemble ``length`` bytes starting at absolute offset ``start``
        from the cache and, for uncached gaps, from the source."""

        result = bytearray()
        pos = start
        end = start + length

        while pos < end:
            cached = self._cached_chunk_at(pos)
            if cached is not None:
                cstart, cend, cdata = cached
                take = min(end, cend) - pos
                result.extend(cdata[pos - cstart:pos - cstart + take])
                pos += take
                continue

            next_cached = self._next_cached_start(pos)
            gap_end = end if next_cached is None else min(end, next_cached)

            # A plain binary source cannot return bytes past its end.
            try:
                source_end = self._source_size()
            except (OSError, ValueError):
                source_end = None
            if source_end is not None and gap_end > source_end:
                gap_end = source_end

            if gap_end <= pos:
                break

            gap_length = gap_end - pos

            # Enforce the budget before any read is sent to the source.
            if (self._limit is not None and
                    self._bytes_read + gap_length > self._limit):
                raise ReadBudgetError(
                    "reading %d byte(s) at offset %d would exceed "
                    "max_read_bytes=%d (already read %d byte(s))" % (
                        gap_length, pos, self._limit, self._bytes_read),
                    max_read_bytes=self._limit,
                    bytes_read=self._bytes_read)

            raw = self._fileobj
            raw.seek(pos, 0)
            chunk = raw.read(gap_length)

            if not isinstance(chunk, bytes):
                raise ValueError(
                    "file object %r is not opened in binary mode" % raw)

            if not chunk:
                break

            self._bytes_read += len(chunk)
            self._cache.append([pos, pos + len(chunk), chunk])
            result.extend(chunk)
            pos += len(chunk)

            # Short read: behave like a normal file object and stop here;
            # callers using StrictFileObject keep their original errors.
            if len(chunk) < gap_length:
                break

        return bytes(result)


@contextmanager
def budgeted_reader(fileobj, max_read_bytes):
    """Context manager yielding the reader to parse with.

    When ``max_read_bytes`` is ``None`` (the default) the source is
    yielded unchanged, preserving the original behaviour.

    Otherwise a :class:`BudgetedReader` is created. Borrowed streams are
    parsed from offset zero and their original position is restored when
    the context exits (whether the parse succeeded or raised). The source
    is never closed by this context manager.
    """

    limit = validate_max_read_bytes(max_read_bytes)

    if limit is None:
        yield fileobj
        return

    reader = BudgetedReader(fileobj, limit)
    original_pos = fileobj.tell()
    reader.seek(0, 0)

    try:
        yield reader
    finally:
        try:
            fileobj.seek(original_pos, 0)
        except OSError:
            # The stream may not support seeking during teardown; the
            # parsing error (if any) is the one that matters.
            pass
