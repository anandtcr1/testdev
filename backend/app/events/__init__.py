"""Image events: recorded in the database (outbox) and published to the message broker.

* outbox.py      record_event(): called where images change, in the same transaction
* subscribers.py the subscriber config file (config/subscribers.toml)
* publisher.py   the service that copies events to one Redis stream per subscriber
"""
