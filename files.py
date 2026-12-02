"""Looks up file resources in the triplestore and resolves them on the share."""

from pathlib import Path

from helpers import log, query
from rdflib import Literal

from file_store import FILES_SHARE, SHARE_SCHEME
from formats import is_musicxml
from jsonapi import error_response


def find_file(file_id):
    result = query(
        f"""
        PREFIX mu: <http://mu.semte.ch/vocabularies/core/>
        PREFIX nfo: <http://www.semanticdesktop.org/ontologies/2007/03/22/nfo#>
        PREFIX nie: <http://www.semanticdesktop.org/ontologies/2007/01/19/nie#>
        PREFIX dct: <http://purl.org/dc/terms/>

        SELECT ?file ?name ?format ?size ?dataSource WHERE {{
            ?file a nfo:FileDataObject ;
                  mu:uuid {Literal(file_id).n3()} .
            OPTIONAL {{ ?file nfo:fileName ?name }}
            OPTIONAL {{ ?file dct:format ?format }}
            OPTIONAL {{ ?file nfo:fileSize ?size }}
            OPTIONAL {{ ?dataSource nie:dataSource ?file }}
        }}
        ORDER BY DESC(ISIRI(?dataSource)) ?file
        LIMIT 1
        """
    )
    bindings = result.get("results", {}).get("bindings", [])
    return bindings[0] if bindings else None


def shared_path(data_source_uri):
    if not data_source_uri or not data_source_uri.startswith(SHARE_SCHEME):
        return None
    return FILES_SHARE / Path(data_source_uri[len(SHARE_SCHEME):]).name


def resolve_source(file, expected_description):
    """Returns (source_path, None) or (None, error_response)."""
    source_path = shared_path(file.get("dataSource", {}).get("value"))
    if source_path is None:
        return None, error_response(
            "The file has no usable nie:dataSource", 500, "file-not-on-share"
        )
    if not source_path.is_file():
        return None, error_response(
            f"File not available on the shared volume: {source_path.name}",
            500,
            "file-not-on-share",
        )
    log("Using %s as %s source", source_path, expected_description)
    return source_path, None


def musicxml_source_or_error(file_id, action):
    """Shared lookups for the MusicXML transformations."""
    file = find_file(str(file_id))
    if file is None:
        return None, error_response("No file found for this id", 404, "file-not-found"), None
    if not is_musicxml(file):
        return None, error_response(
            f"Only MusicXML files can be {action}", 415, "unsupported-media-type"
        ), None
    source_path, failure = resolve_source(file, "MusicXML")
    if failure is not None:
        return None, failure, None
    return file, None, source_path
