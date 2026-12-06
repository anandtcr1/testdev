"""Example subscriber for the Satellite Image Classifier events (Redis Streams).

Needs Python 3.10+ and `pip install redis`.

    EVENTBUS_URL=redis://world-map:<password>@<server>:6380/0 SUBSCRIBER=world-map python subscriber.py

What it shows:
* reading your stream with your consumer group (XREADGROUP), so several instances of your app
  can share the work and a restarted instance continues where it stopped,
* first re-handling messages that were delivered but not acknowledged before a crash,
* acknowledging (XACK) only after the message is handled,
* de-duplicating on eventId and ignoring out-of-date results via updatedAt (delivery is at-least-once).
"""

from __future__ import annotations

import json
import os
import socket

import redis

URL = os.environ["EVENTBUS_URL"]
SUBSCRIBER = os.environ.get("SUBSCRIBER", "world-map")
STREAM = f"sic:events:{SUBSCRIBER}"
GROUP = SUBSCRIBER  # created for you by the publisher; you may create more groups on your stream
CONSUMER = os.environ.get("CONSUMER", socket.gethostname())

seen_events: set[str] = set()  # use your database in a real application
latest: dict[str, str] = {}  # imageId -> updatedAt of the version you hold


def handle(fields: dict[str, str]) -> None:
    """Your application logic: e.g. add or move the image on your map."""
    if fields["eventId"] in seen_events:
        return  # already handled (redelivery)
    image = json.loads(fields["data"])
    if latest.get(image["imageId"], "") > image["updatedAt"]:
        return  # an older version arrived late
    latest[image["imageId"]] = image["updatedAt"]
    seen_events.add(fields["eventId"])
    if fields["type"] == "image.detected":
        print(f"[{fields['seq']}] new {image['source']} image {image['originalFilename']} (processing...)")
    else:  # image.located
        address = image.get("address") or {}
        print(
            f"[{fields['seq']}] located {image['originalFilename']}: {image['latitude']}, {image['longitude']} "
            f"- {image.get('placeName')} [{address.get('state')}, {address.get('countryCode')}] "
            f"via {image['method']} ({image['confidence']:.0%})"
        )


def main() -> None:
    r = redis.Redis.from_url(URL, decode_responses=True)
    # 1. messages delivered to this consumer earlier but never acknowledged (crash before XACK)
    start = "0"
    while True:
        batch = r.xreadgroup(GROUP, CONSUMER, {STREAM: start}, count=100)
        messages = batch[0][1] if batch else []
        if not messages:
            break
        for msg_id, fields in messages:
            handle(fields)
            r.xack(STREAM, GROUP, msg_id)
            start = msg_id
    # 2. new messages, waiting up to 5 s at a time
    print(f"Listening on {STREAM} as {GROUP}/{CONSUMER}")
    while True:
        for _stream, messages in r.xreadgroup(GROUP, CONSUMER, {STREAM: ">"}, count=100, block=5000) or []:
            for msg_id, fields in messages:
                handle(fields)
                r.xack(STREAM, GROUP, msg_id)


if __name__ == "__main__":
    main()
