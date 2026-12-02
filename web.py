import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from helpers import log, update
from title_detection import extract_title as _extract_title
from file_store import store as _store
from formats import (
    MUSICXML_FORMAT,
    PDF_FORMAT,
    is_musicxml as _is_musicxml,
    is_pdf as _is_pdf,
)
from files import (
    find_file as _find_file,
    musicxml_source_or_error as _musicxml_source_or_error,
    resolve_source as _resolve_source,
)
from jsonapi import (
    created_response as _created_response,
    error_response as _error,
    parse_bool,
    request_payload as _request_payload,
)
from music21 import chord, clef, converter, harmony, interval, pitch, stream
from musicxml.parser.parser import parse_musicxml
from musicxml.xmlelement.xmlelement import (
    XMLMeasure,
    XMLPart,
    XMLWork,
    XMLWorkTitle,
)
from rdflib import URIRef

HOMR_COMMAND = os.environ.get("HOMR_COMMAND", "homr").split()
HOMR_CONFIG = os.environ.get("HOMR_CONFIG")
HOMR_DPI = os.environ.get("HOMR_DPI", "300")
KEEP_OMR_WORKDIR = os.environ.get("KEEP_OMR_WORKDIR", "false").lower() == "true"
HOMR_WORK_DIR = Path(os.environ.get("OMR_WORK_DIR", "/tmp/sheetmusic-work"))
OMR_TIMEOUT = int(os.environ.get("OMR_TIMEOUT", 900))

# `app` is created by the mu-python-template and injected into this module.


def _workdir_root():
    HOMR_WORK_DIR.mkdir(parents=True, exist_ok=True)
    return str(HOMR_WORK_DIR)


def _extract_musicxml(archive, destination):
    with zipfile.ZipFile(archive) as zipped:
        names = [n for n in zipped.namelist() if n.lower().endswith(".musicxml")]
        if not names:
            return None
        with zipped.open(names[0]) as source, open(destination, "wb") as out:
            shutil.copyfileobj(source, out)
    return destination


def _find_musicxml_files(search_dirs, workdir):
    """Returns every MusicXML homr produced, one per rasterised page."""
    for search_dir in search_dirs:
        candidates = sorted(Path(search_dir).rglob("*.musicxml"))
        if candidates:
            return candidates
    archives = []
    for search_dir in search_dirs:
        archives.extend(
            sorted(Path(search_dir).rglob("*.mxl"))
            + sorted(Path(search_dir).rglob("*.zip"))
        )
    extracted = []
    for index, archive in enumerate(archives, 1):
        destination = workdir / f"output-{index:03d}.musicxml"
        result = _extract_musicxml(archive, destination)
        if result is not None:
            extracted.append(result)
    return extracted


def _pdf_to_images(pdf_path, destination_dir):
    """homr only accepts images, so rasterise every PDF page first."""
    destination_dir.mkdir(parents=True, exist_ok=True)
    prefix = destination_dir / "page"
    result = subprocess.run(
        ["pdftoppm", "-r", HOMR_DPI, "-png", str(pdf_path), str(prefix)],
        capture_output=True,
        text=True,
        timeout=OMR_TIMEOUT,
    )
    if result.returncode != 0:
        log("pdftoppm failed (%s): %s", result.returncode, result.stderr[-2000:])
        raise RuntimeError(
            result.stderr[-2000:].strip() or "Could not render the PDF to images"
        )
    pages = sorted(destination_dir.glob("page*.png"))
    if not pages:
        raise RuntimeError("The PDF produced no pages")
    return destination_dir


def _run_homr(pdf_path, workdir):
    output_dir = workdir / "out"
    output_dir.mkdir(parents=True, exist_ok=True)
    images_dir = _pdf_to_images(pdf_path, workdir / "images")

    command = list(HOMR_COMMAND)
    if HOMR_CONFIG:
        command += ["--config", HOMR_CONFIG]
    command.append(str(images_dir))

    pages = sorted(images_dir.glob("page*.png"))
    log("Running OMR conversion on %s (%s page(s))", pdf_path, len(pages))
    result = subprocess.run(
        command,
        cwd=str(output_dir),
        capture_output=True,
        text=True,
        timeout=OMR_TIMEOUT,
    )
    if result.returncode != 0:
        log("homr failed (%s): %s", result.returncode, result.stderr[-2000:])
        raise RuntimeError(result.stderr[-2000:].strip() or "homr failed")
    if result.stderr:
        log("homr output: %s", result.stderr[-2000:])

    scores = _find_musicxml_files([output_dir, images_dir], workdir)
    log("homr produced %s MusicXML file(s): %s", len(scores), scores)
    if not scores:
        raise RuntimeError("homr produced no MusicXML output")
    return scores


def _wants_chord_symbols():
    """Reads the `chordSymbols` toggle from the JSON body."""
    payload = _request_payload() or {}
    return parse_bool(payload.get("chordSymbols"))


def _set_musicxml_title(musicxml_path, title):
    """Writes the work title into the MusicXML document."""
    if not title:
        return False
    document = parse_musicxml(str(musicxml_path))
    works = document.get_children_of_type(XMLWork)
    if not works:
        return False
    titles = works[0].get_children_of_type(XMLWorkTitle)
    if titles:
        titles[0].value_ = title
    else:
        works[0].add_child(XMLWorkTitle(title))
    document.write(str(musicxml_path))
    return True


def _merge_musicxml_files(source_paths, destination_path):
    """Joins per-page MusicXML documents by appending measures per part id.

    homr writes one score-partwise document per page. Merging the documents
    rather than parsed music21 objects keeps every staff (grand staff parts
    become PartStaffs of the same part) and leaves the <attributes> elements,
    and therefore clefs, key and time signatures, untouched.
    """
    documents = [parse_musicxml(str(path)) for path in source_paths]
    merged = documents[0]
    measure_numbers = {
        part.attributes["id"]: len(part.get_children_of_type(XMLMeasure))
        for part in merged.get_children_of_type(XMLPart)
    }

    for document in documents[1:]:
        for part in document.get_children_of_type(XMLPart):
            part_id = part.attributes["id"]
            target = next(
                (
                    candidate
                    for candidate in merged.get_children_of_type(XMLPart)
                    if candidate.attributes["id"] == part_id
                ),
                None,
            )
            if target is None:
                log("Skipping unknown part %s while merging pages", part_id)
                continue
            offset = measure_numbers.get(part_id, 0)
            for index, measure in enumerate(part.get_children_of_type(XMLMeasure), 1):
                measure.attributes["number"] = str(offset + index)
                target.add_child(measure)
            measure_numbers[part_id] = offset + len(
                part.get_children_of_type(XMLMeasure)
            )

    merged.write(str(destination_path))
    return destination_path


def _merge_scores(source_paths):
    """Parses the merged score so downstream steps work on the full piece."""
    if len(source_paths) == 1:
        return converter.parse(str(source_paths[0]))
    merged_path = Path(source_paths[0]).with_name("merged.musicxml")
    _merge_musicxml_files(source_paths, merged_path)
    return converter.parse(str(merged_path))


def _write_merged(source_paths, destination_path):
    _merge_musicxml_files(source_paths, destination_path)
    return destination_path


def _add_chord_symbols(flattened, wanted):
    """Adds chord letters based on the vertical sonority of the chordified score."""
    if not wanted:
        return 0
    symbol_count = 0
    for measure in flattened.recurse().getElementsByClass(stream.Measure):
        chords = measure.getElementsByClass(chord.Chord)
        if not chords:
            continue
        sonority = chords[0]
        if len(sonority.pitches) < 3:
            continue
        figure = harmony.chordSymbolFigureFromChord(sonority)
        if figure == "Chord Symbol Cannot Be Identified":
            continue
        symbol = harmony.ChordSymbol(figure)
        symbol.quarterLength = sonority.quarterLength
        measure.insert(sonority.offset, symbol)
        symbol_count += 1
    return symbol_count


def _chordify(source_paths, destination_path, chord_symbols=False):
    if isinstance(source_paths, (str, Path)):
        source_paths = [source_paths]
    log("Chordifying %s page(s) (chord symbols: %s)", len(source_paths), chord_symbols)
    score = _merge_scores(source_paths)
    flattened = score.chordify()
    inserted = _add_chord_symbols(flattened, chord_symbols)
    if chord_symbols:
        log("Added %s chord symbol(s)", inserted)
    flattened.write("musicxml", fp=str(destination_path))
    return destination_path


KEY_ALIASES = {
    "c": "C",
    "c#": "C#",
    "db": "D-",
    "d": "D",
    "d#": "D#",
    "eb": "E-",
    "e": "E",
    "f": "F",
    "f#": "F#",
    "gb": "G-",
    "g": "G",
    "g#": "G#",
    "ab": "A-",
    "a": "A",
    "a#": "A#",
    "bb": "B-",
    "b": "B",
    "cb": "C-",
}


def _key_interval(from_key, to_key):
    """Returns the semitone distance from one key name to another."""
    def parse(name):
        key = str(name or "").strip().replace("♭", "b").replace("♯", "#")
        key = key.lower()
        if key not in KEY_ALIASES:
            raise ValueError(
                f"Unknown key {name!r}. Use note names like C, Bb, F# or Eb."
            )
        return KEY_ALIASES[key]

    source = parse(from_key)
    target = parse(to_key)
    delta = (pitch.Pitch(target).midi - pitch.Pitch(source).midi) % 12
    if delta > 6:
        delta -= 12
    return delta


CLEFS = {
    "treble": clef.TrebleClef,
    "bass": clef.BassClef,
    "tenor": clef.TenorClef,
    "alto": clef.AltoClef,
    "soprano": clef.SopranoClef,
    "mezzo-soprano": clef.MezzoSopranoClef,
    "baritone": clef.FBaritoneClef,
    "c-baritone": clef.CBaritoneClef,
    "percussion": clef.PercussionClef,
}


def _clef_name(name):
    key = str(name or "").strip().lower().replace("_", "-").replace(" ", "-")
    if key.endswith("-clef"):
        key = key[: -len("-clef")]
    if key not in CLEFS:
        raise ValueError(
            f"Unknown clef {name!r}. Supported clefs: {', '.join(sorted(CLEFS))}"
        )
    return key


def _staves(score):
    """Returns the innermost parts so grand staff parts are handled per staff."""
    staves = []
    for part in score.recurse().getElementsByClass(stream.Part):
        nested = list(part.getElementsByClass(stream.Part))
        if not nested:
            staves.append(part)
            continue
        staves.extend(nested)
    return staves


CLEF_NAMES = {value: key for key, value in CLEFS.items()}

# Sounding-pitch compensation applied when a clef is rewritten, in semitones.
OCTAVE_SHIFTS = {
    ("treble", "bass"): -12,
    ("bass", "treble"): 12,
}


def _detect_clef(staff):
    """Returns the clef name a staff starts in, or None when unknown."""
    clefs = list(staff.recurse().getElementsByClass(clef.Clef))
    if not clefs:
        return None
    for class_, name in CLEF_NAMES.items():
        if isinstance(clefs[0], class_):
            return name
    return None


def _change_clef(source_paths, destination_path, target_clef, source_clef=None):
    """Rewrites staff clefs, optionally only where source_clef is used.

    Without a source clef every staff is rewritten to the target clef, so the
    caller only has to pick the clef they want to end up with.
    """
    target_key = _clef_name(target_clef)
    source_key = _clef_name(source_clef) if source_clef else None
    log("Changing clef to %s (from %s)", target_key, source_key or "any")

    score = _merge_scores(source_paths)
    staves = _staves(score)
    detected = sorted(
        {name for name in (_detect_clef(staff) for staff in staves) if name}
    )

    changed = 0
    octave_shifts = set()
    for staff in staves:
        clefs = list(staff.recurse().getElementsByClass(clef.Clef))
        if source_key is not None and not any(
            isinstance(c, CLEFS[source_key]) for c in clefs
        ):
            continue

        # A clef rewrite alone would change the sounding pitches, so compensate
        # with an octave: treble -> bass sounds an octave lower, bass -> treble
        # an octave higher. Other clef pairs are left untouched.
        current = _detect_clef(staff)
        steps = OCTAVE_SHIFTS.get((current, target_key), 0)
        if steps:
            octave_shifts.add(steps)

        # Replace the clef in place so the pitch meaning of the notes follows it.
        for existing in clefs:
            existing.activeSite.replace(existing, CLEFS[target_key]())
        if not clefs:
            staff.insert(0, CLEFS[target_key]())
        if steps:
            _shift_staff(staff, steps)
        changed += 1

    if changed == 0:
        raise ValueError(
            f"No staff uses the {source_key} clef" if source_key
            else "The score contains no staves"
        )
    log(
        "Rewrote %s staff/staves; detected clefs: %s; octave shifts: %s",
        changed,
        detected,
        sorted(octave_shifts) or "none",
    )
    score.write("musicxml", fp=str(destination_path))
    return {
        "changed": changed,
        "detected": detected,
        "target": target_key,
        "octaveShift": sorted(octave_shifts)[0] if octave_shifts else 0,
    }


def _transpose_octaves(steps):
    """Returns the interval for whole-octave transposition."""
    return interval.Interval("P8") if steps > 0 else interval.Interval("P-8")


def _shift_staff(staff, steps):
    """Transposes one staff by whole octaves, in place."""
    staff.transpose(_transpose_octaves(steps), inPlace=True)


def _transpose(source_paths, destination_path, semitones=None, from_key=None, to_key=None):
    """Transposes the score by an interval, given in semitones or as a key change."""
    if from_key or to_key:
        if not (from_key and to_key):
            raise ValueError("Both from and to are required for a key transposition")
        steps = _key_interval(from_key, to_key)
    elif semitones is not None:
        steps = int(semitones)
    else:
        raise ValueError("Provide either semitones or from and to keys")
    log("Transposing by %s semitone(s)", steps)

    score = _merge_scores(source_paths)
    transposed = score.transpose(interval.ChromaticInterval(steps))
    transposed.write("musicxml", fp=str(destination_path))
    return {"semitones": steps}

def _render_pdf(source_path, destination_path):
    log("Rendering %s to PDF", source_path)
    score = converter.parse(str(source_path))
    # music21 fills movementName with the file name, and MuseScore prints it
    # instead of the work title. Prefer the actual title when there is one.
    if score.metadata.title:
        score.metadata.movementName = score.metadata.title
    # MuseScore, used by music21 for PDF export, needs a QPA platform
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        score.write("musicxml.pdf", fp=str(destination_path))
    except KeyError:
        # music21's makeRests/makeTies pass assumes a stable set of voices per
        # measure. homr output can vary the voices between measures, which
        # raises a KeyError there. Skipping makeNotation prints the score as
        # OMR transcribed it instead of failing the whole conversion.
        log(
            "Notation pass failed for %s, rendering without makeNotation",
            source_path,
        )
        score.write("musicxml.pdf", fp=str(destination_path), makeNotation=False)
    return destination_path


@app.route("/files/<file_id>/omr-conversions", methods=["POST"])
def omr_conversion(file_id):
    file = _find_file(str(file_id))
    if file is None:
        return _error("No file found for this id", 404, "file-not-found")

    if not _is_pdf(file):
        return _error("Only PDF files can be converted", 415, "unsupported-media-type")

    pdf_path, failure = _resolve_source(file, "PDF")
    if failure is not None:
        return failure

    HOMR_WORK_DIR.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(dir=str(HOMR_WORK_DIR)))
    try:
        input_path = workdir / pdf_path.name
        shutil.copyfile(pdf_path, input_path)

        musicxml_paths = _run_homr(input_path, workdir)
        musicxml_path = workdir / "recognised.musicxml"
        _write_merged(musicxml_paths, musicxml_path)

        title = _extract_title(pdf_path)
        if title:
            log("Using %r as the score title", title)
            _set_musicxml_title(musicxml_path, title)
        # The input is a PDF, so name the output after it without the extension.
        name = Path(file.get("name", {}).get("value", "score.pdf")).stem + ".musicxml"
        stored = _store(
            URIRef(file["file"]["value"]),
            name,
            musicxml_path,
            "musicxml",
            MUSICXML_FORMAT,
            "recognised",
        )
        return _created_response(stored, file_id)
    except subprocess.TimeoutExpired:
        return _error("OMR conversion timed out", 504, "omr-timeout")
    except RuntimeError as exc:
        log("OMR conversion failed for %s: %s", file_id, exc)
        return _error(str(exc)[:500], 500, "omr-conversion-failed")
    finally:
        if KEEP_OMR_WORKDIR:
            log("Keeping OMR work directory for debugging: %s", workdir)
        else:
            shutil.rmtree(workdir, ignore_errors=True)


@app.route("/files/<file_id>/musicxml-conversions", methods=["POST"])
def musicxml_conversion(file_id):
    file = _find_file(str(file_id))
    if file is None:
        return _error("No file found for this id", 404, "file-not-found")

    name = file.get("name", {}).get("value", "score.musicxml")
    if not _is_musicxml(file):
        return _error(
            "Only MusicXML files can be converted to PDF",
            415,
            "unsupported-media-type",
        )

    source_path, failure = _resolve_source(file, "MusicXML")
    if failure is not None:
        return failure

    with tempfile.TemporaryDirectory(
        prefix="musicxml-pdf-", dir=_workdir_root()
    ) as tmpdir:
        workdir = Path(tmpdir)
        input_path = workdir / source_path.name
        shutil.copyfile(source_path, input_path)
        output_path = workdir / "score.pdf"

        try:
            _render_pdf(input_path, output_path)
        except Exception as exc:
            log("MusicXML to PDF conversion failed for %s: %s", input_path, exc)
            return _error(str(exc)[:500], 500, "musicxml-conversion-failed")

        stored = _store(
            URIRef(file["file"]["value"]),
            name,
            output_path,
            "pdf",
            PDF_FORMAT,
            "rendered",
        )
        return _created_response(stored, file_id)


@app.route("/files/<file_id>/chordify", methods=["POST"])
def chordify(file_id):
    file = _find_file(str(file_id))
    if file is None:
        return _error("No file found for this id", 404, "file-not-found")

    name = file.get("name", {}).get("value", "score.musicxml")
    if not _is_musicxml(file):
        return _error(
            "Only MusicXML files can be chordified", 415, "unsupported-media-type"
        )

    source_path, failure = _resolve_source(file, "MusicXML")
    if failure is not None:
        return failure

    with tempfile.TemporaryDirectory(prefix="chordify-", dir=_workdir_root()) as tmpdir:
        workdir = Path(tmpdir)
        input_path = workdir / source_path.name
        shutil.copyfile(source_path, input_path)
        output_path = workdir / "chordified.musicxml"

        try:
            _chordify(
                source_path,
                output_path,
                chord_symbols=_wants_chord_symbols(),
            )
        except Exception as exc:
            log("Chordification failed for %s: %s", source_path, exc)
            return _error(str(exc)[:500], 500, "chordify-failed")

        stored = _store(
            URIRef(file["file"]["value"]),
            name,
            output_path,
            "musicxml",
            MUSICXML_FORMAT,
            "chordified",
        )
        return _created_response(stored, file_id)


def _transformed_response(
    file, file_id, name, workdir, prefix, transform, code, extra=None
):
    """Runs a MusicXML transformation and stores the resulting MusicXML."""
    output_path = workdir / f"{prefix}.musicxml"
    try:
        details = transform(output_path) or {}
    except ValueError as exc:
        return _error(str(exc)[:500], 400, f"{code}-invalid-request")
    except Exception as exc:
        log("%s failed for %s: %s", code, file_id, exc)
        return _error(str(exc)[:500], 500, f"{code}-failed")

    stored = _store(
        URIRef(file["file"]["value"]),
        name,
        output_path,
        "musicxml",
        MUSICXML_FORMAT,
        prefix,
    )
    metadata = {**(extra or {}), **details}
    return _created_response(stored, file_id, extra_attributes=metadata)


@app.route("/files/<file_id>/clef-conversions", methods=["POST"])
def clef_conversion(file_id):
    file, failure, source_path = _musicxml_source_or_error(
        file_id, "given a different clef"
    )
    if failure is not None:
        return failure

    payload = _request_payload() or {}
    target_clef = payload.get("to")
    source_clef = payload.get("from")
    if not target_clef:
        return _error(
            "The target clef (to) is required", 400, "clef-conversion-invalid-request"
        )

    with tempfile.TemporaryDirectory(prefix="clef-", dir=_workdir_root()) as tmpdir:
        workdir = Path(tmpdir)
        input_path = workdir / source_path.name
        shutil.copyfile(source_path, input_path)
        name = file.get("name", {}).get("value", "score.musicxml")
        return _transformed_response(
            file,
            file_id,
            name,
            workdir,
            "clef",
            lambda output: _change_clef(
                [input_path], output, target_clef, source_clef
            ),
            "clef-conversion",
        )


@app.route("/files/<file_id>/transpositions", methods=["POST"])
def transposition(file_id):
    file, failure, source_path = _musicxml_source_or_error(file_id, "transposed")
    if failure is not None:
        return failure

    payload = _request_payload() or {}
    semitones = payload.get("semitones")
    from_key = payload.get("from")
    to_key = payload.get("to")
    if semitones is not None:
        try:
            semitones = int(semitones)
        except (TypeError, ValueError):
            return _error(
                "semitones must be an integer", 400, "transposition-invalid-request"
            )

    with tempfile.TemporaryDirectory(
        prefix="transpose-", dir=_workdir_root()
    ) as tmpdir:
        workdir = Path(tmpdir)
        input_path = workdir / source_path.name
        shutil.copyfile(source_path, input_path)
        name = file.get("name", {}).get("value", "score.musicxml")
        return _transformed_response(
            file,
            file_id,
            name,
            workdir,
            "transposed",
            lambda output: _transpose(
                [input_path], output, semitones, from_key, to_key
            ),
            "transposition",
        )




@app.route("/health", methods=["GET"])
def health():
    return {"status": "ok"}
