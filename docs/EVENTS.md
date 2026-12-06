# Image events: guide for subscribing applications

The Satellite Image Classifier publishes an event every time a new image arrives and every time an image gets a location. Your application receives these events from a **message broker with history**: Redis Streams on the service's `eventbus` Redis.

## What you get

| Event | When | `data` contains |
|---|---|---|
| `image.detected` | A new file appeared in the watched folder, or someone uploaded one. Duplicate content does not produce an event. | The image record with `status: "detected"` and `source: "folder"` or `"upload"`. There is no location yet: processing takes a few seconds. |
| `image.located` | The image has a confident location (status `completed`), from processing or because a user confirmed it on the map. | The full result: `latitude`, `longitude`, `placeName`, `address` (country, state, district, village, road, postcode, …), `countries` with coverage, and the GeoJSON `footprint`. |

An image can get `image.located` more than once: after reprocessing, or when a user corrects the location. Treat each one as "insert or update this image".
Images that can't be located confidently go to manual review and produce no `image.located` until someone confirms them.

`data` is a snapshot of the image object of the REST API. Its `previewUrl` and `fileUrl` are signed links that expire after 1–2 hours; for a fresh link, fetch the image from the API with your API key.
Otherwise, `data` is exactly the image object of the REST API (`GET /api/v1/images/{id}`), described field by field in [API.md](API.md).

## Your stream

The service administrator adds your application to `config/subscribers.toml` and gives you:

| Item | Example |
|---|---|
| Broker address | `<server>:6380` |
| User name | `world-map` (your subscriber name) |
| Password | (from the administrator) |
| Stream | `sic:events:world-map` |
| Consumer group | `world-map` (already created for you) |

Your stream contains only the event types you subscribed to. It keeps the last **30 days** of history (`EVENT_RETENTION_DAYS`). Your user can read only your own stream.

```
redis://world-map:<password>@<server>:6380/0
```

## Message format

Each stream entry has these string fields:

| Field | Example | Meaning |
|---|---|---|
| `eventId` | `0b6f5a0e-…` | Unique ID of the event. Use it to ignore repeats. |
| `type` | `image.located` | Event type |
| `seq` | `42` | Global event number, increasing. The same number as in `GET /api/v1/events`. |
| `imageId` | `12d8e44c-…` | The image |
| `occurredAt` | `2026-12-04T12:08:19Z` | When it happened (UTC) |
| `data` | `{"imageId": …}` | The image result as JSON text: parse it |

## Reading the stream

Use your consumer group, so that:
- a restarted application continues exactly where it stopped,
- several instances of your application share the work,
- the service can show how far behind you are.

The loop:
1. On start, read with ID `0` to re-handle messages you received but didn't acknowledge, for example after a crash.
2. Then read with `>` for new messages, blocking up to a few seconds per call.
3. Acknowledge each message with `XACK` **after** you've handled it.

A complete Python example is in [examples/subscriber.py](examples/subscriber.py):

```python
import json, redis

r = redis.Redis.from_url("redis://world-map:<password>@<server>:6380/0", decode_responses=True)
stream, group, consumer = "sic:events:world-map", "world-map", "map-server-1"

while True:
    for _, messages in r.xreadgroup(group, consumer, {stream: ">"}, count=100, block=5000) or []:
        for msg_id, fields in messages:
            image = json.loads(fields["data"])
            if fields["type"] == "image.located":
                upsert_on_map(image["imageId"], image["latitude"], image["longitude"], image["footprint"])
            r.xack(stream, group, msg_id)
```

Any Redis client with stream support works, for example ioredis or node-redis for Node.js, Jedis or Lettuce for Java, and StackExchange.Redis for .NET. The commands are `XREADGROUP`, `XACK`, `XPENDING`, `XAUTOCLAIM` and `XRANGE`.

## Rules for receivers

- **At-least-once delivery.** In rare cases, such as a service restart at the wrong moment, the same event arrives twice. Ignore an `eventId` you have already handled.
- **Order.** Events for the same image are published in order. To be safe when processing in parallel, ignore a result whose `data.updatedAt` is older than the version you already hold.
- **Replay.** To rebuild your data, create a second group at the start of your stream (`XGROUP CREATE sic:events:world-map rebuild 0`), or read it with `XRANGE`. For history older than the retention period, use the REST feed: `GET /api/v1/events?after=<seq>&type=image.located`, paged with `nextAfter`.
- **Offline for a while?** Nothing is lost while your application is down, for up to the retention period. Longer than that, catch up through the REST feed from the last `seq` you handled.

## For the service administrator

Adding a subscriber:

1. Add an entry to `config/subscribers.toml`:
   ```toml
   [[subscriber]]
   name = "fleet-map"
   events = ["image.located"]        # or ["image.detected", "image.located"], or ["*"]
   history = "all"                   # "all": start with the retained history; "new": from now on
   password_env = "SUBSCRIBER_FLEET_MAP_PASSWORD"
   ```
2. Put the password in `.env`: `SUBSCRIBER_FLEET_MAP_PASSWORD=<long random string>`. Then run `docker compose up -d publisher` so it reads the new variable.
3. The publisher applies file changes on its own within a second. It creates the stream, the group and the user. With `history = "all"`, it also copies the retained history into the new stream from the database.

Removing a subscriber from the file disables its user. Its stream stays until you delete it yourself: `DEL sic:events:<name>` with the admin password.

Monitoring: `GET /api/v1/events/status` shows, for each subscriber, how many messages are retained, delivered but not acknowledged (`pending`) and not yet read (`lag`). It also shows whether the publisher is alive and how many events wait to be published.

Network: the broker listens on `EVENTBUS_PORT` (6380). Production binds it on all interfaces, so allow only the subscriber hosts in the firewall. It has password authentication but no TLS: keep it on the internal network.
