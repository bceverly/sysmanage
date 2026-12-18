# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Check an uploaded report-branding logo before it is stored (ROADMAP 28.5).

The logo is embedded in every HTML report (a ``data:`` URL inside an
``<img src="...">``) and served back to the console, so neither the declared
type nor the bytes can be taken on trust:

* the type must be exactly one of four, never a prefix match -- the old
  ``startswith`` check let ``image/png" onerror="...`` through into the report
  HTML;
* a PNG, JPEG or WEBP must open as that format with Pillow;
* an SVG must be plain SVG: no DOCTYPE or entities, no script or
  foreignObject or other embedding element, no ``on...`` event attribute, and
  no link that leaves the document (only ``#fragment`` and ``data:image/``).
"""

import io
from typing import Optional

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException
from PIL import Image, UnidentifiedImageError

RASTER_FORMATS = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/webp": "WEBP",
}
SVG_TYPE = "image/svg+xml"
ALLOWED_TYPES = tuple(RASTER_FORMATS) + (SVG_TYPE,)

_SVG_FORBIDDEN_TAGS = frozenset(
    {
        "script",
        "foreignobject",
        "iframe",
        "embed",
        "object",
        "handler",
        "listener",
        "audio",
        "video",
    }
)
_HREF_NAMES = frozenset({"href", "src", "action", "formaction"})


def normalized_type(content_type: Optional[str]) -> Optional[str]:
    """The declared type without parameters, lower case; ``None`` unless it
    is exactly one of the allowed types."""
    media = (content_type or "").split(";", 1)[0].strip().lower()
    return media if media in ALLOWED_TYPES else None


def _local(name: str) -> str:
    """``{namespace}local`` -> ``local``, lower case."""
    return name.rsplit("}", 1)[-1].lower()


def _attribute_problem(name: str, value: str) -> Optional[str]:
    """Why one SVG attribute is refused, or ``None``."""
    attr = _local(name)
    if attr.startswith("on"):
        return "event-attribute"
    text = value.strip().lower()
    if attr in _HREF_NAMES and not text.startswith(("#", "data:image/")):
        return "external-link"
    if "javascript:" in text:
        return "javascript"
    return None


def _element_problem(element) -> Optional[str]:
    """Why one SVG element is refused, or ``None``."""
    if _local(element.tag) in _SVG_FORBIDDEN_TAGS:
        return "element"
    for name, value in element.attrib.items():
        problem = _attribute_problem(name, value)
        if problem:
            return problem
    return None


def _svg_problem(data: bytes) -> Optional[str]:
    """Why the SVG is refused, or ``None`` when it is plain SVG."""
    lowered = data.lower()
    if b"<!doctype" in lowered or b"<!entity" in lowered:
        return "doctype"
    try:
        root = SafeET.fromstring(data)
    except (SafeET.ParseError, DefusedXmlException, ValueError):
        return "not-xml"
    if _local(root.tag) != "svg":
        return "not-svg"
    for element in root.iter():
        problem = _element_problem(element)
        if problem:
            return problem
    return None


def _raster_problem(data: bytes, expected: str) -> Optional[str]:
    """Why the raster image is refused, or ``None`` when it is ``expected``."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            actual = image.format
            image.verify()
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        return "not-an-image"
    return None if actual == expected else "wrong-format"


def logo_problem(media_type: str, data: bytes) -> Optional[str]:
    """Why ``data`` is not a safe logo of ``media_type``, or ``None``."""
    if media_type == SVG_TYPE:
        return _svg_problem(data)
    expected = RASTER_FORMATS.get(media_type)
    if expected is None:
        return "type"
    return _raster_problem(data, expected)
