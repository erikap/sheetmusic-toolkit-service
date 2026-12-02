"""Persists conversion output and registers it as an nfo:FileDataObject.

Outputs are copied to the shared volume and described in the triplestore so the
file service can list and serve them.
"""

import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from helpers import update
from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS, RDF, XSD

MU_CORE = Namespace("http://mu.semte.ch/vocabularies/core/")
NFO = Namespace("http://www.semanticdesktop.org/ontologies/2007/03/22/nfo#")
NIE = Namespace("http://www.semanticdesktop.org/ontologies/2007/01/19/nie#")
DBPEDIA = Namespace("http://dbpedia.org/ontology/")

FILE_RESOURCE_BASE = os.environ.get("FILE_RESOURCE_BASE", "http://music.data.gift/files")
FILES_SHARE = Path(os.environ.get("FILES_SHARE", "/share"))
SHARE_SCHEME = "share://"


def now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _file_data_object_triples(resource, uid, filename, size, fmt, created):
    timestamp = Literal(created.isoformat(), datatype=XSD.dateTime)
    extension = Path(filename).suffix.lstrip(".")
    return [
        (resource, RDF.type, NFO.FileDataObject),
        (resource, MU_CORE.uuid, Literal(uid)),
        (resource, NFO.fileName, Literal(filename)),
        (resource, NFO.fileSize, Literal(int(size))),
        (resource, NFO.fileCreated, timestamp),
        (resource, NFO.fileModified, timestamp),
        (resource, DCTERMS.created, timestamp),
        (resource, DCTERMS.modified, timestamp),
        (resource, DCTERMS.format, Literal(fmt)),
        # The file service looks this up for both metadata and downloads.
        (resource, DBPEDIA.fileExtension, Literal(extension)),
    ]


def store(source_resource, source_name, output_path, extension, fmt, suffix):
    created = now()

    filename = Path(source_name).name
    uid = str(uuid.uuid4())
    data_source_uid = str(uuid.uuid4())
    disk_name = f"{uid}.{extension}"
    output_name = f"{Path(filename).stem}-{suffix}-{uid}.{extension}"

    destination = FILES_SHARE / disk_name
    shutil.copyfile(output_path, destination)

    data_source = URIRef(f"{SHARE_SCHEME}{destination.name}")
    file_resource = URIRef(f"{FILE_RESOURCE_BASE}/{uid}")
    size = destination.stat().st_size

    graph = Graph()
    for triple in _file_data_object_triples(
        file_resource, uid, output_name, size, fmt, created
    ):
        graph.add(triple)
    for triple in _file_data_object_triples(
        data_source, data_source_uid, disk_name, size, fmt, created
    ):
        graph.add(triple)
    graph.add((data_source, NIE.dataSource, file_resource))
    graph.add((file_resource, NIE.interpretedAs, source_resource))

    triples = graph.serialize(format="nt").strip()
    update(f"INSERT DATA {{ {triples} }}")

    return {
        "resource": file_resource,
        "uuid": uid,
        "data_source": data_source,
        "data_source_uuid": data_source_uid,
        "name": output_name,
        "size": size,
        "format": fmt,
    }

