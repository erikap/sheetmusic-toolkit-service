"""Helpers for reading JSON:API requests and building JSON:API responses."""

from flask import jsonify, request
from helpers import error

HTTP_STATUS_TITLES = {
    400: "Bad Request",
    404: "Not Found",
    415: "Unsupported Media Type",
    500: "Internal Server Error",
    504: "Gateway Timeout",
}


def request_payload():
    """Returns the JSON object body, or None when the body is absent or not JSON."""
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else None


def parse_bool(value, default=False):
    """Returns the value when it is a JSON boolean, otherwise the default."""
    return value if isinstance(value, bool) else default


def error_response(detail, status, code):
    return error(
        detail,
        status,
        code=code,
        title=HTTP_STATUS_TITLES.get(status, "Error"),
    )


def created_response(stored, source_file_id, status=201, extra_attributes=None):
    attributes = {
        "name": stored["name"],
        "format": stored["format"],
        "size": stored["size"],
    }
    attributes.update(extra_attributes or {})
    response = jsonify(
        {
            "data": {
                "type": "files",
                "id": stored["uuid"],
                "attributes": attributes,
                "relationships": {
                    "data-source": {
                        "data": {
                            "type": "files",
                            "id": stored["data_source_uuid"],
                        }
                    },
                    "interpreted-as": {
                        "data": {
                            "type": "files",
                            "id": source_file_id,
                        }
                    },
                },
                "links": {
                    "self": str(stored["resource"]),
                },
            }
        }
    )
    response.status_code = status
    response.headers["Content-Type"] = "application/vnd.api+json"
    return response
