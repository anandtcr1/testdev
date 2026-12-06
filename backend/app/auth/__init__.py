"""Authentication: sign-in against Active Directory, sessions, API keys and signed media links.

* directory.py  Active Directory over LDAP: check passwords, find people, read role groups
* accounts.py   roles from AD groups and from grants on the Users page; local accounts
* sessions.py   the session cookie (signed token) set at sign-in
* passwords.py  password hashes of local accounts (e.g. administrator)
* throttle.py   locks a username for a while after repeated wrong passwords
* api_keys.py   keys for other applications calling the API
* signing.py    short-lived HMAC signatures for preview/download links (<img> tags send no cookie
                to another origin and no API key)
* user.py       the signed-in user and the role hierarchy viewer < operator < admin
* manage.py     command line: create the administrator, reset a local password

With AUTH_ENABLED=false everything is open (development, tests).
"""
