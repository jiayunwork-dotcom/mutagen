MP3
===

.. automodule:: mutagen.mp3

Scrubbing tags
--------------

:meth:`mutagen.mp3.MP3.scrub_tags` removes artist and/or comment values
from every tag layer of an MP3 file (an ID3v2.3/ID3v2.4 tag at the start,
an ID3v1 tag in the final 128 bytes and an APEv2 tag at the end). It
re-reads the file from disk on every call and returns the requested field
names found in each layer without their original values::

    from mutagen.mp3 import MP3

    audio = MP3("song.mp3")

    # Inspect first, without modifying anything
    print(audio.scrub_tags(["artist", "comment"], dry_run=True))
    # e.g. {'id3v1': ['artist'], 'id3v2': ['artist'], 'apev2': []}

    # Then remove them; artist is TPE1 / ID3v1 Artist / APEv2 Artist,
    # comment is every COMM frame / the ID3v1 and APEv2 Comment fields
    audio.scrub_tags(["artist", "comment"])

Only the listed fields are touched: each layer keeps its version and its
other values, the audio bytes are unchanged and no new tag layer is added.
Files using an unsupported layout raise :class:`mutagen.MutagenError`
without being modified.

.. autoclass:: mutagen.mp3.MP3
    :show-inheritance:
    :members:

.. autoclass:: mutagen.mp3.MPEGInfo
    :show-inheritance:
    :members:

.. autoclass:: mutagen.mp3.BitrateMode
    :members:

.. autoclass:: mutagen.mp3.EasyMP3
    :show-inheritance:
    :members:
    :exclude-members: ID3
