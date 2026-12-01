# Copyright (C) 2026  Mutagen Authors
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""Removal of artist/comment values from the tag layers of an MP3 file.

Only the three tag layouts explicitly supported here are touched:

* an ID3v2.3 or ID3v2.4 tag at the very start of the file,
* an ID3v1 tag in the final 128 bytes,
* an APEv2 tag at the very end or directly in front of the ID3v1 tag.

Anything else (ID3v2.2, multiple or non-leading ID3v2 tags, APEv2 tags at
the start, Lyrics3 ...) makes the file an unrecognized layout and is
reported via :class:`mutagen.MutagenError` instead of being modified.
"""

import os
import shutil
import tempfile
import contextlib

from mutagen import MutagenError
from mutagen._util import get_size, is_fileobj
from mutagen.apev2 import APEv2, APENoHeaderError, _APEv2Data, \
    _find_trailing_id3v1
from mutagen.id3 import ID3, ID3NoHeaderError
from mutagen.id3._id3v1 import find_id3v1
from mutagen.id3._tags import ID3Header
from mutagen.id3._util import ID3UnsupportedVersionError, error as ID3Error

__all__ = ["scrub_tags", "SCRUBBABLE_FIELDS"]

SCRUBBABLE_FIELDS = ("artist", "comment")

# ID3v2 frame IDs that carry the requested fields.
_ID3V2_FRAMES = {
    "artist": ("TPE1",),
    "comment": ("COMM",),
}

# APEv2 keys that carry the requested fields (matched case insensitively
# by the APEv2 dict itself).
_APE_KEYS = {
    "artist": "Artist",
    "comment": "Comment",
}

# Offsets and lengths of the cleanable fields inside a 128 byte ID3v1.1
# tag. https://id3.org/ID3v1 -- TAG(3), title(30), artist(30), album(30),
# year(4), comment(28), null separator, track(1), genre(1).
_ID3V1_ARTIST_SLICE = slice(33, 63)
_ID3V1_COMMENT_SLICE = slice(97, 125)


@contextlib.contextmanager
def _file_lock(path, write):
    """Serialize access to *path* across processes.

    A shared lock is taken for read-only operations and an exclusive one
    for writes, so view and cleanup calls on the same path always run in a
    well defined serial order. Best effort only: platforms without
    :func:`fcntl.flock` simply skip locking.
    """

    lock_fd = os.open(path, os.O_RDONLY)
    try:
        try:
            import fcntl
        except ImportError:
            yield
        else:
            fcntl.flock(lock_fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            try:
                yield
            finally:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
    finally:
        os.close(lock_fd)


def _validate_fields(fields):
    """Return the de-duplicated, requested field names.

    Raises ValueError for anything that is not a non-empty list of the
    supported field names.
    """

    if not isinstance(fields, list) or not fields:
        raise ValueError(
            "fields must be a non-empty list of %r"
            % (list(SCRUBBABLE_FIELDS),))

    unique = []
    for field in fields:
        if not isinstance(field, str) or field not in SCRUBBABLE_FIELDS:
            raise ValueError(
                "unknown field %r; valid fields are %r"
                % (field, list(SCRUBBABLE_FIELDS)))
        if field not in unique:
            unique.append(field)
    return unique


def _read_id3v2_header(fileobj, size):
    """Validate a leading ID3v2 tag and return its total size.

    Returns None if the file does not start with an ID3v2 tag.
    Raises MutagenError for unsupported or malformed tags.
    """

    if size < 10:
        return None
    fileobj.seek(0)
    data = fileobj.read(10)
    if data[:3] != b"ID3":
        return None

    vmaj = data[3]
    if vmaj not in (3, 4):
        raise MutagenError(
            "only ID3v2.3 and ID3v2.4 tags are supported, found ID3v2.%d"
            % vmaj)

    fileobj.seek(0)
    try:
        header = ID3Header(fileobj)
    except (ID3NoHeaderError, ID3UnsupportedVersionError, ID3Error) as e:
        raise MutagenError(e)
    return header.size


def _assert_no_other_id3v2(fileobj, leading_size):
    """Reject files that carry more than the single leading ID3v2 tag."""

    fileobj.seek(leading_size)
    if fileobj.read(3) == b"ID3":
        raise MutagenError(
            "more than one ID3v2 tag found; layout is not supported")


def _assert_no_foreign_tag_markers(fileobj, size, leading_size):
    """Reject ID3v2 markers outside the single leading tag.

    MP3 audio can contain arbitrary bytes, but an "ID3" marker followed by
    a supported major version is how e.g. trailing or stacked tags show up;
    those layouts are not supported.
    """

    scan_from = leading_size
    if scan_from > size - 3:
        return
    fileobj.seek(scan_from)
    data = fileobj.read(size - scan_from)
    start = 0
    while True:
        index = data.find(b"ID3", start)
        if index < 0:
            return
        if index + 4 <= len(data) and data[index + 3] in (3, 4):
            raise MutagenError(
                "ID3v2 tag outside the start of the file; "
                "layout is not supported")
        start = index + 1


def _assert_supported_ape_layout(fileobj, size, id3v1_present):
    """Validate the position of any APEv2 tag.

    APEv2 tags may only sit at the end of the file or directly in front of
    the trailing ID3v1 tag. A tag at the start or one separated from the
    ID3v1 tag (e.g. by a Lyrics3 block) is an unsupported layout.
    """

    data = _APEv2Data(fileobj)
    if data.metadata is None:
        return
    if data.is_at_start or data.start is None or data.end is None:
        raise MutagenError(
            "APEv2 tag in an unsupported position; layout is not supported")
    if id3v1_present:
        if data.end != size - 128:
            raise MutagenError(
                "APEv2 tag is not directly adjacent to the ID3v1 tag; "
                "layout is not supported")
    elif data.end != size:
        raise MutagenError(
            "APEv2 tag is not at the end of the file; "
            "layout is not supported")


def _id3v1_field_missing(raw_field):
    """A field counts as missing when it is all spaces or all zero bytes."""

    return all(b in (0x00, 0x20) for b in raw_field)


def _plan_id3v1(fileobj, size, fields):
    """Return ``(present, hit_fields)`` for the ID3v1 layer.

    Absolute byte offsets are only computed while applying the changes,
    because the other tag layers can move the ID3v1 trailer around.
    """

    if find_id3v1(fileobj)[0] is None:
        return False, []

    if size < 128:
        raise MutagenError("trailing ID3v1 tag in a file shorter than 128 "
                           "bytes; layout is not supported")
    fileobj.seek(size - 128)
    raw = fileobj.read(128)
    if raw[:3] != b"TAG" or len(raw) != 128:
        raise MutagenError("could not read the trailing ID3v1 tag")

    hits = []
    field_slices = {
        "artist": _ID3V1_ARTIST_SLICE,
        "comment": _ID3V1_COMMENT_SLICE,
    }
    for field in fields:
        rel = field_slices[field]
        if not _id3v1_field_missing(raw[rel]):
            hits.append(field)
    return True, hits


def _plan_id3v2(path, fields):
    """Return the field names present in the leading ID3v2 tag."""

    try:
        # ID3v1 frames must not be considered part of the ID3v2 layer;
        # otherwise a value removed from ID3v2 but still present (or zeroed)
        # in the ID3v1 trailer would keep being reported here.
        id3 = ID3(path, load_v1=False)
    except ID3NoHeaderError:
        return []
    except MutagenError:
        raise
    except Exception as e:
        raise MutagenError(e)

    hits = []
    for field in fields:
        for frame_id in _ID3V2_FRAMES[field]:
            if id3.getall(frame_id):
                hits.append(field)
                break
    return hits


def _plan_ape(path, fields):
    """Return the field names present in the APEv2 tag."""

    try:
        ape = APEv2(path)
    except APENoHeaderError:
        return []
    except MutagenError:
        raise
    except Exception as e:
        raise MutagenError(e)

    hits = []
    for field in fields:
        if _APE_KEYS[field] in ape:
            hits.append(field)
    return hits


def _apply_id3v1_edits(path, fields):
    """Zero the requested ID3v1 fields in the trailing 128 byte tag.

    Offsets are derived from the current end of the file, so a trailer
    shifted by an earlier ID3v2/APEv2 rewrite is handled correctly. The
    track number byte is never touched.
    """

    if not fields:
        return
    field_slices = {
        "artist": _ID3V1_ARTIST_SLICE,
        "comment": _ID3V1_COMMENT_SLICE,
    }
    with open(path, "r+b") as fileobj:
        size = get_size(fileobj)
        if size < 128:
            raise MutagenError("ID3v1 tag vanished while scrubbing")
        tag_start = size - 128
        fileobj.seek(tag_start)
        if fileobj.read(3) != b"TAG":
            raise MutagenError("ID3v1 marker vanished while scrubbing")
        for field in fields:
            rel = field_slices[field]
            fileobj.seek(tag_start + rel.start)
            fileobj.write(b"\x00" * (rel.stop - rel.start))
        fileobj.flush()
        os.fsync(fileobj.fileno())


def _apply_id3v2(path, fields):
    """Delete the requested frames from the leading ID3v2 tag.

    The tag keeps its existing version; an on-disk ID3v1 trailer is left
    untouched.
    """

    # Load without merging ID3v1 frames so that nothing is written back to
    # the ID3v2 tag from the (possibly already scrubbed) ID3v1 trailer.
    id3 = ID3(path, load_v1=False)
    version = id3.version[1]
    for field in fields:
        for frame_id in _ID3V2_FRAMES[field]:
            id3.delall(frame_id)
    id3.save(path, v2_version=version, preserve_id3v1=True)


def _apply_ape(path, fields):
    """Delete the requested keys from the APEv2 tag.

    If the tag becomes empty it is removed from the file instead of being
    written as an unreadable empty APEv2 tag; this never creates a layer.
    """

    ape = APEv2(path)
    for field in fields:
        try:
            del ape[_APE_KEYS[field]]
        except KeyError:
            pass
    if not len(ape):
        ape.delete(path)
    else:
        ape.save(path, preserve_id3v1=True)


def scrub_tags(mp3, fields, dry_run=False):
    """Scrub artist/comment values from every tag layer of an MP3.

    Args:
        mp3 (mutagen.mp3.MP3): an MP3 instance opened from a path
        fields (list[str]): field names to remove, any subset of
            :data:`SCRUBBABLE_FIELDS`
        dry_run (bool): only report which fields would be removed

    Returns:
        dict: ``{"id3v1": [...], "id3v2": [...], "apev2": [...]}`` with the
        requested field names found in each layer, sorted alphabetically.
        Original values are never included.

    Raises:
        ValueError: invalid *fields*
        mutagen.MutagenError: unreadable/corrupt data or an unrecognized
            tag layout
    """

    if not isinstance(dry_run, bool):
        raise ValueError("dry_run must be a boolean")

    path = getattr(mp3, "filename", None)
    if path is None or is_fileobj(path):
        raise MutagenError(
            "scrub_tags() requires an MP3 opened from a file path")

    requested = _validate_fields(fields)

    with _file_lock(path, write=not dry_run):
        # Always inspect the file on disk; state held by the MP3 instance
        # must not be able to resurrect values already removed elsewhere.
        try:
            with open(path, "rb") as fileobj:
                size = get_size(fileobj)

                leading_size = _read_id3v2_header(fileobj, size)
                has_leading_v2 = leading_size is not None
                if leading_size is not None and leading_size > size:
                    raise MutagenError(
                        "leading ID3v2 tag extends past the end of the file")
                if leading_size is None:
                    leading_size = 0
                else:
                    _assert_no_other_id3v2(fileobj, leading_size)
                _assert_no_foreign_tag_markers(
                    fileobj, size, leading_size)

                v1_present, v1_hits = _plan_id3v1(
                    fileobj, size, requested)

                _assert_supported_ape_layout(
                    fileobj, size, id3v1_present=v1_present)

            v2_hits = (_plan_id3v2(path, requested)
                       if has_leading_v2 else [])
            ape_hits = _plan_ape(path, requested)
        except MutagenError:
            raise
        except (OSError, IOError) as e:
            raise MutagenError(e)
        except Exception as e:
            raise MutagenError(e)

        result = {
            "id3v1": sorted(v1_hits),
            "id3v2": sorted(v2_hits),
            "apev2": sorted(ape_hits),
        }

        if dry_run:
            return result

        changed = bool(v1_hits) or bool(v2_hits) or bool(ape_hits)
        if not changed:
            # Nothing matched; the file bytes must stay untouched.
            return result

        backup = _backup_file(path)
        try:
            try:
                # Rewrite the structured tag layers first; they never
                # create or modify the ID3v1 trailer thanks to
                # preserve_id3v1.
                if v2_hits:
                    _apply_id3v2(path, v2_hits)
                if ape_hits:
                    _apply_ape(path, ape_hits)
                if v1_hits:
                    _apply_id3v1_edits(path, v1_hits)
            except MutagenError:
                raise
            except (OSError, IOError) as e:
                raise MutagenError(e)
            except Exception as e:
                raise MutagenError(e)
        except BaseException:
            _restore_file(path, backup)
            raise
        finally:
            _discard_backup(backup)

        return result


def _backup_file(path):
    """Copy the file next to itself and return the backup path."""

    directory = os.path.dirname(os.path.abspath(path))
    fd, backup = tempfile.mkstemp(
        prefix=os.path.basename(path) + ".", suffix=".scrubbak",
        dir=directory)
    os.close(fd)
    try:
        shutil.copyfile(path, backup)
    except BaseException:
        _discard_backup(backup)
        raise
    return backup


def _restore_file(path, backup):
    """Put the backup bytes back in place, best effort."""

    try:
        shutil.copyfile(backup, path)
    except (OSError, IOError):
        pass


def _discard_backup(backup):
    try:
        os.unlink(backup)
    except OSError:
        pass
