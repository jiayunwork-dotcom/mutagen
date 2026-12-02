==============================
Limiting the Number of Bytes
==============================

.. currentmodule:: mutagen

When processing a large batch of files it can be useful to cap how many
bytes Mutagen reads from each source. The optional ``max_read_bytes``
argument is accepted by :func:`mutagen.File`, :class:`mutagen.flac.FLAC`
and :class:`mutagen.mp4.MP4`, as well as by the ``load()`` method of the
latter two classes::

    import mutagen
    from mutagen.flac import FLAC
    from mutagen.mp4 import MP4

    # Guess the type (only FLAC and MP4 are considered with a budget).
    audio = mutagen.File("album/01.flac", max_read_bytes=1_048_576)

    # Load a specific format directly.
    flac = FLAC("album/01.flac", max_read_bytes=1_048_576)
    mp4 = MP4("album/02.m4a", max_read_bytes=1_048_576)

    # Reload an existing object with its own fresh budget.
    flac.load("album/01.flac", max_read_bytes=524_288)
    mp4.load("album/02.m4a", max_read_bytes=524_288)

The source can be either a path (``str``, ``bytes`` or
:class:`os.PathLike`) or a seekable binary file-like object such as
:class:`io.BytesIO` or an open ``"rb"`` file.

Passing ``None`` explicitly or omitting the argument disables the limit and
keeps the default behaviour::

    mutagen.File(path)                       # no limit
    mutagen.File(path, max_read_bytes=None)  # no limit

The budget must be a non-negative integer. Booleans (which are integers in
Python) and every other type raise :class:`ValueError`::

    FLAC(path, max_read_bytes=0)      # valid: a zero-byte budget
    FLAC(path, max_read_bytes=1024)  # valid
    FLAC(path, max_read_bytes=True)  # ValueError: bool is rejected
    FLAC(path, max_read_bytes=-1)    # ValueError
    FLAC(path, max_read_bytes=1.5)    # ValueError
    FLAC(path, max_read_bytes="1024") # ValueError

Budget Exceeded
---------------

If a read would take the total number of bytes fetched from the source
beyond the budget, :class:`mutagen.ReadBudgetError` is raised *before* the
read request is sent to the underlying source. ``ReadBudgetError`` is a
subclass of :class:`mutagen.MutagenError`::

    from mutagen import ReadBudgetError

    try:
        FLAC(path, max_read_bytes=16)
    except ReadBudgetError as exc:
        print("budget exceeded:", exc)
        print("limit:", exc.max_read_bytes, "bytes read:", exc.bytes_read)

A budget that is used exactly up to its limit is sufficient for a
successful parse; only a read that would cross the limit fails. Other
read behaviour, short reads and format errors keep their usual semantics
(for example a truncated FLAC still raises
``mutagen.flac.FLACNoHeaderError``).

How the Budget Is Accounted For
-------------------------------

* Seeking and ``tell()`` are free and never consume budget. Parsers skip
  audio payload they do not need (for example the ``mdat`` box of an MP4
  file or FLAC audio frames) with seeks instead of reads.
* Bytes at a given offset are fetched from the source at most once. A
  small offset cache lets later parsing reuse bytes already read; cached
  reads do not consume additional budget.
* When :func:`mutagen.File` is used with a budget, detection is restricted
  to :class:`mutagen.flac.FLAC` and :class:`mutagen.mp4.MP4`. It still
  reads the first 128 bytes of the file for detection (a shorter file is
  read up to its end), and those detection bytes count towards the same
  budget as the following parse. The detection prefix is reused by the
  format parser.
* The ``options`` argument of :func:`mutagen.File` may be omitted (in
  which case ``[FLAC, MP4]`` is used) or be a sequence containing only
  the ``FLAC`` and ``MP4`` classes. Passing any other class raises
  :class:`ValueError`. If neither format matches the detected header,
  ``None`` is returned, just like without a budget.

Atomic Reloads
--------------

Calling ``load()`` on an existing ``FLAC`` or ``MP4`` object parses into a
temporary state first. Only after the whole parse succeeds are the file
association (``filename``), stream information (``info``), tags, FLAC
pictures (``pictures``) and MP4 chapters (``chapters``) committed to the
object. If the reload fails — including with a ``ReadBudgetError`` — the
object keeps its previous state. Every call starts with its own, newly
created budget, so a failed tight-budget reload does not affect later
calls with a larger budget.

Borrowed File-like Objects
--------------------------

When the source is a file-like object (rather than a path opened by
Mutagen), parsing always starts at the beginning of the stream regardless
of its current position. The original position is restored when the call
returns or raises, and the stream is left open::

    from io import BytesIO

    with open("album/01.flac", "rb") as handle:
        stream = BytesIO(handle.read())

    stream.seek(1234)  # any starting position
    audio = FLAC(stream, max_read_bytes=1 << 20)
    assert stream.tell() == 1234  # original position restored
    assert not stream.closed

The caller is expected to keep the source content unchanged while
Mutagen is reading and not to use the same stream concurrently.
