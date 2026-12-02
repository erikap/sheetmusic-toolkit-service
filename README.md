# sheetmusic-toolkit-service

A [mu.semte.ch](https://mu.semte.ch) microservice for working with sheet music. It converts scanned PDF scores to [MusicXML](https://www.w3.org/2021/06/musicxml40/) using [homr](https://github.com/liebharc/homr), and uses [music21](https://www.music21.org/) and [MuseScore](https://musescore.org/) to chordify, transpose and re-clef scores and to render them back to PDF.

The service works on file resources in the triplestore: it looks up an `nfo:FileDataObject` by its `mu:uuid`, reads the underlying file from the shared volume, runs the requested operation, and stores the result as a new `nfo:FileDataObject`.

```text
                     ┌─────────────────────────────┐
  PDF / MusicXML ───▶│ sheetmusic-toolkit-service  │───▶ new file in triplestore
  (file uuid)        │  homr · music21 · MuseScore │     + file on /share
                     └─────────────────────────────┘
```

## Getting started

### How to add the service to your application stack

Add the service to your `docker-compose.yml`. It needs access to the shared file volume (the same `/share` mount used by the file service) and to the triplestore as `database`:

```yaml
services:
  sheetmusic-toolkit-service:
    image: sheetmusic-toolkit-service:latest
    volumes:
      - ./data/files:/share
```

Then route the toolkit endpoints to it from your dispatcher:

```elixir
post "/files/:id/omr-conversions", @json do
  forward conn, [], "http://sheetmusic-toolkit-service/files/#{id}/omr-conversions"
end

post "/files/:id/musicxml-conversions", @json do
  forward conn, [], "http://sheetmusic-toolkit-service/files/#{id}/musicxml-conversions"
end

post "/files/:id/chordify", @json do
  forward conn, [], "http://sheetmusic-toolkit-service/files/#{id}/chordify"
end

post "/files/:id/clef-conversions", @json do
  forward conn, [], "http://sheetmusic-toolkit-service/files/#{id}/clef-conversions"
end

post "/files/:id/transpositions", @json do
  forward conn, [], "http://sheetmusic-toolkit-service/files/#{id}/transpositions"
end
```

Send parameters as a JSON body (`Content-Type: application/json`); endpoints without parameters accept `{}`. See the [Reference](#reference) for the per-endpoint parameters, the response shape and the environment variables.

## Reference

### Endpoints

| Method | Path | Input | Output |
| --- | --- | --- | --- |
| `POST` | `/files/<file_id>/omr-conversions` | PDF | MusicXML |
| `POST` | `/files/<file_id>/musicxml-conversions` | MusicXML | PDF |
| `POST` | `/files/<file_id>/chordify` | MusicXML | MusicXML |
| `POST` | `/files/<file_id>/clef-conversions` | MusicXML | MusicXML |
| `POST` | `/files/<file_id>/transpositions` | MusicXML | MusicXML |
| `GET` | `/health` | — | `{"status": "ok"}` |

`<file_id>` is the `mu:uuid` of an `nfo:FileDataObject` in the triplestore. The service requires a `nie:dataSource` that resolves to a file on the shared volume.

Parameters are read from the JSON body only, so every `POST` must send `Content-Type: application/json` (use `{}` when it has no parameters). Query-string parameters are ignored. Each endpoint returns the [created file](#created-file-response).

#### `POST /files/<file_id>/omr-conversions`

Runs optical music recognition on a PDF and stores the resulting MusicXML.

No parameters.

#### `POST /files/<file_id>/musicxml-conversions`

Renders a MusicXML score to PDF with MuseScore.

No parameters.

#### `POST /files/<file_id>/chordify`

Flattens the texture of a MusicXML score.

| Parameter | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `chordSymbols` | boolean | no | `false` | Also add chord symbols (e.g. `{"chordSymbols": true}`). |

#### `POST /files/<file_id>/clef-conversions`

Rewrites staff clefs, transposing by an octave where the sounding pitch would otherwise change (treble ↔ bass).

| Parameter | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `to` | string | yes | — | Target clef, see [Clefs](#clefs). |
| `from` | string | no | any clef | Only rewrite staves that start in this clef, see [Clefs](#clefs). |

#### `POST /files/<file_id>/transpositions`

Transposes a MusicXML score, either by a number of semitones or from one key to another.

| Parameter | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `semitones` | integer | one of | — | Interval to transpose by, e.g. `3` or `-2`. |
| `from` | string | one of | — | Source key, see [Keys](#keys). |
| `to` | string | one of | — | Target key, see [Keys](#keys). |

Give either `semitones` or both `from` and `to`; when `from`/`to` are given they take precedence.

### Created file response

Every conversion endpoint answers `201 Created` with `Content-Type: application/vnd.api+json` and a JSON:API document describing the newly stored file:

```json
{
  "data": {
    "type": "files",
    "id": "<uuid>",
    "attributes": {
      "name": "score-chordified-<uuid>.musicxml",
      "format": "application/vnd.recordare.musicxml+xml",
      "size": 15234
    },
    "relationships": {
      "data-source": { "data": { "type": "files", "id": "<data-source-uuid>" } },
      "interpreted-as": { "data": { "type": "files", "id": "<source-file-uuid>" } }
    },
    "links": { "self": "http://music.data.gift/files/<uuid>" }
  }
}
```

| Field | Description |
| --- | --- |
| `attributes.name` | File name of the stored output. |
| `attributes.format` | Media type of the output (`application/vnd.recordare.musicxml+xml` or `application/pdf`). |
| `attributes.size` | Size of the stored file in bytes, when available. |
| `relationships.data-source` | Physical copy of the file on the shared volume (the `nfo:FileDataObject` the file service serves downloads from). |
| `relationships.interpreted-as` | The source file the output was derived from. |
| `links.self` | URI of the file resource. |

Some endpoints add attributes specific to their operation:

| Endpoint | Extra attributes |
| --- | --- |
| `clef-conversions` | `changed` (number of staves rewritten), `detected` (clefs found in the score), `target` (the requested clef), `octaveShift` (applied octave compensation in octaves, `0` when none). |
| `transpositions` | `semitones` (the interval that was applied, also when it was derived from `from`/`to`). |

### Clefs

`treble`, `bass`, `tenor`, `alto`, `soprano`, `mezzo-soprano`, `baritone`, `c-baritone`, `percussion`.

### Keys

Note names are matched case-insensitively; `♭`/`♯` are accepted and normalised:

`C`, `C#`/`Db`, `D`, `D#`/`Eb`, `E`, `F`, `F#`/`Gb`, `G`, `G#`/`Ab`, `A`, `A#`/`Bb`, `B`, `Cb`.

### Environment variables

| Variable | Default | Description |
| --- | --- | --- |
| `FILE_RESOURCE_BASE` | `http://music.data.gift/files` | Base URI for the file resources this service creates. |
| `FILES_SHARE` | `/share` | Mounted path of the shared file volume. |
| `HOMR_COMMAND` | `homr` | Command used to run OMR (split on whitespace). |
| `HOMR_CONFIG` | *(unset)* | Path to a homr config file, passed as `--config`. |
| `HOMR_DPI` | `300` | DPI used to rasterise PDF pages with `pdftoppm`. |
| `OMR_WORK_DIR` | `/tmp/sheetmusic-work` | Scratch directory for conversions. |
| `OMR_TIMEOUT` | `900` | Timeout in seconds for rasterisation and OMR. |
| `KEEP_OMR_WORKDIR` | `false` | Keep the OMR work directory for debugging instead of deleting it. |
| `QT_QPA_PLATFORM` | `offscreen` (set in the image) | Required by MuseScore for headless PDF export. |

The service also honours the template's variables (`LOG_LEVEL`, `MODE`, `MU_SPARQL_ENDPOINT`, `WEB_CONCURRENCY`, ...); see the [mu-python-template documentation](https://github.com/mu-semtech/mu-python-template). Set `MODE` to `development` to run with live reload.

### Error responses

Errors are returned as JSON:API error objects with a status, a `code` and a title:

| Status | `code` | When |
| --- | --- | --- |
| `400` | `clef-conversion-invalid-request` | Missing or invalid clef. |
| `400` | `transposition-invalid-request` | `semitones` not an integer, or key change missing `from`/`to`. |
| `404` | `file-not-found` | No file with that id exists. |
| `415` | `unsupported-media-type` | Wrong input format for the endpoint (e.g. chordifying a PDF). |
| `500` | `file-not-on-share` | The file has no `nie:dataSource` or is not on the shared volume. |
| `500` | `omr-conversion-failed` | homr or rasterisation failed. |
| `500` | `musicxml-conversion-failed` | MuseScore rendering failed. |
| `500` | `chordify-failed` | Chordification failed. |
| `500` | `clef-conversion-failed` / `transposition-failed` | Transformation failed. |
| `504` | `omr-timeout` | The OMR run exceeded `OMR_TIMEOUT`. |

### Used libraries

| Library | Used for |
| --- | --- |
| [homr](https://github.com/liebharc/homr) | Optical music recognition: turns score page images into MusicXML. |
| [music21](https://www.music21.org/) | Score manipulation: chordification, clef changes, transposition and PDF export. |
| [musicxml](https://github.com/alexgorji/musicxml) | Parses and edits MusicXML documents (merging pages, setting the title). |
| [MuseScore](https://musescore.org/) | Renders MusicXML to PDF (invoked through music21). |
| [poppler](https://poppler.freedesktop.org/) | Provides `pdftoppm` to rasterise PDF pages to PNG before OMR. |
| [PyMuPDF](https://pymupdf.readthedocs.io/) | Reads PDF metadata and text, and rasterises the header for OCR. |
| [Tesseract](https://github.com/tesseract-ocr/tesseract) | OCR of the score header to detect a title in scanned PDFs. |


