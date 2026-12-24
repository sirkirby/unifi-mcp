"""Pictures in tool results.

A model sees a picture only when it arrives as an MCP image block. Encoded in a
result's JSON it is unreadable text, and a long one. So a picture has two forms:

- **On its way** it is data: a record holding ``image_base64`` and an image
  ``content_type``. Tools, batches and the relay pass it on like any other.
- **To the client a model reads through** it is an image block. The record keeps
  everything else and says which block is its own in ``attached_image``, counting
  from 1. Only the last one before that client attaches: this package when the
  client is connected to a server itself, the cloud worker when it is not.

``attach_images`` and ``restore_images`` are the only way between the two, and
undo each other. ``result_image_cases.json`` holds the rule's cases. The cloud
worker is tested against the same file: change them together.
"""

from __future__ import annotations

from typing import Any, NamedTuple

IMAGE = "image_base64"
CONTENT_TYPE = "content_type"
ATTACHED = "attached_image"


class Picture(NamedTuple):
    data: str
    content_type: str


def _is_picture(record: dict[str, Any]) -> bool:
    data, content_type = record.get(IMAGE), record.get(CONTENT_TYPE)
    return isinstance(data, str) and bool(data) and isinstance(content_type, str) and content_type.startswith("image/")


def attach_images(result: Any) -> tuple[Any, list[Picture]]:
    """*result* with each picture taken out, and the pictures in the order they are numbered."""
    pictures: list[Picture] = []

    def attach(value: Any) -> Any:
        if isinstance(value, list):
            return [attach(item) for item in value]
        if not isinstance(value, dict):
            return value
        if not _is_picture(value):
            return {key: attach(item) for key, item in value.items()}
        pictures.append(Picture(value[IMAGE], value[CONTENT_TYPE]))
        number = len(pictures)
        return {(ATTACHED if key == IMAGE else key): (number if key == IMAGE else item) for key, item in value.items()}

    return attach(result), pictures


def restore_images(result: Any, images: list[str]) -> Any:
    """*result* with each of its attached *images* (base64) put back as data."""
    if not images:
        return result
    if isinstance(result, list):
        return [restore_images(item, images) for item in result]
    if not isinstance(result, dict):
        return result
    number = result.get(ATTACHED)
    if type(number) is int and 1 <= number <= len(images):
        return {
            (IMAGE if key == ATTACHED else key): (images[number - 1] if key == ATTACHED else item)
            for key, item in result.items()
        }
    return {key: restore_images(item, images) for key, item in result.items()}
